"""字幕域端到端测试：SRT / WebVTT / ASS 互转。

不需要 FFmpeg 或 LibreOffice，纯文本解析，适合在 CI 里快速回归。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from bootstrap import build_service  # noqa: E402
from domain.model import SUBTITLE, Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "subtitle_test"

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


def convert(svc, src: Path, ext: str):
    jid = svc.convert([src], Format(ext, SUBTITLE))
    svc.wait_all()
    job = svc.status(jid)
    return (job.status if job else "?"), (job.output if job else None), (
        job.error if job else "job missing")


def main() -> int:
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)
    svc = build_service()

    print("=== 1. 探测与目标列表 ===")
    srt = TMP / "demo.srt"
    srt.write_text(
        "1\n00:00:01,000 --> 00:00:03,500\n你好，世界\n\n"
        "2\n00:00:04,000 --> 00:00:06,250\n第二行字幕\n",
        encoding="utf-8",
    )
    f = svc.detector.detect(srt)
    check("SRT 识别为字幕", f.ext == "srt" and f.category == SUBTITLE, str(f))
    targets = {t.ext for t in svc.targets_for(srt) if t.category == SUBTITLE}
    check("SRT 目标为 VTT/ASS", targets == {"vtt", "ass"}, str(targets))

    vtt = TMP / "demo.vtt"
    vtt.write_text(
        "WEBVTT\n\n"
        "00:00:01.000 --> 00:00:03.500\n你好，世界\n\n"
        "00:00:04.000 --> 00:00:06.250\n第二行字幕\n",
        encoding="utf-8",
    )
    check("WebVTT 识别", svc.detector.detect(vtt).ext == "vtt")
    ass = TMP / "demo.ass"
    ass.write_text(
        "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:03.50,Default,,0,0,0,,你好，世界\n",
        encoding="utf-8",
    )
    check("ASS 识别", svc.detector.detect(ass).ext == "ass")
    ssa = TMP / "legacy.ssa"
    ssa.write_text(
        "[Script Info]\nScriptType: v4.00\n\n[Events]\n"
        "Format: Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: Marked=0,0:00:01.00,0:00:03.50,Default,,0,0,0,,旧版字幕\n",
        encoding="utf-8",
    )
    check("SSA 扩展名归一到 ASS", svc.detector.detect(ssa).ext == "ass")

    print("=== 2. SRT → VTT ===")
    status, out, err = convert(svc, srt, "vtt")
    check("转换成功", status == "done" and out is not None and out.exists(), f"{status} {err}")
    if out and out.exists():
        text = out.read_text(encoding="utf-8")
        check("带 WEBVTT 头", text.startswith("WEBVTT"), text[:40])
        check("时间码使用点号", "00:00:01.000 --> 00:00:03.500" in text, text[:200])
        check("文本保留中文", "你好，世界" in text and "第二行字幕" in text, text)

    print("=== 3. VTT → ASS ===")
    status, vtt_ass, err = convert(svc, vtt, "ass")
    check("转换成功", status == "done" and vtt_ass is not None and vtt_ass.exists(),
          f"{status} {err}")
    if vtt_ass and vtt_ass.exists():
        text = vtt_ass.read_text(encoding="utf-8")
        check("有 ASS Events 段", "[Events]" in text and "Dialogue:" in text, text[:120])
        check("时间码为 ASS 格式", "0:00:01.00,0:00:03.50" in text, text[:500])
        check("中文文本保留", "你好，世界" in text, text[:500])

    print("=== 4. ASS → SRT ===")
    status, back_srt, err = convert(svc, ass, "srt")
    check("转换成功", status == "done" and back_srt is not None and back_srt.exists(),
          f"{status} {err}")
    if back_srt and back_srt.exists():
        text = back_srt.read_text(encoding="utf-8")
        check("SRT 自动编号", text.startswith("1\n"), text[:40])
        check("时间码回到逗号", "00:00:01,000 --> 00:00:03,500" in text, text[:200])
        check("文本保留", "你好，世界" in text, text)

    print("=== 5. SSA 旧格式 ===")
    status, ssa_out, err = convert(svc, ssa, "srt")
    check("SSA → SRT 成功", status == "done" and ssa_out is not None and ssa_out.exists(),
          f"{status} {err}")
    if ssa_out and ssa_out.exists():
        check("SSA 文本保留", "旧版字幕" in ssa_out.read_text(encoding="utf-8"))

    print("=== 6. GBK 编码字幕 ===")
    gbk = TMP / "gbk.srt"
    gbk.write_bytes(
        "1\n00:00:01,000 --> 00:00:02,000\n国标编码字幕\n".encode("gbk")
    )
    status, gbk_out, err = convert(svc, gbk, "vtt")
    check("GBK → VTT 成功", status == "done" and gbk_out is not None
          and gbk_out.exists(), f"{status} {err}")
    if gbk_out and gbk_out.exists():
        check("GBK 中文未乱码", "国标编码字幕" in gbk_out.read_text(encoding="utf-8"))

    print("=== 7. 空字幕与坏时间轴 ===")
    empty = TMP / "empty.srt"
    empty.write_text("这不是字幕\n", encoding="utf-8")
    status, _, err = convert(svc, empty, "vtt")
    check("无字幕条目被拒绝", status == "failed" and "没有解析到" in err, f"{status} {err}")

    bad = TMP / "bad.srt"
    bad.write_text("1\n00:00:05,000 --> 00:00:01,000\n倒序\n", encoding="utf-8")
    status, _, err = convert(svc, bad, "vtt")
    check("结束时间早于开始被拒绝", status == "failed" and "结束时间" in err,
          f"{status} {err}")

    shutil.rmtree(TMP, ignore_errors=True)
    for p in (ROOT / "data" / "output").glob("demo*"):
        if p.is_file():
            p.unlink()
    for p in (ROOT / "data" / "output").glob("legacy*"):
        if p.is_file():
            p.unlink()

    print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
