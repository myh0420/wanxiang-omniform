"""邮件 / 日历名片 / 表格写出 / PDF 表单与直转 HTML 验收。

覆盖本轮新增能力：
- EML → HTML/TXT/PDF：中文头、cid 内嵌图、附件清单、活动内容清理；
- ICS / VCF → CSV/JSON：折行、转义、事件/名片字段；
- CSV → XLS/ODS：产物能被标准库或项目自身读回；
- PDF → HTML：单文件可读结果；
- PDF 表单字段列出与填写（含中文值），填写值可被 pypdf 读回。
"""
from __future__ import annotations

import base64
import json
import shutil
import sys
import zipfile
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
import xlrd  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from pypdf import PdfReader  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_mail_ics_pdf"

PREFIX = "mailics_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name} {detail}")


svc = build_service()


def run_convert(sources, target, preset=None):
    jid = svc.convert(sources, target, preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def txt(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


print("\n=== 1. EML → HTML / TXT / PDF ===")
png = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8DwHwAFAAH/q842iQAAAABJRU5ErkJggg=="
)
msg = EmailMessage()
msg["Subject"] = "测试邮件：中文主题"
msg["From"] = "张三 <zhangsan@example.com>"
msg["To"] = "李四 <lisi@example.com>"
msg["Date"] = "Fri, 19 Dec 2026 10:00:00 +0800"
msg.set_content("这是纯文本正文。\n第二行。")
msg.add_alternative(
    '<html><body><p>这是 HTML 正文。</p>'
    '<p><img src="cid:pic1"></p>'
    '<script>alert(1)</script>'
    '<iframe src="https://example.com"></iframe>'
    '</body></html>',
    subtype="html",
)
html_part = msg.get_payload()[1]
html_part.add_related(png, maintype="image", subtype="png", cid="<pic1>",
                      filename="图片.png")
msg.add_attachment(b"attachment-bytes", maintype="application",
                   subtype="octet-stream", filename="附件.bin")
eml = TMP / f"{PREFIX}_邮件.eml"
eml.write_bytes(msg.as_bytes())

check("EML 被识别为邮件", svc.detector.detect(eml).ext == "eml",
      str(svc.detector.detect(eml)))
eml_targets = [t.ext for t in svc.targets_for(eml)]
check("EML 目标含 html/txt/pdf",
      all(e in eml_targets for e in ("html", "txt", "pdf")), str(eml_targets))

for target in ("html", "txt", "pdf"):
    job = run_convert([eml], Format(target, "document"))
    check(f"EML → {target} 完成",
          job is not None and job.status == "done",
          f"{job.status if job else 'no job'} {job.error if job else ''}")
    if not (job and job.status == "done"):
        continue
    output = Path(job.output)
    check(f"EML → {target} 产物存在且非空",
          output.is_file() and output.stat().st_size > 0, str(output))
    if target == "html":
        body = txt(output)
        check("HTML 保留中文主题", "测试邮件：中文主题" in body)
        check("HTML 正文段落保留", "这是 HTML 正文" in body)
        check("cid 图片已内联为 data URI",
              "cid:pic1" not in body and "data:image/png;base64," in body)
        check("脚本与 iframe 已清理",
              "<script" not in body.lower() and "<iframe" not in body.lower())
        check("附件清单含文件名与大小",
              "附件.bin" in body and "application/octet-stream" in body
              and "字节" in body)
    elif target == "txt":
        body = txt(output)
        check("TXT 保留纯文本正文", "这是纯文本正文" in body)
        check("TXT 列出附件", "附件.bin" in body)
    else:
        check("PDF 有 PDF 文件头", output.read_bytes()[:4] == b"%PDF")

print("\n=== 2. ICS / VCF → CSV / JSON ===")
ics = TMP / f"{PREFIX}_日程.ics"
ics.write_text(
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    "UID:abc-123\r\nDTSTART:20261219T100000Z\r\nDTEND:20261219T110000Z\r\n"
    "SUMMARY:项目评审\\, 第二轮\r\nLOCATION:天津\r\n"
    "DESCRIPTION:第一行\\n第二行\r\n"
    "ATTENDEE;CN=张三:mailto:zhangsan@example.com\r\n"
    "END:VEVENT\r\nEND:VCALENDAR\r\n",
    encoding="utf-8",
)
check("ICS 被识别为数据",
      svc.detector.detect(ics).ext == "ics", str(svc.detector.detect(ics)))
for target in ("csv", "json"):
    job = run_convert([ics], Format(target, "data"))
    check(f"ICS → {target} 完成",
          job is not None and job.status == "done",
          f"{job.status if job else 'no job'} {job.error if job else ''}")
    if job and job.status == "done":
        body = txt(Path(job.output))
        check(f"ICS → {target} 保留标题与地点",
              "项目评审" in body and "天津" in body, body[:300])

vcf = TMP / f"{PREFIX}_联系人.vcf"
vcf.write_text(
    "BEGIN:VCARD\r\nVERSION:3.0\r\n"
    "FN:张三\r\nN:张;三;;;\r\nORG:万象工作室\r\nTITLE:工程师\r\n"
    "TEL;TYPE=CELL:+8613800000000\r\nEMAIL:zhangsan@example.com\r\n"
    "END:VCARD\r\n",
    encoding="utf-8",
)
job = run_convert([vcf], Format("json", "data"))
check("VCF → JSON 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    data = json.loads(txt(Path(job.output)))
    row = data[0] if isinstance(data, list) else data
    check("VCF 姓名/组织/电话/邮箱字段齐全",
          row.get("姓名") == "张三" and row.get("组织") == "万象工作室"
          and "+8613800000000" in str(row.get("电话", ""))
          and row.get("邮箱") == "zhangsan@example.com", str(row))

print("\n=== 3. CSV → XLS / ODS ===")
csv = TMP / f"{PREFIX}_数据.csv"
csv.write_text("姓名,城市,数量\n张三,天津,3\n李四,北京,5\n", encoding="utf-8")
job = run_convert([csv], Format("xls", "data"))
check("CSV → XLS 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    book = xlrd.open_workbook(job.output)
    sheet = book.sheet_by_index(0)
    check("XLS 可读且行列正确", (sheet.nrows, sheet.ncols) == (3, 3),
          f"{sheet.nrows}x{sheet.ncols}")
    check("XLS 中文单元格正确", sheet.cell_value(1, 0) == "张三",
          str(sheet.row_values(1)))

job = run_convert([csv], Format("ods", "data"))
check("CSV → ODS 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    ods = Path(job.output)
    with zipfile.ZipFile(ods) as zf:
        names = zf.namelist()
        check("ODS 是合法 zip 且 mimetype 首条",
              names[0] == "mimetype" and "content.xml" in names, str(names))
        check("ODS mimetype 为电子表格",
              zf.read("mimetype").decode() ==
              "application/vnd.oasis.opendocument.spreadsheet")
    back = run_convert([ods], Format("csv", "data"))
    check("ODS 能被项目自身读回",
          back is not None and back.status == "done",
          f"{back.status if back else 'no job'} {back.error if back else ''}")
    if back and back.status == "done":
        check("ODS 读回内容正确", "张三" in txt(Path(back.output)),
              txt(Path(back.output))[:200])

print("\n=== 4. PDF → HTML 与表单字段 ===")
pdf = TMP / f"{PREFIX}_文档.pdf"
doc = pymupdf.open()
page = doc.new_page()
page.insert_text((72, 72), "PDF to HTML sample", fontsize=16)
for name, y in (("name", 120), ("date", 160)):
    widget = pymupdf.Widget()
    widget.field_name = name
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    widget.rect = pymupdf.Rect(100, y, 320, y + 24)
    widget.field_value = ""
    page.add_widget(widget)
doc.save(pdf)
doc.close()

pdf_targets = [t.ext for t in svc.targets_for(pdf)]
check("PDF 目标含 html / pdf-fields / pdf-forms",
      all(e in pdf_targets for e in ("html", "pdf-fields", "pdf-forms")),
      str(pdf_targets))

job = run_convert([pdf], Format("html", "document"))
check("PDF → HTML 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    body = txt(Path(job.output))
    normalized = " ".join(body.split())
    check("PDF → HTML 保留正文文本", "PDF to HTML sample" in normalized)
    check("PDF → HTML 是单文件（无外链资源目录）",
          "src=\"file:" not in body and "<link" not in body.lower(), body[:300])

job = run_convert([pdf], Format("pdf-fields", "document"))
check("pdf-fields 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    fields = json.loads(txt(Path(job.output)))
    names = [f["name"] for f in fields]
    check("表单字段名正确", names == ["name", "date"], str(names))
    check("字段初始值为空", all(f["value"] == "" for f in fields), str(fields))

job = run_convert(
    [pdf], Format("pdf-forms", "document"),
    preset={"form": ["name=张三", "date=2026-12-19"]},
)
check("pdf-forms 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    filled = PdfReader(job.output)
    values = {k: v.get("/V") for k, v in (filled.get_fields() or {}).items()}
    check("填写值可被 pypdf 读回",
          values.get("name") == "张三" and values.get("date") == "2026-12-19",
          str(values))

print("\n=== 5. PDF 新建 AcroForm 表单 ===")
blank = TMP / f"{PREFIX}_空白.pdf"
blank_doc = pymupdf.open()
blank_doc.new_page()
blank_doc.save(blank)
blank_doc.close()
check("PDF 目标含 pdf-form-create",
      "pdf-form-create" in [t.ext for t in svc.targets_for(blank)],
      str([t.ext for t in svc.targets_for(blank)]))
form_spec = {
    "page": 1,
    "fields": [
        {"name": "姓名", "type": "text", "rect": [72, 120, 200, 24],
         "label": "姓名", "value": "张三", "font_size": 12},
        {"name": "同意", "type": "checkbox", "rect": [72, 180, 16, 16],
         "label": "同意条款", "checked": True},
        {"name": "城市", "type": "dropdown", "rect": [72, 220, 160, 24],
         "label": "城市", "options": ["上海", "北京", "广州"], "value": "上海"},
        {"name": "性别", "type": "radio", "rect": [72, 280, 240, 20],
         "label": "性别", "options": ["男", "女"], "value": "女"},
        {"name": "备注", "type": "text", "rect": [72, 340, 300, 60],
         "label": "备注", "value": "第一行\n第二行", "multiline": True},
    ],
}
job = run_convert(
    [blank], Format("pdf-form-create", "document"),
    preset={"form_spec": json.dumps(form_spec, ensure_ascii=False)},
)
check("pdf-form-create 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
created = Path(job.output) if job and job.status == "done" else None
if created and created.is_file():
    reader = PdfReader(str(created))
    fields = reader.get_fields() or {}
    check("新建字段名完整",
          list(fields) == ["姓名", "同意", "城市", "性别", "备注"], str(list(fields)))
    check("文本默认值正确", fields["姓名"].get("/V") == "张三",
          str(fields["姓名"].get("/V")))
    check("复选框默认值正确", str(fields["同意"].get("/V")) == "/Yes",
          str(fields["同意"].get("/V")))
    check("下拉默认值正确", fields["城市"].get("/V") == "上海",
          str(fields["城市"].get("/V")))
    check("单选组选项与默认值正确",
          fields["性别"].get("/Opt") == ["男", "女"]
          and str(fields["性别"].get("/V")) == "/1",
          f"{fields['性别'].get('/Opt')} {fields['性别'].get('/V')}")
    check("中文字段名可回读", "姓名" in fields and "备注" in fields, str(list(fields)))
    check("PDF 内嵌了中文字体",
          b"/OmniCJK" in created.read_bytes(), "未找到 /OmniCJK")

    filled_job = run_convert(
        [created], Format("pdf-forms", "document"),
        preset={"form": ["姓名=李四", "城市=北京", "性别=男"]},
    )
    check("新建表单可再次填写",
          filled_job is not None and filled_job.status == "done",
          f"{filled_job.status if filled_job else 'no job'} "
          f"{filled_job.error if filled_job else ''}")
    if filled_job and filled_job.status == "done":
        filled = PdfReader(filled_job.output)
        values = {k: v.get("/V") for k, v in (filled.get_fields() or {}).items()}
        check("填写后文本值正确",
              values.get("姓名") == "李四" and values.get("城市") == "北京",
              str(values))
        check("填写后单选组选中「男」",
              str(values.get("性别")) in ("/0", "0"), str(values.get("性别")))

    narrow_spec = {
        "page": 1,
        "fields": [
            {"name": "性别", "type": "radio", "rect": [72, 280, 16, 16],
             "options": ["男", "女"]},
        ],
    }
    narrow_job = run_convert(
        [blank], Format("pdf-form-create", "document"),
        preset={"form_spec": json.dumps(narrow_spec, ensure_ascii=False)},
    )
    narrow_error = (narrow_job.error if narrow_job else "") or ""
    check("单选组过窄会拒绝并提示宽度",
          narrow_job is not None and narrow_job.status == "failed"
          and "rect 太窄" in narrow_error,
          f"{narrow_job.status if narrow_job else 'no job'} {narrow_error}")

print("\n=== 6. 历史中文状态名单选组可填写 ===")
hist_src = None
if created and created.is_file():
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject

    hist_writer = PdfWriter()
    hist_writer.append(PdfReader(str(created)))
    acro = hist_writer._root_object["/AcroForm"]
    patched = False
    for ref in acro["/Fields"].get_object():
        field = ref.get_object()
        if str(field.get("/T")) != "性别":
            continue
        field.pop(NameObject("/Opt"), None)
        kids = field.get("/Kids")
        for kid_ref in (kids.get_object() if kids else []):
            widget = kid_ref.get_object()
            normal = widget["/AP"]["/N"].get_object()
            renamed = {}
            for key, stream in normal.items():
                text = str(key)[1:]
                renamed[NameObject(
                    "/" + {"0": "男", "1": "女"}.get(text, text)
                )] = stream
            widget[NameObject("/AP")][NameObject("/N")] = DictionaryObject(
                renamed
            )
            widget[NameObject("/AS")] = NameObject(
                "/女" if str(widget.get("/AS")) == "/1" else "/男"
            )
        field[NameObject("/V")] = NameObject("/女")
        patched = True
    if patched:
        hist_src = TMP / f"{PREFIX}_历史表单.pdf"
        with open(hist_src, "wb") as fh:
            hist_writer.write(fh)

if hist_src is not None:
    hist_job = run_convert(
        [hist_src], Format("pdf-forms", "document"),
        preset={"form": ["性别=男"]},
    )
    check("历史表单填写完成",
          hist_job is not None and hist_job.status == "done",
          f"{hist_job.status if hist_job else 'no job'} "
          f"{hist_job.error if hist_job else ''}")
    if hist_job and hist_job.status == "done":
        hist_fields = PdfReader(hist_job.output).get_fields() or {}
        hist_value = str((hist_fields.get("性别") or {}).get("/V"))
        check("历史中文状态名可命中 /男", hist_value == "/男", hist_value)
        import pymupdf as _pymupdf

        hist_doc = _pymupdf.open(hist_job.output)
        states = [w.field_value for w in hist_doc[0].widgets()
                  if w.field_name == "性别"]
        hist_doc.close()
        check("历史单选组只有选中项为开",
              states.count("男") == 1 and states.count("Off") == 1, str(states))

for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
sys.exit(1 if failed else 0)
