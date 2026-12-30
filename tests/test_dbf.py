"""DBF（dBASE / FoxPro）输入验收：魔数、目标列表、字段类型、删除记录与坏文件。

测试样本用标准 DBF III 头手工生成，不依赖外部数据文件。
"""
from __future__ import annotations

import json
import shutil
import struct
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import DATA, Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_dbf"

PREFIX = "dbf_test"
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


def field(name: str, ftype: str, length: int, decimals: int = 0) -> bytes:
    raw = name.encode("ascii")[:11].ljust(11, b"\x00")
    return raw + ftype.encode("ascii") + b"\x00" * 4 + bytes([length, decimals]) + b"\x00" * 14


FIELDS = [
    ("NAME", "C", 8, 0),
    ("AGE", "N", 3, 0),
    ("VIP", "L", 1, 0),
    ("BORN", "D", 8, 0),
    ("SEQ", "I", 4, 0),
    ("SCORE", "B", 8, 0),
    ("PAY", "Y", 8, 4),
    ("HIRED", "T", 8, 0),
]
RECORD_LEN = 1 + sum(x[2] for x in FIELDS)
HEADER_LEN = 32 + len(FIELDS) * 32 + 1
JULIAN = date(2026, 12, 19).toordinal() + 1721425
HIRED = struct.pack("<II", JULIAN, (9 * 3600 + 30 * 60) * 1000)


def record(name: str, age: str, vip: str, born: str, deleted: bool = False) -> bytes:
    raw = name.encode("gbk").ljust(8, b" ")
    raw += age.encode("ascii").rjust(3, b" ")
    raw += vip.encode("ascii")
    raw += born.encode("ascii")
    raw += struct.pack("<i", 7)
    raw += struct.pack("<d", 1.5)
    raw += struct.pack("<q", 12345)
    raw += HIRED
    return (b"*" if deleted else b" ") + raw


def make_dbf(path: Path) -> None:
    head = bytearray(32)
    head[0] = 0x03
    head[1:4] = bytes([126, 12, 19])     # 2026-12-19（自 1900 年起的偏移）
    head[4:8] = struct.pack("<I", 3)
    head[8:10] = struct.pack("<H", HEADER_LEN)
    head[10:12] = struct.pack("<H", RECORD_LEN)
    head[29] = 0x7A                       # LDID: cp936
    body = b"".join(field(*f) for f in FIELDS) + b"\x0D"
    rows = (
        record("张三", "28", "T", "19960102")
        + record("李四", "35", "F", "19881231")
        + record("已删除", "99", "T", "20000101", deleted=True)
    )
    path.write_bytes(bytes(head) + body + rows)


svc = build_service()
src = TMP / f"{PREFIX}.dbf"
make_dbf(src)
renamed = TMP / f"{PREFIX}-renamed.bin"
make_dbf(renamed)

print("=== 1. 探测与目标列表 ===")
fmt = svc.detector.detect(src)
check("DBF 被识别为数据表", fmt.category == DATA and fmt.ext == "dbf", str(fmt))
fmt2 = svc.detector.detect(renamed)
check("改扩展名仍按表头识别", fmt2.category == DATA and fmt2.ext == "dbf", str(fmt2))
targets = {f.ext for f in svc.targets_for_format(Format("dbf", DATA))}
check("目标含 CSV/XLSX/JSON/Markdown",
      {"csv", "xlsx", "json", "md"}.issubset(targets), str(sorted(targets)))
check("不把 DBF 当输出目标", "dbf" not in targets)

print("\n=== 2. CSV 输出：字段类型与删除记录 ===")


def convert(target: str):
    jid = svc.convert([src], Format(target, DATA), preset={})
    svc.wait_all()
    return svc.status(jid)


job = convert("csv")
check("DBF → CSV 完成", job is not None and job.status == "done",
      str(getattr(job, "error", "")))
csv_path = job.output if job and job.status == "done" else None
check("CSV 产物存在", csv_path is not None and csv_path.is_file(), str(csv_path))
if csv_path and csv_path.is_file():
    text = csv_path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    check("CSV 表头正确",
          lines[0] == "NAME,AGE,VIP,BORN,SEQ,SCORE,PAY,HIRED",
          lines[0] if lines else "")
    check("CSV 只保留两条有效记录", len(lines) == 3, f"{len(lines)} 行")
    check("中文按 cp936 正确解码", "张三" in text and "李四" in text, text[:80])
    check("删除标记记录被跳过", "已删除" not in text, text[:80])
    check("逻辑字段转 true/false", ",true," in text.lower() or ",false," in text.lower(), text[:80])

print("\n=== 3. JSON 输出：类型保持 ===")
job = convert("json")
check("DBF → JSON 完成", job is not None and job.status == "done",
      str(getattr(job, "error", "")))
json_path = job.output if job and job.status == "done" else None
if json_path and json_path.is_file():
    data = json.loads(json_path.read_text(encoding="utf-8"))
    check("JSON 为两条对象", isinstance(data, list) and len(data) == 2, str(data)[:100])
    if isinstance(data, list) and data:
        first = data[0]
        check("数字字段为整数", first.get("AGE") == 28 and isinstance(first.get("AGE"), int), str(first))
        check("逻辑字段为布尔", first.get("VIP") is True, str(first))
        check("日期字段为 ISO 文本", first.get("BORN") == "1996-01-02", str(first))
        check("I/B/Y/T 类型正确",
              first.get("SEQ") == 7 and first.get("SCORE") == 1.5
              and abs(first.get("PAY", 0) - 1.2345) < 1e-9
              and str(first.get("HIRED", "")).startswith("2026-12-19T09:30:00"),
              str(first))
else:
    check("JSON 产物存在", False, str(json_path))

print("\n=== 4. XLSX 与坏文件 ===")
job = convert("xlsx")
check("DBF → XLSX 完成", job is not None and job.status == "done",
      str(getattr(job, "error", "")))
xlsx_path = job.output if job and job.status == "done" else None
if xlsx_path and xlsx_path.is_file():
    from openpyxl import load_workbook
    wb = load_workbook(xlsx_path, read_only=True, data_only=True)
    try:
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    check("XLSX 表头正确",
          rows and list(rows[0]) == ["NAME", "AGE", "VIP", "BORN",
                                     "SEQ", "SCORE", "PAY", "HIRED"],
          str(rows[:1]))
    check("XLSX 有两条数据", len(rows) == 3, str(len(rows)))
else:
    check("XLSX 产物存在", False, str(xlsx_path))

bad = TMP / f"{PREFIX}-bad.dbf"
bad.write_bytes(b"\x03" + b"\x00" * 20)
job = convert("csv")
# 用坏文件单独跑一次
jid = svc.convert([bad], Format("csv", DATA), preset={})
svc.wait_all()
bad_job = svc.status(jid)
check("损坏 DBF 失败且原因可读",
      bad_job is not None and bad_job.status == "failed"
      and ("DBF" in (bad_job.error or "") or "表头" in (bad_job.error or "")),
      str(getattr(bad_job, "error", "")))

print(f"\n结果：{passed} 通过，{failed} 失败")
shutil.rmtree(TMP, ignore_errors=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
sys.exit(0 if failed == 0 else 1)
