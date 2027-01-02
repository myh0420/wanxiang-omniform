"""打印目标：把 PDF / Word / 图片直接送到打印机。

这块的特点是没有产物文件（成果是纸），所以除了参数校验，还要盯住两件事：
队列第 5 步的产物抽检必须跳过它，成功时得有一句「送去了哪台机、几页几份」，
否则任务卡上就是一片空白。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from domain.model import DOCUMENT, IMAGE, Format, Job, Result  # noqa: E402
from infrastructure import printing  # noqa: E402
from plugins.print import PRINT_EXT, PrintConverter  # noqa: E402


class FakeDetector:
    """只按扩展名给类别：打印插件的分支判断就看这个。"""

    def __init__(self, mapping: dict[str, Format]) -> None:
        self.mapping = mapping

    def detect(self, path) -> Format:
        ext = Path(path).suffix.lower().lstrip(".")
        if ext not in self.mapping:
            raise ValueError(f"unknown ext {ext}")
        return self.mapping[ext]


SOURCE_FORMATS = {
    "pdf": Format("pdf", DOCUMENT),
    "docx": Format("docx", DOCUMENT),
    "png": Format("png", IMAGE),
    "mp3": Format("mp3", "media"),
}


@pytest.fixture(autouse=True)
def _print_channel(monkeypatch):
    """默认假定打印通道在位。

    CI 的 ubuntu / macos 上没有 Windows GDI，`printing.available()` 会返回假，
    那样 `supported_targets` 会（按设计）不列 print，测的就成了「看不到目标」。
    """
    monkeypatch.setattr(printing, "available", lambda: True)
    monkeypatch.setattr(printing, "_resource_dir", lambda: Path(ROOT / "src" / "resources" / "print"))


@pytest.fixture
def conv() -> PrintConverter:
    return PrintConverter(FakeDetector(SOURCE_FORMATS), printing.PrintEngine())


def _job(path: Path, preset: dict | None = None) -> Job:
    return Job(sources=[path], target_format=Format(PRINT_EXT, DOCUMENT),
               preset=preset or {})


def test_no_channel_hides_target_and_explains(conv, monkeypatch):
    """没有打印通道（非 Windows / 缺 PowerShell）就别挂墙，直调也要说清原因。"""
    monkeypatch.setattr(printing, "available", lambda: False)
    assert conv.supported_targets(Format("pdf", DOCUMENT)) == []
    got = conv.precheck(_job(Path("C:/tmp/a.pdf")))
    assert got is not None and got.error_code == "print.no_channel"


# ---------- 打印机列表解析 ----------


def test_parse_printers_puts_default_first():
    raw = json.dumps({"default": "HP LaserJet",
                      "printers": [{"Name": "Fax", "PrinterStatus": "Normal"},
                                   {"Name": "HP LaserJet", "DriverName": "HPDriver"}]})
    rows = printing._parse_printers(raw)
    assert [row["name"] for row in rows] == ["HP LaserJet", "Fax"]
    assert rows[0]["default"] is True
    assert rows[0]["driver"] == "HPDriver"
    assert rows[1]["default"] is False


def test_parse_printers_handles_single_object_and_garbage():
    one = printing._parse_printers(
        '{"default": "X", "printers": {"Name": "X", "PrinterStatus": "Idle"}}')
    assert one == [{"name": "X", "default": True, "status": "Idle", "driver": ""}]
    assert printing._parse_printers("") == []
    assert printing._parse_printers("不是 JSON") == []
    assert printing._parse_printers('{"printers": [{"Name": ""}]}') == []


def test_default_printer_prefers_system_default():
    rows = [{"name": "A", "default": False}, {"name": "B", "default": True}]
    assert printing.default_printer(rows) == "B"
    assert printing.default_printer([]) == ""


# ---------- 打印脚本回执解析 ----------


class _Proc:
    def __init__(self, stdout: str, stderr: str = "", code: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = code


def test_parse_print_result_reads_ok_line():
    got = printing._parse_print_result(_Proc("打印中\nOK|printed|3\n"),
                                       {"printer": "HP"})
    assert got["ok"] is True
    assert got["printed"] == 3
    assert got["printer"] == "HP"


def test_parse_print_result_names_missing_printer():
    got = printing._parse_print_result(
        _Proc("ERROR|printer_not_found|发送至 OneNote 2010"),
        {"printer": "发送至 OneNote 2010"})
    assert got["ok"] is False
    # 中文打印机名要原样回给用户，不能退化成问号
    assert "发送至 OneNote 2010" in got["error"]


def test_parse_print_result_other_error_and_silence():
    got = printing._parse_print_result(_Proc("ERROR|print_failed|纸没了"),
                                       {"printer": "HP"})
    assert got["ok"] is False and "纸没了" in got["error"]
    quiet = printing._parse_print_result(_Proc("", "崩溃了", 1), {"printer": "HP"})
    assert quiet["ok"] is False and "崩溃了" in quiet["error"]


# ---------- 目标与类别 ----------


def test_print_is_not_a_file_producing_converter():
    assert PrintConverter.produces_output is False


def test_supported_targets_follow_source_category(conv):
    assert conv.supported_targets(Format("pdf", DOCUMENT)) == [Format(PRINT_EXT, DOCUMENT)]
    assert conv.supported_targets(Format("png", IMAGE)) == [Format(PRINT_EXT, IMAGE)]
    # 音视频没排纸的路子，不能挂在墙上让用户点了才报错
    assert conv.supported_targets(Format("mp3", "media")) == []


def test_supports_does_not_compare_categories(conv):
    # pdf 源 → 文档类打印目标
    assert conv.supports(Format("pdf", DOCUMENT), Format(PRINT_EXT, DOCUMENT))
    # png 源 → 图片类打印目标；给错类别就不该接
    assert conv.supports(Format("png", IMAGE), Format(PRINT_EXT, IMAGE))
    assert not conv.supports(Format("png", IMAGE), Format(PRINT_EXT, DOCUMENT))


# ---------- 参数校验 ----------


def test_precheck_rejects_unknown_printer(conv, monkeypatch):
    monkeypatch.setattr(printing, "list_printers",
                        lambda refresh=False: [{"name": "HP", "default": True}])
    job = _job(Path("C:/tmp/a.pdf"), {"printer": "幽灵打印机"})
    got = conv.precheck(job)
    assert got is not None
    assert got.error_code == "print.printer_missing"
    assert got.error_params["printer"] == "幽灵打印机"


def test_precheck_accepts_known_printer_and_default(conv, monkeypatch):
    monkeypatch.setattr(printing, "list_printers",
                        lambda refresh=False: [{"name": "HP", "default": True}])
    assert conv.precheck(_job(Path("C:/tmp/a.pdf"), {"printer": "HP"})) is None
    assert conv.precheck(_job(Path("C:/tmp/a.pdf"), {})) is None


@pytest.mark.parametrize("copies", ["零", 0, 100, -3])
def test_precheck_rejects_bad_copies(conv, copies):
    got = conv.precheck(_job(Path("C:/tmp/a.pdf"), {"copies": copies}))
    assert got is not None and got.error_code == "print.copies_invalid"


def test_precheck_accepts_copies_in_range(conv):
    for copies in (1, 2, 99):
        assert conv.precheck(_job(Path("C:/tmp/a.pdf"), {"copies": copies})) is None


# ---------- 执行 ----------


def test_convert_skips_output_check(conv, monkeypatch, tmp_path):
    """没有产物文件也要算成功：第 5 步抽检不能把打印判成「产物为空」。"""
    src = tmp_path / "a.png"
    src.write_bytes(b"x")

    def fake_do(job, engine, src_format):
        return Result(output=None, ok=True, note_code="print.sent",
                      note_params={"printer": "HP", "pages": 1, "copies": 1})

    monkeypatch.setattr(conv, "do_convert", fake_do)
    job = Job(sources=[src], target_format=Format(PRINT_EXT, IMAGE), preset={})
    got = conv.convert(job)
    assert got.ok is True
    assert got.output is None
    assert got.note_code == "print.sent"


def test_do_convert_reports_pages_and_printer(conv, monkeypatch, tmp_path):
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4 fake")
    page = tmp_path / "page1.png"
    page.write_bytes(b"png")
    sent: dict = {}

    monkeypatch.setattr(printing, "render_pages",
                        lambda pdf, out_dir, dpi=200, on_progress=None: [page])
    monkeypatch.setattr(printing, "_resource_dir", lambda: tmp_path)
    (tmp_path / "pages.ps1").write_text("", encoding="utf-8")

    def fake_print(pages, printer="", copies=1, duplex="default", paper="",
                   to_file="", timeout=printing.PRINT_TIMEOUT):
        sent.update(printer=printer, copies=copies, duplex=duplex, pages=len(pages))
        return {"ok": True, "printed": len(pages), "error": None, "printer": printer}

    monkeypatch.setattr(printing, "print_pages", fake_print)
    got = conv.do_convert(_job(src, {"printer": "HP", "copies": 2, "print_dpi": 300}),
                          printing.PrintEngine(), Format("pdf", DOCUMENT))
    assert got.ok is True and got.output is None
    assert got.note_code == "print.sent"
    assert got.note_params == {"printer": "HP", "pages": 1, "copies": 2, "dpi": 300}
    assert sent == {"printer": "HP", "copies": 2, "duplex": "default", "pages": 1}


def test_do_convert_surfaces_print_failure(conv, monkeypatch, tmp_path):
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4 fake")
    page = tmp_path / "page1.png"
    page.write_bytes(b"png")
    monkeypatch.setattr(printing, "render_pages",
                        lambda pdf, out_dir, dpi=200, on_progress=None: [page])
    monkeypatch.setattr(printing, "print_pages",
                        lambda *a, **kw: {"ok": False, "printed": 0,
                                          "error": "打印机脱机"})
    got = conv.do_convert(_job(src, {"printer": "HP"}),
                          printing.PrintEngine(), Format("pdf", DOCUMENT))
    assert got.ok is False
    assert got.error_code == "print.failed"
    assert "打印机脱机" in got.error


def test_do_convert_without_printer_is_explicit(conv, monkeypatch, tmp_path):
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setattr(printing, "default_printer", lambda: "")
    got = conv.do_convert(_job(src), printing.PrintEngine(), Format("pdf", DOCUMENT))
    assert got.ok is False
    assert got.error_code == "print.no_printer"


# ---------- 网页端目标解析 ----------


def test_web_resolve_target_keeps_print_category():
    """网页端 target=print 必须按源类别落地，否则会报「不支持转换为 PRINT」。"""
    from interfaces import web_api

    server = object.__new__(web_api.APIHandler)
    got = server._resolve_target(None, "print", "image")
    assert got == Format(PRINT_EXT, IMAGE)
    got = server._resolve_target(None, "print", "document")
    assert got == Format(PRINT_EXT, DOCUMENT)
    # 类别不认识时按文档处理，至少不会崩在 None 上
    got = server._resolve_target(None, "print", "media")
    assert got == Format(PRINT_EXT, DOCUMENT)


# ---------- 阶段提示 ----------


def test_do_convert_walks_through_stages(conv, monkeypatch, tmp_path):
    """打印几十秒，界面得看得到「在排版 / 渲染到第几页 / 正在发送」。"""
    src = tmp_path / "a.docx"
    src.write_bytes(b"docx")
    page = tmp_path / "page1.png"
    page.write_bytes(b"png")
    marks: dict = {}

    def fake_to_pdf(job, source, work):
        marks["prepare"] = (job.stage_code, job.stage_params.get("ext"), job.progress)
        return tmp_path / "x.pdf"

    def fake_render(pdf, out_dir, dpi=200, on_progress=None):
        marks["render"] = (job.stage_code, job.progress)
        if on_progress:
            on_progress(1, 4)
            marks["tick"] = (job.stage_code, job.stage_params, round(job.progress, 1))
        return [page, page, page, page]

    def fake_print(*args, **kwargs):
        marks["send"] = (job.stage_code, job.stage_params.get("printer"),
                         job.stage_params.get("pages"))
        return {"ok": True, "printed": 4, "error": None}

    monkeypatch.setattr(conv, "_to_pdf", fake_to_pdf)
    monkeypatch.setattr(printing, "render_pages", fake_render)
    monkeypatch.setattr(printing, "print_pages", fake_print)
    job = _job(src, {"printer": "HP"})
    got = conv.do_convert(job, printing.PrintEngine(), Format("docx", DOCUMENT))

    assert got.ok is True
    assert marks["prepare"] == ("print.stage.prepare", "docx", 3)
    assert marks["render"][0] == "print.stage.render" and marks["render"][1] == 55
    # 每渲一页往前走一格：1/4 页时 55 + 25×0.25 = 61.2
    assert marks["tick"] == ("print.stage.render_pages",
                             {"done": 1, "pages": 4}, 61.2)
    assert marks["send"] == ("print.stage.send", "HP", 4)


def test_office_source_marks_layout_stage(conv, monkeypatch, tmp_path):
    """Word/Excel/PPT 要先过 LibreOffice：界面得明说在排版。"""
    src = tmp_path / "a.docx"
    src.write_bytes(b"docx")
    seen: dict = {}

    def fake_office(job, source, target, timeout=180.0):
        seen["stage"] = (job.stage_code, job.progress)
        return target

    monkeypatch.setattr(conv, "_office_to_pdf", fake_office)
    job = _job(src)
    conv._to_pdf(job, Format("docx", DOCUMENT), tmp_path)
    assert seen["stage"] == ("print.stage.layout", 12)


def test_print_office_layout_gets_300_seconds(conv, monkeypatch, tmp_path):
    """本机冷启动实测 176 秒，正好卡在普通转换的 180 秒线上。

    不放宽就等于「第一次必失败、靠自动重试才成」，所以打印这条链要 300 秒。
    """
    from infrastructure.engines.document import DocumentEngine

    got: dict = {}

    def fake_convert(self, job, src, output, target_ext, timeout=180.0):
        got.update(target=target_ext, timeout=timeout)
        from domain.model import Result

        Path(output).write_bytes(b"%PDF-1.4 fake")
        return Result.success(output)

    monkeypatch.setattr(DocumentEngine, "convert_office_to", fake_convert)
    src = tmp_path / "a.docx"
    src.write_bytes(b"docx")
    got_result = conv._office_to_pdf(_job(src), src, tmp_path / "a.pdf")
    assert got == {"target": "pdf", "timeout": 300.0}
    assert got_result == tmp_path / "a.pdf"


def test_office_export_passes_timeout_through(monkeypatch, tmp_path):
    """convert_office_to 的 timeout 要真的落到 LibreOffice 子进程那一层。"""
    from infrastructure.engines.document import DocumentEngine

    got: dict = {}

    def fake_export(self, job, src, output, target_ext, label, timeout=180.0):
        got.update(label=label, timeout=timeout)
        from domain.model import Result

        return Result.success(output)

    monkeypatch.setattr(DocumentEngine, "_libreoffice_export", fake_export)
    job = _job(tmp_path / "a.docx")
    DocumentEngine().convert_office_to(job, tmp_path / "a.docx", tmp_path / "a.pdf",
                                       "pdf", timeout=300.0)
    assert got["timeout"] == 300.0 and got["label"] == "docx → pdf"
    # 不传就走原来的 180 秒，其它转换的行为不能被顺手改掉
    DocumentEngine().convert_office_to(job, tmp_path / "a.docx", tmp_path / "a.pdf", "pdf")
    assert got["timeout"] == 180.0


def test_pdf_source_skips_layout_stage(conv, tmp_path):
    """PDF 不用排版，别给它挂一条「正在用 LibreOffice 排版」的假话。"""
    src = tmp_path / "a.pdf"
    src.write_bytes(b"%PDF-1.4 fake")
    job = _job(src)
    assert conv._to_pdf(job, Format("pdf", DOCUMENT), tmp_path) == src
    assert job.stage_code is None


def test_render_pages_reports_each_page(tmp_path):
    """渲染回调要按页报数：240 页的 PDF 不能只在最后跳一下。"""
    import pymupdf as fitz

    doc = fitz.open()
    for _ in range(3):
        doc.new_page()
    pdf = tmp_path / "x.pdf"
    doc.save(str(pdf))
    doc.close()

    got: list = []
    pages = printing.render_pages(pdf, tmp_path / "out", dpi=72,
                                  on_progress=lambda done, total: got.append((done, total)))
    assert len(pages) == 3
    assert got == [(1, 3), (2, 3), (3, 3)]


def test_stage_text_is_localized_and_optional():
    """阶段句子由服务端按 code 翻：英文界面不能冒出中文，没阶段就别造一句。"""
    from interfaces import web_api

    job = _job(Path("x.pdf"))
    job.stage_code = "print.stage.render_pages"
    job.stage_params = {"done": 3, "pages": 240}
    zh = web_api._stage_text(job, "zh-CN")
    en = web_api._stage_text(job, "en")
    assert zh["code"] == "print.stage.render_pages"
    assert "3/240" in zh["text"]
    assert "3" in en["text"] and "240" in en["text"]
    assert zh["text"] != en["text"]
    assert web_api._stage_text(_job(Path("x.pdf")), "zh-CN") is None
