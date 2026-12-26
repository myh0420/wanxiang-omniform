"""XML 的注释与 CDATA：以前这两类内容在 JSON 中转一圈就消失了。

- `<!-- 说明 -->` 被 ElementTree 默认丢弃；
- `<![CDATA[ a < b && c > d ]]>` 与普通文本在 JSON 里没法区分，
  写回时被转义成 `&lt;`，代码块（XSLT/xsltproc 的 <style> 段）语义就坏了。

实现口径（刻意保守，宁可少"保真"也不乱造）：
- 注释存在 `$comments` 键里，写回时挂到宿主元素的第一个子节点之前——
  JSON 对象没有"第几段文字之间"的表达，还原不到确切原位置；
- CDATA 不进 JSON 结构（否则每个纯文本元素都得加标记键），靠"文本值相同"
  匹配，写回时把这些文本重新包成 CDATA。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from domain.model import Format, Job  # noqa: E402
from infrastructure.engines.structured import StructuredEngine  # noqa: E402

XML_WITH_COMMENTS = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <!-- 顶层说明：服务端口 -->
  <server>
    <port>8080</port>
    <!-- 逐项说明：主机名 -->
    <host>localhost</host>
  </server>
  <items>
    <item id="1">甲</item>
  </items>
</config>
"""

XML_WITH_CDATA = """<?xml version="1.0" encoding="UTF-8"?>
<xsl:stylesheet xmlns:xsl="http://www.w3.org/1999/XSL/Transform" version="1.0">
  <xsl:template match="/">
    <script>
      <![CDATA[
        if (a < b && c > d) { return "x & y"; }
      ]]>
    </script>
    <plain>a &amp; b</plain>
  </xsl:template>
</xsl:stylesheet>
"""


def convert(tmp_path: Path, src: Path, target: str,
            preset: dict | None = None, name: str | None = None) -> Path:
    out = tmp_path / (name or f"{src.stem}.{target}")
    options = {"src_ext": src.suffix.lstrip("."), **(preset or {})}
    job = Job(sources=[src], target_format=Format(target, "config"),
              preset=preset or {})
    result = StructuredEngine().run(job, options, out)
    assert result.ok, result.error
    return out


def read_json(tmp_path: Path, src: Path) -> dict:
    return json.loads(convert(tmp_path, src, "json").read_text(encoding="utf-8"))


def write_json(path: Path, payload: dict) -> Path:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class TestComments:
    def test_comments_land_in_dollar_key(self, tmp_path: Path) -> None:
        src = tmp_path / "c.xml"
        src.write_text(XML_WITH_COMMENTS, encoding="utf-8")
        data = read_json(tmp_path, src)
        assert data["config"]["$comments"] == ["顶层说明：服务端口"], data
        assert data["config"]["server"]["$comments"] == ["逐项说明：主机名"]

    def test_comments_do_not_pollute_values(self, tmp_path: Path) -> None:
        src = tmp_path / "c.xml"
        src.write_text(XML_WITH_COMMENTS, encoding="utf-8")
        data = read_json(tmp_path, src)["config"]
        assert data["server"]["port"] == 8080
        assert data["server"]["host"] == "localhost"

    def test_comments_written_back(self, tmp_path: Path) -> None:
        src = tmp_path / "c.xml"
        src.write_text(XML_WITH_COMMENTS, encoding="utf-8")
        payload = read_json(tmp_path, src)
        back = convert(tmp_path, write_json(tmp_path / "c.json", payload), "xml")
        text = back.read_text(encoding="utf-8")
        assert "<!-- 顶层说明：服务端口 -->" in text, text
        assert "<!-- 逐项说明：主机名 -->" in text, text

    def test_comment_position_is_before_first_child(self, tmp_path: Path) -> None:
        # 固有边界：只能回到宿主元素的第一个子节点之前，不能精确到原位置
        src = tmp_path / "c.xml"
        src.write_text(XML_WITH_COMMENTS, encoding="utf-8")
        payload = read_json(tmp_path, src)
        text = convert(tmp_path, write_json(tmp_path / "c.json", payload),
                       "xml").read_text(encoding="utf-8")
        server = text.split("<server>", 1)[1]
        assert server.index("<!-- 逐项说明：主机名 -->") < server.index("<port>")

    def test_roundtrip_stable(self, tmp_path: Path) -> None:
        src = tmp_path / "c.xml"
        src.write_text(XML_WITH_COMMENTS, encoding="utf-8")
        payload = read_json(tmp_path, src)
        once = convert(tmp_path, write_json(tmp_path / "c.json", payload), "xml")
        again = read_json(tmp_path, once)
        assert again == payload

    def test_illegal_double_dash_is_neutralized(self, tmp_path: Path) -> None:
        # XML 注释里不能出现 "--"，JSON 里手写的注释文本可能带，必须净化
        payload = {"root": {"$comments": ["a -- b -"], "v": 1}}
        text = convert(tmp_path, write_json(tmp_path / "n.json", payload),
                       "xml").read_text(encoding="utf-8")
        body = text.split("<!--", 1)[1].split("-->", 1)[0]
        assert "--" not in body, text
        assert "a - - b" in body, body

    def test_comment_only_element_survives(self, tmp_path: Path) -> None:
        src = tmp_path / "only.xml"
        src.write_text("<r><e><!-- 只有注释 --></e></r>", encoding="utf-8")
        payload = read_json(tmp_path, src)
        assert payload["r"]["e"]["$comments"] == ["只有注释"]
        text = convert(tmp_path, write_json(tmp_path / "only.json", payload),
                       "xml").read_text(encoding="utf-8")
        assert "<!-- 只有注释 -->" in text

    def test_dollar_comments_not_treated_as_element(self, tmp_path: Path) -> None:
        # $ 前缀的键是保留名，不能被当成子元素标签写出去
        payload = {"root": {"$comments": ["说明"], "v": 1}}
        text = convert(tmp_path, write_json(tmp_path / "d.json", payload),
                       "xml").read_text(encoding="utf-8")
        assert "$comments" not in text, text
        assert "<v>1</v>" in text


class TestCData:
    def test_cdata_text_parsed_as_plain_value(self, tmp_path: Path) -> None:
        src = tmp_path / "s.xml"
        src.write_text(XML_WITH_CDATA, encoding="utf-8")
        data = read_json(tmp_path, src)
        script = data["xsl:stylesheet"]["xsl:template"]["script"]
        assert "a < b && c > d" in script
        assert '"x & y"' in script
        assert "<![CDATA[" not in script   # 标记不该进 JSON 值

    def test_cdata_written_back_as_cdata(self, tmp_path: Path) -> None:
        src = tmp_path / "s.xml"
        src.write_text(XML_WITH_CDATA, encoding="utf-8")
        payload = read_json(tmp_path, src)
        text = convert(tmp_path, write_json(tmp_path / "s.json", payload),
                       "xml").read_text(encoding="utf-8")
        assert "<![CDATA[" in text, text
        assert "a < b && c > d" in text
        # CDATA 段里的内容不能被再次转义
        assert "&lt;" not in text.split("<![CDATA[")[1].split("]]>")[0]

    def test_ordinary_text_still_escaped(self, tmp_path: Path) -> None:
        src = tmp_path / "s.xml"
        src.write_text(XML_WITH_CDATA, encoding="utf-8")
        payload = read_json(tmp_path, src)
        text = convert(tmp_path, write_json(tmp_path / "s.json", payload),
                       "xml").read_text(encoding="utf-8")
        plain = text.split("<plain>", 1)[1].split("</plain>", 1)[0]
        assert plain == "a &amp; b", plain   # 普通文本照常转义，不是 CDATA

    def test_cdata_roundtrip_stable(self, tmp_path: Path) -> None:
        src = tmp_path / "s.xml"
        src.write_text(XML_WITH_CDATA, encoding="utf-8")
        payload = read_json(tmp_path, src)
        once = convert(tmp_path, write_json(tmp_path / "s.json", payload), "xml")
        assert read_json(tmp_path, once) == payload

    def test_no_cdata_marker_leaks_into_yaml(self, tmp_path: Path) -> None:
        # 转 YAML/TOML 时不能把内部占位符带出去
        src = tmp_path / "s.xml"
        src.write_text(XML_WITH_CDATA, encoding="utf-8")
        text = convert(tmp_path, src, "yaml").read_text(encoding="utf-8")
        assert "\ue000" not in text and "\ue001" not in text, text
        assert "a < b && c > d" in text
