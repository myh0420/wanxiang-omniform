"""首页把四个前端文件带版本号发出去 + 卸载接口不接受空 id。

两件事都来自真机上遇到的具体问题：

1. 改了 `web/app.js` 却在浏览器里跑到旧副本（桌面壳 WebView2 与手机浏览器的缓存都不归
   我们管），表现出来就是「按钮画出来了、点了没反应」这种最费时间的假故障。首页改成
   `/app.js?v=<mtime>`，文件一改 URL 就变。
2. `/api/engines/uninstall` 的 id 为空时会落到默认引擎（LibreOffice，1.6GB）。一次手滑的
   空请求不该有能力删掉这么大一坨东西，所以空 id 直接 400。
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

ASSETS = ("/app.css", "/skins.css", "/i18n.js", "/app.js")


@pytest.fixture()
def server():
    from interfaces import web_api

    srv = web_api.create_server("127.0.0.1", 0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        srv.shutdown()
        srv.server_close()


def _get(port: int, path: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=30) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _post(port: int, path: str) -> tuple[int, bytes]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def test_index_links_carry_the_file_mtime_as_version(server):
    status, body = _get(server, "/")
    assert status == 200
    html = body.decode("utf-8")
    for rel in ASSETS:
        assert f'"{rel}?v=' in html, f"{rel} 没带版本号，改了前端也拿旧副本"
    # 版本号得是真的 mtime，别写死一个常量当成版本
    stamp = int((ROOT / "web" / "app.js").stat().st_mtime)
    assert f'"/app.js?v={stamp}"' in html


def test_versioned_asset_is_served_with_the_right_type(server):
    stamp = int((ROOT / "web" / "app.js").stat().st_mtime)
    status, body = _get(server, f"/app.js?v={stamp}")
    assert status == 200
    assert b"engineList" in body, "发的不是真的 app.js"


def test_uninstall_without_id_is_rejected(server, monkeypatch):
    from interfaces import web_api

    called = {"n": 0}

    def fake_manager(engine_id=""):
        called["n"] += 1
        raise AssertionError("空 id 不该走到管理器")

    monkeypatch.setattr(web_api, "engine_manager", fake_manager)
    status, body = _post(server, "/api/engines/uninstall")
    assert status == 400
    assert "http.missing_engine_id" in body.decode("utf-8")
    assert called["n"] == 0


def test_uninstall_route_reports_what_the_manager_said(server, monkeypatch):
    """接口只负责转发结果，不自己改写 reason——页面靠 reason 选提示文案。"""
    from interfaces import web_api

    monkeypatch.setattr(
        web_api, "engine_manager",
        lambda engine_id="": type("M", (), {
            "uninstall": lambda self: {"removed": False, "reason": "absent",
                                       "path": "E:/x/tools/jxl", "freed_mb": 0.0,
                                       "detail": ""}})())
    monkeypatch.setattr(web_api, "invalidate_engine_cache", lambda: None)
    status, body = _post(server, "/api/engines/uninstall?id=jxl")
    assert status == 200
    data = json.loads(body.decode("utf-8"))
    assert data["reason"] == "absent" and data["removed"] is False

