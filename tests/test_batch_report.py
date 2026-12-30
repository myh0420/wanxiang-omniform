"""批量转换报告的结构与排版（1.65.0）。

报告层只管结构与排版，不碰词条：这里用一组固定标签验证四件事——

1. 五种任务状态（成功/跳过/失败/取消/运行中）分类不串；
2. 统计口径：跳过不计进失败，也不算进成功；
3. Markdown 表格不会因为单元格里的竖线或换行被撑破；
4. CSV 带 BOM、列数恒定，JSON 字段稳定（脚本可以直接读）。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from infrastructure.report import Report, ReportRow, format_for, row_from_job  # noqa: E402

checks = 0

LABELS = {
    "title": "批量转换报告", "generated": "生成时间：{time}",
    "summary": "共 {total} 个任务：成功 {done}、跳过 {skipped}、失败 {failed}、"
               "取消 {canceled}；总用时 {duration} 秒",
    "empty": "这一批没有任务。",
    "col_source": "源文件", "col_target": "目标", "col_status": "状态",
    "col_output": "产物", "col_duration": "用时", "col_detail": "说明",
    "status_done": "成功", "status_skipped": "跳过",
    "status_failed": "失败", "status_canceled": "未完成",
}


def check(label: str, ok: bool, detail: object = "") -> None:
    global checks
    checks += 1
    if not ok:
        raise AssertionError(f"{label}：{detail}")
    print(f"  ✓ {label}")


class FakeJob:
    def __init__(self, status="done", note=None, output="out.txt",
                 started=100.0, finished=101.5):
        self.status = status
        self.note_code = note
        self.output = Path(output) if output else None
        self.started_at = started
        self.finished_at = finished
        self.sources = [Path("src.txt")]
        self.target_format = type("F", (), {"ext": "txt", "category": "document"})()

    @property
    def primary_source(self):
        return self.sources[0]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="omniform-report-"))
    try:
        # 1. 分类：note_code=job.skipped 才算跳过，状态仍是 done
        check("成功", row_from_job("j1", FakeJob()).kind == "done")
        check("跳过靠 note 认",
              row_from_job("j2", FakeJob(note="job.skipped")).kind == "skipped")
        check("失败", row_from_job("j3", FakeJob(status="failed")).kind == "failed")
        check("取消", row_from_job("j4", FakeJob(status="canceled")).kind == "canceled")
        check("运行中按未完成算",
              row_from_job("j5", FakeJob(status="running")).kind == "canceled")
        check("耗时按开始到结束",
              row_from_job("j6", FakeJob()).duration == 1.5)
        check("没有开始时间就没有耗时",
              row_from_job("j7", FakeJob(started=None)).duration is None)

        report = Report(rows=[
            ReportRow("a.md", "txt", "done", "/out/a.txt", 1.5, ""),
            ReportRow("b.md", "txt", "skipped", "/out/b.txt", 0.0,
                      "同名文件已存在，已跳过转换：b.txt"),
            ReportRow("c.md", "txt", "failed", "", 2.0, "转换失败：坏文件"),
            ReportRow("d.md", "txt", "canceled", "", None, ""),
        ])
        s = report.summary()
        check("统计：总数 4", s["total"] == 4, s)
        check("统计：成功只数真转换", s["done"] == 1, s)
        check("统计：跳过单独一类", s["skipped"] == 1, s)
        check("统计：失败不吞跳过", s["failed"] == 1, s)
        check("统计：未完成有位置", s["canceled"] == 1, s)
        check("统计：用时合计 3.5", s["duration"] == 3.5, s)

        # 2. Markdown：六列、竖线与换行被处理
        md = report.as_markdown(LABELS)
        check("MD 有标题", md.startswith("# 批量转换报告"), md[:30])
        check("MD 有统计行", "共 4 个任务：成功 1、跳过 1、失败 1" in md, md)
        table = [line for line in md.splitlines() if line.startswith("|")]
        check("MD 表头 + 分隔 + 4 行", len(table) == 6, len(table))
        check("MD 每行六列",
              all(len([c for c in line.split("|")[1:-1]]) == 6 for line in table),
              table[0])
        check("MD 状态列是本地化文案",
              "| 跳过 |" in md and "| 失败 |" in md, md)
        messy = Report(rows=[ReportRow("x|y.md", "txt", "failed", "",
                                       0.5, "第一行\n第二行")])
        messy_md = messy.as_markdown(LABELS)
        check("MD 竖线被转义", "x\\|y.md" in messy_md, messy_md)
        check("MD 换行被压平", "第一行 第二行" in messy_md, messy_md)
        check("空报告给出说明", Report().as_markdown(LABELS).count("这一批没有任务") == 1)

        # 3. CSV：BOM 由 save 加，列数恒定
        csv_text = report.as_csv(LABELS)
        rows = [line for line in csv_text.splitlines() if line]
        check("CSV 表头 + 4 行", len(rows) == 5, len(rows))
        check("CSV 表头六列", rows[0].count(",") == 5, rows[0])
        saved = report.save(tmp / "报告.csv", LABELS)
        raw = saved.read_bytes()
        check("CSV 落盘带 BOM（Excel 才认 UTF-8）",
              raw.startswith(b"\xef\xbb\xbf"), raw[:6])

        # 4. JSON：字段稳定
        payload = json.loads(report.as_json())
        check("JSON 有 summary", payload["summary"]["total"] == 4, payload["summary"])
        check("JSON 有 4 行", len(payload["rows"]) == 4, len(payload["rows"]))
        check("JSON 保留秒数用于计算",
              payload["rows"][0]["duration_seconds"] == 1.5, payload["rows"][0])
        check("JSON 有可读用时", payload["rows"][0]["duration"] == "1.5 s",
              payload["rows"][0])
        check("JSON 生成时间是 ISO", "T" in payload["generated_at"],
              payload["generated_at"])

        # 5. 扩展名决定格式，未知退回 Markdown
        check("md 扩展名", format_for(tmp / "a.md") == "md")
        check("csv 扩展名", format_for(tmp / "a.CSV") == "csv")
        check("json 扩展名", format_for(tmp / "a.json") == "json")
        check("未知扩展名退回 md", format_for(tmp / "a.xlsx") == "md")
        plain = report.save(tmp / "无扩展名", LABELS)
        check("无扩展名也写成 md",
              plain.read_text(encoding="utf-8").startswith("# 批量转换报告"))
        nested = report.save(tmp / "深" / "层" / "r.json", LABELS)
        check("父目录自动创建", nested.exists(), nested)
        check("json 落盘可解析", json.loads(nested.read_text(encoding="utf-8"))["summary"]["total"] == 4)

        print(f"\ntest_batch_report：{checks} 项通过")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
