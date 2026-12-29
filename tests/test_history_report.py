"""历史报告按筛选导出：状态 / 目标格式 / 关键词三条口径都要跟界面一致。

背景：历史页早就有了「只看完成 / 只看失败」和搜索框，但导出报告的链接是写死的
`limit=200` 全量。用户筛完点导出，拿到的是全部记录——筛了个寂寞，失败原因还得
自己在几百行里翻。这里把筛选口径搬到服务端，并单测它真的按同一套规则过滤。
"""
from __future__ import annotations

import http.client
import json
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

import interfaces.web_api as wa
from infrastructure.report import row_from_job


def _job(*, status: str = "done", target: str = "pdf", source: str = "a.docx",
         output: str = "out/a.pdf", note_code: str | None = None):
    """造一只够 row_from_job 用的任务（它只走 getattr，不需要真服务）。"""
    return SimpleNamespace(
        status=status,
        target_format=SimpleNamespace(ext=target),
        # 真实任务的 primary_source 是 Path：报告层取 str()、历史接口取 .name
        primary_source=Path(source),
        output=Path(output) if output else None,
        note_code=note_code,
        error_code="common.failed" if status == "failed" else None,
        error_params={},
        error="boom",
        started_at=None,
        finished_at=None,
        restored=False,
    )


class _FakeService:
    """get_service() 的替身：只提供 history(limit)，与真实服务同序（新的在前）。"""

    def __init__(self, jobs):
        self.jobs = jobs

    def history(self, limit: int):
        return self.jobs[:limit]


def _patch(monkeypatch, jobs):
    monkeypatch.setattr(wa, "get_service", lambda: _FakeService(jobs))
    monkeypatch.setattr(wa, "localized_job_error", lambda job, locale: "图片损坏")
    monkeypatch.setattr(wa, "_note_text", lambda job, locale: {"text": "同名跳过"})
    return wa._history_report


def test_report_no_filter_keeps_everything(monkeypatch):
    build = _patch(monkeypatch, [
        ("j1", _job(status="failed", source="坏图.jpg", output=None)),
        ("j2", _job(target="webp", source="好图.jpg", output="out/好图.webp")),
        ("j3", _job(target="docx", source="同名.docx", note_code="job.skipped")),
    ])
    report = build(200, "zh-CN")
    assert [row.source for row in report.rows] == ["坏图.jpg", "好图.jpg", "同名.docx"]


def test_report_status_failed_only(monkeypatch):
    build = _patch(monkeypatch, [
        ("j1", _job(status="failed", source="坏图.jpg", output=None)),
        ("j2", _job(target="webp", source="好图.jpg", output="out/好图.webp")),
    ])
    report = build(200, "zh-CN", status="failed")
    assert [row.source for row in report.rows] == ["坏图.jpg"]
    assert report.rows[0].kind == "failed"
    assert report.rows[0].detail == "图片损坏"


def test_report_status_done_includes_skipped(monkeypatch):
    """跳过在界面上算「完成」，导出时不能把它漏掉——否则两边计数对不上。"""
    build = _patch(monkeypatch, [
        ("j1", _job(status="failed", source="坏图.jpg", output=None)),
        ("j2", _job(target="webp", source="好图.jpg", output="out/好图.webp")),
        ("j3", _job(target="docx", source="同名.docx", note_code="job.skipped")),
    ])
    report = build(200, "zh-CN", status="done")
    assert [row.kind for row in report.rows] == ["done", "skipped"]
    assert "坏图.jpg" not in [row.source for row in report.rows]


def test_report_target_format_ignores_case_and_dot(monkeypatch):
    build = _patch(monkeypatch, [
        ("j1", _job(target="pdf", source="a.docx")),
        ("j2", _job(target="webp", source="b.png", output="out/b.webp")),
        ("j3", _job(target="WEBP", source="c.png", output="out/c.webp")),
    ])
    assert [row.source for row in build(200, "zh-CN", target="pdf").rows] == ["a.docx"]
    assert [row.source for row in build(200, "zh-CN", target=".webp").rows] == ["b.png", "c.png"]


def test_report_query_hits_source_output_and_detail(monkeypatch):
    build = _patch(monkeypatch, [
        ("j1", _job(status="failed", source="坏图.jpg", output=None)),
        ("j2", _job(target="docx", source="教材.docx", output="out/教材.docx")),
    ])
    assert [row.source for row in build(200, "zh-CN", q="教材").rows] == ["教材.docx"]
    # 失败原因也算命中范围：搜「图片损坏」得能找到那条失败
    assert [row.source for row in build(200, "zh-CN", q="图片损坏").rows] == ["坏图.jpg"]
    assert build(200, "zh-CN", q="不存在的词").rows == []


def test_report_combined_filters(monkeypatch):
    build = _patch(monkeypatch, [
        ("j1", _job(target="webp", source="a.png", output="out/a.webp")),
        ("j2", _job(status="failed", target="webp", source="b.png", output=None)),
        ("j3", _job(status="failed", target="pdf", source="c.docx", output=None)),
    ])
    rows = build(200, "zh-CN", status="failed", target="webp").rows
    assert [row.source for row in rows] == ["b.png"]


def test_report_limit_applies_after_filtering(monkeypatch):
    """limit 要截在筛完之后：先截 1 条再筛，只会得到一条与格式无关的记录。"""
    jobs = [("j1", _job(target="docx", source="one.docx"))]
    jobs += [("j2", _job(status="failed", target="pdf", source=f"f{i}.docx", output=None))
             for i in range(3)]
    build = _patch(monkeypatch, jobs)
    rows = build(1, "zh-CN", status="failed").rows
    assert [row.source for row in rows] == ["f0.docx"]


def test_report_scan_window_wider_than_limit(monkeypatch):
    """样本窗口要大过 limit，否则「筛完再截」筛不到更旧的记录。"""
    jobs = [("old", _job(target="pdf", source="老文件.docx"))]
    jobs += [("j%d" % i, _job(target="webp", source=f"img{i}.png",
                              output=f"out/img{i}.webp")) for i in range(30)]
    build = _patch(monkeypatch, jobs)
    assert [row.source for row in build(5, "zh-CN", target="pdf").rows] == ["老文件.docx"]


def test_row_from_job_is_the_same_source_of_truth():
    """过滤靠 ReportRow 的字段，这里确认字段确实从 job 来（防止上游改名）。"""
    row = row_from_job("j1", _job(status="failed", target="pdf", source="a.docx"), "图片损坏")
    assert (row.source, row.target, row.kind, row.detail) == ("a.docx", "pdf", "failed", "图片损坏")


# ---- HTTP 层：查询参数真的被解析并生效 ----


class _BrokenImage:
    """连转换器都进不去：内容和扩展名都对不上，任务必然失败。"""

    def target_category(self) -> str:
        return "image"

    def supports(self, src, dst) -> bool:
        return True

    def convert(self, job):
        from domain.model import Result
        return Result.failure("图片损坏")


def _get_text(conn, path: str):
    conn.request("GET", path)
    resp = conn.getresponse()
    return resp.status, resp.read().decode("utf-8"), dict(resp.getheaders())


def _wait(conn, jid: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        conn.request("GET", f"/api/job?id={jid}")
        resp = conn.getresponse()
        data = json.loads(resp.read())
        if data.get("status") in ("done", "failed"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"job {jid} 超时")


def _multipart(filename: str, content: bytes, target: str):
    boundary = "----histreport" + uuid.uuid4().hex
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"target\"\r\n\r\n{target}\r\n".encode(),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"quality\"\r\n\r\n85\r\n".encode(),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
         f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
        + content + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), boundary


def _upload(conn, filename: str, content: bytes, target: str) -> str:
    body, boundary = _multipart(filename, content, target)
    conn.request("POST", "/api/convert", body=body, headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    })
    resp = conn.getresponse()
    data = json.loads(resp.read())
    assert resp.status == 200 and data.get("job_id"), data
    return data["job_id"]


def test_report_endpoint_honours_filters(tmp_path):
    svc = wa.get_service()
    server = wa.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    tag = uuid.uuid4().hex[:6]
    good_name = f"oksrc-{tag}.png"
    bad_name = f"badsrc-{tag}.png"
    broken = None
    try:
        good = tmp_path / good_name
        Image.new("RGB", (8, 8), "red").save(good)
        good_id = _upload(conn, good_name, good.read_bytes(), "webp")
        assert _wait(conn, good_id)["status"] == "done"

        # 好图转完再把「必失败」的转换器顶上，免得它把前面那条也弄失败
        broken = _BrokenImage()
        svc.registry._converters.insert(0, broken)
        bad = tmp_path / bad_name
        Image.new("RGB", (8, 8), "blue").save(bad)
        bad_id = _upload(conn, bad_name, bad.read_bytes(), "webp")
        assert _wait(conn, bad_id)["status"] == "failed"

        # 只导失败：成功那条不能出现在报告里
        code, text, _ = _get_text(conn, "/api/history/report?format=csv&status=failed&limit=200")
        assert code == 200
        assert bad_name in text and "图片损坏" in text
        assert good_name not in text

        # 只导完成：反过来，且「跳过」那种也算完成
        code, text, _ = _get_text(conn, "/api/history/report?format=csv&status=done&limit=200")
        assert code == 200
        assert good_name in text
        assert bad_name not in text

        # 关键词跟着走
        code, text, _ = _get_text(conn, f"/api/history/report?format=md&q={tag}&limit=200")
        assert code == 200
        assert bad_name in text and good_name in text

        # 目标格式：这批全是 webp，切到 pdf 就该一条没有
        code, text, _ = _get_text(conn, "/api/history/report?format=md&target=pdf&q=" + tag)
        assert code == 200
        assert good_name not in text and bad_name not in text

        # 不认识的 status 当全量处理，不能因为拼错参数就导出一份空报告
        code, text, _ = _get_text(conn, f"/api/history/report?format=csv&status=bogus&q={tag}")
        assert code == 200
        assert good_name in text and bad_name in text
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        if broken is not None:
            try:
                svc.registry._converters.remove(broken)
            except ValueError:
                pass
