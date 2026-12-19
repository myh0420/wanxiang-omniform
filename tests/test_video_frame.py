"""视频抽帧验收：目标列表、默认第 0 秒、指定时间点、时间格式、越界与清理。

依赖 tools/ffmpeg 或 PATH 中的 FFmpeg；不依赖外部样例视频。
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import MEDIA, Format  # noqa: E402
from infrastructure.engines.ffmpeg import find_tool  # noqa: E402

FF = find_tool("ffmpeg")
FP = find_tool("ffprobe")
if not FF or not FP:
    print("SKIP: 未找到 ffmpeg/ffprobe")
    sys.exit(0)

TMP = ROOT / ".runtime" / "temp" / "test_video_frame"
OUT = ROOT / "data" / "output"
PREFIX = "video_frame_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)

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


def run_ff(args: list[str]) -> None:
    subprocess.run(
        [FF, *args], check=True, capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def convert(svc, src: Path, preset: dict):
    jid = svc.convert([src], Format("frame", MEDIA), preset=preset)
    svc.wait_all()
    job = svc.status(jid)
    return job


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


svc = build_service()

print("=== 1. 目标列表 ===")
video_src = TMP / f"{PREFIX}_src.mp4"
run_ff([
    "-y", "-hide_banner", "-loglevel", "error",
    "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=15",
    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
    str(video_src),
])
audio_src = TMP / f"{PREFIX}_src.wav"
run_ff([
    "-y", "-hide_banner", "-loglevel", "error",
    "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
    str(audio_src),
])

video_targets = {f.ext for f in svc.targets_for_format(Format("mp4", MEDIA))}
check("视频目标含抽帧", "frame" in video_targets, str(sorted(video_targets)))
audio_targets = {f.ext for f in svc.targets_for_format(Format("wav", "audio"))}
check("音频目标不含抽帧", "frame" not in audio_targets, str(sorted(audio_targets)))
check("视频仍可转 MP4/GIF", "mp4" in video_targets and "gif" in video_targets)

print("\n=== 2. 默认第 0 秒抽帧 ===")
job = convert(svc, video_src, {})
first = job.output if job and job.status == "done" else None
check("抽帧任务完成", job is not None and job.status == "done",
      str(getattr(job, "error", "")))
check("产物为 -帧.png", first is not None and first.name == f"{PREFIX}_src-帧.png",
      str(first))
if first and first.is_file():
    with Image.open(first) as im:
        check("帧尺寸 320×240", im.size == (320, 240), str(im.size))
        check("帧可被 Pillow 读回", im.mode in ("RGB", "RGBA"), im.mode)
    first_hash = digest(first)
else:
    first_hash = ""

print("\n=== 3. 指定时间点与时间格式 ===")
job = convert(svc, video_src, {"frame_at": "1.5"})
second = job.output if job and job.status == "done" else None
check("1.5 秒抽帧完成", second is not None and second.is_file(),
      str(getattr(job, "error", "")))
check("不同时间点得到不同画面",
      bool(first_hash) and second is not None and digest(second) != first_hash)
job = convert(svc, video_src, {"frame_at": "00:00:02"})
third = job.output if job and job.status == "done" else None
check("HH:MM:SS 时间格式可用", third is not None and third.is_file(),
      str(getattr(job, "error", "")))
check("产物不覆盖前一张", third is not None and third != second,
      f"{third} vs {second}")

print("\n=== 4. 错误与清理 ===")
job = convert(svc, video_src, {"frame_at": "abc"})
check("非法时间给出可读原因",
      job is not None and job.status == "failed" and "抽帧时间" in (job.error or ""),
      str(getattr(job, "error", "")))
job = convert(svc, video_src, {"frame_at": "99"})
check("越界时间给出可读原因",
      job is not None and job.status == "failed" and "超出" in (job.error or ""),
      str(getattr(job, "error", "")))
job = convert(svc, video_src, {"frame_at": "-1"})
check("负数时间被拒绝",
      job is not None and job.status == "failed" and "负数" in (job.error or ""),
      str(getattr(job, "error", "")))
residue = [p for p in OUT.glob(f"{PREFIX}*") if p.suffix == ".png" and "帧" in p.name]
check("失败不残留 PNG", len(residue) == 3, str(residue))
check("音频源不能抽帧", "frame" not in audio_targets)

print(f"\n结果：{passed} 通过，{failed} 失败")
shutil.rmtree(TMP, ignore_errors=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
sys.exit(0 if failed == 0 else 1)
