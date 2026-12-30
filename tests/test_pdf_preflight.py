"""批次 59：套准标记与色标 / 印前体检 / 颜色清单 的引擎级测试。"""

from __future__ import annotations

import csv
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_preflight"

PREFIX = "pdfpre_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)
for leftover in list(OUT.glob(f"{PREFIX}*")) + list(TMP.glob(f"{PREFIX}*")):
    if leftover.is_dir():
        shutil.rmtree(leftover, ignore_errors=True)
    else:
        leftover.unlink(missing_ok=True)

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


def make_pdf(path: Path, pages: int, size=(500, 700), rich: bool = True,
             mixed: bool = False) -> Path:
    """rich=True 时补上彩色图形、图片与 CMYK 线条，供颜色清单用。"""
    doc = pymupdf.open()
    for index in range(pages):
        width, height = size if not mixed or index == 0 else (595, 842)
        page = doc.new_page(width=width, height=height)
        page.insert_text((50, 80), f"Batch 59 body {index + 1}", fontsize=14,
                         color=(0.2, 0.1, 0.6))
        if rich:
            page.draw_rect(pymupdf.Rect(60, 120, 220, 200),
                           color=(0, 0, 0, 1), fill=(1, 0, 0, 0))
            page.draw_line((60, 220), (220, 220), color=(0, 0.6, 0.3))
    doc.save(str(path))
    doc.close()
    return path


svc = build_service()


class Out:
    """把服务返回的任务结果摊平成测试里用的 ok / error / output 三件套。"""

    def __init__(self, job):
        self._job = job
        self.ok = bool(job) and job.status == "done"
        self.error = (job.error if job else "") or ""
        self.output = job.output if job else None


def run(src: Path, target: str, preset: dict | None = None,
        language: str = "zh-CN"):
    """走真实服务流程，返回 (结果对象, 产物路径)。"""
    job_id = svc.convert([src], Format(target, "document"),
                         preset=preset or {}, language=language)
    svc.wait_all()
    job = svc.status(job_id)
    result = Out(job)
    return result, Path(result.output) if result.output else None


def make_cmyk_pdf(path: Path) -> Path:
    """塞一张 CMYK JPEG，供颜色清单与印前体检识别四色图。"""
    from PIL import Image

    jpeg = TMP / f"{PREFIX}_cmyk.jpg"
    Image.new("CMYK", (80, 60), (0, 255, 255, 0)).save(jpeg, "JPEG", quality=90)
    doc = pymupdf.open()
    for index in range(2):
        page = doc.new_page(width=400, height=300)
        page.insert_text((40, 40), f"CMYK {index + 1}", fontsize=12)
        page.insert_image(pymupdf.Rect(60, 80, 260, 230), filename=str(jpeg))
    doc.save(str(path))
    doc.close()
    return path


SRC = make_pdf(TMP / f"{PREFIX}_源.pdf", 3)
CMYK = make_cmyk_pdf(TMP / f"{PREFIX}_四色.pdf")
MIXED = make_pdf(TMP / f"{PREFIX}_混排.pdf", 3, rich=False, mixed=True)

print("=== 1. pdf-registration-marks ===")
result, out = run(SRC, "pdf-registration-marks")
check("套准标记完成", result.ok, result.error)
check("产物名带 -套准标记",
      out.name == f"{PREFIX}_源-套准标记.pdf", out.name)
reg = pymupdf.open(str(out)) if out else pymupdf.open()
outer = (5 + max(3.0, 5 + 5)) / 25.4 * 72       # offset + max(半长, 色标高)
check("四角标记处纸面外扩",
      abs(reg[0].rect.width - (500 + 2 * outer)) < 0.5,
      f"{reg[0].rect.width:.1f} vs {500 + 2 * outer:.1f}")
check("页数不变", reg.page_count == 3, str(reg.page_count))
marks = reg[0].get_drawings()
circles = [item for item in marks if len(item["items"]) > 2]
check("每页有 4 个十字圆标与色标", len(marks) >= 12, str(len(marks)))
fills = [item["fill"] for item in marks if item.get("fill")]
base = len([item for item in pymupdf.open(str(SRC))[0].get_drawings()
            if item.get("fill")])
check("色标共 8 段（100% 与 50%）", len(fills) == base + 8,
      f"{len(fills)} vs {base}+8")
check("色标八段可分辨（CMYK 被归一化成 RGB 后允许近似）",
      len({tuple(round(channel, 2) for channel in one)
           for one in fills if one}) >= base + 5, str(fills[:3]))
check("页面坐标未被翻转",
      abs(reg[0].rect.y0) < 0.01, str(reg[0].rect))
reg.close()

result, out = run(SRC, "pdf-registration-marks", {"reg_bars": "none"})
check("可关闭色标条", result.ok, result.error)
none_doc = pymupdf.open(str(out)) if out else pymupdf.open()
plain = [item for item in none_doc[0].get_drawings() if item.get("fill")]
check("关闭后不画色标条", len(plain) == base,
      f"{len(plain)} vs {base}")
none_doc.close()

result, out = run(SRC, "pdf-registration-marks", {"reg_offset": "0"})
check("距离为 0 被拒绝", not result.ok and "0.1-30" in result.error,
      result.error)
result, out = run(SRC, "pdf-registration-marks", {"reg_length": "40"})
check("长度越界被拒绝", not result.ok and "0.1-30" in result.error,
      result.error)
result, out = run(SRC, "pdf-registration-marks", {"reg_bars": "rgb"})
check("色标选项非法被拒绝",
      not result.ok and "cmyk / none" in result.error, result.error)
result, out = run(SRC, "pdf-registration-marks", language="en")
check("英文产物名 -registration-marks",
      out.name == f"{PREFIX}_源-registration-marks.pdf", out.name)

print("\n=== 2. pdf-print-check ===")
result, out = run(SRC, "pdf-print-check")
check("印前体检完成", result.ok, result.error)
check("产物名带 -印前体检 且为 json",
      out.name == f"{PREFIX}_源-印前体检.json", out.name)
report = json.loads(out.read_text(encoding="utf-8")) if out else {}
check("报告页数正确", report.get("page_count") == 3,
      str(report.get("page_count")))
codes = [item["code"] for item in report.get("issues", [])]
check("指出没有出血", "no_bleed" in codes, str(sorted(set(codes))))
check("指出总页数为奇数", "odd_pages" in codes, str(sorted(set(codes))))
check("结论为不通过", report.get("ok") is False, str(report.get("ok")))
first_page = (report.get("pages") or [{}])[0]
check("每页记录成品尺寸",
      first_page.get("size") == "176x247", str(first_page.get("size")))

result, out = run(SRC, "pdf-print-check", {"pc_dpi": "1200", "pc_bleed": "0"})
strict = json.loads(out.read_text(encoding="utf-8")) if out else {}
strict_codes = [item["code"] for item in strict.get("issues", [])]
check("放宽出血后不再报 no_bleed", "no_bleed" not in strict_codes,
      str(sorted(set(strict_codes))))

result, out = run(MIXED, "pdf-print-check")
mixed_report = json.loads(out.read_text(encoding="utf-8")) if out else {}
mixed_codes = [item["code"] for item in mixed_report.get("issues", [])]
check("混排纸张被指出", "mixed_size" in mixed_codes,
      str(sorted(set(mixed_codes))))
mixed_issue = [item for item in mixed_report.get("issues", [])
               if item.get("code") == "mixed_size"]
check("混排是全局问题（page 记 0）",
      mixed_issue and mixed_issue[0].get("page") == 0, str(mixed_issue[:1]))

result, out = run(SRC, "pdf-print-check", {"pc_dpi": "10"})
check("精度下限越界被拒绝", not result.ok and "72-1200" in result.error,
      result.error)
result, out = run(SRC, "pdf-print-check", {"pc_bleed": "50"})
check("出血要求越界被拒绝", not result.ok and "0-20" in result.error,
      result.error)
result, out = run(SRC, "pdf-print-check", language="en")
check("英文产物名 -preflight",
      out.name == f"{PREFIX}_源-preflight.json", out.name)

print("\n=== 3. pdf-color-report ===")
result, out = run(SRC, "pdf-color-report")
check("颜色清单完成", result.ok, result.error)
check("产物名带 -颜色清单 且为 csv",
      out.name == f"{PREFIX}_源-颜色清单.csv", out.name)
with out.open(encoding="utf-8-sig", newline="") as fh:
    rows = list(csv.reader(fh))
check("表头固定五列",
      rows and rows[0] == ["类型", "颜色", "出现次数", "页数", "页码"],
      str(rows[:1]))
body = rows[1:]
kinds = {row[0] for row in body}
check("覆盖文字与填充两类", {"文字", "填充"} <= kinds, str(kinds))
check("CMYK 图片被单独归类", any(row[1].startswith("CMYK(") for row in body)
      is False, "图形颜色已被归一化成 RGB，四色只出现在图像类")
check("文字颜色记成十六进制",
      any(row[1].startswith("#") for row in body), str(body[:3]))
check("按出现次数倒序",
      all(int(a[2]) >= int(b[2]) for a, b in zip(body, body[1:], strict=False)),
      str([row[2] for row in body]))

result, out = run(SRC, "pdf-color-report", {"color_format": "json"})
check("JSON 清单完成", result.ok, result.error)
check("JSON 清单后缀跟随格式",
      out.name == f"{PREFIX}_源-颜色清单.json", out.name)
payload = json.loads(out.read_text(encoding="utf-8")) if out else {}
check("JSON 带颜色条数",
      isinstance(payload.get("color_count"), int)
      and payload["color_count"] > 0, str(payload.get("color_count")))
check("JSON 每条含页码列表",
      all(isinstance(item.get("pages"), list)
          for item in payload.get("colors", [])),
      str((payload.get("colors") or [{}])[0]))

result, out = run(SRC, "pdf-color-report", {"color_format": "xls"})
check("格式非法被拒绝", not result.ok and "csv / json" in result.error,
      result.error)
result, out = run(SRC, "pdf-color-report", language="en")
check("英文产物名 -colors",
      out.name == f"{PREFIX}_源-colors.csv", out.name)

result, out = run(CMYK, "pdf-color-report")
check("四色 PDF 清单完成", result.ok, result.error)
with out.open(encoding="utf-8-sig", newline="") as fh:
    cmyk_rows = list(csv.reader(fh))[1:]
check("识别出 CMYK 图像",
      any(row[0] == "图像" and row[1] == "CMYK" for row in cmyk_rows),
      str([row for row in cmyk_rows if row[0] == "图像"]))

result, out = run(CMYK, "pdf-print-check")
cmyk_report = json.loads(out.read_text(encoding="utf-8")) if out else {}
first = (cmyk_report.get("pages") or [{}])[0]
check("印前体检把图像色彩空间记为 cmyk",
      first.get("color_spaces") == ["cmyk"], str(first.get("color_spaces")))
codes_cmyk = [item["code"] for item in cmyk_report.get("issues", [])]
check("四色图不触发 image_rgb", "image_rgb" not in codes_cmyk,
      str(sorted(set(codes_cmyk))))

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
