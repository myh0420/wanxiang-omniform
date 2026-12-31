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

