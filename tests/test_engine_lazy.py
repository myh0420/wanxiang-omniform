"""设置页不许在请求路径上探引擎：冷探测本机 3.0 秒，会把「点设置」变成没反应。

钉住这几条：
- 一份缓存都没有时，`engine_rows_for_page()` 立刻返回空 + pending，并踢后台；
- 后台探完之后，下一次调用就拿到行、pending 变 False；
- 有磁盘缓存时先给旧的（并后台补真的），不能因为缓存过期就重新等一遍；
- `settings_view()` 的返回里带 `engines_pending`，且整个调用不超过一次假探测的零头。
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from interfaces import web_api  # noqa: E402


def _rows(marker: int) -> list[dict]:
    return [{"id": "libreoffice", "name": "LibreOffice", "ready": marker > 0,
             "optional": False, "path": "/opt/soffice"}]


def _wait_lock_free(timeout: float = 40.0) -> None:
    """等上一个用例留下的后台探测真正跑完。

    只看 `_ENGINE_REFRESHING` 不够：fixture 下一次开始时会把它抹成 False，
    而那个线程可能仍在锁里跑 `soffice --version`（本机实测十几秒）。抹掉标记之后
    再进来的用例就会在锁上排队——上一轮 `test_settings_view_carries_the_flag`
    被拖到 14.39 秒、判据 `spent < 1.0` 假红，就是这么来的。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if web_api._ENGINE_ROWS_LOCK.acquire(blocking=False):
            web_api._ENGINE_ROWS_LOCK.release()
            return
        time.sleep(0.02)


@pytest.fixture(autouse=True)
def _clean_engine_state():
    _wait_lock_free()
    with web_api._ENGINE_ROWS_LOCK:
        web_api._ENGINE_ROWS = (0.0, [])
        web_api._ENGINE_ROWS_GEN += 1
        web_api._ENGINE_REFRESHING = False
    web_api._ENGINE_LAST_ERROR = ""
    yield
    deadline = time.time() + 5
    while time.time() < deadline:
        with web_api._ENGINE_ROWS_LOCK:
            if not web_api._ENGINE_REFRESHING:
                break
        time.sleep(0.02)
    _wait_lock_free()


def test_cold_page_call_returns_pending_without_probing(monkeypatch):
    probed = {"n": 0}

    def slow_probe() -> list[dict]:
        probed["n"] += 1
        time.sleep(0.8)          # 假装 import pyarrow / soffice --version
        return _rows(1)

    monkeypatch.setattr(web_api, "engine_status", slow_probe)
    monkeypatch.setattr(web_api.engine_cache, "load", lambda: None)
    started = time.time()
    rows, pending, error = web_api.engine_rows_for_page()
    spent = time.time() - started
    assert spent < 0.2, f"设置页又等探测了 {spent:.2f}s"
    assert rows == []
    assert pending is True
    # 后台必须真的被踢起来，否则这一页永远停在「正在探测」
    deadline = time.time() + 3
    while time.time() < deadline:
        rows, pending, error = web_api.engine_rows_for_page()
        if not pending:
            break
        time.sleep(0.02)
    assert probed["n"] >= 1, "后台没有去探"
    assert pending is False and rows and rows[0]["id"] == "libreoffice"


def test_disk_cache_is_served_at_once_and_refreshed_behind(monkeypatch):
    monkeypatch.setattr(web_api.engine_cache, "load", lambda: _rows(1))
    monkeypatch.setattr(web_api.engine_cache, "save", lambda rows: None)
    probed = {"n": 0}

    def probe() -> list[dict]:
        probed["n"] += 1
        return _rows(1)

    monkeypatch.setattr(web_api, "engine_status", probe)
    started = time.time()
    rows, pending, error = web_api.engine_rows_for_page()
    spent = time.time() - started
    assert spent < 0.2, f"读磁盘缓存不该花 {spent:.2f}s"
    assert pending is False
    assert rows and rows[0]["cached"] is True, "磁盘缓存的行要标 cached，页面才知道是旧结论"
    deadline = time.time() + 3
    while time.time() < deadline and probed["n"] == 0:
        time.sleep(0.02)
    assert probed["n"] >= 1, "给了旧结论也要在后台补一次真的"


def test_stale_memory_rows_do_not_reblock(monkeypatch):
    with web_api._ENGINE_ROWS_LOCK:
        web_api._ENGINE_ROWS = (time.time() - 3600, _rows(1))
        web_api._ENGINE_ROWS_GEN += 1
    monkeypatch.setattr(web_api.engine_cache, "load", lambda: None)
    monkeypatch.setattr(web_api.engine_cache, "save", lambda rows: None)
    monkeypatch.setattr(web_api, "engine_status", lambda: _rows(1))
    started = time.time()
    rows, pending, error = web_api.engine_rows_for_page()
    assert time.time() - started < 0.2, "内存里有旧结论就直接给，别重新探"
    assert pending is False and rows


def test_settings_view_carries_the_flag(monkeypatch):
    monkeypatch.setattr(web_api, "engine_status", lambda: _rows(1))
    monkeypatch.setattr(web_api.engine_cache, "load", lambda: None)
    monkeypatch.setattr(web_api.engine_cache, "save", lambda rows: None)
    started = time.time()
    view = web_api.settings_view()
    spent = time.time() - started
    assert "engines_pending" in view, "前端靠这个字段决定显示「正在探测」"
    assert view["engines"] == []
    assert view["engines_pending"] is True
    assert spent < 1.0, f"/api/settings 又被探测堵了 {spent:.2f}s"


def test_background_probe_is_single_flight(monkeypatch):
    gate = threading.Event()

    def slow_probe() -> list[dict]:
        gate.wait(timeout=2)
        return _rows(1)

    monkeypatch.setattr(web_api, "engine_status", slow_probe)
    monkeypatch.setattr(web_api.engine_cache, "load", lambda: None)
    for _ in range(5):
        web_api.engine_rows_for_page()
    with web_api._ENGINE_ROWS_LOCK:
        assert web_api._ENGINE_REFRESHING is True
    gate.set()


def test_page_call_never_waits_for_a_probe_holding_the_lock(monkeypatch):
    """启动预热线程会抱着这把锁跑 soffice --version（本机实测 12.5 秒）。

    设置页那条路要是 `with _ENGINE_ROWS_LOCK`，就陪着等完了——这正是冷开
    「点设置十几秒没反应」的真凶。所以它必须用非阻塞方式拿锁，拿不到直接给 pending。
    """
    monkeypatch.setattr(web_api.engine_cache, "load", lambda: None)
    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with web_api._ENGINE_ROWS_LOCK:
            held.set()
            release.wait(timeout=5)

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    assert held.wait(timeout=2), "锁没被别人占上，这条用例就白跑了"
    started = time.time()
    rows, pending, error = web_api.engine_rows_for_page()
    spent = time.time() - started
    release.set()
    thread.join(timeout=3)
    assert spent < 0.2, f"设置页陪着探测等了 {spent:.2f}s"
    assert rows == [] and pending is True

def test_frontend_shows_probing_row_and_keeps_asking():
    """页面那侧：pending 时显示「正在探测」，并且不许把徽章说成「就绪」。"""
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "settings.engineProbing" in js and "settings.engineProbingHint" in js
    assert "s.engines_pending === true" in js, "响应里的 pending 没被读"
    start = js.index("function renderEngines(engines, pending, error) {")
    pending_branch = js.index("if (pending === true) {", start)
    badge_sync = js.index("syncEngineBadge(", start)
    assert pending_branch < badge_sync, "pending 分支要 return 在徽章同步之前，否则把「还没数完」显示成「就绪」"
    assert "scheduleEngineRetry();" in js[pending_branch:badge_sync], "pending 要自己回来问"
    assert "enginePendingRetry >= 12" in js, "冷探测要十几秒，问两次就放弃等于永远停在探测中"


def test_failed_probe_surfaces_error_instead_of_eternal_pending(monkeypatch):
    """后台探测炸了，页面不许永远转「正在探测」——要把原因交出去。"""

    def boom() -> list[dict]:
        raise RuntimeError("onnxruntime DLL load failed")

    monkeypatch.setattr(web_api, "engine_status", boom)
    monkeypatch.setattr(web_api.engine_cache, "load", lambda: None)
    rows, pending, error = web_api.engine_rows_for_page()
    assert pending is True and rows == [] and error == ""
    deadline = time.time() + 3
    while time.time() < deadline:
        rows, pending, error = web_api.engine_rows_for_page()
        if not pending:
            break
        time.sleep(0.02)
    assert pending is False, "失败了却还停在 pending，页面会一直转"
    assert rows == []
    assert "onnxruntime DLL load failed" in error, f"失败原因没交出去：{error!r}"


def test_retry_clears_the_error_when_the_probe_recovers(monkeypatch):
    monkeypatch.setattr(web_api.engine_cache, "load", lambda: None)
    monkeypatch.setattr(web_api.engine_cache, "save", lambda rows: None)
    monkeypatch.setattr(web_api, "engine_status", lambda: (_ for _ in ()).throw(
        RuntimeError("bad install")))
    web_api.engine_rows_for_page()
    deadline = time.time() + 3
    while time.time() < deadline:
        _, pending, error = web_api.engine_rows_for_page()
        if not pending and error:
            break
        time.sleep(0.02)
    assert error, "先要造出失败态"

    monkeypatch.setattr(web_api, "engine_status", lambda: _rows(1))
    web_api.invalidate_engine_cache()          # 「重新探测」按钮走的就是这一步
    deadline = time.time() + 3
    while time.time() < deadline:
        rows, pending, error = web_api.engine_rows_for_page()
        if not pending and rows:
            break
        time.sleep(0.02)
    assert rows and error == "", "重试之后旧异常必须清掉，不然页面还在报失败"


def test_one_broken_engine_does_not_take_down_the_list(monkeypatch):
    """坏一个引擎（半装的 wheel / 缺 DLL）不该让整页 500，也不该整列消失。"""
    monkeypatch.setattr(web_api.PYARROW_MANAGER, "status", lambda: (_ for _ in ()).throw(
        ImportError("DLL load failed while importing lib: 找不到指定的模块")))
    rows = web_api.engine_status()
    pyarrow = next(r for r in rows if r["id"] == "pyarrow")
    assert pyarrow["ready"] is False
    assert pyarrow["optional"] is True, "坏了别算成「必需引擎缺失」，顶栏会一直红"
    assert "探测出错" in pyarrow["message"] and "DLL load failed" in pyarrow["message"]
    assert pyarrow.get("probe_failed") is True, "要标成「探不出来」，前端才挂得出重试"
    assert len(rows) >= 6, "其它引擎必须照旧列出来"


def test_frontend_puts_retry_on_the_broken_engine_row():
    """坏掉的那一行自己带重试：装好之后点一下变绿，不用整页刷新。"""
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "e.probe_failed" in js, "前端没读 probe_failed，失败行就没有重试入口"
    assert "settings.engineProbeRetry" in js
    start = js.index("function renderEngines(engines, pending, error) {")
    block = js[start:start + 4200]
    assert ("refreshEngineProbe(btn)" in block or "engineRetryNode()" in block), "失败行要接到重新探测"
    assert ("engine-retry" in block or "engineRetryNode()" in block)


def test_refresh_route_exists_and_returns_the_same_shape():
    src = (ROOT / "src" / "interfaces" / "web_api.py").read_text(encoding="utf-8")
    assert '"/api/engines/refresh"' in src, "重试按钮得有后端出口"
    assert "invalidate_engine_cache()" in src.split('"/api/engines/refresh"')[1][:400], \
        "重试要真作废缓存重探，不能只回个 ok"


def test_probe_failure_survives_the_disk_cache(tmp_path):
    """坏安装的结论必须跟着缓存走：读回来还是「探测失败」，不是「未安装」。"""
    row = {"id": "jxl", "name": "JPEG XL", "path": "", "ready": False,
           "optional": True, "source": "missing", "state": "failed",
           "probe_failed": True,
           "message": "探测出错：ImportError: missing DLL libjxl"}
    web_api.engine_cache.save([row], root=tmp_path)
    loaded = web_api.engine_cache.load(root=tmp_path)
    assert loaded, "刚写的缓存读不回来"
    saved = loaded[0]
    assert saved.get("probe_failed") is True, "probe_failed 没落盘，重启就退化成「未安装」"
    assert "探测出错" in saved.get("message", "")
    filled = web_api._absolute_rows(loaded)[0]
    assert filled["state"] == "failed", "读回来被写成了 idle/未安装"
    assert filled["probe_failed"] is True
    assert "探测出错" in filled["message"], "缓存行把原因换成了「未安装」"


def test_failed_snapshot_gets_a_short_life(tmp_path):
    """修好安装之后不该被一份失败快照按住 12 小时。"""
    row = {"id": "jxl", "name": "JPEG XL", "path": "", "ready": False,
           "optional": True, "probe_failed": True, "message": "探测出错"}
    web_api.engine_cache.save([row], root=tmp_path)
    path = web_api.engine_cache.cache_path(tmp_path)
    import json
    data = json.loads(path.read_text(encoding="utf-8"))
    data["probed_at"] = time.time() - 60
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert web_api.engine_cache.load(root=tmp_path), "一分钟前的失败快照该还能用"
    data["probed_at"] = time.time() - (web_api.engine_cache.FAILED_TTL + 60)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert web_api.engine_cache.load(root=tmp_path) is None, "过了失败 TTL 必须作废重探"


def test_healthy_snapshot_still_lives_long(tmp_path):
    """健康结论不受失败 TTL 影响，仍按 12 小时走，别为了坏安装把加速全废了。"""
    row = {"id": "pyarrow", "name": "PyArrow", "ready": False,
           "optional": True, "path": ""}
    web_api.engine_cache.save([row], root=tmp_path)
    path = web_api.engine_cache.cache_path(tmp_path)
    import json
    data = json.loads(path.read_text(encoding="utf-8"))
    data["probed_at"] = time.time() - 6 * 3600
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert web_api.engine_cache.load(root=tmp_path), "六小时前的健康快照不该作废"


def test_cached_failure_kicks_another_probe(monkeypatch):
    """缓存里带着「探不出来」的行时要补一次真探测：刚修好的安装该自己变绿。"""
    failed = [{"id": "jxl", "name": "JPEG XL", "path": "", "ready": False,
               "optional": True, "probe_failed": True, "message": "探测出错"}]
    healed = [{"id": "jxl", "name": "JPEG XL", "path": "/x/pillow_jxl/__init__.py",
               "ready": True, "optional": True, "path_exists": True}]
    monkeypatch.setattr(web_api.engine_cache, "load", lambda *a, **k: [dict(r) for r in failed])
    monkeypatch.setattr(web_api.engine_cache, "save", lambda *a, **k: None)
    calls = {"n": 0}

    def fake_status() -> list[dict]:
        calls["n"] += 1
        return healed

    monkeypatch.setattr(web_api, "engine_status", fake_status)
    rows, pending, error = web_api.engine_rows_for_page()
    assert rows and rows[0]["probe_failed"] is True and pending is False
    deadline = time.time() + 3
    while time.time() < deadline:
        rows, pending, error = web_api.engine_rows_for_page()
        if rows and not rows[0].get("probe_failed"):
            break
        time.sleep(0.02)
    assert calls["n"] >= 1, "缓存里的失败结论没有触发补探，修好后也不会自己变绿"
    assert rows[0]["ready"] is True and not rows[0].get("probe_failed")


def test_failed_ttl_can_be_tuned_by_env(monkeypatch):
    """装在慢盘上可以把失败快照的寿命调大，别写死。"""
    row = {"id": "jxl", "name": "JPEG XL", "path": "", "ready": False,
           "optional": True, "probe_failed": True, "message": "探测出错"}
    import json
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        web_api.engine_cache.save([row], root=root)
        path = web_api.engine_cache.cache_path(root)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["probed_at"] = time.time() - 120
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        assert web_api.engine_cache.load(root=root), "默认 5 分钟，两分钟前的失败快照该还能用"
        monkeypatch.setenv("OMNIFORM_ENGINE_FAILED_TTL", "60")
        assert web_api.engine_cache.load(root=root) is None, "调到 1 分钟后同一份快照必须作废"
    monkeypatch.delenv("OMNIFORM_ENGINE_FAILED_TTL", raising=False)


def test_lan_view_gets_a_hint_not_a_dead_button():
    """手机/局域网页只读：/api/engines/refresh 在手机上一定 403，别给点不动的按钮。"""
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "function isLanView()" in js and "function engineRetryNode()" in js
    assert "settings.engineProbeRetryOnPc" in js, "手机上要说明「到电脑上点」"
    # 两处失败行都走同一个 helper，别再各自 new 一枚按钮
    assert js.count("engineRetryNode()") >= 3, "失败行与 helper 内部各一处"
    start = js.index("function engineRetryNode()")
    block = js[start:start + 700]
    assert "isLanView()" in block and "engine-retry" in block
    # 动作改由文档级委托接管（行会被反复重画，绑在节点上容易跟旧节点一起丢）
    assert "dataset.engineRetry" in block
    assert js.count("refreshEngineProbe(") >= 2, "定义与委托回收各一处"


def test_engine_failure_on_task_card_lands_on_the_engine_panel():
    """任务卡上「打开设置检查引擎」要落到引擎那一块，不是设置页最顶上。"""
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    assert "function goToEngines()" in js
    start = js.index("action.page === 'settings'")
    assert "goToEngines()" in js[start:start + 120], "任务卡的动作还在裸调 showPage"


def test_mobile_whitelist_keeps_probe_refresh_host_only():
    """手机端只读：能看到引擎状态（GET /api/settings），但不许触发本机探测。"""
    sys.path.insert(0, str(ROOT / "src"))
    from interfaces import lan

    assert "/api/settings" in lan.MOBILE_GET
    assert "/api/engines/refresh" not in lan.MOBILE_POST, "手机上不许触发本机探测"


def test_center_engines_falls_back_to_the_document_scroller():
    """窄屏/手机是整页滚动：再按 .main 的 scrollTop 算，徽章跳过去只滚几十像素。"""
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    start = js.index("function centerEngines()")
    block = js[start:start + 1200]
    assert "document.scrollingElement" in block, "整页滚动这条兜底没了"
    assert "scrollHeight <= scroller.clientHeight" in block, ".main 不可滚时要判出来"
    assert "root.scrollTop + box.top - pad" in block, "整页滚动要按列表自己的位置算"


def test_pending_row_does_not_swallow_the_engine_jump():
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    start = js.index("function renderEngines(engines, pending, error) {")
    pending_block = js[start:js.index("if (error) {", start)]
    assert "engineJumpPending = false" not in pending_block, \
        "占位行就把「等会儿要定位」的标记吃掉，真数据画出来后不会再滚"


def test_engine_jump_keeps_resettling_with_timers_not_frames():
    """布局是分批到的，摆一次不算数；而且节奏必须是定时器——页面不在前台时
   浏览器会停掉 requestAnimationFrame，单靠它这条循环一帧都不跑。"""
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    start = js.index("function settleEngines(")
    end = js.index("function goToEngines(", start)
    block = js[start:end]
    assert "setTimeout(tick, 120)" in block, "重校节奏要落在定时器上"
    assert "requestAnimationFrame" not in block, "后台标签会停 rAF，跳转会彻底不动"
    assert block.count("centerEngines()") >= 2, "入口要就地摆一次，后面继续校"


def test_engine_jump_does_not_bail_before_the_list_exists():
    """设置页是第一次进来才搭出来的，点按钮那一刻列表可能还没有。"""
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    start = js.index("function goToEngines(")
    block = js[start:js.index("\n}", js.index("settleEngines();", start))]
    assert "if (!list) return" not in block, "早退会让整条跳转静默不做"
    assert "engineJumpPending = true" in block
    assert "settleEngines()" in block


def test_home_dir_change_does_not_throw_the_engine_cache_away(tmp_path, monkeypatch):
    """换工作目录（隔离调试、多份便携版）不代表引擎装法变了，缓存要留着。"""
    from infrastructure.engines import cache

    monkeypatch.setenv("OMNIFORM_HOME", str(tmp_path / "home-a"))
    first = cache.fingerprint()
    monkeypatch.setenv("OMNIFORM_HOME", str(tmp_path / "home-b"))
    assert cache.fingerprint() == first, "OMNIFORM_HOME 不该再参与指纹"

    monkeypatch.setenv("OMNIFORM_ENGINE_CACHE_TTL", "43200")
    cache.save([{"id": "ffmpeg", "name": "FFmpeg", "ready": False}], root=tmp_path)
    rows = cache.load(root=tmp_path)
    assert rows and rows[0]["id"] == "ffmpeg", "换个 home 就该直接命中旧缓存"


def test_read_only_install_falls_back_to_the_user_data_dir(tmp_path, monkeypatch):
    """装到 Program Files 时 data/ 写不进去，快照要退到用户数据目录，别白等一次 import。"""
    from infrastructure.engines import cache

    blocker = tmp_path / "readonly"
    blocker.write_text("i am a file, not a dir", encoding="utf-8")
    monkeypatch.setattr(cache, "cache_path", lambda root=None: blocker / "data" / "engine_cache.json")
    monkeypatch.setattr(cache, "fallback_cache_path", lambda: tmp_path / "userdata" / "engine_cache.json")

    cache.save([{"id": "ffmpeg", "name": "FFmpeg", "ready": False}], root=None)
    assert (tmp_path / "userdata" / "engine_cache.json").is_file(), "主位置写不进时要落到用户目录"
    rows = cache.load(root=None)
    assert rows and rows[0]["id"] == "ffmpeg", "回退那份也要能读回来"


def test_explicit_root_never_consults_the_fallback(tmp_path, monkeypatch):
    """测试/调用方指定了 root，就只看那一份，不许偷偷用全局用户目录的缓存。"""
    from infrastructure.engines import cache

    monkeypatch.setattr(cache, "fallback_cache_path", lambda: tmp_path / "userdata" / "engine_cache.json")
    assert cache.load(root=tmp_path / "empty") is None


def _engine_rows_for_cli(*, missing: bool) -> list[dict]:
    rows = [
        {"id": "ffmpeg", "name": "FFmpeg", "ready": True, "path": "tools/ffmpeg/ffmpeg.exe"},
        {"id": "libreoffice", "name": "LibreOffice", "ready": True, "path": "tools/libreoffice/soffice"},
    ]
    if missing:
        rows.append({"id": "ghostscript", "name": "Ghostscript", "ready": False, "path": "",
                     "message": "", "probe_failed": False})
    return rows


def test_cli_engines_reports_the_same_table_and_fails_on_missing(monkeypatch, capsys):
    """以前引擎状态只有界面能看到，无头机器上只能靠一次失败转换去猜。"""
    from interfaces import cli

    calls = {}

    def fake_cached(*, fresh=False):
        calls["fresh"] = fresh
        return _engine_rows_for_cli(missing=True)

    monkeypatch.setattr(web_api, "engine_status_cached", fake_cached)
    monkeypatch.setattr(sys, "argv", ["omniform", "engines"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1, "缺引擎要能当信号给 CI/巡检用"
    out = capsys.readouterr().out
    assert "FFmpeg" in out and "LibreOffice" in out and "Ghostscript" in out
    assert calls["fresh"] is False, "默认走缓存"


def test_cli_engines_refresh_skips_the_cache_and_json_is_parseable(monkeypatch, capsys):
    from interfaces import cli

    calls = {}
    monkeypatch.setattr(web_api, "engine_status_cached",
                        lambda *, fresh=False: calls.update(fresh=fresh) or _engine_rows_for_cli(missing=False))
    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "--refresh", "--json"])
    cli.main()
    assert calls["fresh"] is True, "--refresh 要真去重探"
    payload = json.loads(capsys.readouterr().out)
    assert [row["id"] for row in payload] == ["ffmpeg", "libreoffice"]


# --- engines install：看懂缺哪个之后，还得能在无头机器上直接装掉 ---

class _FakeEngine:
    """假装一个管理器：start_install() 立刻回快照，status() 每次推进一格。"""

    def __init__(self, states, ready_at_end=False):
        self._states = list(states)
        self._index = 0
        self.calls = {"start": 0, "status": 0}
        self._ready_at_end = ready_at_end

    def start_install(self):
        self.calls["start"] += 1
        return self.status()

    def status(self):
        self.calls["status"] += 1
        index = min(self._index, len(self._states) - 1)
        state, progress, message = self._states[index]
        if self._index < len(self._states) - 1:
            self._index += 1
        ready = self._ready_at_end and index >= len(self._states) - 1
        return {"id": "libreoffice", "name": "LibreOffice", "state": state,
                "progress": progress, "message": message, "ready": ready}


def test_cli_engines_install_refuses_engines_without_a_manager(monkeypatch, capsys):
    """FFmpeg/UnRAR/Ghostscript 没有下载器，别让它假装在装。"""
    from interfaces import cli

    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "install", "ghostscript"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    out = capsys.readouterr().out
    assert "ghostscript" in out and "tools/" in out, "要告诉人手动放哪"


def test_cli_engines_install_needs_a_target_id(monkeypatch, capsys):
    from interfaces import cli

    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "install"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "engines install libreoffice" in capsys.readouterr().out


def test_cli_engines_install_returns_immediately_when_already_ready(monkeypatch, capsys):
    """已经就位就别再走一遍下载，直接回 0。"""
    from interfaces import cli

    fake = _FakeEngine([("done", 100, "已就位")], ready_at_end=True)
    monkeypatch.setattr(web_api, "engine_manager", lambda engine_id="": fake)
    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "install", "libreoffice"])
    cli.main()
    assert fake.calls["status"] <= 1, "已就位不该再轮询一轮"
    assert "已就位" in capsys.readouterr().out


def test_cli_engines_install_follows_progress_to_done(monkeypatch, capsys):
    """真装的时候要等它有结论，不能启动完就报成功。"""
    from interfaces import cli

    fake = _FakeEngine([("downloading", 0, "开始下载"),
                        ("downloading", 40, "下载 40%"),
                        ("extracting", 90, "解包"),
                        ("done", 100, "装好了")], ready_at_end=True)
    monkeypatch.setattr(web_api, "engine_manager", lambda engine_id="": fake)
    monkeypatch.setattr(cli.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "install", "soffice"])
    cli.main()
    assert fake.calls["start"] == 1
    out = capsys.readouterr().out
    assert "[ 40%]" in out and "[100%]" in out
    assert "装好了" in out


def test_cli_engines_install_fails_loudly_when_the_download_fails(monkeypatch, capsys):
    from interfaces import cli

    fake = _FakeEngine([("downloading", 10, "开始下载"), ("failed", 0, "网络断了")])
    monkeypatch.setattr(web_api, "engine_manager", lambda engine_id="": fake)
    monkeypatch.setattr(cli.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "install", "pyarrow"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1, "装失败了不能算成功"
    assert "网络断了" in capsys.readouterr().out


def test_cli_engines_install_gives_up_after_the_timeout(monkeypatch, capsys):
    """下载卡住时别把 CI 挂到天荒地老，超时要退出并提示去看结果。"""
    from interfaces import cli

    fake = _FakeEngine([("downloading", 5, "一直不动")])
    monkeypatch.setattr(web_api, "engine_manager", lambda engine_id="": fake)
    monkeypatch.setattr(cli.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(sys, "argv",
                        ["omniform", "engines", "install", "ocr", "--timeout", "0"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    assert "0 秒" in capsys.readouterr().out

"""追加到 tests/test_engine_lazy.py 的 engines path / uninstall 用例。"""


class _ManagedEngine:
    """假装一个管理器：只关心它的安装目录与卸载结果。"""

    def __init__(self, install_dir, ready=True, name="JXL"):
        self._dir = install_dir
        self._ready = ready
        self.name = name
        self.uninstalled = 0

    def install_dir(self):
        return self._dir

    def uninstall(self):
        from infrastructure.engines.manager import uninstall_tree

        self.uninstalled += 1
        return uninstall_tree(self)


def _rows_for_path(*keys):
    return [{"id": key, "name": key.upper(), "ready": True, "path": "", "source": "bundled"}
            for key in keys]


def test_cli_engines_path_does_not_scan_sizes_by_default(monkeypatch, capsys):
    """数一棵 LibreOffice 要 30 秒：默认不扫，只有 --size 才扫。"""
    from interfaces import cli

    calls = []
    fake_dirs = {key: tmp_home(monkeypatch, key) for key in ("libreoffice", "pyarrow", "jxl", "ocr")}
    monkeypatch.setattr(web_api, "engine_status_cached", lambda **_: _rows_for_path(*fake_dirs))
    monkeypatch.setattr(web_api, "engine_manager", lambda engine_id="": _ManagedEngine(fake_dirs[engine_id]))
    from infrastructure.engines import manager as manager_module

    monkeypatch.setattr(manager_module, "tree_size", lambda path: calls.append(path) or 12345678)
    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "path"])
    cli.main()
    assert calls == [], "默认不该遍历目录"
    out = capsys.readouterr().out
    assert "libreoffice" in out.lower() or "LibreOffice".lower() in out.lower()
    assert "—" in out, "存在但没扫要给个占位符，不能假装是 0"


def test_cli_engines_path_with_size_reports_megabytes(monkeypatch, capsys):
    from interfaces import cli

    fake_dirs = {key: tmp_home(monkeypatch, key) for key in ("libreoffice", "pyarrow", "jxl", "ocr")}
    monkeypatch.setattr(web_api, "engine_status_cached", lambda **_: _rows_for_path(*fake_dirs))
    monkeypatch.setattr(web_api, "engine_manager", lambda engine_id="": _ManagedEngine(fake_dirs[engine_id]))
    from infrastructure.engines import manager as manager_module

    monkeypatch.setattr(manager_module, "tree_size", lambda path: 12_300_000)
    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "path", "--size"])
    cli.main()
    assert "12.3 MB" in capsys.readouterr().out


def tmp_home(monkeypatch, key):
    """一个真实存在的小目录，冒充某个引擎的安装目录。"""
    import tempfile

    path = Path(tempfile.mkdtemp()) / "tools" / key
    path.mkdir(parents=True)
    (path / "placeholder.txt").write_text("x", encoding="utf-8")
    return path


def test_cli_engines_uninstall_refuses_without_yes(monkeypatch, capsys, tmp_path):
    """不带 --yes 只报路径，一个字节都不动。"""
    from interfaces import cli

    home = tmp_path / "tools" / "jxl"
    home.mkdir(parents=True)
    (home / "keep.txt").write_text("still here", encoding="utf-8")
    engine = _ManagedEngine(home)
    monkeypatch.setattr(web_api, "engine_manager", lambda engine_id="": engine)
    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "uninstall", "jxl"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    out = capsys.readouterr().out
    assert str(home) in out and "--yes" in out
    assert (home / "keep.txt").is_file(), "没确认就删了就是事故"
    assert engine.uninstalled == 0


def test_cli_engines_uninstall_removes_the_tools_dir_and_drops_the_cache(monkeypatch, capsys, tmp_path):
    from interfaces import cli

    tools = tmp_path / "tools"
    home = tools / "jxl"
    home.mkdir(parents=True)
    (home / "lib").mkdir()
    (home / "lib" / "big.bin").write_bytes(b"0" * 4096)
    neighbour = tools / "pyarrow"
    neighbour.mkdir()
    (neighbour / "keep.txt").write_text("keep", encoding="utf-8")
    engine = _ManagedEngine(home)
    engine.root = tmp_path
    invalidated = []
    monkeypatch.setattr(web_api, "engine_manager", lambda engine_id="": engine)
    monkeypatch.setattr(web_api, "invalidate_engine_cache", lambda: invalidated.append(True))
    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "uninstall", "jxl", "--yes"])
    cli.main()
    assert not home.exists(), "确认之后要真删"
    assert (neighbour / "keep.txt").is_file(), "别的引擎目录不许碰"
    assert invalidated, "删完要作废引擎缓存，不然下一次还念「就位」"
    assert "已卸载" in capsys.readouterr().out


def test_uninstall_refuses_a_dir_outside_tools(tmp_path):
    """安装目录形状不对就别动手：宁可不删，也不删到 tools 外面去。"""
    from infrastructure.engines.manager import uninstall_tree

    outside = tmp_path / "not-tools" / "jxl"
    outside.mkdir(parents=True)
    (outside / "keep.txt").write_text("keep", encoding="utf-8")

    class _Engine:
        root = tmp_path
        _state = "idle"

        def install_dir(self):
            return outside

    result = uninstall_tree(_Engine())
    assert result["removed"] is False and result["reason"] == "refused"
    assert (outside / "keep.txt").is_file()


def test_uninstall_reports_absent_and_busy(tmp_path):
    from infrastructure.engines.manager import uninstall_tree

    class _Engine:
        root = tmp_path
        _state = "idle"

        def install_dir(self):
            return tmp_path / "tools" / "jxl"

    assert uninstall_tree(_Engine())["reason"] == "absent"

    class _Busy(_Engine):
        _state = "downloading"

    assert uninstall_tree(_Busy())["reason"] == "busy", "正在装的时候删目录只会删出半份"


def test_cli_engines_uninstall_absent_exits_one(monkeypatch, capsys, tmp_path):
    from interfaces import cli

    engine = _ManagedEngine(tmp_path / "tools" / "jxl")
    engine.root = tmp_path
    monkeypatch.setattr(web_api, "engine_manager", lambda engine_id="": engine)
    monkeypatch.setattr(web_api, "invalidate_engine_cache", lambda: None)
    monkeypatch.setattr(sys, "argv", ["omniform", "engines", "uninstall", "jxl", "--yes"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    assert "不存在" in capsys.readouterr().out


def test_start_install_says_it_will_resume_the_partial_download(tmp_path):
    """半成品还在时，点安装第一句就得说「接着下、还差多少」，别让人以为要从头来。"""
    from infrastructure.engines import downloader, manager

    root = tmp_path
    downloads = root / "data" / "downloads" / "libreoffice"
    downloads.mkdir(parents=True)
    engine = manager.EngineManager(root)
    part = downloader.partial_path(downloads / engine.spec.filename)
    part.write_bytes(b"x" * (8 << 20))
    downloader._save_meta(part, {"total": 30 << 20})

    started = {}
    # 别真起线程去下 359MB：只验「开工时那句话」
    monkeypatch_ok = True
    engine._worker = lambda: started.setdefault("ran", True)
    snapshot = engine.start_install()
    assert "接着下" in snapshot["message"]
    assert "还差" in snapshot["message"]
    assert monkeypatch_ok and started.get("ran") is True


def test_start_install_without_partial_says_plain_prepare(tmp_path):
    """没有半成品时别硬说「接着下」——那会让人以为上次真下过。"""
    from infrastructure.engines import manager

    engine = manager.EngineManager(tmp_path)
    engine._worker = lambda: None
    snapshot = engine.start_install()
    assert "接着下" not in snapshot["message"]
    assert "准备下载" in snapshot["message"]

def test_uninstall_renames_first_so_a_failed_delete_cannot_leave_half_a_tree(tmp_path, monkeypatch):
    """删一半最糟：Windows 上被占用时，tools/<引擎名> 里会剩半棵树，探测还认成「装着」。

    所以先整目录改名（瞬时），删不动就把残留报出来——引擎名那一层必须干净消失。
    """
    from infrastructure.engines import manager as engine_manager_mod

    tools = tmp_path / "tools"
    target = tools / "libreoffice"
    (target / "program").mkdir(parents=True)
    (target / "program" / "soffice.com").write_text("x", encoding="utf-8")

    class _Fake:
        root = tmp_path
        _state = "idle"

        def install_dir(self):
            return target

    real_rmtree = engine_manager_mod.shutil.rmtree
    calls = {"n": 0}

    def flaky_rmtree(path, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError(13, "拒绝访问。", str(path))
        return real_rmtree(path, *a, **kw)

    monkeypatch.setattr(engine_manager_mod.shutil, "rmtree", flaky_rmtree)
    result = engine_manager_mod.uninstall_tree(_Fake())
    assert result["removed"] is True, "名字摘掉了就算卸载成功，否则引擎那一层会留半棵树"
    assert not target.exists(), "tools/libreoffice 必须消失"
    assert "残留" in result["detail"] or result["detail"] == ""
