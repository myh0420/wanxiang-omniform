"""S7：结构化格式的嵌套与多表映射。

三件事，每件都是以前会静默丢信息的地方：
1. 多文档 YAML（--- 分隔）只读第一个文档；
2. XML 命名空间声明被剥掉、带前缀的键变成非法标签；
3. 单元素数组写出去再读回来退化成标量。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from domain.model import Format, Job  # noqa: E402
from infrastructure.engines.structured import StructuredEngine  # noqa: E402

YAML_MULTI = """---
name: dev
replicas: 1
---
name: prod
replicas: 3
---
name: staging
replicas: 2
"""

XML_NS = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/elements/1.1/" xml:lang="zh">
  <title>万象更新日志</title>
  <entry dc:id="e1">
    <title>1.51.0</title>
    <dc:creator>昭野栖朔</dc:creator>
  </entry>
  <entry dc:id="e2">
    <title>1.50.0</title>
  </entry>
</feed>
"""


def convert(tmp_path: Path, src: Path, target: str,
            preset: dict | None = None) -> Path:
    out = tmp_path / f"{src.stem}.{target}"
    job = Job(sources=[src], target_format=Format(target, "config"),
              preset=preset or {})
    result = StructuredEngine().run(
        job, {"src_ext": src.suffix.lstrip("."), **(preset or {})}, out)
    assert result.ok, result.error
    return out


def test_yaml_multi_document_keeps_all(tmp_path: Path) -> None:
    src = tmp_path / "multi.yaml"
    src.write_text(YAML_MULTI, encoding="utf-8")
    data = json.loads(convert(tmp_path, src, "json").read_text(encoding="utf-8"))
    docs = data["$documents"]
    assert [doc["name"] for doc in docs] == ["dev", "prod", "staging"]
    assert docs[1]["replicas"] == 3


def test_yaml_multi_document_roundtrip(tmp_path: Path) -> None:
    src = tmp_path / "multi.yaml"
    src.write_text(YAML_MULTI, encoding="utf-8")
    payload = json.loads(convert(tmp_path, src, "json").read_text(encoding="utf-8"))

    back = tmp_path / "back.json"
    back.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    yaml_text = convert(tmp_path, back, "yaml").read_text(encoding="utf-8")
    assert yaml_text.count("---") >= 2
    assert "name: prod" in yaml_text

    again = tmp_path / "again.json"
    again.write_text(yaml_text, encoding="utf-8")
    assert json.loads(
        convert(tmp_path, again, "json", {"src_ext": "yaml"})
        .read_text(encoding="utf-8")) == payload


def test_yaml_single_document_unchanged(tmp_path: Path) -> None:
    src = tmp_path / "one.yaml"
    src.write_text("name: solo\nreplicas: 1\n", encoding="utf-8")
    data = json.loads(convert(tmp_path, src, "json").read_text(encoding="utf-8"))
    assert data == {"name": "solo", "replicas": 1}


def test_xml_namespace_declarations_kept(tmp_path: Path) -> None:
    src = tmp_path / "atom.xml"
    src.write_text(XML_NS, encoding="utf-8")
    feed = json.loads(convert(tmp_path, src, "json").read_text(encoding="utf-8"))["feed"]
    assert feed["@xmlns"] == "http://www.w3.org/2005/Atom"
    assert feed["@xmlns:dc"] == "http://purl.org/dc/elements/1.1/"
    assert feed["@xml:lang"] == "zh"
    assert feed["entry"][0]["@dc:id"] == "e1"
    assert feed["entry"][0]["dc:creator"] == "昭野栖朔"


def test_xml_namespace_roundtrip(tmp_path: Path) -> None:
    src = tmp_path / "atom.xml"
    src.write_text(XML_NS, encoding="utf-8")
    payload = json.loads(convert(tmp_path, src, "json").read_text(encoding="utf-8"))

    back = tmp_path / "atom.json"
    back.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    xml_text = convert(tmp_path, back, "xml").read_text(encoding="utf-8")
    assert 'xmlns="http://www.w3.org/2005/Atom"' in xml_text
    assert 'xmlns:dc="http://purl.org/dc/elements/1.1/"' in xml_text
    assert "<dc:creator>昭野栖朔</dc:creator>" in xml_text
    assert 'dc:id="e1"' in xml_text
    assert "xml:lang" in xml_text

    again = tmp_path / "again.xml"
    again.write_text(xml_text, encoding="utf-8")
    assert json.loads(
        convert(tmp_path, again, "json") .read_text(encoding="utf-8")) == payload


def test_xml_undeclared_prefix_is_reported(tmp_path: Path) -> None:
    src = tmp_path / "bad.json"
    src.write_text(json.dumps({"root": {"dc:title": "x"}}), encoding="utf-8")
    out = tmp_path / "bad.xml"
    job = Job(sources=[src], target_format=Format("xml", "config"))
    result = StructuredEngine().run(job, {"src_ext": "json"}, out)
    assert not result.ok
    assert "未声明" in (result.error or "")


def test_single_item_array_needs_marker(tmp_path: Path) -> None:
    src = tmp_path / "single.json"
    src.write_text(json.dumps({"list": {"item": ["只有一条"]}}, ensure_ascii=False),
                   encoding="utf-8")

    plain_xml = convert(tmp_path, src, "xml")
    assert "array=" not in plain_xml.read_text(encoding="utf-8")
    plain_back = json.loads(
        convert(tmp_path, plain_xml, "json").read_text(encoding="utf-8"))
    assert plain_back == {"list": {"item": "只有一条"}}


def test_single_item_array_marker_restores_list(tmp_path: Path) -> None:
    src = tmp_path / "single.json"
    src.write_text(json.dumps({"list": {"item": ["只有一条"]}}, ensure_ascii=False),
                   encoding="utf-8")
    marked = convert(tmp_path, src, "xml", {"xml_array_marker": "true"})
    assert 'array="true"' in marked.read_text(encoding="utf-8")
    back = json.loads(convert(tmp_path, marked, "json").read_text(encoding="utf-8"))
    assert back == {"list": {"item": ["只有一条"]}}


def test_multi_item_array_unchanged(tmp_path: Path) -> None:
    src = tmp_path / "two.json"
    src.write_text(json.dumps({"list": {"item": ["a", "b"]}}), encoding="utf-8")
    out = convert(tmp_path, src, "xml")
    assert "array=" not in out.read_text(encoding="utf-8")
    back = json.loads(convert(tmp_path, out, "json").read_text(encoding="utf-8"))
    assert back == {"list": {"item": ["a", "b"]}}


@pytest.mark.parametrize("target", ["yaml", "toml", "ini", "properties"])
def test_other_targets_still_work(tmp_path: Path, target: str) -> None:
    src = tmp_path / "plain.json"
    src.write_text(json.dumps({"app": {"name": "wanxiang", "port": 8813}}),
                   encoding="utf-8")
    text = convert(tmp_path, src, target).read_text(encoding="utf-8")
    assert "wanxiang" in text
