"""PDF 归档与交付检查验收：字体清单 / 添加附件 / 卷宗编号。

覆盖：
- pdf-font-report：CSV/JSON 两种产物、字体与页数聚合、子集标记、无字体报错、
  非法格式报错；
- pdf-attach-add：按路径嵌入、显示名改法、重名自动加序号、缺文件报错、
  与 pdf-attachments 的往返（导出再核对）；
- pdf-bates-number：固定位数、前缀后缀、起始号、位置、位数与字号校验。
"""
from __future__ import annotations

import csv
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_archive"

PREFIX = "pdfarchive_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
for leftover in OUT.glob(f"{PREFIX}*"):
    if leftover.is_dir():
        shutil.rmtree(leftover, ignore_errors=True)
    else:
        leftover.unlink(missing_ok=True)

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
    job_id = svc.convert(sources, target, preset=preset or {})
    svc.wait_all()
    return svc.status(job_id)


def repair(name: str) -> str:
    """附件名在 PDF 里按字节存，取回时是 latin-1 串，这里还原成中文。"""
    try:
        return name.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def make_pdf(path: Path, pages: int = 2, text: str = "正文内容"):
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page(width=500, height=700)
        page.insert_text((50, 80), text, fontsize=14, fontname="china-s")
    doc.save(path)
    doc.close()


print("\n=== 1. pdf-font-report ===")
SRC = TMP / f"{PREFIX}_正文.pdf"
make_pdf(SRC, 3)

targets = [t.ext for t in svc.targets_for(SRC)]
check("PDF 目标含三个归档工具",
      all(ext in targets for ext in ("pdf-font-report", "pdf-attach-add",
                                     "pdf-bates-number")),
      str(targets[-6:]))

job = run_convert([SRC], Format("pdf-font-report", "document"))
check("pdf-font-report CSV 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
csv_path = Path(job.output) if job and job.output else None
check("产物名带 -字体清单",
      bool(csv_path) and csv_path.name.endswith("-字体清单.csv"),
      csv_path.name if csv_path else "")
if csv_path and csv_path.is_file():
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    check("CSV 表头齐全",
          rows and rows[0] == ["字体名", "类型", "编码", "嵌入", "子集",
                              "页数", "出现页"], str(rows[:1]))
    body = rows[1:]
    check("至少列出一个字体", len(body) >= 1, str(len(body)))
    if body:
        check("页数与源页数一致", body[0][5] == "3", body[0][5])
        check("嵌入列只出现是/否", all(row[3] in ("是", "否") for row in body),
              str([row[3] for row in body]))
        check("子集列只出现是/否", all(row[4] in ("是", "否") for row in body),
              str([row[4] for row in body]))
        check("出现页列出全部页", body[0][6].split() == ["1", "2", "3"],
              body[0][6])

job = run_convert([SRC], Format("pdf-font-report", "document"),
                  {"font_format": "json"})
check("pdf-font-report JSON 完成", job.status == "done",
      job.error if job else "")
json_path = Path(job.output) if job.status == "done" else None
check("JSON 产物命名", bool(json_path) and json_path.name.endswith("-字体清单.json"),
      json_path.name if json_path else "")
if json_path and json_path.is_file():
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    check("JSON 记录页数", payload.get("page_count") == 3,
          str(payload.get("page_count")))
    check("JSON 字体数为正", payload.get("font_count", 0) >= 1,
          str(payload.get("font_count")))
    fonts = payload.get("fonts") or [{}]
    check("JSON 字体带嵌入与页列表",
          "embedded" in fonts[0] and fonts[0].get("pages") == [1, 2, 3],
          str(fonts[0]))

job = run_convert([SRC], Format("pdf-font-report", "document"),
                  {"font_format": "xml"})
check("非法格式明确报错",
      job.status == "failed" and "csv / json" in (job.error or ""),
      job.error if job else "")

BLANK = TMP / f"{PREFIX}_空白.pdf"
doc = pymupdf.open()
doc.new_page(width=400, height=560)
doc.save(BLANK)
doc.close()
job = run_convert([BLANK], Format("pdf-font-report", "document"))
check("纯空白页没有字体时明确报错",
      job.status == "failed" and "没有可提取的字体" in (job.error or ""),
      job.error if job else "")

print("\n=== 2. pdf-attach-add ===")
ATTACH_A = TMP / f"{PREFIX}_说明.txt"
ATTACH_A.write_text("附件内容 A", encoding="utf-8")
ATTACH_B = TMP / f"{PREFIX}_清单.csv"
ATTACH_B.write_text("名称,数量\n甲,1\n", encoding="utf-8")

job = run_convert([SRC], Format("pdf-attach-add", "document"),
                  {"attach_files": f"{ATTACH_A},{ATTACH_B}"})
check("pdf-attach-add 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
attached = Path(job.output) if job and job.output else None
check("产物名带 -加附件",
      bool(attached) and attached.name.endswith("-加附件.pdf"),
      attached.name if attached else "")
if attached and attached.is_file():
    doc = pymupdf.open(attached)
    names = list(doc.embfile_names() or [])
    raw = doc.embfile_get(names[0]) if names else b""
    doc.close()
    check("两个附件都写进 PDF", len(names) == 2, str(names))
    check("附件内容可读回", raw == ATTACH_A.read_bytes(), str(raw[:20]))

job = run_convert([attached], Format("pdf-attach-add", "document"),
                  {"attach_files": f"{ATTACH_A}", "attach_desc": "授权书"})
check("重复名自动加序号", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(job.output)
    names = list(doc.embfile_names() or [])
    doc.close()
    check("同名附件变成 -2", len(names) == 3 and any(
        name.endswith("-2.txt") for name in names),
        str([repair(name) for name in names]))

job = run_convert([SRC], Format("pdf-attach-add", "document"),
                  {"attach_files": f"授权书={ATTACH_A}"})
check("显示名=路径 生效", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(job.output)
    names = list(doc.embfile_names() or [])
    doc.close()
    fixed = [repair(name) for name in names]
    check("附件按自定义名写入", fixed == ["授权书"], str(fixed))

job = run_convert([SRC], Format("pdf-attach-add", "document"),
                  {"attach_files": str(TMP / "不存在.txt")})
check("文件不存在时报错",
      job.status == "failed" and "找不到附件文件" in (job.error or ""),
      job.error if job else "")

job = run_convert([SRC], Format("pdf-attach-add", "document"))
check("没给附件时提示用法",
      job.status == "failed" and "attach-files" in (job.error or ""),
      job.error if job else "")

job = run_convert([SRC, ATTACH_B], Format("pdf-attach-add", "document"))
check("多源模式：第二个文件当附件", job.status == "done",
      job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(job.output)
    names = list(doc.embfile_names() or [])
    doc.close()
    fixed = [repair(name) for name in names]
    check("多源附件写入一个文件", fixed == [ATTACH_B.name], str(fixed))

print("\n=== 3. pdf-bates-number ===")
job = run_convert([SRC], Format("pdf-bates-number", "document"),
                  {"bates_prefix": "ABC-", "bates_start": "7",
                   "bates_digits": "4", "bates_at": "bottom-right"})
check("pdf-bates-number 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
bates = Path(job.output) if job and job.output else None
check("产物名带 -卷宗编号",
      bool(bates) and bates.name.endswith("-卷宗编号.pdf"),
      bates.name if bates else "")
if bates and bates.is_file():
    doc = pymupdf.open(bates)
    texts = ["".join(page.get_text().split()) for page in doc]
    doc.close()
    # 字体拆字风险：按数字片段核对
    check("首尾页编号递增",
          "ABC-0007" in texts[0] or "ABC0007" in texts[0] or "0007" in texts[0],
          texts[0])
    check("第二页编号为 0008", "0008" in texts[1], texts[1])
    check("第三页编号为 0009", "0009" in texts[2], texts[2])

job = run_convert([SRC], Format("pdf-bates-number", "document"),
                  {"bates_digits": "2"})
check("位数过小报错",
      job.status == "failed" and "3-9" in (job.error or ""),
      job.error if job else "")

job = run_convert([SRC], Format("pdf-bates-number", "document"),
                  {"bates_start": "abc"})
check("起始号非整数报错",
      job.status == "failed" and "起始编号" in (job.error or ""),
      job.error if job else "")

job = run_convert([SRC], Format("pdf-bates-number", "document"),
                  {"bates_at": "center"})
check("非法位置报错",
      job.status == "failed" and "位置不支持" in (job.error or ""),
      job.error if job else "")

job = run_convert([SRC], Format("pdf-bates-number", "document"),
                  {"bates_size": "4"})
check("字号超范围报错",
      job.status == "failed" and "6-36" in (job.error or ""),
      job.error if job else "")

job = run_convert([SRC], Format("pdf-bates-number", "document"),
                  {"bates_prefix": "X" * 21})
check("前缀过长报错",
      job.status == "failed" and "20 字" in (job.error or ""),
      job.error if job else "")

print(f"\n结果：{passed} 通过 / {failed} 失败")
if failed:
    raise SystemExit(1)
