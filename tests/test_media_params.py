"""批次 61 验收：音视频重编码参数（分辨率 / 帧率 / 码率 / 采样率 / 声道 / 音量 / 去音轨）。

需要 tools/ffmpeg 或 PATH 中有 FFmpeg。重点不是"能不能转"，而是：
参数真的写进了编码器、互相矛盾的组合在动手前就被拒、以及同容器重编码不覆盖源文件。
"""
from __future__ import annotations

import json
import re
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

TMP = ROOT / ".runtime" / "temp" / "mediaparams"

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


def run_ff(args: list[str]) -> None:
    subprocess.run([FF, *args], check=True, capture_output=True)


def streams(path: Path) -> dict[str, dict]:
    out = subprocess.run(
        [FP, "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height,r_frame_rate,"
         "sample_rate,channels,bit_rate,nb_frames,duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    result: dict[str, dict] = {}
    for s in json.loads(out.stdout).get("streams", []):
        result.setdefault(s.get("codec_type", "?"), s)
    return result


def mean_volume(path: Path) -> float | None:
    out = subprocess.run(
        [FF, "-hide_banner", "-nostdin", "-i", str(path),
         "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    match = re.search(r"mean_volume:\s*(-?[\d.]+) dB", out.stderr or "")
    return float(match.group(1)) if match else None


def webp_canvas(path: Path) -> tuple[int, int] | None:
    """动图 WebP 的 ffprobe 读不出宽高（本环境报 image data not found），
    直接按 RIFF 容器解析 VP8X 画布尺寸，比依赖解复用器可靠。"""
    head = path.read_bytes()[:40]
    if len(head) < 30 or head[12:16] != b"VP8X":
        return None
    width = int.from_bytes(head[24:27], "little") + 1
    height = int.from_bytes(head[27:30], "little") + 1
    return width, height


def frame_rate(stream: dict) -> float | None:
    raw = stream.get("r_frame_rate") or ""
    if "/" not in raw:
        return None
    num, _, den = raw.partition("/")
    try:
        return float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return None


class Runner:
    def __init__(self, svc) -> None:
        self.svc = svc
        self.counter = 0

    def go(self, src: Path, target: str, profile: str = "compat",
           **extra) -> tuple[str, Path | None, str]:
        self.counter += 1
        preset = {"profile": profile, "quality": 85, **extra}
        jid = self.svc.convert([src], Format(target, MEDIA), preset=preset)
        self.svc.wait_all()
        job = self.svc.status(jid)
        if job is None:
            return "missing", None, "no job"
        output = job.output if job.status == "done" else None
        return job.status, output, (job.error or "")


def main() -> int:
    global passed, failed
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)

    src = TMP / "src.mp4"
    run_ff(["-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ac", "2", "-ar", "44100", "-shortest", str(src)])
    base_mean = mean_volume(src)

    svc = build_service()
    states: dict[str, dict] = {}
    svc.subscribe(Events.DONE, lambda *a, **k: states.update({"last": "done"}))
    svc.subscribe(Events.FAILED, lambda *a, **k: states.update({"last": "failed"}))
    run = Runner(svc)

    print("=== 1. 分辨率 ===")
    status, out, err = run.go(src, "mp4", media_size="1280x720")
    check("1280x720 转换成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        v = streams(out)["video"]
        check("实际输出 1280x720",
              (v.get("width"), v.get("height")) == (1280, 720),
              f"{v.get('width')}x{v.get('height')}")

    status, out, err = run.go(src, "mp4", media_size="720p")
    check("720p 别名转换成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        v = streams(out)["video"]
        check("720p 按短边等比：960x720",
              (v.get("width"), v.get("height")) == (960, 720),
              f"{v.get('width')}x{v.get('height')}")

    status, out, err = run.go(src, "mp4", media_size="1281x721")
    check("奇数分辨率被拒绝",
          status == "failed" and "偶数" in err, f"{status} {err}")

    status, out, err = run.go(src, "mp4", media_size="big")
    check("非法分辨率被拒绝",
          status == "failed" and "1280x720" in err, f"{status} {err}")

    status, out, err = run.go(src, "mp4", media_size="12x12")
    check("过小分辨率被拒绝",
          status == "failed" and "16" in err, f"{status} {err}")

    print("=== 2. 帧率 ===")
    status, out, err = run.go(src, "mp4", media_fps=24)
    check("24fps 转换成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        rate = frame_rate(streams(out)["video"])
        check("实际帧率为 24", rate is not None and abs(rate - 24) < 0.01, str(rate))

    status, out, err = run.go(src, "mp4", media_fps=200)
    check("帧率 200 被拒绝",
          status == "failed" and "1–120" in err, f"{status} {err}")

    status, out, err = run.go(src, "mxf", media_fps=30)
    check("MXF 改帧率被拒绝",
          status == "failed" and "25fps" in err, f"{status} {err}")

    print("=== 3. 码率 ===")
    engine = MediaEngine()
    plan, plan_err = engine._media_plan({"media_bitrate": 500}, "mp4", "compat")
    check("码率被解析进 plan", plan_err is None and plan["bitrate"] == 500,
          f"{plan_err} {plan.get('bitrate')}")
    stripped = MediaEngine._strip_pairs(
        ["-c:v", "libx264", "-crf", "23", "-b:a", "128k"],
        ("-crf", "-q:v", "-qscale:v", "-qp", "-b:v"),
    )
    check("固定码率会摘掉 CRF", stripped == ["-c:v", "libx264", "-b:a", "128k"],
          str(stripped))

    status, out, err = run.go(src, "mp4", media_bitrate=300)
    check("300kbps 转换成功", status == "done" and out is not None, f"{status} {err}")
    _, crf_out, _ = run.go(src, "mp4", media_size="1280x720")
    _, capped_out, _ = run.go(src, "mp4", media_size="1280x720", media_bitrate=100)
    if crf_out and capped_out:
        crf_rate = int(streams(crf_out)["video"].get("bit_rate") or 0)
        cap_rate = int(streams(capped_out)["video"].get("bit_rate") or 0)
        # x264 的 ABR 在测试图案上会欠发，所以只比相对大小，不断言绝对值
        check("100kbps 比同分辨率 CRF 更省字节",
              0 < cap_rate < crf_rate, f"crf={crf_rate} capped={cap_rate}")

    status, out, err = run.go(src, "mp4", media_bitrate=50)
    check("码率过低被拒绝",
          status == "failed" and "100" in err, f"{status} {err}")

    status, out, err = run.go(src, "gif", media_bitrate=300)
    check("GIF 拒绝视频码率",
          status == "failed" and "不使用视频码率" in err, f"{status} {err}")

    status, out, err = run.go(src, "flac", media_abrate=128)
    check("无损目标拒绝音频码率",
          status == "failed" and "无损" in err, f"{status} {err}")

    status, out, err = run.go(src, "m4a", media_abrate=64)
    check("M4A 64kbps 转换成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        raw = streams(out)["audio"].get("bit_rate")
        actual = int(raw) if raw else 0
        check("音频码率不超过 96kbps", 0 < actual <= 96_000, f"{actual}")

    print("=== 4. 采样率与声道 ===")
    status, out, err = run.go(src, "mp4", media_arate=22050)
    check("22050Hz 转换成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        a = streams(out)["audio"]
        check("采样率为 22050", int(a.get("sample_rate") or 0) == 22050,
              str(a.get("sample_rate")))

    status, out, err = run.go(src, "mp4", media_channels=1)
    check("单声道转换成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        a = streams(out)["audio"]
        check("声道数为 1", int(a.get("channels") or 0) == 1, str(a.get("channels")))

    status, out, err = run.go(src, "wav", media_arate=8000, media_channels=1)
    check("WAV 8kHz 单声道成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        a = streams(out)["audio"]
        check("WAV 采样率 8000、单声道",
              int(a.get("sample_rate") or 0) == 8000
              and int(a.get("channels") or 0) == 1,
              f"{a.get('sample_rate')}/{a.get('channels')}")

    status, out, err = run.go(src, "amr", media_arate=44100)
    check("AMR 改采样率被拒绝",
          status == "failed" and "8kHz" in err, f"{status} {err}")

    status, out, err = run.go(src, "mp4", media_channels=6)
    check("6 声道被拒绝",
          status == "failed" and "1（单声道）" in err, f"{status} {err}")

    print("=== 5. 音量与去音轨 ===")
    status, out, err = run.go(src, "mp4", media_volume=-6)
    check("-6dB 转换成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        lowered = mean_volume(out)
        check("实测音量下降约 6dB",
              base_mean is not None and lowered is not None
              and -7.5 <= lowered - base_mean <= -4.5,
              f"base={base_mean} now={lowered}")

    status, out, err = run.go(src, "mp4", media_volume=50)
    check("音量超范围被拒绝",
          status == "failed" and "30" in err, f"{status} {err}")

    status, out, err = run.go(src, "mp4", media_no_audio=True)
    check("去音轨转换成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        info = streams(out)
        check("只剩视频流", "audio" not in info and "video" in info, str(list(info)))

    status, out, err = run.go(src, "mp4", media_no_audio=True, media_volume=-3)
    check("去音轨与音量互斥被拒绝",
          status == "failed" and "互相矛盾" in err, f"{status} {err}")

    status, out, err = run.go(src, "mp3", media_no_audio=True)
    check("音频目标不能去音轨",
          status == "failed" and "纯音频" in err, f"{status} {err}")

    print("=== 6. 预设与目标的边界 ===")
    status, out, err = run.go(src, "mkv", profile="fastcopy", media_size="640x480")
    check("极速换容器拒绝改分辨率",
          status == "failed" and "极速换容器" in err, f"{status} {err}")

    status, out, err = run.go(src, "frame", media_size="640x480")
    check("抽帧目标拒绝编码参数",
          status == "failed" and "抽帧" in err, f"{status} {err}")

    status, out, err = run.go(src, "mp3", media_size="640x480")
    check("音频目标拒绝分辨率",
          status == "failed" and "没有画面" in err, f"{status} {err}")

    print("=== 7. GIF / 动图 WebP 复用同样的参数 ===")
    status, out, err = run.go(src, "gif", media_size="240x180", media_fps=6)
    check("GIF 自定义尺寸成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        v = streams(out)["video"]
        check("GIF 帧尺寸 240x180",
              (v.get("width"), v.get("height")) == (240, 180),
              f"{v.get('width')}x{v.get('height')}")
        rate = frame_rate(v)
        check("GIF 帧率约 6", rate is not None and abs(rate - 6) < 0.6, str(rate))

    status, out, err = run.go(src, "webp", media_size="200x150")
    check("动图 WebP 自定义尺寸成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        canvas = webp_canvas(out)
        check("WebP 画布 200x150", canvas == (200, 150), str(canvas))

    print("=== 8. 同容器重编码不覆盖源，无参数时行为不变 ===")
    status, out, err = run.go(src, "mp4", media_size="640x360")
    check("同格式重编码成功", status == "done" and out is not None, f"{status} {err}")
    if out:
        check("产物不是源文件本身", out.resolve() != src.resolve(), str(out))
        check("源文件仍在", src.is_file())
        v = streams(out)["video"]
        check("同格式产物尺寸为 640x360",
              (v.get("width"), v.get("height")) == (640, 360),
              f"{v.get('width')}x{v.get('height')}")

    status, out, err = run.go(src, "mp4")
    check("不带媒体参数的 mp4 重编码仍成功",
          status == "done" and out is not None, f"{status} {err}")
    if out:
        v = streams(out)["video"]
        check("无参数时保持原分辨率 320x240",
              (v.get("width"), v.get("height")) == (320, 240),
              f"{v.get('width')}x{v.get('height')}")

    print(f"\n结果：{passed} 通过，{failed} 失败")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
