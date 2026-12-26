"""U3：ASS 样式 / 颜色 / 位置在字幕互转里的保真范围。

ASS 是唯一能表达"这条字幕是粗体黄字、放在顶部"的常见文本字幕格式；
以前解析时把所有 {...} 覆盖标签整段删掉，转成 SRT 就只剩一行白字。
这里钉住能在 SRT / VTT 里表达的部分（b/i/u、颜色、\\anN 位置），
以及从 SRT / VTT 回写 ASS 时这些信息能变回覆盖标签。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from domain.model import Format, Job  # noqa: E402
from infrastructure.engines.subtitle import SubtitleEngine  # noqa: E402

ASS_SRC = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H0000FFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,1,8,10,10,10,1
Style: Plain,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,1,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,整条粗体黄字顶对齐
Dialogue: 0,0:00:03.50,0:00:06.00,Plain,,0,0,0,,普通{\\i1}斜体{\\i0}与{\\c&H0000FF&}红字{\\c&HFFFFFF&}\\N第二行
Dialogue: 0,0:00:06.50,0:00:09.00,Plain,,0,0,0,,{\\an3}右下角{\\u1}下划线{\\u0}
"""


def convert(tmp_path: Path, src: Path, target: str) -> str:
    out = tmp_path / f"{src.stem}.{target}"
    job = Job(sources=[src], target_format=Format(target, "subtitle"))
    result = SubtitleEngine().run(
        job, {"src_ext": src.suffix.lstrip(".")}, out)
    assert result.ok, result.error
    return out.read_text(encoding="utf-8")


def styled_ass(tmp_path: Path) -> Path:
    src = tmp_path / "styled.ass"
    src.write_text(ASS_SRC, encoding="utf-8")
    return src


def test_ass_to_srt_keeps_bold_from_style(tmp_path: Path) -> None:
    text = convert(tmp_path, styled_ass(tmp_path), "srt")
    assert "<b>整条粗体黄字顶对齐</b>" in text


def test_ass_to_srt_keeps_alignment(tmp_path: Path) -> None:
    text = convert(tmp_path, styled_ass(tmp_path), "srt")
    assert "{\\an8}" in text          # 样式里的顶部居中
    assert "{\\an3}" in text          # 行内覆盖标签的右下角


def test_ass_to_srt_keeps_inline_italic_and_underline(tmp_path: Path) -> None:
    text = convert(tmp_path, styled_ass(tmp_path), "srt")
    assert "<i>斜体</i>" in text
    assert "<u>下划线</u>" in text


def test_ass_to_srt_drops_colour_only(tmp_path: Path) -> None:
    """SRT 没有颜色表达，颜色类要剥掉但文字必须留下。"""
    text = convert(tmp_path, styled_ass(tmp_path), "srt")
    assert "红字" in text
    assert "<c." not in text


def test_ass_to_vtt_writes_style_block(tmp_path: Path) -> None:
    text = convert(tmp_path, styled_ass(tmp_path), "vtt")
    assert "STYLE" in text
    assert "::cue(.ffff00) { color: #ffff00; }" in text
    assert "<c.ff0000>" in text


def test_ass_to_vtt_writes_cue_settings(tmp_path: Path) -> None:
    text = convert(tmp_path, styled_ass(tmp_path), "vtt")
    assert "line:0% align:center" in text       # \an8
    assert "align:right" in text                # \an3


def test_ass_to_vtt_has_no_ass_tags_left(tmp_path: Path) -> None:
    text = convert(tmp_path, styled_ass(tmp_path), "vtt")
    assert "{\\" not in text


def test_vtt_to_ass_writes_overlay_tags(tmp_path: Path) -> None:
    vtt = tmp_path / "styled.vtt"
    vtt.write_text(
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:03.000 line:0% align:center\n"
        "<c.ff0000><b>红字加粗</b></c>\n\n"
        "00:00:04.000 --> 00:00:06.000 align:right\n"
        "<i>斜体</i>普通\n",
        encoding="utf-8")
    text = convert(tmp_path, vtt, "ass")
    assert "{\\b1}" in text and "{\\b0}" in text
    assert "{\\i1}" in text
    assert "{\\c&H0000FF&}" in text
    assert "{\\an8}" in text
    assert "{\\an3}" in text
    assert "<b>" not in text and "<c." not in text


def test_srt_to_ass_writes_overlay_tags(tmp_path: Path) -> None:
    srt = tmp_path / "styled.srt"
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\n"
        "{\\an8}<b>粗体</b>与<i>斜体</i>\n",
        encoding="utf-8")
    text = convert(tmp_path, srt, "ass")
    assert "{\\an8}" in text
    assert "{\\b1}粗体{\\b0}" in text
    assert "{\\i1}斜体{\\i0}" in text


def test_plain_subtitle_stays_plain(tmp_path: Path) -> None:
    """没有任何样式时不许凭空加标签，否则每条字幕都会被污染。"""
    srt = tmp_path / "plain.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\n普通一行\n", encoding="utf-8")
    assert convert(tmp_path, srt, "ass").count("{\\b") == 0
    assert "<" not in convert(tmp_path, srt, "vtt")


def test_srt_an_tag_becomes_alignment_not_text(tmp_path: Path) -> None:
    """SRT 里被工具塞进来的 {\\an9} 要当对齐读，不许当正文字符带进 TTML。"""
    srt = tmp_path / "an.srt"
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:03,000\n{\\an9}<b>右上</b>文字\n"
        "2\n00:00:04,000 --> 00:00:06,000\n{\\an5}中间\n",
        encoding="utf-8")
    text = convert(tmp_path, srt, "ttml")
    assert "{\\an9}" not in text
    assert "{\\an5}" not in text
    assert 'tts:textAlign="right"' in text and 'tts:displayAlign="before"' in text
    assert "右上" in text


def test_srt_an_tag_round_trips_through_vtt(tmp_path: Path) -> None:
    srt = tmp_path / "an.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,000\n{\\an7}左上\n", encoding="utf-8")
    text = convert(tmp_path, srt, "vtt")
    assert "align:left" in text and "line:0%" in text
    assert "{\\an" not in text
