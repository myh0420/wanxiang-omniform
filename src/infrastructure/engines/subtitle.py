"""字幕引擎：SRT / WebVTT / ASS 互转。

只做“文本字幕”的格式转换，不处理位图字幕（PGS/DVD），也不负责把字幕
混流进视频。解析时统一成 Cue 列表，输出时再按目标格式重新编号和排版，
避免直接做字符串替换导致时间轴错位。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from domain.model import Job, Result


class _SubtitleProblem(Exception):
    pass


@dataclass
class _Cue:
    start: float
    end: float
    text: str


_TIME_RE = re.compile(r"^\s*(\d+):(\d{1,2}):(\d{1,2})(?:[.,](\d{1,3}))?\s*$")
_SHORT_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{1,2})(?:[.,](\d{1,3}))?\s*$")
_ASS_TAG_RE = re.compile(r"\{[^}]*\}")


def _parse_time(raw: str) -> float:
    text = (raw or "").strip().replace(",", ".")
    match = _TIME_RE.match(text)
    if match:
        h, m, s, frac = match.groups()
    else:
        short = _SHORT_TIME_RE.match(text)
        if not short:
            raise _SubtitleProblem(f"无法识别的时间码：{raw!r}")
        h = "0"
        m, s, frac = short.groups()
    seconds = int(h) * 3600 + int(m) * 60 + int(s)
    if frac:
        seconds += int(frac.ljust(3, "0")[:3]) / 1000
    return float(seconds)


def _fmt_srt(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _fmt_vtt(seconds: float) -> str:
    return _fmt_srt(seconds).replace(",", ".")


def _fmt_ass(seconds: float) -> str:
    cs = max(0, int(round(seconds * 100)))
    h, rem = divmod(cs, 360_000)
    m, rem = divmod(rem, 6_000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    # UTF-16 只在有 BOM 时尝试：无 BOM 的 GBK 文本按 utf-16 解会得到乱码
    encodings = ("utf-8-sig", "utf-16", "gb18030") if data[:2] in (
        b"\xff\xfe", b"\xfe\xff"
    ) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _clean_vtt_text(text: str) -> str:
    """去掉 VTT 的 cue 标签/时间戳，保留 SRT 也支持的粗体斜体下划线。"""
    text = re.sub(r"<(?!/?(?:i|b|u)\b)[^>]*>", "", text)
    return re.sub(r"\d{2}:\d{2}(?::\d{2})?\.\d{3}", "", text)


def _parse_srt(text: str) -> list[_Cue]:
    cues: list[_Cue] = []
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    for block in blocks:
        lines = [line.rstrip() for line in block.split("\n")]
        if not lines or not any(line.strip() for line in lines):
            continue
        timeline_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timeline_index is None:
            continue
        left, right = lines[timeline_index].split("-->", 1)
        start = _parse_time(left)
        end = _parse_time(right.strip().split()[0] if right.strip() else "")
        body = "\n".join(lines[timeline_index + 1:]).strip()
        if end <= start:
            raise _SubtitleProblem("字幕时间轴结束时间不大于开始时间")
        cues.append(_Cue(start, end, body))
    return cues


def _parse_vtt(text: str) -> list[_Cue]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", normalized)
    cues: list[_Cue] = []
    for block in blocks:
        lines = [line.rstrip() for line in block.split("\n")]
        if not lines:
            continue
        first = lines[0].strip().upper()
        if first.startswith("WEBVTT"):
            # 头块可能带 Kind/Language 等元数据，没有时间轴就跳过
            if not any("-->" in line for line in lines):
                continue
        if first in ("NOTE", "STYLE", "REGION") or first.startswith("NOTE "):
            continue
        timeline_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timeline_index is None:
            continue
        left, right = lines[timeline_index].split("-->", 1)
        end_token = right.strip().split()[0] if right.strip() else ""
        start = _parse_time(left)
        end = _parse_time(end_token)
        body = "\n".join(lines[timeline_index + 1:]).strip()
        if end <= start:
            raise _SubtitleProblem("字幕时间轴结束时间不大于开始时间")
        cues.append(_Cue(start, end, _clean_vtt_text(body).strip()))
    return cues


def _parse_ass(text: str) -> list[_Cue]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    in_events = False
    fields: list[str] = []
    cues: list[_Cue] = []
    for line in lines:
        stripped = line.strip()
        if stripped.lower() == "[events]":
            in_events = True
            continue
        if in_events and stripped.startswith("[") and stripped.endswith("]"):
            in_events = False
        if not in_events:
            continue
        if stripped.lower().startswith("format:"):
            fields = [part.strip() for part in stripped.split(":", 1)[1].split(",")]
            continue
        if not stripped.lower().startswith("dialogue:"):
            continue
        if not fields:
            raise _SubtitleProblem("ASS 的 [Events] 缺少 Format 行")
        values = stripped.split(":", 1)[1].split(",", len(fields) - 1)
        if len(values) < len(fields):
            values += [""] * (len(fields) - len(values))
        row = dict(zip(fields, values, strict=True))
        start = _parse_time(row.get("Start", ""))
        end = _parse_time(row.get("End", ""))
        body = _ASS_TAG_RE.sub("", row.get("Text", ""))
        body = body.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
        if end <= start:
            raise _SubtitleProblem("ASS 字幕结束时间不大于开始时间")
        cues.append(_Cue(start, end, body.strip()))
    return cues


def _render_srt(cues: list[_Cue]) -> str:
    parts = []
    for index, cue in enumerate(cues, start=1):
        parts.append(f"{index}\n{_fmt_srt(cue.start)} --> {_fmt_srt(cue.end)}\n{cue.text}")
    return "\n\n".join(parts) + "\n"


def _render_vtt(cues: list[_Cue]) -> str:
    parts = ["WEBVTT"]
    for cue in cues:
        parts.append(f"{_fmt_vtt(cue.start)} --> {_fmt_vtt(cue.end)}\n{cue.text}")
    return "\n\n".join(parts) + "\n"


_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,1,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _render_ass(cues: list[_Cue]) -> str:
    rows = []
    for cue in cues:
        body = cue.text.replace("\n", "\\N")
        rows.append(
            f"Dialogue: 0,{_fmt_ass(cue.start)},{_fmt_ass(cue.end)},"
            f"Default,,0,0,0,,{body}"
        )
    return _ASS_HEADER + "\n".join(rows) + "\n"


class SubtitleEngine:
    """字幕引擎：解析 → 统一 Cue → 按目标格式输出。"""

    def available(self) -> bool:
        return True

    def run(self, job: Job, preset: dict, output: object) -> Result:
        src = Path(job.primary_source)
        target = job.target_format.ext.lower()
        try:
            raw = _read_text(src)
            source_ext = (preset.get("src_ext") or src.suffix.lstrip(".")).lower()
            if source_ext == "srt":
                cues = _parse_srt(raw)
            elif source_ext == "vtt":
                cues = _parse_vtt(raw)
            elif source_ext in ("ass", "ssa"):
                cues = _parse_ass(raw)
            else:
                # 扩展名不可信时按内容嗅探，避免 .txt 改名后直接拒绝
                if raw.lstrip().upper().startswith("WEBVTT"):
                    cues = _parse_vtt(raw)
                elif "[SCRIPT INFO]" in raw.upper():
                    cues = _parse_ass(raw)
                else:
                    cues = _parse_srt(raw)
            if not cues:
                return Result.failure("没有解析到任何字幕条目，请检查文件内容。")
            if target == "srt":
                rendered = _render_srt(cues)
            elif target == "vtt":
                rendered = _render_vtt(cues)
            elif target == "ass":
                rendered = _render_ass(cues)
            else:
                return Result.failure(f"不支持的字幕目标格式：{target}")

            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(rendered, encoding="utf-8")
            job.progress = 1.0
            return Result.success(output)
        except _SubtitleProblem as exc:
            return Result.failure(f"字幕解析失败：{exc}")
        except OSError as exc:
            return Result.failure(f"字幕文件读取/写入失败：{exc}")
        except Exception as exc:
            return Result.failure(f"字幕转换失败：{type(exc).__name__}: {exc}")
