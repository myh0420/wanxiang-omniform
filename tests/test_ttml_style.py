"""TTML 的样式与位置保真：tts:color / fontWeight / fontStyle / textDecoration
以及 tts:textAlign + tts:displayAlign ↔ 内部的 <b>/<i>/<u>/<c.xxxxxx> 与 \\anN。

这条链路以前只搬纯文本：TTML 里的 <span tts:color> 被 html.escape 成字面
标签文本，转 SRT 会看见一堆 `<span tts:color=...>` 明文；位置也整体丢失。
这里锁住三件事——读得出来、写得回去、跨格式（SRT/VTT/ASS）不丢。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.engines.subtitle import (  # noqa: E402
    _parse_ttml,
    _render_ass,
    _render_srt,
    _render_ttml,
    _render_vtt,
    _ttml_align,
    _ttml_colour,
)

HEAD = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<tt xmlns="http://www.w3.org/ns/ttml" '
    'xmlns:tts="http://www.w3.org/ns/ttml#styling" xml:lang="zh">\n'
    "  <body><div>\n{}\n  </div></body>\n</tt>\n"
)


def parse_one(inner: str):
    cues = _parse_ttml(HEAD.format(inner))
    assert len(cues) == 1, cues
    return cues[0]


class TestColour:
    def test_hex_and_short_hex(self):
        assert _ttml_colour("#FF0000") == "#ff0000"
        assert _ttml_colour("#F00") == "#ff0000"
        assert _ttml_colour("#0f8") == "#00ff88"

    def test_named_colours(self):
        assert _ttml_colour("red") == "#ff0000"
        assert _ttml_colour("Lime") == "#00ff00"
        assert _ttml_colour("yellow") == "#ffff00"

    def test_white_is_no_colour(self):
        # 白色是字幕默认色，当成"没指定"，否则每条都要包一层无意义的标签
        assert _ttml_colour("#ffffff") == ""
        assert _ttml_colour("white") == ""

    def test_unknown_is_ignored(self):
        # rgb()/rgba() 不猜，宁可没颜色也别猜错
        assert _ttml_colour("rgb(255,0,0)") == ""
        assert _ttml_colour("currentColor") == ""
        assert _ttml_colour("#12") == ""


class TestAlign:
    def test_absent_means_default(self):
        assert _ttml_align({}) == 0

    def test_bottom_row(self):
        assert _ttml_align({"tts:textAlign": "left"}) == 1
        assert _ttml_align({"tts:textAlign": "center"}) == 2
        assert _ttml_align({"tts:textAlign": "right"}) == 3

    def test_middle_and_top(self):
        assert _ttml_align({"tts:displayAlign": "center",
                            "tts:textAlign": "center"}) == 5
        assert _ttml_align({"tts:displayAlign": "before",
                            "tts:textAlign": "right"}) == 9

    def test_start_end_aliases(self):
        assert _ttml_align({"tts:textAlign": "start"}) == 1
        assert _ttml_align({"tts:textAlign": "end"}) == 3

    def test_namespaced_keys(self):
        # 真实文件里属性名带命名空间 URI，键不会长成 "tts:textAlign"
        key = "{http://www.w3.org/ns/ttml#styling}textAlign"
        assert _ttml_align({key: "right"}) == 3


class TestParse:
    def test_span_styles_become_inline_tags(self):
        cue = parse_one(
            '<p begin="1s" end="3s">'
            '<span tts:color="#ff0000" tts:fontWeight="bold">红粗</span>普通</p>'
        )
        assert cue.text == "<c.ff0000><b>红粗</b></c>普通", cue.text

    def test_italic_and_underline(self):
        cue = parse_one(
            '<p begin="1s" end="3s">'
            '<span tts:fontStyle="italic">斜</span>'
            '<span tts:textDecoration="underline">下</span></p>'
        )
        assert cue.text == "<i>斜</i><u>下</u>", cue.text

    def test_plain_attribute_colour_also_works(self):
        # 有些工具直接写 color="red" 而不带 tts 前缀
        cue = parse_one('<p begin="1s" end="3s" color="red">红</p>')
        assert "<c.ff0000>" in cue.text, cue.text

    def test_other_namespaces_are_not_style(self):
        cue = parse_one(
            '<p begin="1s" end="3s">'
            '<span xmlns:x="http://example.com/x" x:color="#ff0000">文字</span></p>'
        )
        assert cue.text == "文字", cue.text

    def test_align_read_from_p(self):
        cue = parse_one('<p begin="1s" end="3s" tts:textAlign="right" '
                        'tts:displayAlign="before">顶部右</p>')
        assert cue.align == 9

    def test_no_align_stays_zero(self):
        cue = parse_one('<p begin="1s" end="3s">普通</p>')
        assert cue.align == 0


class TestRender:
    def test_span_written_back(self):
        cue = parse_one('<p begin="1s" end="3s">'
                        '<span tts:color="#ff0000" tts:fontWeight="bold">红</span></p>')
        out = _render_ttml([cue])
        assert '<span tts:color="#ff0000">' in out, out
        assert '<span tts:fontWeight="bold">' in out, out
        assert 'xmlns:tts="http://www.w3.org/ns/ttml#styling"' in out

    def test_tts_namespace_declared_even_without_styles(self):
        # 没有样式也要声明 tts，否则以后手改文件加 tts:* 会立刻非法
        out = _render_ttml(_parse_ttml(HEAD.format('<p begin="1s" end="2s">文字</p>')))
        assert 'xmlns:tts=' in out

    def test_plain_text_is_escaped_not_used_as_tags(self):
        out = _render_ttml(_parse_ttml(HEAD.format(
            '<p begin="1s" end="2s">a &amp; b &lt; c</p>')))
        assert "a &amp; b &lt; c" in out, out

    def test_layout_attrs_only_when_needed(self):
        cue = parse_one('<p begin="1s" end="3s" tts:displayAlign="before" '
                        'tts:textAlign="right">顶端</p>')
        out = _render_ttml([cue])
        assert 'tts:textAlign="right"' in out
        assert 'tts:displayAlign="before"' in out
        # 底部居中（ASS 的 2）是默认位置，不写，免得每条都挂两个属性
        plain = _render_ttml(_parse_ttml(HEAD.format(
            '<p begin="1s" end="3s" tts:textAlign="center">居中</p>')))
        assert "tts:textAlign" not in plain, plain

    def test_round_trip_stable(self):
        original = HEAD.format(
            '<p begin="00:00:01.000" end="00:00:03.000" tts:textAlign="right" '
            'tts:displayAlign="before">'
            '<span tts:color="#ff0000" tts:fontWeight="bold">红粗</span>普通</p>'
        )
        once = _parse_ttml(original)
        twice = _parse_ttml(_render_ttml(once))
        assert [(c.start, c.end, c.text, c.align) for c in once] == [
            (c.start, c.end, c.text, c.align) for c in twice
        ], [(c.text, c.align) for c in twice]

    def test_unclosed_inline_tag_is_closed(self):
        # 内部标签理论上都是闭合的，但手改过的文件可能不是——输出必须合法
        from infrastructure.engines.subtitle import _Cue  # noqa: PLC0415

        out = _render_ttml([_Cue(1.0, 2.0, "<b>没闭合")])
        assert out.count("<span") == out.count("</span>"), out


class TestCrossFormat:
    def test_srt_keeps_bold_and_position(self):
        cue = parse_one('<p begin="1s" end="3s" tts:displayAlign="before" '
                        'tts:textAlign="right">'
                        '<span tts:fontWeight="bold">粗</span></p>')
        srt = _render_srt([cue])
        assert "{\\an9}" in srt, srt
        assert "<b>粗</b>" in srt, srt
        assert "span" not in srt, srt

    def test_vtt_gets_style_block(self):
        cue = parse_one('<p begin="1s" end="3s">'
                        '<span tts:color="#ff0000">红</span></p>')
        vtt = _render_vtt([cue])
        assert "::cue(.ff0000) { color: #ff0000; }" in vtt, vtt
        assert "<c.ff0000>红</c>" in vtt, vtt

    def test_ass_gets_override_tags(self):
        cue = parse_one('<p begin="1s" end="3s" tts:textAlign="right">'
                        '<span tts:color="#00ff00" tts:fontStyle="italic">绿斜</span></p>')
        ass = _render_ass([cue])
        assert "{\\an3}" in ass, ass
        assert "\\c&H00FF00&" in ass, ass
        assert "\\i1" in ass, ass

    @pytest.mark.parametrize("renderer", [_render_srt, _render_vtt, _render_ass])
    def test_no_raw_span_leaks_into_other_formats(self, renderer):
        cue = parse_one('<p begin="1s" end="3s">'
                        '<span tts:color="#ff0000">红</span></p>')
        assert "tts:" not in renderer([cue])


DOC = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<tt xmlns="http://www.w3.org/ns/ttml" '
    'xmlns:tts="http://www.w3.org/ns/ttml#styling" xml:lang="zh">\n'
    "  <head><styling>\n{defs}\n  </styling></head>\n"
    "  <body><div>\n{cues}\n  </div></body>\n</tt>\n"
)


def parse_with(defs: str, cues: str):
    return _parse_ttml(DOC.format(defs=defs, cues=cues))


class TestReferences:
    """<style>/<region> 定义与 style=/region= 引用：规范里这才是样式的常见写法。"""

    def test_style_reference_applies(self):
        cues = parse_with(
            '<style xml:id="s1" tts:color="#ff0000" tts:fontWeight="bold"/>',
            '<p begin="00:00:01.000" end="00:00:03.000" style="s1">引用样式</p>')
        assert cues[0].text == "<c.ff0000><b>引用样式</b></c>"

    def test_region_reference_gives_position(self):
        cues = parse_with(
            '<region xml:id="r1" tts:textAlign="right" tts:displayAlign="before"/>',
            '<p begin="00:00:01.000" end="00:00:03.000" region="r1">区域右上</p>')
        assert cues[0].align == 9

    def test_own_attribute_beats_region(self):
        cues = parse_with(
            '<region xml:id="r1" tts:textAlign="right" tts:displayAlign="before"/>',
            '<p begin="00:00:01.000" end="00:00:03.000" region="r1" '
            'tts:textAlign="center">自己写的中</p>')
        # 自己的 textAlign 覆盖区域，垂直仍取区域 before → 8
        assert cues[0].align == 8

    def test_multiple_style_refs_last_wins(self):
        cues = parse_with(
            '<style xml:id="a" tts:color="#ff0000"/>'
            '<style xml:id="b" tts:color="#0000ff"/>',
            '<p begin="00:00:01.000" end="00:00:03.000" style="a b">后者优先</p>')
        assert cues[0].text == "<c.0000ff>后者优先</c>"

    def test_style_chain_inherits(self):
        cues = parse_with(
            '<style xml:id="base" tts:color="#00ff00" tts:fontStyle="italic"/>'
            '<style xml:id="child" style="base" tts:fontStyle="normal"/>',
            '<p begin="00:00:01.000" end="00:00:03.000" style="child">继承</p>')
        # 颜色继承自 base，斜体被 child 关掉
        assert cues[0].text == "<c.00ff00>继承</c>"

    def test_style_cycle_does_not_hang(self):
        cues = parse_with(
            '<style xml:id="a" style="b" tts:color="#ff0000"/>'
            '<style xml:id="b" style="a" tts:color="#0000ff"/>',
            '<p begin="00:00:01.000" end="00:00:03.000" style="a">成环</p>')
        assert "成环" in cues[0].text

    def test_unknown_reference_is_ignored(self):
        cues = parse_with(
            '<region xml:id="r1" tts:textAlign="left"/>',
            '<p begin="00:00:01.000" end="00:00:03.000" style="没有这个">无定义</p>')
        assert cues[0].text == "无定义"
        assert cues[0].align == 0

    def test_span_style_reference(self):
        cues = parse_with(
            '<style xml:id="hl" tts:color="#ffff00" tts:textDecoration="underline"/>',
            '<p begin="00:00:01.000" end="00:00:03.000">'
            '前<span style="hl">高亮</span>后</p>')
        assert cues[0].text == "前<c.ffff00><u>高亮</u></c>后"
