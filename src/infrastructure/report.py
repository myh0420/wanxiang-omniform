"""批量转换报告：把一串任务归一成表，渲染成 Markdown / CSV / JSON。

只做结构与排版，不碰词条：列名、状态名、统计句都由调用方按当前语言传进来。
这样 CLI 与网页端能出一致的三列口径，又不必为了同一份报告写两遍本地化。

「跳过」单独成一类——它的任务状态是 done（产物确实在，用户要能拿到路径），
但在报告里必须和「真转换过」分开，否则重跑一批的收益看不出来。
"""
from __future__ import annotations

import csv
import io
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

KINDS = ("done", "skipped", "failed", "canceled")

# 报告里的一行：都用字符串存，渲染时不必再考虑类型
COLUMNS = ("source", "target", "kind", "output", "duration", "detail")


@dataclass
class ReportRow:
    source: str = ""
    target: str = ""
    kind: str = "done"
    output: str = ""
    duration: float | None = None
    detail: str = ""

    def as_dict(self) -> dict:
        return {key: getattr(self, key) for key in COLUMNS}


@dataclass
class Report:
    rows: list[ReportRow] = field(default_factory=list)
    generated_at: float = field(default_factory=time.time)

    def summary(self) -> dict:
        counts = {kind: 0 for kind in KINDS}
        total_seconds = 0.0
        for row in self.rows:
            counts[row.kind] = counts.get(row.kind, 0) + 1
            if row.duration:
                total_seconds += float(row.duration)
        return {
            "total": len(self.rows),
            "done": counts["done"],
            "skipped": counts["skipped"],
            "failed": counts["failed"],
            "canceled": counts["canceled"],
            "duration": round(total_seconds, 1),
        }

    # ---- 渲染 ----
    def as_markdown(self, labels: dict) -> str:
        summary = self.summary()
        lines = [
            f"# {labels['title']}",
            "",
            labels["generated"].format(
                time=time.strftime("%Y-%m-%d %H:%M:%S",
                                   time.localtime(self.generated_at))),
            "",
            labels["summary"].format(**summary),
            "",
        ]
        if not self.rows:
            lines.append(labels["empty"])
            lines.append("")
            return "\n".join(lines)
        lines.append("| " + " | ".join([
            labels["col_source"], labels["col_target"], labels["col_status"],
            labels["col_output"], labels["col_duration"], labels["col_detail"],
        ]) + " |")
        lines.append("|" + "|".join([" --- "] * 6) + "|")
        for row in self.rows:
            lines.append("| " + " | ".join([
                _cell(row.source), _cell(row.target),
                _cell(labels.get(f"status_{row.kind}", row.kind)),
                _cell(row.output or "—"),
                _cell(_duration_text(row.duration)),
                _cell(row.detail or "—"),
            ]) + " |")
        lines.append("")
        return "\n".join(lines)

    def as_csv(self, labels: dict) -> str:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow([labels["col_source"], labels["col_target"],
                         labels["col_status"], labels["col_output"],
                         labels["col_duration"], labels["col_detail"]])
        for row in self.rows:
            writer.writerow([
                row.source, row.target,
                labels.get(f"status_{row.kind}", row.kind),
                row.output, _duration_text(row.duration), row.detail,
            ])
        return buffer.getvalue()

    def as_json(self) -> str:
        payload = {
            "generated_at": time.strftime(
                "%Y-%m-%dT%H:%M:%S", time.localtime(self.generated_at)),
            "summary": self.summary(),
            "rows": [{**row.as_dict(),
                      "duration": _duration_text(row.duration),
                      "duration_seconds": row.duration}
                     for row in self.rows],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def render(self, fmt: str, labels: dict) -> str:
        if fmt == "csv":
            return self.as_csv(labels)
        if fmt == "json":
            return self.as_json()
        return self.as_markdown(labels)

    def save(self, path: Path, labels: dict) -> Path:
        path = Path(path).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        fmt = format_for(path)
        # 带 BOM 的 CSV 才能让 Excel 直接认出 UTF-8（否则中文列名变乱码）
        text = self.render(fmt, labels)
        if fmt == "csv":
            text = "\ufeff" + text
        path.write_text(text, encoding="utf-8")
        return path


def format_for(path: Path) -> str:
    """按扩展名挑格式；不认识的按 Markdown 写，总比什么都不生成强。"""
    suffix = Path(path).suffix.lower().lstrip(".")
    return suffix if suffix in ("md", "csv", "json") else "md"


def row_from_job(job_id: str, job, detail: str = "") -> ReportRow:
    """把一只任务拍成报告行。

    detail 由调用方给（失败原因 / 跳过说明的本地化文本）：报告层不懂词条。
    「跳过」靠 note_code 认，状态仍算 done——报告里单独计数，但不改任务结论。
    """
    status = str(getattr(job, "status", "") or "")
    # 取消落的是 failed + common.canceled（队列层故意不另立状态，免得污染
    # 历史与成功/失败统计），报告里必须按「取消」归：否则用户按 Ctrl+C 停下，
    # 报告写成「失败 3 个」还催他重跑这 3 个，等于把人的主动决定当故障。
    canceled = getattr(job, "error_code", None) == "common.canceled"
    if status == "failed" and not canceled:
        kind = "failed"
    elif status == "failed" or status in ("canceled", "pending", "running"):
        kind = "canceled"
    elif getattr(job, "note_code", None) == "job.skipped":
        kind = "skipped"
    else:
        kind = "done"

    duration = None
    started = getattr(job, "started_at", None)
    if started:
        finished = getattr(job, "finished_at", None) or time.time()
        duration = max(0.0, float(finished) - float(started))

    output = getattr(job, "output", None)
    target = getattr(job, "target_format", None)
    source = getattr(job, "primary_source", None)
    return ReportRow(
        source=str(source) if source else job_id,
        target=getattr(target, "ext", "") or "",
        kind=kind,
        output=str(output) if output else "",
        duration=duration,
        detail=str(detail or ""),
    )



def _cell(text: str) -> str:
    """表格单元格里不能有换行与竖线，否则一行会撑破表。"""
    return str(text or "").replace("|", "\\|").replace("\n", " ").strip() or "—"


def _duration_text(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    seconds = float(seconds)
    if seconds < 1:
        return f"{seconds * 1000:.0f} ms"
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, rest = divmod(seconds, 60)
    return f"{int(minutes)} min {rest:.0f} s"
