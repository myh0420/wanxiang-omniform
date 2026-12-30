"""数据表格扩展格式验收：XLS（BIFF）与 ODS 读取。

覆盖：
- XLS 的 OLE 魔数识别、改扩展名仍能认、目标过滤；
- XLS 读取类型（数字/布尔/日期）、指定工作表、坏文件错误；
- ODS 的 ZIP 内部 mimetype 识别、content.xml 直接解析、指定工作表；
- ODS 的重复行列、text:s / tab / line-break 内联文本、尾部空列裁剪；
- 输出 xlsx 可被 openpyxl 重新打开。
"""
from __future__ import annotations

import json
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Format, Formats  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_data_formats"

FIX = ROOT / "tests" / "fixtures" / "data"
PREFIX = "datafmt_test"
TMP.mkdir(parents=True, exist_ok=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)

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
detector = HeaderDetector()


def run_convert(source: Path, target: Format, preset: dict | None = None):
    jid = svc.convert([source], target, preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def targets(path: Path) -> set[str]:
    return {t.ext for t in svc.targets_for(path) if t.category == "data"}


def copy_fixture(name: str, new_name: str) -> Path:
    dst = TMP / f"{PREFIX}_{new_name}"
    shutil.copyfile(FIX / name, dst)
    return dst


print("\n=== 1. 探测器：XLS / ODS 识别与目标过滤 ===")
xls = copy_fixture("sample.xls", "sample.xls")
xls_renamed = copy_fixture("sample.xls", "sample.bin")
fmt = detector.detect(xls)
check("xls 识别为 xls/data", fmt.ext == "xls" and fmt.category == "data", str(fmt))
check("改名为 .bin 后仍按 OLE 目录识别为 xls",
      detector.detect(xls_renamed).ext == "xls", str(detector.detect(xls_renamed)))
check("xls 目标含 xlsx/csv/json/md",
      {"xlsx", "csv", "json", "md"} <= targets(xls), str(targets(xls)))

ods = copy_fixture("sample.ods", "sample.ods")
ods_renamed = copy_fixture("sample.ods", "sample.dat")
fmt = detector.detect(ods)
check("ods 识别为 ods/data", fmt.ext == "ods" and fmt.category == "data", str(fmt))
check("改名后仍按 ZIP mimetype 识别为 ods",
      detector.detect(ods_renamed).ext == "ods", str(detector.detect(ods_renamed)))
check("ods 目标含 xlsx/csv/json/md",
      {"xlsx", "csv", "json", "md"} <= targets(ods), str(targets(ods)))

print("\n=== 2. XLS → JSON：类型、日期、工作表 ===")
job = run_convert(xls, Formats.JSON)
out = job.output if job else None
check("xls→json 完成", job is not None and job.status == "done", job.error if job else "")
if out and out.exists():
    data = json.loads(out.read_text(encoding="utf-8"))
    row = data[0]
    check("中文表头与文本正确", row.get("名称") == "笔", str(row))
    check("数字为 JSON number", row.get("数量") == 12
          and isinstance(row.get("数量"), int), repr(row.get("数量")))
    check("布尔值正确", row.get("启用") is True, repr(row.get("启用")))
    check("日期还原为 ISO 日期", row.get("日期") == "2026-01-02", repr(row.get("日期")))

job = run_convert(xls, Formats.JSON, preset={"sheet": "明细"})
out = job.output if job else None
check("可指定 xls 工作表", job is not None and job.status == "done", job.error if job else "")
if out and out.exists():
    data = json.loads(out.read_text(encoding="utf-8"))
    check("读取「明细」表", data == [{"项目": "打印纸", "金额": 39.5}], str(data))

job = run_convert(xls, Formats.JSON, preset={"sheet": "不存在"})
check("xls 指定不存在工作表给出可读错误",
      job is not None and job.status == "failed"
      and "工作表" in (job.error or ""), str(job.error if job else ""))

print("\n=== 3. XLS → XLSX：产物可重新打开 ===")
job = run_convert(xls, Formats.XLSX)
out = job.output if job else None
check("xls→xlsx 完成", job is not None and job.status == "done", job.error if job else "")
if out and out.exists():
    from openpyxl import load_workbook
    wb = load_workbook(out)
    ws = wb.active
    check("xlsx 表头正确",
          [ws.cell(1, c).value for c in range(1, 5)]
          == ["名称", "数量", "启用", "日期"],
          str([ws.cell(1, c).value for c in range(1, 5)]))
    check("xlsx 数据正确", ws.cell(2, 1).value == "笔"
          and ws.cell(2, 2).value == 12)
    wb.close()

print("\n=== 4. ODS → JSON / CSV：内容与尾部空列 ===")
job = run_convert(ods, Formats.JSON)
out = job.output if job else None
check("ods→json 完成", job is not None and job.status == "done", job.error if job else "")
if out and out.exists():
    data = json.loads(out.read_text(encoding="utf-8"))
    check("ODS 中文与类型正确",
          data == [{"名称": "笔", "数量": 12, "启用": True, "日期": "2026-01-02"}],
          str(data))
    check("没有把 16380 个重复空列写成「列5」等垃圾列",
          all(not str(k).startswith("列") for k in data[0]), str(data[0]))

job = run_convert(ods, Formats.CSV)
out = job.output if job else None
check("ods→csv 完成", job is not None and job.status == "done", job.error if job else "")
if out and out.exists():
    lines = out.read_text(encoding="utf-8-sig").splitlines()
    check("CSV 只有 4 列且中文正确",
          lines[0] == "名称,数量,启用,日期" and lines[1] == "笔,12,true,2026-01-02",
          str(lines))

job = run_convert(ods, Formats.JSON, preset={"sheet": "明细"})
out = job.output if job else None
check("可指定 ODS 工作表", job is not None and job.status == "done", job.error if job else "")
if out and out.exists():
    data = json.loads(out.read_text(encoding="utf-8"))
    check("读取 ODS「明细」表", data == [{"项目": "打印纸", "金额": 39.5}], str(data))

print("\n=== 5. ODS 内联文本：多空格 / Tab / 换行 / 重复行 ===")
special = TMP / f"{PREFIX}_special.ods"
content = """<?xml version="1.0" encoding="UTF-8"?>
<office:document-content
 xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">
 <office:body><office:spreadsheet>
  <table:table table:name="特殊">
   <table:table-row>
    <table:table-cell office:value-type="string"><text:p>名称</text:p></table:table-cell>
    <table:table-cell office:value-type="string"><text:p>说明</text:p></table:table-cell>
   </table:table-row>
   <table:table-row table:number-rows-repeated="2">
    <table:table-cell office:value-type="string"><text:p>甲</text:p></table:table-cell>
    <table:table-cell office:value-type="string"><text:p>前<text:s text:c="2"/>后<text:tab/>右<text:line-break/>下</text:p></table:table-cell>
   </table:table-row>
  </table:table>
 </office:spreadsheet></office:body>
</office:document-content>
"""
with zipfile.ZipFile(special, "w") as zf:
    zf.writestr("mimetype",
                "application/vnd.oasis.opendocument.spreadsheet",
                compress_type=zipfile.ZIP_STORED)
    zf.writestr("content.xml", content.encode("utf-8"))
job = run_convert(special, Formats.JSON)
out = job.output if job else None
check("特殊 ODS→json 完成", job is not None and job.status == "done", job.error if job else "")
if out and out.exists():
    data = json.loads(out.read_text(encoding="utf-8"))
    check("重复行展开为两行", len(data) == 2, str(data))
    check("text:s 变两个空格、tab 与换行保留",
          data[0]["说明"] == "前  后\t右\n下", repr(data[0].get("说明")))

print("\n=== 6. 失败路径：坏 XLS / 坏 ODS ===")
bad_xls = TMP / f"{PREFIX}_bad.xls"
bad_xls.write_bytes(b"not an excel file")
job = run_convert(bad_xls, Formats.JSON)
check("坏 xls 失败且提示可读",
      job is not None and job.status == "failed"
      and "无法读取 .xls" in (job.error or ""), str(job.error if job else ""))

bad_ods = TMP / f"{PREFIX}_bad.ods"
with zipfile.ZipFile(bad_ods, "w") as zf:
    zf.writestr("mimetype",
                "application/vnd.oasis.opendocument.spreadsheet",
                compress_type=zipfile.ZIP_STORED)
    zf.writestr("content.xml", b"<not-xml")
job = run_convert(bad_ods, Formats.JSON)
check("坏 ods 失败且提示可读",
      job is not None and job.status == "failed"
      and ("ODS" in (job.error or "") or "ods" in (job.error or "")),
      str(job.error if job else ""))

# 只清理本测试创建的文件
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
sys.exit(1 if failed else 0)
