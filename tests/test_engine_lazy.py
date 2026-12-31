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
    rows, pending = web_api.engine_rows_for_page()
    spent = time.time() - started
    assert spent < 0.2, f"设置页又等探测了 {spent:.2f}s"
    assert rows == []
    assert pending is True
    # 后台必须真的被踢起来，否则这一页永远停在「正在探测」
    deadline = time.time() + 3
    while time.time() < deadline:
        rows, pending = web_api.engine_rows_for_page()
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
    rows, pending = web_api.engine_rows_for_page()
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
    rows, pending = web_api.engine_rows_for_page()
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
    rows, pending = web_api.engine_rows_for_page()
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
    start = js.index("function renderEngines(engines, pending) {")
    pending_branch = js.index("if (pending === true) {", start)
    badge_sync = js.index("syncEngineBadge(", start)
    assert pending_branch < badge_sync, "pending 分支要 return 在徽章同步之前，否则把「还没数完」显示成「就绪」"
    assert "scheduleEngineRetry();" in js[pending_branch:badge_sync], "pending 要自己回来问"
    assert "enginePendingRetry >= 12" in js, "冷探测要十几秒，问两次就放弃等于永远停在探测中"
