"""品牌图：随包资源、ICO 多尺寸、HTTP 白名单路由与页面引用。

图标这类东西最容易「本地看着好、打包后 404」，所以这里既不 mock 文件系统，
也不 mock 服务：直接读真实字节，起真实的 ThreadingHTTPServer 拉一遍。
"""
from __future__ import annotations

import http.client
import struct
import sys
import threading
from pathlib import Path

import interfaces.web_api as wa

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "src" / "resources" / "brand"


def _png_size(raw: bytes) -> tuple[int, int]:
    assert raw[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG"
    return struct.unpack(">II", raw[16:24])


def _ico_sizes(raw: bytes) -> list[int]:
    reserved, kind, count = struct.unpack("<HHH", raw[:6])
    assert (reserved, kind) == (0, 1), "不是 ICONDIR"
    sizes = []
    for index in range(count):
        width = raw[6 + index * 16]
        sizes.append(256 if width == 0 else width)   # 0 在 ICO 里表示 256
    return sizes


def test_brand_files_exist_and_have_expected_shape() -> None:
    for name in ("logo-icon-512.png", "logo-icon-light-512.png",
                 "logo-symbol-transparent.png", "logo-lockup-horizontal.png",
                 "logo.ico"):
        path = BRAND / name
        assert path.is_file(), f"缺品牌资源 {name}"
        assert path.stat().st_size > 1024, f"{name} 太小，可能是坏文件"

    for name in ("logo-icon-512.png", "logo-icon-light-512.png"):
        assert _png_size((BRAND / name).read_bytes()) == (512, 512)
    # 透明符号：RGBA 才有 alpha，8 位色深
    symbol = (BRAND / "logo-symbol-transparent.png").read_bytes()
    assert _png_size(symbol) == (512, 512)
    assert symbol[25] == 6, "符号图应为 RGBA（含透明通道）"
    width, height = _png_size((BRAND / "logo-lockup-horizontal.png").read_bytes())
    assert width == 3 * height, "横版组合应为 3:1"


def test_ico_has_multi_size_entries() -> None:
    sizes = _ico_sizes((BRAND / "logo.ico").read_bytes())
    assert len(sizes) >= 5, f"ICO 只有 {len(sizes)} 个尺寸：{sizes}"
    for expected in (16, 32, 48, 256):
        assert expected in sizes, f"ICO 缺 {expected}px：{sizes}"


def test_brand_bytes_are_what_the_server_sends() -> None:
    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        for route, ctype, source in (
            ("/favicon.ico", "image/x-icon", "logo.ico"),
            ("/brand/logo-icon-512.png", "image/png", "logo-icon-512.png"),
            ("/brand/logo-lockup-horizontal.png", "image/png",
             "logo-lockup-horizontal.png"),
        ):
            conn.request("GET", route)
            resp = conn.getresponse()
            body = resp.read()
            assert resp.status == 200, f"{route} → {resp.status}"
            assert resp.getheader("Content-Type") == ctype
            assert body == (BRAND / source).read_bytes(), f"{route} 内容对不上"
    finally:
        srv.shutdown()
        srv.server_close()


def test_brand_route_rejects_unknown_and_traversal() -> None:
    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        for route in ("/brand/nope.png", "/brand/../config.json",
                      "/brand/%2e%2e%2fconfig.json", "/brand/logo.ico/../../config.json"):
            conn.request("GET", route)
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 404, f"{route} 不该通过：{resp.status}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_missing_brand_dir_falls_back_to_204(tmp_path, monkeypatch) -> None:
    """资源没打进包时 favicon 只回 204：浏览器不会因为反复 404 报错。"""
    monkeypatch.setattr(wa, "BRAND_DIRS", (tmp_path,))
    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        conn.request("GET", "/favicon.ico")
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 204
    finally:
        srv.shutdown()
        srv.server_close()


def test_pages_reference_brand_assets() -> None:
    """前端要真的引用这些图，否则「接进来了」只是躺在目录里。"""
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert 'rel="icon" href="/brand/logo.ico"' in html
    assert 'rel="apple-touch-icon" href="/brand/logo-icon-512.png"' in html
    assert 'class="brand-mark"' in html and "/brand/logo-icon-512.png" in html
    assert 'data-i18n="settings.aboutTagline"' in html

    css = (ROOT / "web" / "app.css").read_text(encoding="utf-8")
    assert ".brand-mark img" in css and ".about-logo" in css

    # 安装器 / exe 图标：配置里必须指到存在的 .ico，否则打出来还是默认图标
    spec = (ROOT / "packaging" / "omniform.spec").read_text(encoding="utf-8")
    assert "logo.ico" in spec and "icon=ICON" in spec
    iss = (ROOT / "packaging" / "omniform.iss").read_text(encoding="utf-8")
    assert "SetupIconFile=..\\src\\resources\\brand\\logo.ico" in iss


def test_desktop_window_icon_goes_through_win32() -> None:
    """窗口图标不能只靠 webview.start(icon=...)：Windows 后端不读它。

    这条守着回归——pywebview 的 icon 参数文档写明只支持 GTK/QT，Windows 上必须
    自己发 WM_SETICON，否则标题栏和任务栏仍是 python.exe 的图标。
    """
    source = (ROOT / "src" / "interfaces" / "desktop.py").read_text(encoding="utf-8")
    for token in ("WM_SETICON", "LoadImageW", "FindWindowW",
                  "SetCurrentProcessExplicitAppUserModelID"):
        assert token in source, f"桌面壳缺 {token}"
    # start 必须带回调：图标要在窗口建好之后才装得上去
    assert "webview.start(on_started" in source
    # icon= 只在签名叫它时才传（更早的 pywebview 没这个参数，传了就 TypeError 起不来），
    # 所以要先取签名再判；不要求写成一行，只看两个要点都在。
    assert "inspect.signature(webview.start).parameters" in source
    assert '"icon" in params' in source


def test_desktop_icon_helper_is_safe_without_window() -> None:
    """找不到窗口就返回 False，不能抛异常拖垮启动。"""
    from interfaces import desktop

    assert desktop._win32_apply_icon("不存在的窗口标题", BRAND / "logo.ico") is False
    if sys.platform != "win32":
        assert desktop._apply_icon("x", BRAND / "logo.ico", attempts=1, interval=0) is False

