"""设置页不许在请求路径上探引擎：冷探测本机 3.0 秒，会把「点设置」变成没反应。

钉住这几条：
- 一份缓存都没有时，`engine_rows_for_page()` 立刻返回空 + pending，并踢后台；
- 后台探完之后，下一次调用就拿到行、pending 变 False；
- 有磁盘缓存时先给旧的（并后台补真的），不能因为缓存过期就重新等一遍；
- `settings_view()` 的返回里带 `engines_pending`，且整个调用不超过一次假探测的零头。
"""
from __future__ import annotations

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


@pytest.fixture(autouse=True)
def _clean_engine_state():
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
    assert "refreshEngineProbe(btn)" in block, "失败行的按钮要接到重新探测"
    assert "engine-retry" in block


def test_refresh_route_exists_and_returns_the_same_shape():
    src = (ROOT / "src" / "interfaces" / "web_api.py").read_text(encoding="utf-8")
    assert '"/api/engines/refresh"' in src, "重试按钮得有后端出口"
    assert "invalidate_engine_cache()" in src.split('"/api/engines/refresh"')[1][:400], \
        "重试要真作废缓存重探，不能只回个 ok"
