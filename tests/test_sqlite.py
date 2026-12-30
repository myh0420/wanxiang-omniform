"""SQLite 只读输入验收：魔数、目标、单表/多表、字段类型、BLOB、坏文件。"""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import DATA, Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_sqlite"

PREFIX = "sqlite_test"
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


def make_db(path: Path, tables: dict[str, list[tuple]]) -> None:
    con = sqlite3.connect(path)
    try:
        for name, rows in tables.items():
            quoted = '"' + name.replace('"', '""') + '"'
            con.execute(f"CREATE TABLE {quoted} "
                        "(id INTEGER, name TEXT, score REAL, "
                        "active INTEGER, note TEXT, payload BLOB)")
            con.executemany(
                f"INSERT INTO {quoted} VALUES (?, ?, ?, ?, ?, ?)", rows
            )
        con.commit()
    finally:
        con.close()


svc = build_service()
one = TMP / f"{PREFIX}.sqlite"
make_db(one, {
    "people": [
        (1, "张三", 90.5, 1, None, b"\x00\x01"),
        (2, "李四", 80.0, 0, "备注", b""),
    ],
})
multi = TMP / f"{PREFIX}-multi.db"
make_db(multi, {
    "alpha": [(1, "甲", 1.0, 1, None, None)],
    "beta": [(2, "乙", 2.0, 0, None, None)],
})
renamed = TMP / f"{PREFIX}-renamed.bin"
shutil.copyfile(one, renamed)

print("=== 1. 探测与目标列表 ===")
fmt = svc.detector.detect(one)
check("SQLite 魔数识别为 data/sqlite",
      fmt.category == DATA and fmt.ext == "sqlite", str(fmt))
fmt_db = svc.detector.detect(multi)
check(".db 扩展名也归一到 sqlite",
      fmt_db.category == DATA and fmt_db.ext == "sqlite", str(fmt_db))
fmt_renamed = svc.detector.detect(renamed)
check("改扩展名仍按魔数识别",
      fmt_renamed.category == DATA and fmt_renamed.ext == "sqlite", str(fmt_renamed))
targets = {f.ext for f in svc.targets_for_format(Format("sqlite", DATA))}
check("目标含 CSV/XLSX/JSON/Markdown",
      {"csv", "xlsx", "json", "md"}.issubset(targets), str(sorted(targets)))
check("不把 SQLite 当输出目标", "sqlite" not in targets)


def convert(src: Path, target: str, sheet: str | None = None):
    preset = {"sheet": sheet} if sheet is not None else {}
    jid = svc.convert([src], Format(target, DATA), preset=preset)
    svc.wait_all()
    return svc.status(jid)


print("\n=== 2. 单表读取：CSV ===")
job = convert(one, "csv")
check("SQLite → CSV 完成", job is not None and job.status == "done",
      str(getattr(job, "error", "")))
csv_path = job.output if job and job.status == "done" else None
if csv_path and csv_path.is_file():
    text = csv_path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    check("表头取自 PRAGMA/查询列",
          lines[0] == "id,name,score,active,note,payload",
          lines[0] if lines else "")
    check("两条记录且中文正确", len(lines) == 3 and "张三" in text and "李四" in text,
          text[:100])
    check("BLOB 转为可读占位", "[BLOB 2 字节]" in text, text[:120])
else:
    check("CSV 产物存在", False, str(csv_path))

print("\n=== 3. JSON 类型与 NULL ===")
job = convert(one, "json")
json_path = job.output if job and job.status == "done" else None
check("SQLite → JSON 完成", job is not None and job.status == "done",
      str(getattr(job, "error", "")))
if json_path and json_path.is_file():
    data = json.loads(json_path.read_text(encoding="utf-8"))
    check("JSON 为两条对象", isinstance(data, list) and len(data) == 2, str(data)[:100])
    if isinstance(data, list) and data:
        first = data[0]
        check("整数/浮点/布尔整数保持类型",
              first.get("id") == 1 and isinstance(first.get("id"), int)
              and first.get("score") == 90.5
              and first.get("active") == 1,
              str(first))
        check("NULL 与 BLOB 占位正确",
              first.get("note") is None and first.get("payload") == "[BLOB 2 字节]",
              str(first))
else:
    check("JSON 产物存在", False, str(json_path))

print("\n=== 4. 多表：默认第一张与指定表 ===")
job = convert(multi, "json")
default_path = job.output if job and job.status == "done" else None
if default_path and default_path.is_file():
    data = json.loads(default_path.read_text(encoding="utf-8"))
    check("多表未指定时默认 alpha",
          data and data[0].get("name") == "甲", str(data))
else:
    check("多表默认转换完成", False, str(getattr(job, "error", "")))

job = convert(multi, "json", sheet="beta")
sheet_path = job.output if job and job.status == "done" else None
if sheet_path and sheet_path.is_file():
    data = json.loads(sheet_path.read_text(encoding="utf-8"))
    check("sheet=beta 读取指定表",
          data and data[0].get("name") == "乙", str(data))
else:
    check("指定表转换完成", False, str(getattr(job, "error", "")))

job = convert(multi, "csv", sheet="不存在")
check("指定表不存在时失败且列出可选表",
      job is not None and job.status == "failed"
      and "未找到数据表" in (job.error or "") and "alpha" in (job.error or ""),
      str(getattr(job, "error", "")))

print("\n=== 5. 空库与损坏文件 ===")
empty = TMP / f"{PREFIX}-empty.sqlite"
con = sqlite3.connect(empty)
con.close()
job = convert(empty, "csv")
check("空库给中文原因",
      job is not None and job.status == "failed"
      and "没有可读的数据表" in (job.error or ""),
      str(getattr(job, "error", "")))

bad = TMP / f"{PREFIX}-bad.sqlite"
bad.write_bytes(b"SQLite format 3\x00" + b"\x00" * 80)
job = convert(bad, "csv")
check("损坏 SQLite 失败且原因可读",
      job is not None and job.status == "failed"
      and ("SQLite" in (job.error or "")),
      str(getattr(job, "error", "")))

print("\n=== 6. 特殊表名 ===")
odd = TMP / f"{PREFIX}-odd.sqlite"
make_db(odd, {'quo"te': [(9, "引号表", 9.0, 1, None, None)]})
job = convert(odd, "json", sheet='quo"te')
odd_path = job.output if job and job.status == "done" else None
if odd_path and odd_path.is_file():
    data = json.loads(odd_path.read_text(encoding="utf-8"))
    check("表名中的双引号被安全转义",
          data and data[0].get("name") == "引号表", str(data))
else:
    check("特殊表名转换完成", False, str(getattr(job, "error", "")))

print(f"\n结果：{passed} 通过，{failed} 失败")
shutil.rmtree(TMP, ignore_errors=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
sys.exit(0 if failed == 0 else 1)
