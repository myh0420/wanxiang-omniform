"""结构化配置与文档表格验收：XML / YAML / TOML / INI / properties ↔ JSON，
以及 HTML / Markdown 表格 → XLSX。

自带清理：只删除本测试自建的临时文件与 struct_test_ 前缀产物，可重复运行。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from application.events import Events  # noqa: E402
from bootstrap import build_service  # noqa: E402
from domain.model import DATA, Format  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_structured"

PREFIX = "struct_test_"
TMP.mkdir(parents=True, exist_ok=True)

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


svc = build_service()
detector = HeaderDetector()
_errors: list[str] = []
_done: list[object] = []
svc.subscribe(Events.FAILED, lambda job_id, job, error: _errors.append(error))
svc.subscribe(Events.DONE, lambda job_id, job, result: _done.append(result))


def convert(source: Path, target: str) -> tuple[object, str | None]:
    _errors.clear()
    jid = svc.convert_one(source, Format(target, DATA))
    svc.wait_all()
    job = svc.status(jid)
    return job, (_errors[-1] if _errors else None)


def make(name: str, text: str) -> Path:
    path = TMP / f"{PREFIX}{name}"
    path.write_text(text, encoding="utf-8")
    return path


def read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


print("=== 1. 探测与能力边 ===")
sample_ext = {
    "yaml": "yaml", "yml": "yaml", "toml": "toml", "ini": "ini",
    "cfg": "ini", "properties": "properties", "xml": "xml",
}
for ext, expected in sample_ext.items():
    p = TMP / f"{PREFIX}probe.{ext}"
    p.write_text("", encoding="utf-8")
    got = detector.detect(p)
    check(f".{ext} 识别为 {expected}", got.ext == expected, str(got))

json_src = TMP / f"{PREFIX}probe.json"
json_src.write_text("{}", encoding="utf-8")
json_targets = {t.ext for t in svc.targets_for(json_src)}
check("JSON 目标含配置文件格式",
      {"yaml", "toml", "ini", "properties", "xml"} <= json_targets,
      str(json_targets))
check("配置目标不重复别名（yml/cfg）",
      "yml" not in json_targets and "cfg" not in json_targets,
      str(json_targets))
yaml_src = TMP / f"{PREFIX}probe.yaml"
yaml_src.write_text("a: 1\n", encoding="utf-8")
check("YAML 源目标含 JSON",
      "json" in {t.ext for t in svc.targets_for(yaml_src)},
      str(svc.targets_for(yaml_src)))

print("=== 2. YAML → JSON ===")
yaml_text = """\
name: 万象
version: 1
enabled: true
ratio: 1.5
empty: null
features:
  - 转换
  - 批量
nested:
  db:
    host: localhost
    port: 5432
"""
yaml_file = make("config.yaml", yaml_text)
job, err = convert(yaml_file, "json")
check("转换成功", job.status == "done" and job.output is not None, err or "")
if job.status == "done" and job.output:
    data = read_json(job.output)
    check("中文与字符串保留", data.get("name") == "万象", str(data))
    check("整数/浮点/布尔/null 类型保留",
          data.get("version") == 1 and data.get("ratio") == 1.5
          and data.get("enabled") is True and data.get("empty") is None,
          str(data))
    check("数组保留", data.get("features") == ["转换", "批量"], str(data))
    check("嵌套对象保留",
          data.get("nested", {}).get("db", {}).get("port") == 5432, str(data))

bad_yaml = make("bad.yaml", "a: 1\n  b: 2\n")
job, err = convert(bad_yaml, "json")
check("坏 YAML 失败", job.status == "failed", str(job))
check("坏 YAML 给出行列", bool(err and "行" in err and "列" in err), str(err))

print("=== 3. JSON → YAML → JSON ===")
source_obj = {
    "名称": "万象",
    "版本": 2,
    "tags": ["a", "b"],
    "nested": {"ok": True, "ports": [80, 443]},
}
json_file = make("roundtrip.json",
                 json.dumps(source_obj, ensure_ascii=False, indent=2))
job, err = convert(json_file, "yaml")
check("JSON → YAML 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    text = job.output.read_text(encoding="utf-8")
    check("YAML 保留中文", "万象" in text, text)
    back, err = convert(job.output, "json")
    check("YAML → JSON 成功", back.status == "done" and back.output, err or "")
    if back.status == "done" and back.output:
        check("结构往返一致", read_json(back.output) == source_obj,
              str(read_json(back.output)))

print("=== 4. TOML ↔ JSON ===")
toml_text = """\
title = "万象"
[owner]
name = "昭野"
ports = [80, 443]
[[products]]
name = "基础版"
price = 0
[[products]]
name = "专业版"
price = 99
"""
toml_file = make("config.toml", toml_text)
job, err = convert(toml_file, "json")
check("TOML → JSON 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    data = read_json(job.output)
    check("TOML 普通表", data.get("owner", {}).get("name") == "昭野", str(data))
    check("TOML 表数组",
          [p.get("name") for p in data.get("products", [])] == ["基础版", "专业版"],
          str(data))
    back, err = convert(job.output, "toml")
    check("JSON → TOML 成功", back.status == "done" and back.output, err or "")
    if back.status == "done" and back.output:
        again, err = convert(back.output, "json")
        check("TOML 往返成功", again.status == "done" and again.output, err or "")
        if again.status == "done" and again.output:
            check("TOML 往返结构一致", read_json(again.output) == data,
                  str(read_json(again.output)))

bad_toml = make("bad.toml", "a = [1,\n")
job, err = convert(bad_toml, "json")
check("坏 TOML 失败且原因可读",
      job.status == "failed" and bool(err and "TOML" in err), str(err))

print("=== 4b. 日期 / 时间安全落成字符串 ===")
toml_date = make("date.toml", "created = 2024-01-02\nat = 07:30:00\n")
job, err = convert(toml_date, "json")
check("TOML 日期/时间可转 JSON", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    data = read_json(job.output)
    check("TOML 日期/时间写成等值字符串",
          data.get("created") == "2024-01-02" and data.get("at") == "07:30:00",
          str(data))

yaml_date = make("date.yaml", "day: 2024-01-02\n")
job, err = convert(yaml_date, "json")
check("YAML 日期可转 JSON", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    check("YAML 日期写成等值字符串",
          read_json(job.output).get("day") == "2024-01-02",
          str(read_json(job.output)))

print("=== 5. INI ↔ JSON ===")
ini_text = """\
[main]
name=万象
port=8080
debug=true
[db]
host=localhost
timeout=30
"""
ini_file = make("config.ini", ini_text)
job, err = convert(ini_file, "json")
check("INI → JSON 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    data = read_json(job.output)
    check("INI 配置节保留",
          data.get("main", {}).get("name") == "万象"
          and data.get("db", {}).get("host") == "localhost", str(data))
    check("INI 标量类型还原",
          data.get("main", {}).get("port") == 8080
          and data.get("main", {}).get("debug") is True, str(data))

ini_obj = {"main": {"name": "万象", "port": 8080}, "db": {"host": "localhost"}}
ini_json = make("ini.json", json.dumps(ini_obj, ensure_ascii=False))
job, err = convert(ini_json, "ini")
check("JSON → INI 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    back, err = convert(job.output, "json")
    check("INI 往返成功", back.status == "done" and back.output, err or "")
    if back.status == "done" and back.output:
        check("INI 往返结构一致", read_json(back.output) == ini_obj,
              str(read_json(back.output)))

job, err = convert(make("bad.ini", "[main\nkey=1\n"), "json")
check("坏 INI 失败且原因可读",
      job.status == "failed" and bool(err and "INI" in err), str(err))
job, err = convert(make("empty.ini", "\n\n"), "json")
check("空 INI 给出明确原因",
      job.status == "failed" and bool(err and "为空" in err), str(err))

print("=== 6. properties ↔ JSON ===")
props_text = """\
# 注释
name=万象
port=8080
debug=true
nested.ok=true
nested.ports=[80, 443]
"""
props_file = make("config.properties", props_text)
job, err = convert(props_file, "json")
check("properties → JSON 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    data = read_json(job.output)
    check("properties 点号路径还原层级",
          data.get("nested", {}).get("ports") == [80, 443], str(data))
    check("properties 类型还原",
          data.get("port") == 8080 and data.get("debug") is True, str(data))

job, err = convert(make("unicode.properties", r"name=\u4e07\u8c61" + "\n"), "json")
check("properties 支持 \\uXXXX 转义", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    check("properties Unicode 转义还原为中文",
          read_json(job.output).get("name") == "万象",
          str(read_json(job.output)))

props_json = make("props.json",
                  json.dumps({"name": "万象", "nested": {"ok": True, "ports": [1, 2]}},
                             ensure_ascii=False))
job, err = convert(props_json, "properties")
check("JSON → properties 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    text = job.output.read_text(encoding="utf-8")
    check("嵌套对象展开为点号键", "nested.ok=true" in text, text)
    back, err = convert(job.output, "json")
    check("properties 往返成功", back.status == "done" and back.output, err or "")
    if back.status == "done" and back.output:
        check("properties 往返结构一致",
              read_json(back.output) == {"name": "万象",
                                         "nested": {"ok": True, "ports": [1, 2]}},
              str(read_json(back.output)))

job, err = convert(make("bad.properties", "没有分隔符\n"), "json")
check("坏 properties 失败且原因可读",
      job.status == "failed" and bool(err and "properties" in err), str(err))

print("=== 7. XML ↔ JSON ===")
xml_text = """\
<?xml version="1.0" encoding="UTF-8"?>
<config version="2">
  <name>万象</name>
  <debug>true</debug>
  <item id="1">甲</item>
  <item id="2">乙</item>
</config>
"""
xml_file = make("config.xml", xml_text)
check("XML 魔数识别为 data/xml",
      detector.detect(xml_file).ext == "xml"
      and detector.detect(xml_file).category == DATA,
      str(detector.detect(xml_file)))
job, err = convert(xml_file, "json")
check("XML → JSON 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    data = read_json(job.output)
    check("XML 根元素保留", "config" in data, str(data))
    root = data.get("config", {})
    check("XML 属性写成 @ 前缀", root.get("@version") == 2, str(root))
    check("XML 重复子元素聚成数组",
          [i.get("#text") for i in root.get("item", [])] == ["甲", "乙"],
          str(root))
    check("XML 布尔还原", root.get("debug") is True, str(root))

xml_json = make("xml.json",
                json.dumps({"config": {"@version": 3, "name": "万象",
                                       "item": [{"@id": 1, "#text": "甲"},
                                                {"@id": 2, "#text": "乙"}]}},
                           ensure_ascii=False))
job, err = convert(xml_json, "xml")
check("JSON → XML 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    text = job.output.read_text(encoding="utf-8")
    check("XML 声明与属性写出",
          '<?xml version="1.0" encoding="UTF-8"?>' in text
          and 'version="3"' in text, text)
    back, err = convert(job.output, "json")
    check("XML 往返成功", back.status == "done" and back.output, err or "")
    if back.status == "done" and back.output:
        data = read_json(back.output)
        check("XML 往返根与属性一致",
              data.get("config", {}).get("@version") == 3, str(data))

job, err = convert(make("bad.xml", "<root><a></root>"), "json")
check("坏 XML 失败且原因可读",
      job.status == "failed" and bool(err and "XML" in err), str(err))
job, err = convert(make(
    "dtd.xml",
    '<!DOCTYPE root [<!ENTITY x "boom">]><root>&x;</root>'), "json")
check("XML DTD / 实体声明被拒绝",
      job.status == "failed" and bool(err and "DTD" in err), str(err))
job, err = convert(make("badkey.json", json.dumps({"a b": 1})), "xml")
check("非法 XML 标签名被拒绝",
      job.status == "failed" and bool(err and "标签" in err), str(err))

print("=== 8. HTML 表格 → XLSX ===")
html_text = """\
<html><body>
<h1>人口</h1>
<table>
  <tr><th>城市</th><th>人口</th><th>备注</th></tr>
  <tr><td>北京</td><td>2189</td><td rowspan="1">首都</td></tr>
  <tr><td>天津</td><td colspan="2">1364</td></tr>
</table>
<table><tr><td>第二张表不处理</td></tr></table>
</body></html>
"""
html_file = make("table.html", html_text)
html_targets = {t.ext for t in svc.targets_for(html_file)}
check("HTML 源目标含 xlsx", "xlsx" in html_targets, str(html_targets))
job, err = convert(html_file, "xlsx")
check("HTML 表格 → XLSX 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    back, err = convert(job.output, "json")
    check("XLSX 可回读", back.status == "done" and back.output, err or "")
    if back.status == "done" and back.output:
        rows = read_json(back.output)
        check("表头与首行正确",
              rows[0].get("城市") == "北京" and rows[0].get("人口") == 2189,
              str(rows))
        check("colspan 展开为空单元格",
              rows[1].get("人口") == 1364, str(rows))

rowspan_html = """\
<table>
  <tr><th>区域</th><th>城市</th><th>人口</th></tr>
  <tr><td rowspan="2">华北</td><td>北京</td><td>2189</td></tr>
  <tr><td>天津</td><td>1364</td></tr>
</table>
"""
rowspan_file = make("rowspan.html", rowspan_html)
job, err = convert(rowspan_file, "xlsx")
check("rowspan 表格 → XLSX 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    back, err = convert(job.output, "json")
    if back.status == "done" and back.output:
        rows = read_json(back.output)
        check("rowspan 跨行填充到后续行",
              rows[1].get("区域") == "华北"
              and rows[1].get("城市") == "天津"
              and rows[1].get("人口") == 1364, str(rows))

combo_html = """\
<table>
  <tr><th>区域</th><th>省份</th><th>城市</th></tr>
  <tr><td rowspan="2" colspan="2">华北</td><td>北京</td></tr>
  <tr><td>天津</td></tr>
</table>
"""
job, err = convert(make("rowspan_colspan.html", combo_html), "xlsx")
check("rowspan + colspan 组合 → XLSX 成功",
      job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    back, err = convert(job.output, "json")
    if back.status == "done" and back.output:
        rows = read_json(back.output)
        check("rowspan + colspan 组合按网格展开",
              rows[0].get("区域") == "华北" and rows[0].get("省份") in (None, "")
              and rows[0].get("城市") == "北京"
              and rows[1].get("区域") == "华北" and rows[1].get("省份") in (None, "")
              and rows[1].get("城市") == "天津", str(rows))

nested_html = """\
<table>
  <tr><th>名称</th></tr>
  <tr><td>外<table><tr><td>内</td></tr></table>层</td></tr>
</table>
"""
job, err = convert(make("nested_table.html", nested_html), "xlsx")
if job.status == "done" and job.output:
    back, err = convert(job.output, "json")
    if back.status == "done" and back.output:
        rows = read_json(back.output)
        check("嵌套表格文本不污染外层单元格",
              rows[0].get("名称") == "外层", str(rows))

job, err = convert(make("notable.html", "<html><body><p>无表格</p></body></html>"),
                   "xlsx")
check("HTML 无表格失败且原因可读",
      job.status == "failed" and bool(err and "没有找到" in err), str(err))

# 表格直出单文件 HTML：不再走 XLSX → CSV → HTML 多跳
csv_file = make("html_table.csv", "城市,人口\n北京,2189\n天津,1364\n")
job, err = convert(csv_file, "xlsx")
check("表格 → XLSX 准备成功", job.status == "done" and job.output, err or "")
xlsx_file = job.output
html_targets = {t.ext for t in svc.targets_for(xlsx_file)}
check("XLSX 源目标含 html", "html" in html_targets, str(html_targets))
job, err = convert(xlsx_file, "html")
check("XLSX 表格 → HTML 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    text = job.output.read_text(encoding="utf-8")
    check("HTML 表格保留表头与单元格",
          "<table>" in text and "<th>城市</th>" in text and "北京" in text,
          text[:300])
    check("HTML 表格是完整文档",
          text.startswith("<!doctype html>") and "</html>" in text, text[:120])
special = make("html_escape.csv", "城市,备注\n北京,<b>首都</b>\n")
job, err = convert(special, "html")
if job.status == "done" and job.output:
    text = job.output.read_text(encoding="utf-8")
    check("HTML 单元格被转义", "<b>首都</b>" not in text and "&lt;b&gt;首都&lt;/b&gt;" in text,
          text)

print("=== 9. Markdown 表格 → XLSX ===")
md_text = """\
# 人口

| 城市 | 人口 |
| --- | ---: |
| 北京 | 2189 |
| 天津 | 1364 |
"""
md_file = make("table.md", md_text)
md_targets = {t.ext for t in svc.targets_for(md_file)}
check("Markdown 源目标含 xlsx", "xlsx" in md_targets, str(md_targets))
job, err = convert(md_file, "xlsx")
check("Markdown 表格 → XLSX 成功", job.status == "done" and job.output, err or "")
if job.status == "done" and job.output:
    back, err = convert(job.output, "json")
    check("Markdown 表格可回读", back.status == "done" and back.output, err or "")
    if back.status == "done" and back.output:
        rows = read_json(back.output)
        check("Markdown 表格内容正确",
              [r.get("城市") for r in rows] == ["北京", "天津"]
              and [r.get("人口") for r in rows] == [2189, 1364], str(rows))

job, err = convert(make("notable.md", "# 只有标题\n\n没有表格。\n"), "xlsx")
check("Markdown 无表格失败且原因可读",
      job.status == "failed" and bool(err and "没有找到" in err), str(err))

# 清理本测试产物：临时目录 + data/output 里的前缀产物
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_file():
        p.unlink()
for p in TMP.glob("*"):
    if p.is_file():
        p.unlink()

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
