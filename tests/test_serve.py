"""批次 99：网页版启动器（端口探测 + 就绪后开浏览器）。

显式指定路径跑：`pytest tests/test_serve.py`
（`pyproject.toml` 的 `python_files` 只收 test_smoke / test_suites，见 D.49）
"""
from __future__ import annotations

import importlib.util
import pathlib
import socket

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load_serve():
    spec = importlib.util.spec_from_file_location(
        "omniform_serve", ROOT / "scripts" / "serve.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


serve = _load_serve()


def _listen(port: int = 0):
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    return sock


def test_port_busy_detects_listener():
    sock = _listen()
    try:
        port = sock.getsockname()[1]
        assert serve.port_busy("127.0.0.1", port) is True
    finally:
        sock.close()
    assert serve.port_busy("127.0.0.1", port, timeout=0.2) is False


def test_pick_port_skips_busy_ones():
    first = _listen()
    second = _listen()
    try:
        base = first.getsockname()[1]
        # 两个相邻的监听端口排在一起时，挑选结果必须落在它们之后
        if second.getsockname()[1] != base + 1:
            second.close()
            second = None
        picked = serve.pick_port("127.0.0.1", base, tries=10)
        assert picked > base
        assert serve.port_busy("127.0.0.1", picked, timeout=0.2) is False
    finally:
        first.close()
        if second is not None:
            second.close()


def test_dry_run_prints_url(capsys):
    sock = _listen()
    try:
        port = sock.getsockname()[1]
    finally:
        sock.close()
    assert serve.main(["--dry-run", "--port", str(port)]) == 0
    out = capsys.readouterr().out.strip()
    assert out == f"http://127.0.0.1:{port}/"


# --- 命令行 `omniform serve`：和双击启动是同一份实现 ---

def test_cli_serve_delegates_to_the_same_launcher(monkeypatch):
    """命令行没另写一套启动逻辑：参数原样交给启动器（挑端口 / 开浏览器都在那儿）。"""
    import sys

    sys.path.insert(0, str(ROOT / "src"))
    from interfaces import cli, serve_launcher

    seen = {}
    monkeypatch.setattr(serve_launcher, "main", lambda argv: seen.update(argv=argv) or 0)
    monkeypatch.setattr(sys, "argv",
                        ["omniform", "serve", "--port", "8801", "--lan", "--no-browser"])
    try:
        cli.main()
    except SystemExit as exc:
        assert exc.code == 0, "启动器成功就要以 0 退出"
    assert seen["argv"] == ["--port", "8801", "--lan", "--no-browser"]


def test_cli_serve_keeps_the_no_lan_default(monkeypatch):
    """默认只听本机：不带 --lan 就别把 0.0.0.0 传下去。"""
    import sys

    sys.path.insert(0, str(ROOT / "src"))
    from interfaces import cli, serve_launcher

    seen = {}
    monkeypatch.setattr(serve_launcher, "main", lambda argv: seen.update(argv=argv) or 0)
    monkeypatch.setattr(sys, "argv", ["omniform", "serve"])
    try:
        cli.main()
    except SystemExit as exc:
        assert exc.code == 0
    assert seen["argv"] == ["--port", "8766"]

"""追加到 tests/test_serve.py：`--status` 与停下时清口令文件。"""
import json as _json  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

sys.path.insert(0, str(ROOT / "src"))
from interfaces import serve_launcher  # noqa: E402


def _fake_omniform(payload):
    """一个只回 /api/lan 的假服务，替身够用：status_report 只问这一个接口。"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - 基类命名
            if self.path != "/api/lan":
                self.send_error(404)
                return
            body = _json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_serve_status_reports_a_running_lan_instance(capsys):
    srv = _fake_omniform({"active": True, "enabled": False, "bound_host": "0.0.0.0",
                          "code": "123456", "pair_url": "http://192.168.0.9:1/?t=123456",
                          "sessions": 2})
    try:
        port = srv.server_address[1]
        assert serve_launcher.main(["--status", "--port", str(port)]) == 0
    finally:
        srv.shutdown()
        srv.server_close()
    out = capsys.readouterr().out
    assert "正在运行" in out and "123456" in out
    assert "已连接手机数：2" in out


def test_serve_status_says_nothing_is_running(capsys):
    sock = _listen()
    port = sock.getsockname()[1]
    sock.close()
    assert serve_launcher.main(["--status", "--port", str(port)]) == 1
    out = capsys.readouterr().out
    assert "没有服务在跑" in out and f"--port {port}" in out


def test_serve_status_tells_foreign_listeners_apart(capsys):
    """端口有东西在听但不是 OmniForm：不能顺着说「正在运行」。"""
    srv = _fake_omniform({"whatever": True})
    try:
        port = srv.server_address[1]
        # 换掉路由行为：任何路径都 404
        assert serve_launcher._lan_snapshot(port) is not None
        handler_404 = ThreadingHTTPServer(("127.0.0.1", 0), _not_found())
        threading.Thread(target=handler_404.serve_forever, daemon=True).start()
        try:
            other = handler_404.server_address[1]
            assert serve_launcher.main(["--status", "--port", str(other)]) == 1
        finally:
            handler_404.shutdown()
            handler_404.server_close()
    finally:
        srv.shutdown()
        srv.server_close()
    assert "不是 OmniForm" in capsys.readouterr().out


def _not_found():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_error(404)

        def log_message(self, *args):
            pass

    return Handler


def test_drop_lan_handoff_only_removes_our_own_file(tmp_path):
    """口令文件只在那串口令还是这一份时才删；被别的实例改写过就不碰。"""
    saved = tmp_path / "lan-access.txt"
    saved.write_text("口令：654321\n地址：http://192.168.0.9:8766\n", encoding="utf-8")
    serve_launcher._drop_lan_handoff(saved, "123456")
    assert saved.is_file(), "内容已经是别人的口令，删了就是把别人的交接弄丢"

    serve_launcher._drop_lan_handoff(saved, "654321")
    assert not saved.exists()


def test_drop_lan_handoff_ignores_missing_file(tmp_path):
    serve_launcher._drop_lan_handoff(tmp_path / "nope.txt", "123456")
    serve_launcher._drop_lan_handoff(None, "123456")


def test_serve_reuses_the_instance_already_listening(monkeypatch, capsys):
    """双击两次启动脚本不该起第二个实例（两个实例会抢写同一份口令文件）。"""
    import interfaces.serve_launcher as launcher

    monkeypatch.setattr(launcher, "port_busy", lambda host, port, timeout=0.35: True)
    monkeypatch.setattr(launcher, "_lan_snapshot",
                        lambda port: {"active": True, "code": "135790",
                                      "pair_url": "http://192.168.0.9:8766/?t=135790",
                                      "sessions": 2})
    opened = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: opened.append(url))
    code = launcher._reuse_running(8766, want_lan=False, no_browser=False)
    assert code == 0
    out = capsys.readouterr().out
    assert "已经在跑" in out and "http://127.0.0.1:8766/" in out
    assert "135790" in out
    assert opened == ["http://127.0.0.1:8766/"]


def test_serve_reuse_stays_quiet_when_no_browser(monkeypatch):
    import interfaces.serve_launcher as launcher

    monkeypatch.setattr(launcher, "port_busy", lambda host, port, timeout=0.35: True)
    monkeypatch.setattr(launcher, "_lan_snapshot", lambda port: {"active": False})
    opened = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: opened.append(url))
    assert launcher._reuse_running(8766, want_lan=False, no_browser=True) == 0
    assert opened == []


def test_serve_reuse_refuses_lan_when_the_running_one_is_local_only(monkeypatch, capsys):
    """现有实例只听本机、这次又要 --lan：不硬起第二个，把「得重起」说清楚。"""
    import interfaces.serve_launcher as launcher

    monkeypatch.setattr(launcher, "port_busy", lambda host, port, timeout=0.35: True)
    monkeypatch.setattr(launcher, "_lan_snapshot", lambda port: {"active": False})
    assert launcher._reuse_running(8766, want_lan=True, no_browser=False) == 2
    out = capsys.readouterr().out
    assert "只听本机" in out and "--lan" in out


def test_serve_reuse_ignores_a_foreign_program_on_the_port(monkeypatch):
    """端口上不是自己：照旧换端口，不能把别人的服务认成自己的。"""
    import interfaces.serve_launcher as launcher

    monkeypatch.setattr(launcher, "port_busy", lambda host, port, timeout=0.35: True)
    monkeypatch.setattr(launcher, "_lan_snapshot", lambda port: None)
    assert launcher._reuse_running(8766, want_lan=False, no_browser=False) is None
