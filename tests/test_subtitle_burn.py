"""字幕烧录端到端验收测试（需要带 libass 的 FFmpeg）。"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _suite_paths  # noqa: E402,F401  产物落 .runtime/temp/suite_out，不写用户目录

from application.events import Events  # noqa: E402
from bootstrap import build_service  # noqa: E402
from domain.model import MEDIA, Format  # noqa: E402
from infrastructure.engines.ffmpeg import MediaEngine, find_tool  # noqa: E402

FF = find_tool("ffmpeg")
FP = find_tool("ffprobe")
if not FF or not FP:
    print("SKIP: 未找到 ffmpeg/ffprobe")
    sys.exit(0)

TMP = ROOT / ".runtime" / "temp" / "subtitleburn"

passed = 0
failed = 0
_errors: dict[str, str] = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


def run_ff(args: list[str]) -> None:
    subprocess.run([FF, *args], check=True, capture_output=True)


def duration_of(path: Path) -> float | None:
    out = subprocess.run(
        [FP, "-v", "error", "-show_entries", "stream=codec_type",
         "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    try:
        import json
        return float(json.loads(out.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError):
        return None


def subtitle_streams(path: Path) -> int:
    import json
    out = subprocess.run(
        [FP, "-v", "error", "-show_entries", "stream=codec_type",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return sum(1 for s in json.loads(out.stdout).get("streams", [])
               if s.get("codec_type") == "subtitle")


def run_convert(svc, src: Path, target: str, preset: dict):
    jid = svc.convert([src], Format(target, MEDIA), preset=preset)
    svc.wait_all()
    job = svc.status(jid)
    if job is None:
        return "?", None, "任务不存在"
    return job.status, job.output, _errors.get(jid, "")


def bright_pixels(path: Path) -> int:
    from PIL import Image
    img = Image.open(path).convert("RGB")
    w, h = img.size
    box = img.crop((int(w * 0.15), int(h * 0.72), int(w * 0.85), int(h * 0.98)))
    data = box.tobytes()
    return sum(1 for i in range(0, len(data), 3)
               if data[i] > 170 and data[i + 1] > 170 and data[i + 2] > 170)


def main() -> int:
    global passed, failed
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)

    src = TMP / "green.mp4"
    run_ff(["-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=green:s=320x240:d=2:r=15",
            "-f", "lavfi", "-i", "anullsrc=channel_layout=mono:sample_rate=44100",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(src)])

    srt = TMP / "中文.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\n测试字幕 TEST SUBTITLE\n",
                   encoding="utf-8")
    vtt = TMP / "test.vtt"
    vtt.write_text("WEBVTT\n\n00:00.000 --> 00:02.000\nVTT 字幕\n", encoding="utf-8")
    ass = TMP / "test.ass"
    ass.write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 320\nPlayResY: 240\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, BackColour, Bold, "
        "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,24,&H00FFFFFF,&H00000000,0,0,0,0,100,100,0,0,"
        "1,2,0,2,10,10,10,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, "
        "MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,ASS 字幕\n",
        encoding="utf-8")
    empty = TMP / "empty.srt"
    empty.write_bytes(b"")
    bad_ext = TMP / "subtitle.txt"
    bad_ext.write_text("not a subtitle", encoding="utf-8")

    svc = build_service()
    _errors.clear()
    svc.subscribe(Events.DONE, lambda job_id, job, result: None)
    svc.subscribe(Events.FAILED,
                  lambda job_id, job, error: _errors.__setitem__(job_id, error))

    print("=== 1. 字幕文件校验 ===")
    engine = MediaEngine()
    check("缺少字幕文件", "不存在" in (engine._check_subtitle_file(TMP / "nope.srt") or ""))
    check("不支持的扩展名", "仅支持" in (engine._check_subtitle_file(bad_ext) or ""))
    check("空字幕文件", "空的" in (engine._check_subtitle_file(empty) or ""))
    check("SRT 校验通过", engine._check_subtitle_file(srt) is None)
    check("ASS 校验通过", engine._check_subtitle_file(ass) is None)

    print("=== 2. 路径转义 ===")
    filt = engine._subtitle_filter(Path(r"C:\Users\测试\a b's.srt"))
    check("盘符冒号被转义", r"C\:/" in filt, filt)
    check("单引号被转义", r"\'" in filt, filt)
    check("路径分隔符转成正斜杠", "/Users/" in filt and "\\\\Users" not in filt, filt)

    print("=== 3. SRT 烧录到 MP4 ===")
    status, out, err = run_convert(svc, src, "mp4", {"subtitle": str(srt)})
    check("烧录成功", status == "done", err or status)
    check("产物存在", bool(out and out.is_file() and out.stat().st_size > 0), str(out))
    if out and out.is_file():
        check("时长仍为 2 秒左右", (duration_of(out) or 0) > 1.5, str(duration_of(out)))
        check("不保留字幕轨", subtitle_streams(out) == 0, str(subtitle_streams(out)))
        frame = TMP / "burned.png"
        run_ff(["-y", "-hide_banner", "-loglevel", "error",
                "-ss", "1", "-i", str(out), "-frames:v", "1", str(frame)])
        original = TMP / "original.png"
        run_ff(["-y", "-hide_banner", "-loglevel", "error",
                "-ss", "1", "-i", str(src), "-frames:v", "1", str(original)])
        check("画面出现白色字幕像素", bright_pixels(frame) > 50,
              f"burned={bright_pixels(frame)} original={bright_pixels(original)}")
        check("原视频底部没有白色像素", bright_pixels(original) < 20,
              str(bright_pixels(original)))

    print("=== 4. 其他字幕格式 ===")
    status, out, err = run_convert(svc, src, "mkv", {"subtitle": str(vtt)})
    check("WebVTT 烧录到 MKV", status == "done", err or status)
    status, out, err = run_convert(svc, src, "mov", {"subtitle": str(ass)})
    check("ASS 烧录到 MOV", status == "done", err or status)

    print("=== 5. 边界与报错 ===")
    status, _, err = run_convert(svc, src, "mp3", {"subtitle": str(srt)})
    check("音频目标拒绝烧录", status == "failed" and "只支持视频" in err, err)
    status, _, err = run_convert(svc, src, "mkv", {"subtitle": str(srt),
                                                   "profile": "fastcopy"})
    check("fastcopy 拒绝烧录", status == "failed" and "极速换容器" in err, err)
    status, _, err = run_convert(svc, src, "mp4", {"subtitle": str(TMP / "nope.srt")})
    check("字幕不存在给中文原因", status == "failed" and "不存在" in err, err)
    status, _, err = run_convert(svc, src, "mp4", {"subtitle": str(bad_ext)})
    check("扩展名不支持给中文原因", status == "failed" and "仅支持" in err, err)
    status, _, err = run_convert(svc, src, "mp4", {"subtitle": str(empty)})
    check("空字幕给中文原因", status == "failed" and "空的" in err, err)

    print("=== 6. 与截取组合 ===")
    status, out, err = run_convert(svc, src, "mp4",
                                   {"subtitle": str(srt), "trim_start": 0.5,
                                    "trim_end": 1.5})
    check("截取 + 烧录成功", status == "done", err or status)
    if out and out.is_file():
        check("截取后时长约 1 秒", 0.7 < (duration_of(out) or 0) < 1.4,
              str(duration_of(out)))

    for f in TMP.iterdir():
        if f.suffix in (".png",):
            f.unlink(missing_ok=True)
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
