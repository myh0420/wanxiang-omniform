"""数据表格域验收：CSV / TSV / JSON / JSONL / XLSX 互转。

自带清理：只删除本测试自建的临时文件与 data_test_ 前缀产物，可重复运行。
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from application.events import Events  # noqa: E402
from bootstrap import build_service  # noqa: E402
from domain.model import Format, Formats  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402
from infrastructure.engines.columnar import available as columnar_available  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_data"

PREFIX = "data_test_"
COLUMNAR_TARGETS = {"parquet", "orc"} if columnar_available() else set()
TMP.mkdir(parents=True, exist_ok=True)

# 清掉上轮残留（仅限本测试目录与 data_test_ 前缀产物）
for p in TMP.glob("*"):
    if p.is_file():
        p.unlink()
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_file():
        p.unlink()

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


def run(svc, source: Path, target: Format, preset: dict | None = None):
    """提交并等待单个转换任务，返回 (job, error)。"""
    err = []
    done = []
    svc.subscribe(Events.FAILED, lambda job_id, job, error: err.append(error))
    svc.subscribe(Events.DONE, lambda job_id, job, result: done.append(result))
    jid = svc.convert_one(source, target, preset=preset or {})
    svc.wait_all()
    job = svc.status(jid)
    return job, (err[0] if err else None)


svc = build_service()
detector = HeaderDetector()

print("\n=== 1. 探测器：表格格式识别 ===")
csv_src = TMP / f"{PREFIX}src.csv"
csv_src.write_text(
    "姓名,年龄,编号,分数,备注\n"
    "张三,28,0012,95.5,正常\n"
    "李四,35,0007,88,=1+1\n"
    "王五,41,0100,70,\n",
    encoding="utf-8-sig",
)
fmt = detector.detect(csv_src)
check("csv 识别为数据域 csv", fmt.ext == "csv" and fmt.category == "data", str(fmt))

tsv_src = TMP / f"{PREFIX}src.tsv"
tsv_src.write_text("城市\t人口\n北京\t2189\n上海\t2487\n", encoding="utf-8")
check("tsv 识别为 tsv/data", detector.detect(tsv_src) == Formats.TSV)
json_src = TMP / f"{PREFIX}src.json"
json_src.write_text('[{"a":1}]', encoding="utf-8")
check("json 识别为 json/data", detector.detect(json_src) == Formats.JSON)
jsonl_src = TMP / f"{PREFIX}src.jsonl"
jsonl_src.write_text('{"a":1}\n', encoding="utf-8")
check("jsonl 识别为 jsonl/data", detector.detect(jsonl_src) == Formats.JSONL)
ndjson_src = TMP / f"{PREFIX}src.ndjson"
ndjson_src.write_text('{"a":1}\n', encoding="utf-8")
check("ndjson 归一为 jsonl", detector.detect(ndjson_src) == Formats.JSONL)

from openpyxl import Workbook, load_workbook  # noqa: E402

xlsx_src = TMP / f"{PREFIX}src.xlsx"
wb = Workbook()
ws = wb.active
ws.title = "汇总"
ws.append(["名称", "数量", "启用", "日期"])
ws.append(["笔", 12, True, date(2026, 1, 2)])
ws2 = wb.create_sheet("明细")
ws2.append(["项目", "金额"])
ws2.append(["打印纸", 39.5])
wb.save(xlsx_src)
wb.close()
check("xlsx 经 ZIP 魔数识别为 xlsx/data",
      detector.detect(xlsx_src) == Formats.XLSX)

print("\n=== 2. 智能过滤：每个源格式只列真实可转目标 ===")
def data_targets(path):
    return {t.ext for t in svc.targets_for(path) if t.category == "data"}

csv_targets = data_targets(csv_src)
check("csv 可转 xlsx/xls/ods/json/jsonl/tsv/avro/md/html/pdf（+可选列式），配置格式为两跳",
      csv_targets == {"xlsx", "xls", "ods", "json", "jsonl", "tsv", "avro", "md", "html",
                      "pdf",
                      "yaml", "toml", "ini", "properties", "xml"} | COLUMNAR_TARGETS,
      str(csv_targets))
json_targets = data_targets(json_src)
check("json 可转 xlsx/xls/ods/csv/tsv/jsonl/avro/md/html/pdf（+可选列式）与配置格式",
      json_targets == {"xlsx", "xls", "ods", "csv", "tsv", "jsonl", "avro", "md", "html",
                       "pdf",
                       "yaml", "toml", "ini", "properties", "xml"} | COLUMNAR_TARGETS,
      str(json_targets))
xlsx_targets = data_targets(xlsx_src)
check("xlsx 可转 csv/tsv/xls/ods/json/jsonl/avro/md/html/pdf（+可选列式），配置格式为两跳",
      xlsx_targets == {"xlsx", "csv", "tsv", "xls", "ods", "json", "jsonl", "avro",
                       "md", "html", "pdf",
                       "yaml", "toml", "ini", "properties", "xml"} | COLUMNAR_TARGETS,
      str(xlsx_targets))
# xlsx 是数据域唯一允许「同格式重存」的源：重写一遍就能把公式与数字格式留住，
# 这是唯一能保住公式的组合（xls 写不出带缓存值的公式，其余目标都是纯数据格式）。
check("xlsx 可转自身（重存保公式）", "xlsx" in xlsx_targets, str(xlsx_targets))
check("不混入图片/文档/音视频目标",
      all(t.category not in ("image", "document", "media")
          for t in svc.targets_for(csv_src)),
      str([t.ext for t in svc.targets_for(csv_src)]))
check("csv 不返回自身", "csv" not in csv_targets)
check("注册表不把 csv 派给文档域",
      svc.registry.find(Formats.CSV, Format("docx", "document")) is None)

print("\n=== 3. CSV → XLSX：中文、类型、样式、公式防护 ===")
job, err = run(svc, csv_src, Formats.XLSX)
out_xlsx = job.output if job else None
check("任务成功", job is not None and job.status == "done" and out_xlsx,
      err or (job.status if job else "no job"))
if out_xlsx and out_xlsx.exists():
    check("产物为 .xlsx 且非空", out_xlsx.suffix == ".xlsx"
          and out_xlsx.stat().st_size > 0)
    wb = load_workbook(out_xlsx)
    ws = wb.active
    check("表头中文正确", [ws.cell(1, c).value for c in range(1, 6)]
          == ["姓名", "年龄", "编号", "分数", "备注"])
    check("表头加粗且用主色填充",
          ws.cell(1, 1).font.bold is True
          and str(ws.cell(1, 1).fill.fgColor.rgb).endswith("0F6E56"),
          str(ws.cell(1, 1).fill.fgColor.rgb))
    check("冻结首行", ws.freeze_panes == "A2", str(ws.freeze_panes))
    check("开了筛选", bool(ws.auto_filter.ref), str(ws.auto_filter.ref))
    check("中文单元格正确", ws.cell(2, 1).value == "张三", str(ws.cell(2, 1).value))
    check("整数写成数字 28", ws.cell(2, 2).value == 28
          and isinstance(ws.cell(2, 2).value, int))
    check("前导零编号 0012 保持文本", ws.cell(2, 3).value == "0012"
          and isinstance(ws.cell(2, 3).value, str), repr(ws.cell(2, 3).value))
    check("小数写成数字 95.5", ws.cell(2, 4).value == 95.5)
    evil = ws.cell(3, 5)
    check("=1+1 按文本写入不当公式",
          evil.value == "=1+1" and evil.data_type == "s",
          f"{evil.value!r} / {evil.data_type}")
    check("列宽已按内容设置",
          (ws.column_dimensions["A"].width or 0) >= 8)
    wb.close()

print("\n=== 4. XLSX → CSV：往返正确、带 BOM、前导零不丢 ===")
job, err = run(svc, xlsx_src, Formats.CSV)
out_csv = job.output if job else None
check("任务成功", job is not None and job.status == "done", err or "")
if out_csv and out_csv.exists():
    raw = out_csv.read_bytes()
    check("输出带 UTF-8 BOM（Excel 打开不乱码）", raw.startswith(b"\xef\xbb\xbf"))
    lines = raw.decode("utf-8-sig").splitlines()
    check("表头正确", lines[0] == "名称,数量,启用,日期", lines[0] if lines else "")
    check("数据行正确（布尔、日期）",
          len(lines) > 1 and lines[1] == "笔,12,true,2026-01-02",
          lines[1] if len(lines) > 1 else "")

print("\n=== 5. GBK 编码 CSV → JSON：中文不乱码 ===")
gbk_src = TMP / f"{PREFIX}gbk.csv"
gbk_src.write_bytes("名称,数量\n苹果,3\n香蕉,5\n".encode("gbk"))
job, err = run(svc, gbk_src, Formats.JSON)
out_json = job.output if job else None
check("任务成功", job is not None and job.status == "done", err or "")
if out_json and out_json.exists():
    data = json.loads(out_json.read_text(encoding="utf-8"))
    check("GBK 中文正确解析", data[0]["名称"] == "苹果", str(data))
    check("数字转为 JSON number", data[0]["数量"] == 3
          and isinstance(data[0]["数量"], int), repr(data[0]["数量"]))

print("\n=== 6. 嵌套 JSON → CSV / XLSX ===")
nested_src = TMP / f"{PREFIX}nested.json"
nested_src.write_text(json.dumps([
    {"name": "测试", "tags": ["a", "b"], "meta": {"k": 1},
     "note": None, "score": 9.5},
    {"name": "第二条", "extra": "新列", "score": 3},
], ensure_ascii=False), encoding="utf-8")
job, err = run(svc, nested_src, Formats.CSV)
out_nested_csv = job.output if job else None
check("嵌套 JSON→CSV 成功", job is not None and job.status == "done", err or "")
if out_nested_csv and out_nested_csv.exists():
    import csv as _csv
    rows = list(_csv.reader(out_nested_csv.read_text("utf-8-sig").splitlines()))
    check("列名取所有对象的并集",
          rows[0] == ["name", "tags", "meta", "note", "score", "extra"],
          str(rows[0]))
    check("嵌套数组/对象序列化为 JSON 文本、缺失补空",
          rows[1][1] == '["a", "b"]' and rows[1][2] == '{"k": 1}'
          and rows[1][3] == "" and rows[2][3] == "", str(rows[1]))

job, err = run(svc, nested_src, Formats.XLSX)
out_nested_xlsx = job.output if job else None
check("嵌套 JSON→XLSX 成功", job is not None and job.status == "done", err or "")
if out_nested_xlsx and out_nested_xlsx.exists():
    wb = load_workbook(out_nested_xlsx)
    ws = wb.active
    check("嵌套值写成 JSON 文本", ws.cell(2, 2).value == '["a", "b"]')
    check("数字类型保留 9.5", ws.cell(2, 5).value == 9.5)
    wb.close()

print("\n=== 7. TSV ↔ CSV 分隔符互转 ===")
job, err = run(svc, tsv_src, Formats.CSV)
out_tsv_csv = job.output if job else None
check("TSV→CSV 成功", job is not None and job.status == "done", err or "")
if out_tsv_csv and out_tsv_csv.exists():
    lines = out_tsv_csv.read_text("utf-8-sig").splitlines()
    check("制表符换成逗号且中文正确",
          lines[0] == "城市,人口" and lines[1] == "北京,2189", str(lines))
job, err = run(svc, csv_src, Formats.TSV)
out_csv_tsv = job.output if job else None
check("CSV→TSV 成功", job is not None and job.status == "done", err or "")
if out_csv_tsv and out_csv_tsv.exists():
    first = out_csv_tsv.read_text("utf-8-sig").splitlines()[0]
    check("输出确实是制表符分隔", first == "姓名\t年龄\t编号\t分数\t备注", repr(first))

print("\n=== 8. 分号分隔 CSV 自动识别 ===")
semi_src = TMP / f"{PREFIX}semi.csv"
semi_src.write_text("a;b\n1;2\n3;4\n", encoding="utf-8")
job, err = run(svc, semi_src, Formats.JSON)
out_semi = job.output if job else None
check("分号 CSV 成功", job is not None and job.status == "done", err or "")
if out_semi and out_semi.exists():
    data = json.loads(out_semi.read_text(encoding="utf-8"))
    check("按分号正确切列", data == [{"a": 1, "b": 2}, {"a": 3, "b": 4}],
          str(data))

print("\n=== 9. JSONL ↔ JSON ===")
jsonl2 = TMP / f"{PREFIX}rows.jsonl"
jsonl2.write_text('{"学号":1,"姓名":"甲"}\n{"学号":2,"姓名":"乙","备注":"转学"}\n',
                  encoding="utf-8")
job, err = run(svc, jsonl2, Formats.CSV)
out_jl_csv = job.output if job else None
check("JSONL→CSV 成功", job is not None and job.status == "done", err or "")
if out_jl_csv and out_jl_csv.exists():
    lines = out_jl_csv.read_text("utf-8-sig").splitlines()
    check("列取并集、缺列补空",
          lines[0] == "学号,姓名,备注" and lines[1] == "1,甲,"
          and lines[2] == "2,乙,转学", str(lines))
job, err = run(svc, json_src, Formats.JSONL)
out_to_jl = job.output if job else None
check("JSON→JSONL 成功", job is not None and job.status == "done", err or "")
if out_to_jl and out_to_jl.exists():
    lines = out_to_jl.read_text("utf-8").splitlines()
    check("每行一个合法 JSON 对象",
          len(lines) == 1 and json.loads(lines[0]) == {"a": 1}, str(lines))

print("\n=== 10. XLSX → JSON：类型保留、多工作表 ===")
job, err = run(svc, xlsx_src, Formats.JSON)
out_x2j = job.output if job else None
check("XLSX→JSON 成功", job is not None and job.status == "done", err or "")
if out_x2j and out_x2j.exists():
    data = json.loads(out_x2j.read_text(encoding="utf-8"))
    row = data[0]
    check("默认取第一张工作表", row.get("名称") == "笔", str(data))
    check("数字/布尔/日期类型正确",
          row.get("数量") == 12 and row.get("启用") is True
          and row.get("日期") == "2026-01-02", str(row))
job, err = run(svc, xlsx_src, Formats.JSON, preset={"sheet": "明细"})
out_sheet = job.output if job else None
check("可指定工作表", job is not None and job.status == "done", err or "")
if out_sheet and out_sheet.exists():
    data = json.loads(out_sheet.read_text(encoding="utf-8"))
    check("读到「明细」表内容",
          data == [{"项目": "打印纸", "金额": 39.5}], str(data))
job, err = run(svc, xlsx_src, Formats.JSON, preset={"sheet": "不存在"})
check("指定不存在的工作表给出可读错误",
      job is not None and job.status == "failed"
      and "工作表" in (err or "") and "不存在" in (err or ""), str(err))

print("\n=== 11. 失败路径：错误信息可读 ===")
empty_csv = TMP / f"{PREFIX}empty.csv"
empty_csv.write_text("\n\n", encoding="utf-8")
job, err = run(svc, empty_csv, Formats.JSON)
check("空 CSV 失败且提示为空",
      job is not None and job.status == "failed" and "为空" in (err or ""),
      str(err))

bad_json = TMP / f"{PREFIX}bad.json"
bad_json.write_text('{"a": 1,}', encoding="utf-8")
job, err = run(svc, bad_json, Formats.CSV)
check("坏 JSON 失败且指出解析失败",
      job is not None and job.status == "failed" and "JSON 解析失败" in (err or ""),
      str(err))

bad_jsonl = TMP / f"{PREFIX}bad.jsonl"
bad_jsonl.write_text('{"a":1}\nnot json\n', encoding="utf-8")
job, err = run(svc, bad_jsonl, Formats.CSV)
check("坏 JSONL 指出出错行号",
      job is not None and job.status == "failed" and "第 2 行" in (err or ""),
      str(err))

print("\n=== 12. 列名规整：重复列、空列名 ===")
dup_csv = TMP / f"{PREFIX}dup.csv"
dup_csv.write_text("a,a,\n1,2,3\n", encoding="utf-8")
job, err = run(svc, dup_csv, Formats.JSON)
out_dup = job.output if job else None
check("重复/空列名任务成功", job is not None and job.status == "done", err or "")
if out_dup and out_dup.exists():
    data = json.loads(out_dup.read_text(encoding="utf-8"))
    check("列名自动去重并补名",
          data == [{"a": 1, "a_2": 2, "列3": 3}], str(data))

print("\n=== 13. 同名输出自动加序号，不覆盖 ===")
dup_src2 = TMP / f"{PREFIX}dupname.csv"
dup_src2.write_text("x\n1\n", encoding="utf-8")
job1, _ = run(svc, dup_src2, Formats.XLSX)
job2, _ = run(svc, dup_src2, Formats.XLSX)
o1, o2 = (job1.output if job1 else None), (job2.output if job2 else None)
check("首次输出原名", o1 is not None and o1.name == f"{PREFIX}dupname.xlsx",
      str(o1))
check("二次输出加 -1 不覆盖",
      o2 is not None and o1 is not None and o2 != o1
      and o2.name == f"{PREFIX}dupname-1.xlsx", str(o2))

print("\n=== 14. 表格导出 Markdown ===")
md_csv = TMP / f"{PREFIX}md.csv"
md_csv.write_text(
    '名称,说明,数量\n'
    '"A|B","第一行\n第二行",3\n'
    'C,普通,4\n',
    encoding="utf-8",
)
md_targets = data_targets(md_csv)
check("CSV 目标含 md", "md" in md_targets, str(md_targets))

job_md, err_md = run(svc, md_csv, Format("md", "data"))
out_md = job_md.output if job_md else None
check("CSV → Markdown 完成",
      job_md is not None and job_md.status == "done"
      and out_md is not None and out_md.suffix == ".md",
      f"{err_md or ''} {out_md}")
if out_md and out_md.is_file():
    md_text = out_md.read_text(encoding="utf-8")
    check("表头与分隔行正确",
          md_text.startswith("| 名称 | 说明 | 数量 |\n| --- | --- | --- |"),
          repr(md_text[:80]))
    check("竖线转义、单元格换行转 <br>",
          "A\\|B" in md_text and "第一行<br>第二行" in md_text,
          repr(md_text))
    check("数据行完整", "| C | 普通 | 4 |" in md_text, repr(md_text))

job_tsv_md, err_tsv_md = run(svc, tsv_src, Format("md", "data"))
tsv_md = job_tsv_md.output if job_tsv_md else None
check("TSV → Markdown 中文正确",
      tsv_md is not None and tsv_md.is_file()
      and "| 城市 | 人口 |" in tsv_md.read_text(encoding="utf-8")
      and "北京" in tsv_md.read_text(encoding="utf-8"),
      str(err_tsv_md))

md_as_source = TMP / f"{PREFIX}note.md"
md_as_source.write_text("# 标题\n", encoding="utf-8")
check("Markdown 文件由文档域接管（不再落到 unknown）",
      detector.detect(md_as_source).category == "document",
      str(detector.detect(md_as_source)))

print(f"\n结果：{passed} 通过，{failed} 失败")

# 清理本测试产物（仅限本测试自建文件）
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_file():
        p.unlink()
for p in TMP.glob("*"):
    if p.is_file():
        p.unlink()

if failed:
    sys.exit(1)
