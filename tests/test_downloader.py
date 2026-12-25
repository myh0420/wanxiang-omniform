"""断点续传下载器：真起一个本地 HTTP 服务器，别用桩糊弄。"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from infrastructure.engines.downloader import (
    DownloadError,
    describe_partial,
    download,
)


class _RangeHandler(BaseHTTPRequestHandler):
    payload = b""
    support_range = True
    requests: list[dict] = []

    def do_GET(self):                        # noqa: N802 - 框架约定
        type(self).requests.append(dict(self.headers))
        data = type(self).payload
        total = len(data)
        rng = self.headers.get("Range") if type(self).support_range else None
        if rng and rng.startswith("bytes="):
            start = int(rng.split("=", 1)[1].split("-")[0])
            if start >= total:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", '"v1"')
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(total))
        self.send_header("ETag", '"v1"')
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):            # 别把访问日志写到测试输出里
        pass


@pytest.fixture()
def server():
    payload = bytes(range(256)) * 40          # 10 KB，够切两段
    _RangeHandler.payload = payload
    _RangeHandler.support_range = True
    _RangeHandler.requests = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}/pkg.bin", payload
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_download_fresh(server, tmp_path):
    url, payload = server
    dest = tmp_path / "pkg.bin"
    seen = []
    result = download(url, dest, report=lambda pct, msg: seen.append(pct))
    assert dest.read_bytes() == payload
    assert result.resumed_from == 0
    assert result.total == len(payload)
    assert seen and seen[-1] == 100
    assert not (tmp_path / "pkg.bin.part").exists()
    assert not (tmp_path / "pkg.bin.part.json").exists()


def test_download_resumes_from_partial(server, tmp_path):
    url, payload = server
    dest = tmp_path / "pkg.bin"
    part = tmp_path / "pkg.bin.part"
    half = len(payload) // 2
    part.write_bytes(payload[:half])
    (tmp_path / "pkg.bin.part.json").write_text(
        f'{{"url": "{url}", "etag": "\\"v1\\"", "total": {len(payload)}}}',
        encoding="utf-8")

    result = download(url, dest, part=part)
    assert result.resumed_from == half
    assert result.bytes_written == len(payload) - half
    assert dest.read_bytes() == payload
    assert _RangeHandler.requests[0].get("Range") == f"bytes={half}-"
    assert _RangeHandler.requests[0].get("If-Range") == '"v1"'


def test_download_restarts_when_server_ignores_range(server, tmp_path):
    url, payload = server
    _RangeHandler.support_range = False       # 回 200 全量，不能把旧字节拼在后面
    dest = tmp_path / "pkg.bin"
    part = tmp_path / "pkg.bin.part"
    part.write_bytes(b"garbage-half")
    (tmp_path / "pkg.bin.part.json").write_text(
        f'{{"url": "{url}"}}', encoding="utf-8")

    result = download(url, dest, part=part)
    assert result.resumed_from == 0
    assert dest.read_bytes() == payload


def test_download_drops_partial_when_url_changes(server, tmp_path):
    url, payload = server
    dest = tmp_path / "pkg.bin"
    part = tmp_path / "pkg.bin.part"
    part.write_bytes(b"old-version-bytes")
    (tmp_path / "pkg.bin.part.json").write_text(
        '{"url": "https://example.invalid/other.bin"}', encoding="utf-8")

    result = download(url, dest, part=part)
    assert result.resumed_from == 0
    assert dest.read_bytes() == payload


def test_download_reports_incomplete_and_keeps_partial(monkeypatch, tmp_path):
    """服务器声明 100 字节只发 10 字节：必须报错，半成品留着给下次续。"""
    dest = tmp_path / "pkg.bin"
    part = tmp_path / "pkg.bin.part"

    class FakeResp:
        status = 200
        headers = {"Content-Length": "100", "ETag": '"v1"'}

        def __init__(self):
            self._chunks = [b"0123456789"]
            self.headers = dict(FakeResp.headers)

        def read(self, n=-1):
            return self._chunks.pop(0) if self._chunks else b""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr("infrastructure.engines.downloader.urlopen",
                        lambda req, timeout=60: FakeResp())

    with pytest.raises(DownloadError) as excinfo:
        download("https://example.invalid/pkg.bin", dest)
    assert "不完整" in str(excinfo.value)
    assert part.is_file() and part.stat().st_size == 10


def test_describe_partial_text(tmp_path):
    dest = tmp_path / "pkg.bin"
    assert describe_partial(dest) == ""
    part = tmp_path / "pkg.bin.part"
    part.write_bytes(b"x" * (3 << 20))
    (tmp_path / "pkg.bin.part.json").write_text(
        '{"total": 10485760}', encoding="utf-8")
    text = describe_partial(dest)
    assert "3MB" in text and "7MB" in text
