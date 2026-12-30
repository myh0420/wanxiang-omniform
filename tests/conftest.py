"""共享测试夹具。

`update_server` 原来只写在 test_updater.py 里，CLI 的 update 子命令测试也要用
同一个回环服务器，所以提到 conftest，两处共用一份实现。
"""
from __future__ import annotations

import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

# 转换历史会落盘：pytest 收集前就把落点指到临时目录，别把测试任务写进用户真实历史
_TMP_HISTORY = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "pytest"
_TMP_HISTORY.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("OMNIFORM_HISTORY", str(_TMP_HISTORY / "history.jsonl"))

# 产物同理：函数式用例会进程内起真实服务，不拦的话产物直接落进用户的真实产物目录
# （这几个用例以前没人注意到，因为断言只看 job.output，不看落在哪）。
_TMP_OUTPUT = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "pytest_out"
_TMP_OUTPUT.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("OMNIFORM_OUTPUT", str(_TMP_OUTPUT))


@pytest.fixture
def update_server(tmp_path):
    """在临时目录起一个回环静态服务器，返回 (根目录, 基地址)。"""
    root = tmp_path / "served"
    root.mkdir()

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root), **kwargs)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield root, f"http://127.0.0.1:{srv.server_address[1]}/"
    finally:
        srv.shutdown()
        srv.server_close()
