"""Web 失败任务重试：服务端保留源，页面刷新后 /api/retry 仍能重跑。"""
from __future__ import annotations

import http.client
import io
import json
import threading
import time
import uuid
from pathlib import Path

from PIL import Image

import interfaces.web_api as wa


class FlakyImage:
    """第一次确定性失败，第二次成功；避免触发队列的瞬时错误自动重试。"""

    def __init__(self, output: Path) -> None:
        self.output = output
        self.calls = 0

    def target_category(self) -> str:
        return "image"

    def supports(self, src, dst) -> bool:
        return True

    def convert(self, job):
        from domain.model import Result
        self.calls += 1
        if self.calls == 1:
            return Result.failure("图片损坏")
        self.output.write_bytes(b"retry-ok")
        return Result.success(self.output)


def _multipart(filename: str, content: bytes, target: str) -> tuple[bytes, str]:
    boundary = "----retry" + uuid.uuid4().hex
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"target\"\r\n\r\n{target}\r\n".encode(),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"quality\"\r\n\r\n85\r\n".encode(),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
         f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
        + content + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), boundary


def _post(conn, path: str, body: bytes = b"", headers: dict | None = None):
    conn.request("POST", path, body=body, headers=headers or {})
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


def _get(conn, path: str):
    conn.request("GET", path)
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


def _wait(conn, jid: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        _, data = _get(conn, f"/api/job?id={jid}")
        if data.get("status") in ("done", "failed"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"job {jid} 超时")


def test_retry_api_after_failed_upload(tmp_path):
    svc = wa.get_service()
    flaky = FlakyImage(tmp_path / "retry-api-out.webp")
    svc.registry._converters.insert(0, flaky)

    server = wa.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        img = tmp_path / "src.jpg"
        Image.new("RGB", (8, 8), "red").save(img)
        body, boundary = _multipart("src.jpg", img.read_bytes(), "webp")
        code, data = _post(conn, "/api/convert", body, {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        })
        assert code == 200 and data["job_id"]
        old_id = data["job_id"]
        assert _wait(conn, old_id)["status"] == "failed"

        code, hist = _get(conn, "/api/history?limit=10")
        assert code == 200
        row = next(it for it in hist["items"] if it["job_id"] == old_id)
        assert row["retryable"] is True

        code, new = _post(conn, f"/api/retry?id={old_id}")
        assert code == 200 and new["job_id"] and new["job_id"] != old_id
        final = _wait(conn, new["job_id"])
        assert final["status"] == "done"
        assert flaky.calls == 2
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        import shutil
        shutil.rmtree(wa.RETRY_ROOT, ignore_errors=True)
        (tmp_path / "retry-api-out.webp").unlink(missing_ok=True)
