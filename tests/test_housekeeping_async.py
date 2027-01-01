"""设置页的「缓存占用」不能把界面堵住。

真实事件：`test_web_async` 在 `/api/settings` 上超时失败——那个接口每次都
递归走一遍缓存目录算体量（本机冷跑 2 秒，磁盘被 FFmpeg/LibreOffice 占着时
能到 20 秒以上），而设置页一开、应用一启动就打它。用户看到的是「设置页打不开」。

改法是把「数目录」挪出请求路径：结果缓存 60 秒，过期只在后台重算，接口先回
`pending`；只有用户点清理那种「确实要看新数字」的场合才同步重算。这里钉住
这几条行为，尤其「接口不许被磁盘堵住」这条。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from interfaces import web_api  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_cache():
    """每个用例从「没算过」开始，顺带把线程状态清干净。"""
    with web_api._HOUSEKEEPING_LOCK:
        web_api._HOUSEKEEPING_CACHE["payload"] = None
        web_api._HOUSEKEEPING_CACHE["at"] = 0.0
        web_api._HOUSEKEEPING_BUSY = False
    yield
    deadline = time.time() + 5
    while time.time() < deadline:
        with web_api._HOUSEKEEPING_LOCK:
            if not web_api._HOUSEKEEPING_BUSY:
                break
        time.sleep(0.02)


def _payload(marker: int = 1) -> dict:
    """慢面（缓存体量）那块的形状，跟 _scan_cache_usage 的返回一致。"""
    return {"caches": [], "cache_bytes": marker, "cache_size": f"{marker} B"}


def test_cold_request_is_not_blocked_by_the_disk_walk(monkeypatch):
    slow = {"calls": 0}

    def slow_scan() -> dict:
        slow["calls"] += 1
        time.sleep(0.6)          # 假装目录很大
        return _payload(7)

    monkeypatch.setattr(web_api, "_scan_cache_usage", slow_scan)
    started = time.time()
    first = web_api.housekeeping_view()
    spent = time.time() - started
    assert spent < 0.3, f"接口等了 {spent:.2f}s，等于又把界面堵住了"
    assert first["caches_pending"] is True
    assert first["cache_bytes"] is None
    assert isinstance(first["history_path"], str)   # 形状齐全，前端不用判空
    assert {"caches", "cache_bytes", "cache_size", "history_rows",
            "history_bytes", "history_path", "retry"} <= set(first)


def test_history_numbers_do_not_wait_for_the_slow_half():
    """历史行数是读一个文件就能答的，没理由陪着 40 秒的缓存体量一起挂「统计中」。"""
    assert web_api.housekeeping_view()["history_rows"] is not None
    assert web_api.housekeeping_view()["caches_pending"] is True


def test_background_warm_fills_the_numbers(monkeypatch):
    monkeypatch.setattr(web_api, "_scan_cache_usage", lambda: _payload(9))
    assert web_api.housekeeping_view()["caches_pending"] is True
    deadline = time.time() + 3
    second = None
    while time.time() < deadline:
        second = web_api.housekeeping_view()
        if second.get("caches_pending") is False and not second.get("stale"):
            break
        time.sleep(0.02)
    assert second is not None
    assert second["cache_bytes"] == 9
    assert second["cache_size"] == "9 B"


def test_fresh_cache_is_reused_without_rescanning(monkeypatch):
    calls = {"n": 0}

    def scan() -> dict:
        calls["n"] += 1
        return _payload(calls["n"])

    monkeypatch.setattr(web_api, "_scan_cache_usage", scan)
    first = web_api.housekeeping_view(refresh=True)
    assert first["cache_bytes"] == 1
    for _ in range(5):
        assert web_api.housekeeping_view()["cache_bytes"] == 1
    assert calls["n"] == 1, "10 分钟内不该再走一遍目录"


def test_stale_cache_is_served_immediately_and_refreshed_behind(monkeypatch):
    monkeypatch.setattr(web_api, "_scan_cache_usage", lambda: _payload(5))
    with web_api._HOUSEKEEPING_LOCK:
        web_api._HOUSEKEEPING_CACHE["payload"] = _payload(4)
        web_api._HOUSEKEEPING_CACHE["at"] = time.time() - 3600
    served = web_api.housekeeping_view()
    assert served["cache_bytes"] == 4       # 先给旧的，不让界面空着
    assert served["stale"] is True
    deadline = time.time() + 3
    while time.time() < deadline:
        if web_api.housekeeping_view()["cache_bytes"] == 5:
            return
        time.sleep(0.02)
    raise AssertionError("后台没有把新数字算出来")


def test_refresh_recomputes_synchronously(monkeypatch):
    calls = {"n": 0}

    def scan() -> dict:
        calls["n"] += 1
        return _payload(calls["n"])

    monkeypatch.setattr(web_api, "_scan_cache_usage", scan)
    assert web_api.housekeeping_view(refresh=True)["cache_bytes"] == 1
    assert web_api.housekeeping_view(refresh=True)["cache_bytes"] == 2
    assert calls["n"] == 2


def test_settings_view_carries_housekeeping_without_waiting(monkeypatch):
    # 判据用「跟那次假扫描比」而不是写死几秒：这台机器上光引擎探测一轮就要 3.0 秒
    # （ffmpeg / soffice 各要起一次子进程），它跟统计没关系，却会把预算吃光——
    # 全量跑时红过一回，单跑又绿，红的原因并不在统计。
    # 假扫描睡 3 秒：它若真在请求路径上，spent 必然 >= 3；只剩读配置、包信息、
    # 队列设置这些毫秒级活儿时，spent 该在零点几秒。
    monkeypatch.setattr(web_api, "engine_status_cached", lambda **kw: [])
    monkeypatch.setattr(web_api, "_scan_cache_usage", lambda: (
        time.sleep(3.0) or _payload(3)))
    started = time.time()
    view = web_api.settings_view()
    spent = time.time() - started
    # 上限放到 2 秒：这台机器上 /api/settings 本身就有 1 秒左右的抖动（引擎探测
    # 一轮 3 秒那类活儿虽然 patch 掉了，字体、语言包、托盘这些还在），但假扫描
    # 若真在请求里就是整 3 秒，2 秒这个坎仍然分得开。
    assert spent < 2.0, f"/api/settings 被统计堵了 {spent:.2f}s（假扫描本身要 3s）"
    assert view["housekeeping"]["caches_pending"] is True
    assert view["housekeeping"]["history_rows"] is not None   # 快面已经在
    assert "output_dir" in view and "language" in view
