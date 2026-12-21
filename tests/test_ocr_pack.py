"""OCR 附加包：多 wheel 安装、路径挂载与状态展示。

不连外网：用本地回环 HTTP 提供自造的 wheel，SHA-256 按真实内容算。
源码环境本身装了 rapidocr，测试里把 ocrpack 的探测改写成只看 tools/ocr，
否则「已就绪」会让 start_install 直接返回，测不到安装流程。
"""
from __future__ import annotations

import hashlib
import io
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from infrastructure.engines import manager as eng_manager
from infrastructure.engines import ocrpack
from infrastructure.engines.manager import EngineSpec, OcrPackManager

PACKAGE = "rapidocr_onnxruntime"


def _wheel(package: str = PACKAGE, files: dict | None = None) -> bytes:
    payload = {"__init__.py": "VERSION = '1.2.3'\n", "models/model.onnx": b"0" * 64}
    payload.update(files or {})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in payload.items():
            zf.writestr(f"{package}/{name}", data)
    return buf.getvalue()


class _Handler(BaseHTTPRequestHandler):
    blobs: dict[str, bytes] = {}

    def do_GET(self):  # noqa: N802 - http.server 约定
        data = self.blobs.get(self.path.lstrip("/"))
        if data is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        return


@pytest.fixture
def wheel_server():
    payload = _wheel()
    _Handler.blobs = {"rapidocr_onnxruntime-1.2.3-py3-none-any.whl": payload}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, payload
    srv.shutdown()
    srv.server_close()


def _spec(base: str, payload: bytes) -> EngineSpec:
    return EngineSpec(
        key="ocr",
        name="RapidOCR",
        version="1.2.3",
        url=f"{base}/rapidocr_onnxruntime-1.2.3-py3-none-any.whl",
        sha256=hashlib.sha256(payload).hexdigest(),
        filename="rapidocr_onnxruntime-1.2.3-py3-none-any.whl",
        download_mb=12,
    )


def _isolate_pack(tmp_path, monkeypatch) -> None:
    """让附加包探测只看临时根，模拟没装过的打包环境。"""
    target = tmp_path / "tools" / "ocr"

    def _ready() -> bool:
        return (target / PACKAGE / "__init__.py").is_file()

    monkeypatch.setattr(ocrpack, "pack_dirs", lambda: [target])
    monkeypatch.setattr(ocrpack, "available", _ready)
    monkeypatch.setattr(
        ocrpack, "module_path",
        lambda: str(target / PACKAGE / "__init__.py") if _ready() else "")
    monkeypatch.setattr(ocrpack, "version", lambda: "1.2.3" if _ready() else "")


def _manager(tmp_path, base, payload, monkeypatch, wheels=None):
    _isolate_pack(tmp_path, monkeypatch)
    mgr = OcrPackManager(tmp_path)
    mgr.specs = wheels or (_spec(base, payload),)
    mgr.spec = mgr.specs[0]
    monkeypatch.setattr(OcrPackManager, "_installable", lambda self: True)
    return mgr


def _wait(mgr, timeout=30.0) -> str:
    end = time.time() + timeout
    while time.time() < end:
        state = mgr.status()["state"]
        if state not in ("downloading", "verifying", "extracting"):
            return state
        time.sleep(0.05)
    return mgr.status()["state"]


def test_status_shape_and_target(tmp_path):
    mgr = OcrPackManager(tmp_path)
    status = mgr.status()
    assert status["id"] == "ocr"
    assert "RapidOCR" in status["name"]
    assert status["optional"] is True
    # 七个 wheel 合计：12 + 16 + 2 + 三个 0MB（四舍五入后），不应低于 30MB
    assert status["download_mb"] >= 30
    assert status["version"] == "1.2.3"
    assert str(mgr._target()) == str(tmp_path / "tools" / "ocr")


def test_install_extracts_wheel_and_reports_ready(tmp_path, wheel_server,
                                                  monkeypatch):
    base, payload = wheel_server
    mgr = _manager(tmp_path, base, payload, monkeypatch)
    target = tmp_path / "tools" / "ocr"
    assert not target.exists()
    mgr.start_install()
    assert _wait(mgr) == "done"
    assert (target / PACKAGE / "__init__.py").is_file()
    assert (target / PACKAGE / "models" / "model.onnx").is_file()
    data = mgr.status()
    assert data["ready"] is True
    assert data["progress"] == 100
    # 装完不留 wheel 与临时目录
    assert not list((tmp_path / "data" / "downloads" / "ocr").glob("*.whl"))
    assert not list((tmp_path / "tools").glob(".ocr-staging-*"))


def test_install_merges_two_wheels_into_one_dir(tmp_path, wheel_server,
                                                 monkeypatch):
    base, payload = wheel_server
    second = _wheel("pyclipper", {"__init__.py": "VERSION='1.4.0'\n"})
    _Handler.blobs["pyclipper-1.4.0-cp314-cp314-win_amd64.whl"] = second
    extra = EngineSpec(
        key="ocr", name="pyclipper", version="1.4.0",
        url=f"{base}/pyclipper-1.4.0-cp314-cp314-win_amd64.whl",
        sha256=hashlib.sha256(second).hexdigest(),
        filename="pyclipper-1.4.0-cp314-cp314-win_amd64.whl", download_mb=0)
    mgr = _manager(tmp_path, base, payload, monkeypatch,
                   wheels=(_spec(base, payload), extra))
    mgr.start_install()
    assert _wait(mgr) == "done"
    assert (tmp_path / "tools" / "ocr" / PACKAGE).is_dir()
    assert (tmp_path / "tools" / "ocr" / "pyclipper").is_dir()


def test_bad_hash_rolls_back_and_keeps_previous_pack(tmp_path, wheel_server,
                                                     monkeypatch):
    base, payload = wheel_server
    mgr = _manager(tmp_path, base, payload, monkeypatch)
    bad = EngineSpec(key="ocr", name="RapidOCR", version="1.2.3",
                     url=mgr.specs[0].url, sha256="0" * 64,
                     filename=mgr.specs[0].filename, download_mb=12)
    mgr.specs = (bad,)
    mgr.spec = bad
    # 旧目录存在但不可用（缺 __init__.py），安装失败时必须原样保留
    old = tmp_path / "tools" / "ocr" / "keep.txt"
    old.parent.mkdir(parents=True)
    old.write_text("OLD=1\n", encoding="utf-8")
    mgr.start_install()
    assert _wait(mgr) == "failed"
    assert old.read_text(encoding="utf-8") == "OLD=1\n"
    assert not (tmp_path / "tools" / "ocr" / PACKAGE).exists()
    assert "校验失败" in mgr.status()["message"]


def test_sys_path_gets_pack_dir(tmp_path, wheel_server, monkeypatch):
    base, payload = wheel_server
    mgr = _manager(tmp_path, base, payload, monkeypatch)
    mgr.start_install()
    assert _wait(mgr) == "done"
    assert str(tmp_path / "tools" / "ocr") in ocrpack.ensure_tool_path()


def test_status_reports_missing_with_install_hint(tmp_path, monkeypatch):
    monkeypatch.setattr(eng_manager, "find_soffice", lambda *a, **k: None)
    _isolate_pack(tmp_path, monkeypatch)
    mgr = OcrPackManager(tmp_path)
    data = mgr.status()
    assert data["ready"] is False
    assert data["source"] == "missing"
    assert data["state"] in {"idle", "failed"}
    assert "安装" in data["message"] or "pip install" in data["message"]


def test_web_registers_ocr_manager():
    from interfaces import web_api

    assert web_api.engine_manager("ocr") is web_api.OCR_MANAGER
    assert web_api.engine_manager("OCR") is web_api.OCR_MANAGER
    ids = {item.get("id") for item in web_api.engine_status()}
    assert "ocr" in ids


def test_ocr_backend_hint_mentions_install_button():
    from infrastructure.engines import ocr

    hint = ocr.hint()
    assert "可选引擎" in hint
    assert "RapidOCR" in hint


def test_pack_module_reports_missing_path_when_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(ocrpack, "pack_dirs", lambda: [tmp_path / "nope"])
    import importlib.util

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert ocrpack.ensure_tool_path() == ""
    assert ocrpack.module_path() == ""
    assert ocrpack.version() == ""
    assert "安装" in ocrpack.hint()
