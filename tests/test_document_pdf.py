"""文档域 docx → PDF 验收（LibreOffice 无头）+ PDF → docx 回归。

覆盖：
- 魔数探测（docx 改名 .dat / pdf 改名 .dat 仍正确识别）与 targets_for 目标过滤；
- 中文 docx → pdf：产物 %PDF、文字/表格内容保留、进度与产物落盘；
- 同名输出自动 -1 不覆盖；失败（损坏 docx）可读中文报错且不残留产物；
- PDF → docx 反向仍可用（两向互转闭环）；临时工作目录清理干净。
"""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from docx import Document  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import DOCUMENT, Format  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_document_pdf"

TMP_ROOT = ROOT / ".runtime" / "temp"
PREFIX = "docpdf_test"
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


def run_convert(sources, target, preset=None):
    jid = svc.convert(sources, target, preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def make_docx(path: Path, title: str, body: str) -> None:
    doc = Document()
    doc.add_heading(title, 0)
    doc.add_paragraph(body)
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "项目"
    tbl.cell(0, 1).text = "结果"
    tbl.cell(1, 0).text = "格式"
    tbl.cell(1, 1).text = "PDF"
    doc.save(path)


def pdf_text(path: Path) -> tuple[int, str]:
    try:
        import pymupdf as fitz  # PyMuPDF 新版入口
    except ImportError:  # 兼容旧入口
        import fitz  # type: ignore
    doc = fitz.open(str(path))
    try:
        return doc.page_count, "".join(page.get_text() for page in doc)
    finally:
        doc.close()


svc = build_service()
docx_path = TMP / f"{PREFIX}_报告.docx"
make_docx(docx_path, "万象 OmniForm 文档测试", "这是中文段落，用于 docx 转 PDF 的验证。")

print("\n=== 1. 探测与目标过滤 ===")
detector = HeaderDetector()
check("docx 被识别为 docx", detector.detect(docx_path).ext == "docx")
renamed = TMP / f"{PREFIX}_改名为dat.dat"
shutil.copyfile(docx_path, renamed)
check("docx 改名 .dat 仍识别为 docx", detector.detect(renamed).ext == "docx",
      detector.detect(renamed).ext)
docx_targets = [t.ext for t in svc.targets_for(docx_path)]
check("docx 可转 pdf", "pdf" in docx_targets, str(docx_targets))
check("docx 不返回自身", "docx" not in docx_targets, str(docx_targets))
check("docx 仍可作为压缩源（含 7z）", "zip" in docx_targets and "7z" in docx_targets,
      str(docx_targets))

print("\n=== 2. 核心：中文 docx → PDF ===")
lo_before = set(TMP_ROOT.glob("omniform_lo_*"))
job = run_convert([docx_path], Format("pdf", DOCUMENT))
check("任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
pdf_out = job.output if job else None
check("输出为同名 .pdf 且落在输出目录",
      pdf_out is not None and pdf_out.name == f"{PREFIX}_报告.pdf"
      and pdf_out.parent == OUT, str(pdf_out))
if pdf_out and pdf_out.is_file():
    data = pdf_out.read_bytes()
    check("产物以 %PDF- 开头", data[:5] == b"%PDF-", repr(data[:8]))
    check("产物非空且体积合理", len(data) > 5000, f"{len(data)}B")
    pages, text = pdf_text(pdf_out)
    check("PDF 至少 1 页", pages >= 1, str(pages))
    check("中文标题保留", "万象 OmniForm 文档测试" in text, text[:80])
    check("中文正文保留", "这是中文段落" in text, text[:160])
    check("表格内容保留", "结果" in text and "PDF" in text, text[:200])

print("\n=== 3. 魔数优先：docx 改名 .pdf 仍按源格式 docx 处理 ===")
fake_pdf = TMP / f"{PREFIX}_伪装源.pdf"
shutil.copyfile(docx_path, fake_pdf)
check("伪装成 .pdf 的 docx 仍被识别为 docx", detector.detect(fake_pdf).ext == "docx")
check("其可转目标仍是 pdf（而非 docx）",
      [t.ext for t in svc.targets_for(fake_pdf)] and
      "pdf" in [t.ext for t in svc.targets_for(fake_pdf)],
      str([t.ext for t in svc.targets_for(fake_pdf)]))

print("\n=== 4. 命名冲突：同名自动加 -1，不覆盖 ===")
job2 = run_convert([docx_path], Format("pdf", DOCUMENT))
check("再次转换完成", job2 is not None and job2.status == "done",
      f"{job2.status if job2 else 'no job'} | {job2.error if job2 else ''}")
if job2 and job2.status == "done":
    check("产物名为 -1 后缀", job2.output.name == f"{PREFIX}_报告-1.pdf",
          job2.output.name)

print("\n=== 5. 失败路径：损坏 docx 不产出、不残留 ===")
bad = TMP / f"{PREFIX}_坏档.docx"
bad.write_bytes(b"this is not a real docx file")
job3 = run_convert([bad], Format("pdf", DOCUMENT))
check("损坏 docx 任务失败", job3 is not None and job3.status == "failed",
      f"{job3.status if job3 else 'no job'}")
check("报错为可读中文", job3 is not None and "有效的 docx" in (job3.error or ""),
      str(job3.error if job3 else ""))
check("失败不残留输出文件", job3 is not None and job3.output is None
      and not list(OUT.glob(f"{PREFIX}_坏档*")),
      str(list(OUT.glob(f"{PREFIX}_坏档*"))))

empty = TMP / f"{PREFIX}_空壳.docx"
with zipfile.ZipFile(empty, "w") as zf:
    zf.writestr("mimetype", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
job3b = run_convert([empty], Format("pdf", DOCUMENT))
check("缺少 word/document.xml 的 ZIP 改名 docx 按 zip 识别并拒绝转 pdf",
      job3b is not None and job3b.status == "failed"
      and "不支持 zip → pdf" in (job3b.error or "")
      and not list(OUT.glob(f"{PREFIX}_空壳*")),
      str(job3b.error if job3b else ""))

print("\n=== 6. 反向回归：PDF → docx 仍可用 ===")
if pdf_out and pdf_out.is_file():
    check("PDF 被识别为 pdf", detector.detect(pdf_out).ext == "pdf")
    pdf_targets = [t.ext for t in svc.targets_for(pdf_out)]
    check("PDF 可转 docx 且不含自身", "docx" in pdf_targets and "pdf" not in pdf_targets,
          str(pdf_targets))
    src_pdf = TMP / f"{PREFIX}_回环源.pdf"
    shutil.copyfile(pdf_out, src_pdf)
    job4 = run_convert([src_pdf], Format("docx", DOCUMENT))
    check("PDF → docx 完成", job4 is not None and job4.status == "done",
          f"{job4.status if job4 else 'no job'} | {job4.error if job4 else ''}")
    if job4 and job4.status == "done" and job4.output and job4.output.is_file():
        check("回环产出 docx 名称正确",
              job4.output.name == f"{PREFIX}_回环源.docx", job4.output.name)
        rt = Document(str(job4.output))
        rt_text = "\n".join(p.text for p in rt.paragraphs)
        check("回环 Word 中保留中文标题", "万象" in rt_text, rt_text[:80])

print("\n=== 7. PDF 拆分与逐页转图 ===")
try:
    import pymupdf as fitz
except ImportError:
    import fitz  # type: ignore

multi = TMP / f"{PREFIX}_三页.pdf"
doc = fitz.open()
for i in range(3):
    page = doc.new_page()
    page.insert_text((72, 72), f"Page {i + 1}", fontsize=24)
doc.save(str(multi))
doc.close()

check("多页 PDF 被识别为 pdf", detector.detect(multi).ext == "pdf")
split_targets = [t.ext for t in svc.targets_for(multi)]
check("PDF 提供拆分与逐页转图目标",
      {"pdf-split", "pdf-pages", "docx"} <= set(split_targets), str(split_targets))

job5 = run_convert([multi], Format("pdf-split", DOCUMENT))
check("拆分任务完成", job5 is not None and job5.status == "done",
      f"{job5.status if job5 else 'no job'} | {job5.error if job5 else ''}")
split_dir = job5.output if job5 else None
check("输出为 -split 目录且落在输出目录",
      split_dir is not None and split_dir.is_dir()
      and split_dir.name == f"{PREFIX}_三页-split"
      and split_dir.parent == OUT, str(split_dir))
if split_dir and split_dir.is_dir():
    parts = sorted(split_dir.glob("*.pdf"))
    check("每页一个 PDF（共 3 个）", len(parts) == 3,
          str([p.name for p in parts]))
    check("分页命名带页号", [p.name for p in parts] == [
        f"{PREFIX}_三页-p01.pdf", f"{PREFIX}_三页-p02.pdf", f"{PREFIX}_三页-p03.pdf"],
        str([p.name for p in parts]))
    if parts:
        pages0, text0 = pdf_text(parts[0])
        check("拆分后每个文件仍是 1 页", pages0 == 1, str(pages0))
        check("拆分后内容保留", "Page 1" in text0, text0[:40])

job6 = run_convert([multi], Format("pdf-pages", DOCUMENT))
check("逐页转图任务完成", job6 is not None and job6.status == "done",
      f"{job6.status if job6 else 'no job'} | {job6.error if job6 else ''}")
pages_dir = job6.output if job6 else None
check("输出为 -pages 目录",
      pages_dir is not None and pages_dir.is_dir()
      and pages_dir.name == f"{PREFIX}_三页-pages", str(pages_dir))
if pages_dir and pages_dir.is_dir():
    pngs = sorted(pages_dir.glob("*.png"))
    check("每页一张 PNG（共 3 张）", len(pngs) == 3, str([p.name for p in pngs]))
    if pngs:
        from PIL import Image
        with Image.open(pngs[0]) as im:
            check("PNG 可读且尺寸合理（150 DPI）",
                  im.format == "PNG" and im.width > 400 and im.height > 400,
                  f"{im.format} {im.size}")

print("\n=== 8. PDF 合并 ===")
other = TMP / f"{PREFIX}_两页.pdf"
doc = fitz.open()
for i in range(2):
    page = doc.new_page()
    page.insert_text((72, 72), f"Other {i + 1}", fontsize=24)
doc.save(str(other))
doc.close()

merge_targets = [t.ext for t in svc.targets_for(multi)]
check("PDF 提供 pdf-merge 目标", "pdf-merge" in merge_targets, str(merge_targets))

job7 = run_convert([multi, other], Format("pdf-merge", DOCUMENT))
check("合并任务完成", job7 is not None and job7.status == "done",
      f"{job7.status if job7 else 'no job'} | {job7.error if job7 else ''}")
merged = job7.output if job7 else None
check("产物为 <首个文件>-合并.pdf",
      merged is not None and merged.is_file() and merged.name == f"{PREFIX}_三页-合并.pdf",
      str(merged))
if merged and merged.is_file():
    pages, text = pdf_text(merged)
    check("合并后总页数为 3 + 2", pages == 5, str(pages))
    check("合并保留两份文件内容",
          "Page 1" in text and "Page 3" in text and "Other 1" in text
          and "Other 2" in text, text[:120])

job8 = run_convert([multi], Format("pdf-merge", DOCUMENT))
check("单个 PDF 合并被拒绝且原因可读",
      job8 is not None and job8.status == "failed"
      and "至少需要 2 个" in (job8.error or ""),
      str(job8.error if job8 else ""))

print("\n=== 9. 提取纯文本（PDF / docx → txt）===")
pdf_targets = [t.ext for t in svc.targets_for(multi)]
check("PDF 目标含 txt", "txt" in pdf_targets, str(pdf_targets))
docx_targets = [t.ext for t in svc.targets_for(docx_path)]
check("docx 目标含 txt", "txt" in docx_targets, str(docx_targets))

job9 = run_convert([multi], Format("txt", DOCUMENT))
check("PDF 提取文本完成", job9 is not None and job9.status == "done"
      and job9.output is not None and job9.output.suffix == ".txt",
      f"{job9.status if job9 else 'no job'} | {job9.error if job9 else ''}")
if job9 and job9.status == "done" and job9.output:
    text = job9.output.read_text(encoding="utf-8")
    check("PDF 文本保留每页内容",
          "Page 1" in text and "Page 3" in text, repr(text[:120]))

job10 = run_convert([docx_path], Format("txt", DOCUMENT))
check("docx 提取文本完成", job10 is not None and job10.status == "done"
      and job10.output is not None,
      f"{job10.status if job10 else 'no job'} | {job10.error if job10 else ''}")
if job10 and job10.status == "done" and job10.output:
    text = job10.output.read_text(encoding="utf-8")
    check("docx 保留标题与正文",
          "万象 OmniForm 文档测试" in text and "这是中文段落" in text, repr(text[:160]))
    check("docx 表格按行提取",
          "格式\tPDF" in text or ("格式" in text and "PDF" in text), repr(text[-80:]))

blank_pdf = TMP / f"{PREFIX}_无文本.pdf"
doc = fitz.open()
doc.new_page()
doc.save(str(blank_pdf))
doc.close()
job11 = run_convert([blank_pdf], Format("txt", DOCUMENT))
check("无文本层 PDF 给出 OCR 提示", job11 is not None and job11.status == "failed"
      and "OCR" in (job11.error or ""),
      str(job11.error if job11 else ""))
check("提取失败不残留 txt 文件",
      not list(OUT.glob(f"{PREFIX}_无文本*")),
      str(list(OUT.glob(f"{PREFIX}_无文本*"))))

print("\n=== 10. docx → Markdown ===")
md_targets = [t.ext for t in svc.targets_for(docx_path)]
check("docx 目标含 md", "md" in md_targets, str(md_targets))

job_md = run_convert([docx_path], Format("md", DOCUMENT))
check("docx 转 Markdown 完成",
      job_md is not None and job_md.status == "done"
      and job_md.output is not None and job_md.output.suffix == ".md",
      f"{job_md.status if job_md else 'no job'} | {job_md.error if job_md else ''}")
if job_md and job_md.status == "done" and job_md.output:
    md = job_md.output.read_text(encoding="utf-8")
    check("标题转为一级标题", md.startswith("# 万象 OmniForm 文档测试"), repr(md[:60]))
    check("表格转为管道表格",
          "| 项目 | 结果 |" in md and "| --- | --- |" in md
          and "| 格式 | PDF |" in md, repr(md[-120:]))
    check("正文段落保留", "这是中文段落" in md, repr(md[:160]))

print("\n=== 11. PDF 页码范围提取 ===")
range_targets = [t.ext for t in svc.targets_for(multi)]
check("PDF 目标含 pdf-range", "pdf-range" in range_targets, str(range_targets))

job_r = run_convert([multi], Format("pdf-range", DOCUMENT), {"pages": "3,1"})
check("按页码提取完成",
      job_r is not None and job_r.status == "done"
      and job_r.output is not None and job_r.output.is_file(),
      f"{job_r.status if job_r else 'no job'} | {job_r.error if job_r else ''}")
extracted = job_r.output if job_r else None
check("产物为 <源名>-提取.pdf",
      extracted is not None and extracted.name == f"{PREFIX}_三页-提取.pdf",
      str(extracted))
if extracted and extracted.is_file():
    pages, text = pdf_text(extracted)
    check("只保留指定页（2 页）", pages == 2, str(pages))
    check("页码顺序按用户书写（先 3 后 1）",
          text.find("Page 3") >= 0 and text.find("Page 1") >= 0
          and text.find("Page 3") < text.find("Page 1"), repr(text[:60]))

job_d = run_convert([multi], Format("pdf-range", DOCUMENT), {"pages": "1，1、2"})
check("中文逗号/顿号与重复页只取一次",
      job_d is not None and job_d.status == "done"
      and job_d.output is not None and pdf_text(job_d.output)[0] == 2,
      f"{job_d.status if job_d else 'no job'} | "
      f"{pdf_text(job_d.output)[0] if job_d and job_d.output else '无产物'}")

before_fail = set(OUT.glob(f"{PREFIX}_三页-提取*"))
job_z = run_convert([multi], Format("pdf-range", DOCUMENT), {"pages": "0"})
check("页码 0 被拒绝", job_z is not None and job_z.status == "failed"
      and "不能小于 1" in (job_z.error or ""), str(job_z.error if job_z else ""))
job_o = run_convert([multi], Format("pdf-range", DOCUMENT), {"pages": "4"})
check("越界页码被拒绝并提示总页数",
      job_o is not None and job_o.status == "failed"
      and "超出范围" in (job_o.error or "") and "3 页" in (job_o.error or ""),
      str(job_o.error if job_o else ""))
job_rev = run_convert([multi], Format("pdf-range", DOCUMENT), {"pages": "2-1"})
check("倒序区间被拒绝", job_rev is not None and job_rev.status == "failed"
      and "写反" in (job_rev.error or ""), str(job_rev.error if job_rev else ""))
job_blank = run_convert([multi], Format("pdf-range", DOCUMENT), {})
check("未填页码被拒绝", job_blank is not None and job_blank.status == "failed"
      and "请填写" in (job_blank.error or ""), str(job_blank.error if job_blank else ""))
check("失败不残留提取文件",
      set(OUT.glob(f"{PREFIX}_三页-提取*")) == before_fail,
      str(sorted(p.name for p in set(OUT.glob(f"{PREFIX}_三页-提取*")) - before_fail)))

print("\n=== 12. PDF 提取内嵌图片 ===")
import io  # noqa: E402

from PIL import Image  # noqa: E402

img_targets = [t.ext for t in svc.targets_for(multi)]
check("PDF 目标含 pdf-images", "pdf-images" in img_targets, str(img_targets))

red_buf = io.BytesIO()
Image.new("RGB", (120, 80), (220, 40, 40)).save(red_buf, format="PNG")
blue_buf = io.BytesIO()
Image.new("RGB", (200, 100), (40, 80, 220)).save(blue_buf, format="JPEG")

pic_pdf = TMP / f"{PREFIX}_带图.pdf"
pd = fitz.open()
p1 = pd.new_page()
p1.insert_image(fitz.Rect(40, 40, 160, 120), stream=red_buf.getvalue())
xref = p1.get_images(full=True)[0][0]
p2 = pd.new_page()
p2.insert_image(fitz.Rect(40, 40, 240, 140), stream=blue_buf.getvalue())
p3 = pd.new_page()
p3.insert_image(fitz.Rect(40, 40, 160, 120), xref=xref)   # 复用同一图片对象
pd.save(str(pic_pdf))
pd.close()

job_i = run_convert([pic_pdf], Format("pdf-images", DOCUMENT))
pics_dir = job_i.output if job_i and job_i.status == "done" else None
check("图片提取任务完成", pics_dir is not None and pics_dir.is_dir(),
      f"{job_i.status if job_i else 'no job'} | {job_i.error if job_i else ''}")
check("输出为 -图片 目录",
      pics_dir is not None and pics_dir.name == f"{PREFIX}_带图-图片", str(pics_dir))
if pics_dir and pics_dir.is_dir():
    files = sorted(pics_dir.glob("*"))
    check("同一 xref 只导出一份（共 2 张）", len(files) == 2,
          str([p.name for p in files]))
    sizes = set()
    for f in files:
        with Image.open(f) as im:
            sizes.add(im.size)
    check("导出图片可读且尺寸保留", sizes == {(120, 80), (200, 100)}, str(sizes))
    check("文件名带页号", all(p.name.startswith("p") for p in files),
          str([p.name for p in files]))

before_fail_img = set(OUT.glob(f"{PREFIX}_三页-图片*"))
job_i2 = run_convert([multi], Format("pdf-images", DOCUMENT))
check("纯文字 PDF 给出可读拒绝",
      job_i2 is not None and job_i2.status == "failed"
      and "没有可提取" in (job_i2.error or ""),
      str(job_i2.error if job_i2 else ""))
check("失败不残留空图片目录",
      set(OUT.glob(f"{PREFIX}_三页-图片*")) == before_fail_img,
      str(sorted(p.name for p in set(OUT.glob(f"{PREFIX}_三页-图片*")) - before_fail_img)))

print("\n=== 13. PDF 页面旋转 ===")
rot_targets = [t.ext for t in svc.targets_for(multi)]
check("PDF 目标含 pdf-rotate", "pdf-rotate" in rot_targets, str(rot_targets))

job_rot = run_convert([multi], Format("pdf-rotate", DOCUMENT), {"rotate": "90"})
rot_out = job_rot.output if job_rot and job_rot.status == "done" else None
check("顺时针旋转 90° 完成",
      rot_out is not None and rot_out.is_file(),
      f"{job_rot.status if job_rot else 'no job'} | {job_rot.error if job_rot else ''}")
check("产物为 <源名>-旋转.pdf",
      rot_out is not None and rot_out.name == f"{PREFIX}_三页-旋转.pdf", str(rot_out))
if rot_out and rot_out.is_file():
    d = fitz.open(str(rot_out))
    rotations = [p.rotation for p in d]
    text = "".join(p.get_text() for p in d)
    d.close()
    check("所有页面 rotation 均为 90°", rotations == [90, 90, 90], str(rotations))
    check("旋转后文字仍保留", "Page 1" in text and "Page 3" in text, repr(text[:40]))

    job_rot2 = run_convert([rot_out], Format("pdf-rotate", DOCUMENT), {"rotate": "90"})
    rot_out2 = job_rot2.output if job_rot2 and job_rot2.status == "done" else None
    if rot_out2 and rot_out2.is_file():
        d = fitz.open(str(rot_out2))
        rotations2 = [p.rotation for p in d]
        d.close()
        check("原有旋转基础上累加（90 + 90 = 180）",
              rotations2 == [180, 180, 180], str(rotations2))
    else:
        check("原有旋转基础上累加（90 + 90 = 180）", False,
              str(job_rot2.error if job_rot2 else "no job"))

job_rot_bad = run_convert([multi], Format("pdf-rotate", DOCUMENT), {"rotate": "45"})
check("非法角度被拒绝", job_rot_bad is not None and job_rot_bad.status == "failed"
      and "90、180 或 270" in (job_rot_bad.error or "")
      and job_rot_bad.error_code == "param.rotate_choices",
      f"{job_rot_bad.error if job_rot_bad else ''} / "
      f"{job_rot_bad.error_code if job_rot_bad else ''}")
job_rot_none = run_convert([multi], Format("pdf-rotate", DOCUMENT), {})
check("未选角度被拒绝", job_rot_none is not None and job_rot_none.status == "failed"
      and "90、180 或 270" in (job_rot_none.error or "")
      and job_rot_none.error_code == "param.rotate_choices",
      f"{job_rot_none.error if job_rot_none else ''} / "
      f"{job_rot_none.error_code if job_rot_none else ''}")

print("\n=== 14. 临时目录与跨进程锁文件 ===")
lo_after = set(TMP_ROOT.glob("omniform_lo_*"))
check("LibreOffice 临时工作目录已清理（无新增残留）",
      lo_after == lo_before, str(sorted(p.name for p in lo_after - lo_before)))
lock_file = ROOT / ".runtime" / "soffice.lock"
check("跨进程互斥锁文件位于工程 .runtime 内",
      lock_file.is_file() and lock_file.resolve().is_relative_to(ROOT.resolve()),
      str(lock_file))
check("工程内无 LibreOffice 系统用户目录污染痕迹（配置落 .runtime）",
      (ROOT / ".runtime" / "lo_profile").is_dir())

print("\n=== 15. 多跳路由：PDF → docx → Markdown ===")
route_docx = TMP / f"{PREFIX}_路由源.docx"
make_docx(route_docx, "万象路由标题", "这是 PDF 经 docx 中转再转 Markdown 的正文。")
job_route_pdf = run_convert([route_docx], Format("pdf", DOCUMENT))
route_pdf = job_route_pdf.output if job_route_pdf and job_route_pdf.status == "done" else None
check("路由源 PDF 生成成功", route_pdf is not None and route_pdf.is_file(),
      f"{job_route_pdf.status if job_route_pdf else 'no job'} | "
      f"{job_route_pdf.error if job_route_pdf else ''}")

route_targets = [t.ext for t in svc.targets_for(route_pdf)] if route_pdf else []
check("PDF 目标含中转得到的 md", "md" in route_targets, str(route_targets))
check("中转目标不污染直连列表（pdf 源不含 docx 自身）",
      "pdf" not in route_targets, str(route_targets))

job_route_md = run_convert([route_pdf], Format("md", DOCUMENT)) if route_pdf else None
route_md = job_route_md.output if job_route_md and job_route_md.status == "done" else None
check("PDF → Markdown 两跳完成",
      route_md is not None and route_md.suffix == ".md",
      f"{job_route_md.status if job_route_md else 'no job'} | "
      f"{job_route_md.error if job_route_md else ''}")
check("多跳产物落在输出目录 且为同名 md",
      route_md is not None and route_md.parent == OUT
      and route_md.stem.startswith(f"{PREFIX}_路由源"), str(route_md))
if route_md and route_md.is_file():
    route_text = route_md.read_text(encoding="utf-8")
    check("多跳 Markdown 保留中文正文",
          "PDF 经 docx 中转" in route_text, repr(route_text[:160]))
check("多跳临时目录已清理",
      not list((OUT / ".route-tmp").glob("route-*")),
      str(list((OUT / ".route-tmp").glob("route-*"))))

print("\n=== 16. PDF 书签回填 Word 标题样式 ===")
head_docx = TMP / f"{PREFIX}_标题源.docx"
head = Document()
head.add_heading("一级标题：声纹鉴定", level=1)
head.add_paragraph("这是标题样式回填的第一段正文。")
head.add_heading("二级标题：频谱特征", level=2)
head.add_paragraph("这是第二段正文。")
head.add_heading("三级标题：结论", level=3)
head.add_paragraph("这是第三段正文。")
head.save(head_docx)

job_head_pdf = run_convert([head_docx], Format("pdf", DOCUMENT))
head_pdf = job_head_pdf.output if job_head_pdf and job_head_pdf.status == "done" else None
check("标题测试 PDF 生成成功", head_pdf is not None and head_pdf.is_file(),
      f"{job_head_pdf.status if job_head_pdf else 'no job'} | "
      f"{job_head_pdf.error if job_head_pdf else ''}")

job_head_docx = run_convert([head_pdf], Format("docx", DOCUMENT)) if head_pdf else None
head_docx_out = job_head_docx.output if job_head_docx and job_head_docx.status == "done" else None
check("PDF → docx 完成", head_docx_out is not None,
      f"{job_head_docx.status if job_head_docx else 'no job'} | "
      f"{job_head_docx.error if job_head_docx else ''}")
if head_docx_out and head_docx_out.is_file():
    styled = Document(str(head_docx_out))
    style_map = {p.text.strip(): p.style.name for p in styled.paragraphs if p.text.strip()}
    check("一级标题回填为 Heading 1",
          style_map.get("一级标题：声纹鉴定") == "Heading 1", str(style_map))
    check("二级标题回填为 Heading 2",
          style_map.get("二级标题：频谱特征") == "Heading 2", str(style_map))
    check("三级标题回填为 Heading 3",
          style_map.get("三级标题：结论") == "Heading 3", str(style_map))

job_head_md = run_convert([head_pdf], Format("md", DOCUMENT)) if head_pdf else None
head_md = job_head_md.output if job_head_md and job_head_md.status == "done" else None
check("PDF → Markdown 两跳完成",
      head_md is not None and head_md.suffix == ".md",
      f"{job_head_md.status if job_head_md else 'no job'} | "
      f"{job_head_md.error if job_head_md else ''}")
if head_md and head_md.is_file():
    text = head_md.read_text(encoding="utf-8")
    check("Markdown 恢复三级标题标记",
          "# 一级标题：声纹鉴定" in text
          and "## 二级标题：频谱特征" in text
          and "### 三级标题：结论" in text, repr(text[:240]))
    check("标题内不再残留 ** 加粗标记",
          "**" not in "\n".join(
              line for line in text.splitlines() if line.startswith("#")),
          repr(text[:240]))

print("\n=== 17. PDF 无损压缩 ===")
raw_pdf = TMP / f"{PREFIX}_未压缩.pdf"
raw = fitz.open()
for page_no in range(3):
    page = raw.new_page()
    lines = [f"Page {page_no + 1} line {line} - 万象压缩测试文本" for line in range(120)]
    page.insert_text((40, 50), "\n".join(lines), fontsize=9)
raw.save(str(raw_pdf), garbage=0, deflate=False)
raw.close()

compress_targets = [t.ext for t in svc.targets_for(raw_pdf)]
check("PDF 目标含 pdf-compress", "pdf-compress" in compress_targets, str(compress_targets))
job_c = run_convert([raw_pdf], Format("pdf-compress", DOCUMENT))
compressed = job_c.output if job_c and job_c.status == "done" else None
check("PDF 压缩完成", compressed is not None and compressed.is_file(),
      f"{job_c.status if job_c else 'no job'} | {job_c.error if job_c else ''}")
check("压缩产物命名为 -压缩.pdf",
      compressed is not None and compressed.name == f"{PREFIX}_未压缩-压缩.pdf",
      str(compressed))
if compressed and compressed.is_file():
    check("压缩后体积变小",
          compressed.stat().st_size < raw_pdf.stat().st_size,
          f"{raw_pdf.stat().st_size} -> {compressed.stat().st_size}")
    pages, text = pdf_text(compressed)
    check("压缩后页数与文字保留", pages == 3 and "Page 3" in text, f"{pages} | {text[:80]}")

print("\n=== 18. 目标不可达的中文原因 ===")
if pdf_out and pdf_out.is_file():
    no_path = run_convert([pdf_out], Format("ico", "image"))
    check("无路径时说明缺少可串联转换器",
          no_path is not None and no_path.status == "failed"
          and "没有可用转换路径" in (no_path.error or "")
          and "已检查最多 3 跳" in (no_path.error or ""),
          str(no_path.error if no_path else ""))

    old_max = svc.planner.max_hops
    try:
        svc.planner.max_hops = 1
        too_far = run_convert([pdf_out], Format("md", DOCUMENT))
        check("超过跳数上限时给出实际跳数与路径",
              too_far is not None and too_far.status == "failed"
              and "至少需要 2 跳" in (too_far.error or "")
              and "pdf → docx → md" in (too_far.error or "")
              and "超过当前最多 1 跳" in (too_far.error or ""),
              str(too_far.error if too_far else ""))
    finally:
        svc.planner.max_hops = old_max

    same = run_convert([pdf_out], Format("pdf", DOCUMENT))
    check("同格式目标说明无需转换",
          same is not None and same.status == "failed"
          and "无需转换" in (same.error or ""),
          str(same.error if same else ""))

pseudo = run_convert([docx_path], Format("pdf-pages", DOCUMENT))
check("伪目标说明需要特定源格式或额外参数",
      pseudo is not None and pseudo.status == "failed"
      and "每页转 PNG" in (pseudo.error or "")
      and "额外参数" in (pseudo.error or ""),
      str(pseudo.error if pseudo else ""))

# 只清理本测试创建的产物
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
sys.exit(1 if failed else 0)
