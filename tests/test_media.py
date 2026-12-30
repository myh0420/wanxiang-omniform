"""音视频域端到端验收测试（需要 tools/ffmpeg 或 PATH 中有 FFmpeg）。

覆盖：魔数探测、目标过滤、容器互转、提取音轨、编码预设、极速换容器、
不兼容组合的可读报错、不支持的源格式拒绝。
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

from _suite_paths import OUT as OUTPUT  # noqa: E402  产物落 .runtime/temp/suite_out

from application.events import Events  # noqa: E402
from bootstrap import build_service  # noqa: E402
from domain.model import MEDIA, Format  # noqa: E402
from infrastructure.engines.ffmpeg import find_tool  # noqa: E402
from interfaces.cli import resolve_target  # noqa: E402

FF = find_tool("ffmpeg")
FP = find_tool("ffprobe")
if not FF or not FP:
    print("SKIP: 未找到 ffmpeg/ffprobe")
    sys.exit(0)

TMP = ROOT / ".runtime" / "temp" / "mediatest"

passed = 0
failed = 0
_states: dict[str, dict] = {}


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


def probe(path: Path) -> list[dict]:
    out = subprocess.run(
        [FP, "-v", "error", "-show_entries", "stream=codec_type,codec_name",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )
    return json.loads(out.stdout).get("streams", [])


def kinds(path: Path) -> dict[str, str]:
    return {s["codec_type"]: s.get("codec_name", "") for s in probe(path)}


def duration_of(path: Path) -> float | None:
    out = subprocess.run(
        [FP, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(out.stdout.strip())
    except ValueError:
        return None


def mean_volume(path: Path, start: float, span: float) -> float | None:
    """截取一小段测平均音量，用来验证淡入淡出真的生效。"""
    out = subprocess.run(
        [FF, "-hide_banner", "-nostdin",
         "-ss", f"{start:.2f}", "-t", f"{span:.2f}",
         "-i", str(path),
         "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    match = re.search(r"mean_volume:\s*(-?[\d.]+) dB", out.stderr or "")
    return float(match.group(1)) if match else None


def max_volume(path: Path) -> float | None:
    """整段峰值，用来验证限幅器有没有把波峰压到上限。"""
    out = subprocess.run(
        [FF, "-hide_banner", "-nostdin", "-i", str(path),
         "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    match = re.search(r"max_volume:\s*(-?[\d.]+) dB", out.stderr or "")
    return float(match.group(1)) if match else None


def convert(svc, src: Path, target_ext: str, profile: str = "compat") -> tuple[str, str, Path | None]:
    jid = svc.convert([src], Format(target_ext, MEDIA),
                      preset={"profile": profile, "quality": 85})
    svc.wait_all()
    job = svc.status(jid)
    return jid, (job.status if job else "?"), (job.output if job else None)


def main() -> int:
    global passed, failed
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)

    # 生成 2 秒测试视频（H.264 + AAC）与测试音频
    src_mp4 = TMP / "mediasrc.mp4"
    run_ff(["-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=15",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(src_mp4)])

    svc = build_service()
    _states.clear()

    def on_done(job_id, job, result):
        _states[job_id] = {"status": "done"}

    def on_failed(job_id, job, error):
        _states[job_id] = {"status": "failed", "error": error}

    svc.subscribe(Events.DONE, on_done)
    svc.subscribe(Events.FAILED, on_failed)

    print("=== 1. 魔数探测 ===")
    f = svc.detector.detect(src_mp4)
    check("mp4 魔数识别", f.ext == "mp4" and f.category == MEDIA, str(f))
    mkv_src = TMP / "tone.mkv"  # 由下面转换产生后回测
    mp3_probe_src = TMP / "probe.mp3"
    run_ff(["-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
            "-i", "sine=frequency=440:duration=1", "-c:a", "libmp3lame", str(mp3_probe_src)])
    f = svc.detector.detect(mp3_probe_src)
    check("mp3 魔数识别", f.ext == "mp3" and f.category == MEDIA, str(f))

    print("=== 2. 目标过滤 ===")
    targets = {t.ext for t in svc.targets_for(src_mp4)}
    check("视频源含视频容器", {"mkv", "webm", "mov"} <= targets, str(targets))
    check("视频源含音频目标", {"mp3", "wav", "flac", "m4a", "ogg"} <= targets, str(targets))
    check("排除自身 mp4 但保留同容器重编码",
          "mp4" in targets and {"mkv", "webm", "mov"} <= targets, str(targets))
    audio_targets = {t.ext for t in svc.targets_for(mp3_probe_src) if t.category == MEDIA}
    check("音频源包含全部音频目标（含自身）",
          audio_targets == {"mp3", "wav", "flac", "m4a", "alac", "ogg",
                            "aac", "opus", "wma", "aiff",
                            "mka", "amr", "ac3", "eac3", "dts", "wv"},
          str(audio_targets))
    check("CLI alac 目标按媒体域解析",
          resolve_target(svc, "alac", [mp3_probe_src]).category == MEDIA,
          str(resolve_target(svc, "alac", [mp3_probe_src])))

    print("=== 3. MP4 → MKV（通用兼容） ===")
    _, status, out = convert(svc, src_mp4, "mkv")
    check("转换成功", status == "done" and out is not None and out.exists(), status)
    if out and out.exists():
        k = kinds(out)
        check("视频 h264", k.get("video") == "h264", str(k))
        check("音频 aac", k.get("audio") == "aac", str(k))
        mkv_src = out

    print("=== 4. MP4 → MP3（提取音轨） ===")
    _, status, mp3_out = convert(svc, src_mp4, "mp3")
    check("转换成功", status == "done" and mp3_out is not None and mp3_out.exists(), status)
    if mp3_out and mp3_out.exists():
        k = kinds(mp3_out)
        check("仅音频流且为 mp3", k == {"audio": "mp3"}, str(k))

    print("=== 5. MP4 → WAV ===")
    _, status, wav_out = convert(svc, src_mp4, "wav")
    check("转换成功", status == "done" and wav_out and wav_out.exists(), status)
    if wav_out and wav_out.exists():
        check("wav pcm_s16le", kinds(wav_out).get("audio") == "pcm_s16le", str(kinds(wav_out)))

    print("=== 6. MP4 → MOV（极速换容器 copy） ===")
    _, status, mov_out = convert(svc, src_mp4, "mov", profile="fastcopy")
    check("copy 成功", status == "done" and mov_out and mov_out.exists(), status)
    if mov_out and mov_out.exists():
        k = kinds(mov_out)
        check("保持 h264/aac", k.get("video") == "h264" and k.get("audio") == "aac", str(k))

    print("=== 7. MP4 → WEBM（网页优先 VP9+Opus） ===")
    _, status, webm_out = convert(svc, src_mp4, "webm", profile="web")
    check("转换成功", status == "done" and webm_out and webm_out.exists(), status)
    if webm_out and webm_out.exists():
        k = kinds(webm_out)
        check("vp9 + opus", k.get("video") == "vp9" and k.get("audio") == "opus", str(k))

    print("=== 8. MKV → MP4（兼容） ===")
    if mkv_src and mkv_src.exists():
        _, status, back_out = convert(svc, mkv_src, "mp4")
        check("转换成功", status == "done" and back_out and back_out.exists(), status)
        if back_out and back_out.exists():
            k = kinds(back_out)
            check("h264 + aac", k.get("video") == "h264" and k.get("audio") == "aac", str(k))

    print("=== 9. MP3 → FLAC（音频互转） ===")
    if mp3_out and mp3_out.exists():
        _, status, flac_out = convert(svc, mp3_out, "flac")
        check("转换成功", status == "done" and flac_out and flac_out.exists(), status)
        if flac_out and flac_out.exists():
            check("flac 编码", kinds(flac_out).get("audio") == "flac", str(kinds(flac_out)))

    print("=== 10. 不兼容组合的可读报错 ===")
    jid, status, _ = convert(svc, src_mp4, "webm", profile="fastcopy")
    err = _states.get(jid, {}).get("error", "")
    check("fastcopy→webm 失败", status == "failed", status)
    check("给出中文原因", "极速换容器" in err, err)

    print("=== 11. 不支持的源拒绝 ===")
    jid = svc.convert([mp3_probe_src], Format("mp4", MEDIA), preset={})
    svc.wait_all()
    job = svc.status(jid)
    check("音频→视频被拒绝", job is not None and job.status == "failed", str(job))
    check("拒绝原因可读", bool(job and job.error and "不支持" in job.error), str(job.error if job else ""))

    print("\n=== 12. 多音轨与字幕保留 ===")
    srt_src = TMP / "sub.srt"
    srt_src.write_text("1\n00:00:00,000 --> 00:00:01,400\n万象字幕\n", encoding="utf-8")
    multi_src = TMP / "multi.mkv"
    run_ff(["-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=1.5:size=160x120:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
            "-f", "lavfi", "-i", "sine=frequency=880:duration=1.5",
            "-i", str(srt_src),
            "-map", "0:v", "-map", "1:a", "-map", "2:a", "-map", "3:s",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-c:s", "srt", str(multi_src)])

    def counts(path: Path) -> dict[str, int]:
        out = {"video": 0, "audio": 0, "subtitle": 0}
        for s in probe(path):
            out[s["codec_type"]] = out.get(s["codec_type"], 0) + 1
        return out

    def audio_subs(path: Path) -> tuple[int, list[str]]:
        streams = probe(path)
        return (sum(1 for s in streams if s["codec_type"] == "audio"),
                [s.get("codec_name", "") for s in streams
                 if s["codec_type"] == "subtitle"])

    check("测试源含 2 条音轨 + 1 条字幕", counts(multi_src) ==
          {"video": 1, "audio": 2, "subtitle": 1}, str(counts(multi_src)))

    _, status, multi_mp4 = convert(svc, multi_src, "mp4")
    check("多轨 MKV → MP4 成功", status == "done" and multi_mp4 is not None
          and multi_mp4.exists(), status)
    if multi_mp4 and multi_mp4.exists():
        audios, subs = audio_subs(multi_mp4)
        check("MP4 保留 2 条音轨", audios == 2, str(probe(multi_mp4)))
        check("MP4 字幕转为 mov_text 并保留", subs == ["mov_text"], str(subs))

        _, status, back_mkv = convert(svc, multi_mp4, "mkv")
        check("多轨 MP4 → MKV 成功（字幕 mov_text → srt）",
              status == "done" and back_mkv is not None and back_mkv.exists(), status)
        if back_mkv and back_mkv.exists():
            audios, subs = audio_subs(back_mkv)
            check("MKV 保留 2 条音轨", audios == 2, str(probe(back_mkv)))
            check("MKV 字幕编码为 srt", subs == ["subrip"], str(subs))

    _, status, multi_webm = convert(svc, multi_src, "webm", profile="web")
    check("多轨 MKV → WEBM 成功", status == "done" and multi_webm is not None
          and multi_webm.exists(), status)
    if multi_webm and multi_webm.exists():
        audios, subs = audio_subs(multi_webm)
        check("WEBM 保留 2 条音轨", audios == 2, str(probe(multi_webm)))
        check("WEBM 不携带字幕（容器不支持）", subs == [], str(subs))

    print("\n=== 13. 视频 → GIF（调色板两遍法）===")
    gif_targets = {t.ext for t in svc.targets_for(src_mp4)}
    check("视频源目标含 gif", "gif" in gif_targets, str(gif_targets))

    _, status, gif_out = convert(svc, src_mp4, "gif")
    check("视频转 GIF 成功", status == "done" and gif_out is not None
          and gif_out.exists(), status)
    if gif_out and gif_out.exists():
        from PIL import Image
        with Image.open(gif_out) as im:
            frames, size = im.n_frames, im.size
        check("产物为 GIF89a", gif_out.read_bytes()[:6] == b"GIF89a")
        check("保留多帧（2 秒 × 12fps ≈ 24 帧）", frames >= 20, str(frames))
        check("宽度缩放到 480", size[0] == 480 and size[1] > 0, str(size))

    jid, status, _ = convert(svc, src_mp4, "gif", profile="fastcopy")
    err = _states.get(jid, {}).get("error", "")
    check("GIF 不支持极速换容器", status == "failed" and "重新编码" in err, err)

    print("\n=== 14. 音频响度标准化（-16 LUFS）===")
    quiet = TMP / "quiet.wav"
    run_ff(["-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-af", "volume=0.08", "-c:a", "pcm_s16le", str(quiet)])

    def lufs(path: Path) -> float:
        """用 loudnorm 的测量模式读整段积分响度。"""
        r = subprocess.run(
            [FF, "-hide_banner", "-nostdin", "-i", str(path), "-map", "0:a:0",
             "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
             "-f", "null", "-"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        blocks = re.findall(r"\{[^{}]*\}", r.stderr or "")
        return float(json.loads(blocks[-1])["input_i"])

    before = lufs(quiet)
    check("测试源本身偏轻（低于 -30 LUFS）", before < -30, str(before))

    jid = svc.convert([quiet], Format("m4a", MEDIA),
                      preset={"loudnorm": True, "quality": 85, "profile": "compat"})
    svc.wait_all()
    norm_job = svc.status(jid)
    check("标准化转换成功", norm_job is not None and norm_job.status == "done"
          and norm_job.output is not None and norm_job.output.exists(),
          str(norm_job.status if norm_job else "?"))
    if norm_job and norm_job.status == "done" and norm_job.output:
        after = lufs(norm_job.output)
        check("输出响度贴近 -16 LUFS（±1.5）", abs(after + 16) <= 1.5,
              f"{after}")
        check("产物体积有效", norm_job.output.stat().st_size > 1000,
              str(norm_job.output.stat().st_size))

    jid = svc.convert([quiet], Format("m4a", MEDIA), preset={"quality": 85})
    svc.wait_all()
    plain_job = svc.status(jid)
    if plain_job and plain_job.status == "done" and plain_job.output:
        check("未勾选时保持原响度", abs(lufs(plain_job.output) - before) <= 1.0,
              str(lufs(plain_job.output)))

    print("\n=== 15. 截取片段（起止秒）===")

    def media_duration(path: Path) -> float:
        out = subprocess.run(
            [FP, "-v", "error", "-show_entries", "format=duration",
             "-of", "json", str(path)],
            capture_output=True, text=True, check=True,
        )
        return float(json.loads(out.stdout)["format"]["duration"])

    jid = svc.convert([src_mp4], Format("mkv", MEDIA),
                      preset={"trim_start": 0.5, "trim_end": 1.5, "quality": 85})
    svc.wait_all()
    trim_job = svc.status(jid)
    check("截取 0.5–1.5 秒成功", trim_job is not None and trim_job.status == "done"
          and trim_job.output is not None, str(trim_job.error if trim_job else "?"))
    if trim_job and trim_job.status == "done" and trim_job.output:
        got = media_duration(trim_job.output)
        check("片段时长约 1 秒", abs(got - 1.0) <= 0.2, f"{got:.2f}")

    jid = svc.convert([src_mp4], Format("mkv", MEDIA),
                      preset={"trim_start": 1.2, "quality": 85})
    svc.wait_all()
    tail_job = svc.status(jid)
    check("只给起点则截到片尾", tail_job is not None and tail_job.status == "done",
          str(tail_job.error if tail_job else "?"))
    if tail_job and tail_job.status == "done" and tail_job.output:
        got = media_duration(tail_job.output)
        check("片尾片段约 0.8 秒", abs(got - 0.8) <= 0.2, f"{got:.2f}")

    jid = svc.convert([src_mp4], Format("mkv", MEDIA),
                      preset={"trim_start": 9, "trim_end": 10})
    svc.wait_all()
    bad_job = svc.status(jid)
    check("起点超时长被拒绝", bad_job is not None and bad_job.status == "failed"
          and "超出时长" in (bad_job.error or ""), str(bad_job.error if bad_job else ""))

    jid = svc.convert([src_mp4], Format("mkv", MEDIA),
                      preset={"trim_start": 1, "trim_end": 1})
    svc.wait_all()
    bad_job = svc.status(jid)
    check("终点必须大于起点", bad_job is not None and bad_job.status == "failed"
          and "大于起点" in (bad_job.error or ""), str(bad_job.error if bad_job else ""))

    print("\n=== 16. 视频转动图 WebP ===")
    webp_targets = {t.ext for t in svc.targets_for(src_mp4)}
    check("视频源目标含 webp", "webp" in webp_targets, str(webp_targets))

    _, status, webp_anim = convert(svc, src_mp4, "webp")
    check("视频转 WebP 成功", status == "done" and webp_anim is not None
          and webp_anim.exists(), status)
    if webp_anim and webp_anim.exists():
        from PIL import Image
        with Image.open(webp_anim) as im:
            frames, size, fmt = im.n_frames, im.size, im.format
            loop = im.info.get("loop")
        check("产物为多帧 WebP", fmt == "WEBP" and frames >= 20,
              f"{fmt} {frames}")
        check("宽度缩放到 480", size[0] == 480, str(size))
        check("循环次数为无限", loop == 0, str(loop))

    jid, status, _ = convert(svc, src_mp4, "webp", profile="fastcopy")
    err = _states.get(jid, {}).get("error", "")
    check("WebP 动图不支持极速换容器", status == "failed" and "重新编码" in err, err)

    print("\n=== 17. 音频淡入淡出 ===")
    fade_src = TMP / "fadesrc.wav"
    run_ff(["-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:a", "pcm_s16le", str(fade_src)])

    jid = svc.convert([fade_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85, "fade": 0.5})
    svc.wait_all()
    fade_job = svc.status(jid)
    fade_out = fade_job.output if fade_job and fade_job.status == "done" else None
    check("淡入淡出转换完成",
          fade_out is not None and fade_out.is_file(),
          f"{fade_job.status if fade_job else 'no job'} | "
          f"{fade_job.error if fade_job else ''}")
    if fade_out and fade_out.is_file():
        dur = duration_of(fade_out)
        check("淡入淡出不改变时长（约 3 秒）",
              dur is not None and 2.8 <= dur <= 3.2, str(dur))
        mid = mean_volume(fade_out, 1.4, 0.1)
        head = mean_volume(fade_out, 0.0, 0.1)
        tail = mean_volume(fade_out, 2.9, 0.1)
        check("开头明显变轻（淡入生效）",
              mid is not None and head is not None and head < mid - 8,
              f"head={head} mid={mid}")
        check("结尾明显变轻（淡出生效）",
              mid is not None and tail is not None and tail < mid - 8,
              f"tail={tail} mid={mid}")

    jid = svc.convert([fade_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85,
                              "trim_start": 0.5, "trim_end": 2.5, "fade": 0.3})
    svc.wait_all()
    trim_fade_job = svc.status(jid)
    trim_fade_out = (trim_fade_job.output
                     if trim_fade_job and trim_fade_job.status == "done" else None)
    check("截取 + 淡入淡出可组合",
          trim_fade_out is not None and trim_fade_out.is_file(),
          f"{trim_fade_job.status if trim_fade_job else 'no job'} | "
          f"{trim_fade_job.error if trim_fade_job else ''}")
    if trim_fade_out and trim_fade_out.is_file():
        dur = duration_of(trim_fade_out)
        head = mean_volume(trim_fade_out, 0.0, 0.1)
        mid = mean_volume(trim_fade_out, 0.9, 0.1)
        check("组合后时长为片段长度（约 2 秒）",
              dur is not None and 1.8 <= dur <= 2.2, str(dur))
        check("组合后淡入仍作用在片段开头",
              mid is not None and head is not None and head < mid - 8,
              f"head={head} mid={mid}")

    jid = svc.convert([fade_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85,
                              "loudnorm": True, "fade": 0.4})
    svc.wait_all()
    both_job = svc.status(jid)
    both_out = both_job.output if both_job and both_job.status == "done" else None
    check("响度标准化 + 淡入淡出可组合（单条 -af）",
          both_out is not None and both_out.is_file(),
          f"{both_job.status if both_job else 'no job'} | "
          f"{both_job.error if both_job else ''}")
    if both_out and both_out.is_file():
        dur = duration_of(both_out)
        check("组合后时长保持", dur is not None and 2.8 <= dur <= 3.2, str(dur))

    jid = svc.convert([fade_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85, "fade": 0})
    svc.wait_all()
    bad_fade = svc.status(jid)
    check("0 秒淡入淡出被拒绝",
          bad_fade is not None and bad_fade.status == "failed"
          and "大于 0" in (bad_fade.error or ""),
          str(bad_fade.error if bad_fade else ""))
    jid = svc.convert([fade_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85, "fade": 5})
    svc.wait_all()
    long_fade = svc.status(jid)
    check("超过总时长一半被拒绝",
          long_fade is not None and long_fade.status == "failed"
          and "超过音频总时长" in (long_fade.error or ""),
          str(long_fade.error if long_fade else ""))
    jid = svc.convert([fade_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85, "fade": "abc"})
    svc.wait_all()
    bad_str = svc.status(jid)
    check("非数字淡入淡出被拒绝",
          bad_str is not None and bad_str.status == "failed"
          and "必须是数字" in (bad_str.error or ""),
          str(bad_str.error if bad_str else ""))

    print("\n=== 18. 音量增益与峰值限制 ===")
    gain_src = TMP / "gainsrc.wav"
    run_ff(["-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-af", "volume=1.6", "-c:a", "pcm_s16le", str(gain_src)])
    base_mean = mean_volume(gain_src, 0.0, 1.5)

    jid = svc.convert([gain_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85, "gain": 6})
    svc.wait_all()
    gain_job = svc.status(jid)
    gain_out = gain_job.output if gain_job and gain_job.status == "done" else None
    check("音量增益转换完成",
          gain_out is not None and gain_out.is_file(),
          f"{gain_job.status if gain_job else 'no job'} | "
          f"{gain_job.error if gain_job else ''}")
    if gain_out and gain_out.is_file():
        boosted = mean_volume(gain_out, 0.0, 1.5)
        check("+6 dB 增益实测约抬高 6 dB",
              base_mean is not None and boosted is not None
              and 5.0 <= boosted - base_mean <= 7.0,
              f"base={base_mean} boosted={boosted}")

    jid = svc.convert([gain_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85, "gain": 50})
    svc.wait_all()
    bad_gain = svc.status(jid)
    check("增益超出 +30 dB 被拒绝",
          bad_gain is not None and bad_gain.status == "failed"
          and "30" in (bad_gain.error or ""),
          str(bad_gain.error if bad_gain else ""))
    jid = svc.convert([gain_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85, "gain": "abc"})
    svc.wait_all()
    bad_gain_str = svc.status(jid)
    check("非数字增益被拒绝",
          bad_gain_str is not None and bad_gain_str.status == "failed"
          and "必须是数字" in (bad_gain_str.error or ""),
          str(bad_gain_str.error if bad_gain_str else ""))

    limit_src = TMP / "limitsrc.wav"
    run_ff(["-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-af", "volume=7.2", "-c:a", "pcm_s16le", str(limit_src)])
    jid = svc.convert([limit_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85,
                              "gain": 20, "limit": -1})
    svc.wait_all()
    limit_job = svc.status(jid)
    limit_out = limit_job.output if limit_job and limit_job.status == "done" else None
    check("增益 + 峰值限制转换完成",
          limit_out is not None and limit_out.is_file(),
          f"{limit_job.status if limit_job else 'no job'} | "
          f"{limit_job.error if limit_job else ''}")
    if limit_out and limit_out.is_file():
        peak = max_volume(limit_out)
        check("峰值被压到 -1 dB 附近",
              peak is not None and -2.0 <= peak <= -0.4, str(peak))

    jid = svc.convert([limit_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85, "limit": 5})
    svc.wait_all()
    bad_limit = svc.status(jid)
    check("峰值限制高于 0 dB 被拒绝",
          bad_limit is not None and bad_limit.status == "failed"
          and "0 dB" in (bad_limit.error or ""),
          str(bad_limit.error if bad_limit else ""))
    jid = svc.convert([limit_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85, "limit": "abc"})
    svc.wait_all()
    bad_limit_str = svc.status(jid)
    check("非数字峰值限制被拒绝",
          bad_limit_str is not None and bad_limit_str.status == "failed"
          and "必须是数字" in (bad_limit_str.error or ""),
          str(bad_limit_str.error if bad_limit_str else ""))

    jid = svc.convert([limit_src], Format("flac", MEDIA),
                      preset={"profile": "compat", "quality": 85,
                              "gain": 6, "limit": -1, "fade": 0.3})
    svc.wait_all()
    combo_job = svc.status(jid)
    combo_out = combo_job.output if combo_job and combo_job.status == "done" else None
    check("增益 + 限幅 + 淡入淡出可组合",
          combo_out is not None and combo_out.is_file(),
          f"{combo_job.status if combo_job else 'no job'} | "
          f"{combo_job.error if combo_job else ''}")
    if combo_out and combo_out.is_file():
        peak = max_volume(combo_out)
        head = mean_volume(combo_out, 0.0, 0.1)
        mid = mean_volume(combo_out, 0.9, 0.1)
        check("组合后峰值仍受 -1 dB 限制",
              peak is not None and -2.0 <= peak <= -0.4, str(peak))
        check("组合后淡入仍生效",
              head is not None and mid is not None and head < mid - 8,
              f"head={head} mid={mid}")

    print("\n=== 19. 扩展输出格式（老容器 / 音频编码）===")
    extended_video = {
        "avi": {"video": "mpeg4", "audio": "mp3"},
        "wmv": {"video": "wmv2", "audio": "wmav2"},
        "flv": {"video": "h264", "audio": "aac"},
        "ts": {"video": "h264", "audio": "aac"},
        "mpg": {"video": "mpeg2video", "audio": "mp2"},
        "3gp": {"video": "h264", "audio": "aac"},
        "m4v": {"video": "h264"},
        "ogv": {"video": "theora", "audio": "vorbis"},
        "vob": {"video": "mpeg2video", "audio": "mp2"},
        "asf": {"video": "wmv2", "audio": "wmav2"},
        "mxf": {"video": "mpeg2video", "audio": "pcm_s16le"},
        "m2ts": {"video": "h264", "audio": "aac"},
        "3g2": {"video": "h264", "audio": "aac"},
    }
    produced: dict[str, Path] = {}
    for ext, expected in extended_video.items():
        _, status, out = convert(svc, src_mp4, ext)
        check(f"MP4 → {ext.upper()} 成功",
              status == "done" and out is not None and out.exists(), status)
        if out and out.exists():
            produced[ext] = out
            k = kinds(out)
            check(f"{ext.upper()} 编码符合预期", k == expected, str(k))

    extended_audio = {
        "aac": "aac",
        "alac": "alac",
        "opus": "opus",
        "wma": "wmav2",
        "aiff": "pcm_s16be",
        "mka": "flac",
        "amr": "amr_nb",
        "ac3": "ac3",
        "eac3": "eac3",
        "dts": "dts",
        "wv": "wavpack",
    }
    for ext, codec in extended_audio.items():
        _, status, out = convert(svc, src_mp4, ext)
        check(f"MP4 → {ext.upper()} 成功",
              status == "done" and out is not None and out.exists(), status)
        if out and out.exists():
            produced[ext] = out
            k = kinds(out)
            check(f"{ext.upper()} 仅音频且编码为 {codec}",
                  k == {"audio": codec}, str(k))
            if ext == "alac":
                check("ALAC 产物使用 M4A 封装", out.suffix.lower() == ".m4a",
                      str(out))

    print("\n=== 20. 新容器/音频的魔数回读 ===")
    for ext in ("ogv", "vob", "asf", "mxf", "m2ts", "3g2",
                "mka", "amr", "ac3", "eac3", "dts", "wv"):
        candidate = produced.get(ext)
        check(f"{ext.upper()} 产物存在", candidate is not None, ext)
        if candidate is not None:
            detected = svc.detector.detect(candidate)
            check(f"{ext.upper()} 魔数识别为 {ext}",
                  detected.ext == ext and detected.category == MEDIA,
                  str(detected))

    # 清理测试产物（data/output 里以 mediasrc / probe 开头的文件）
    for p in list(OUTPUT.glob("mediasrc*")) + list(OUTPUT.glob("probe*")) \
            + list(OUTPUT.glob("multi*")) + list(OUTPUT.glob("quiet*")) \
            + list(OUTPUT.glob("fadesrc*")) + list(OUTPUT.glob("gainsrc*")) \
            + list(OUTPUT.glob("limitsrc*")):
        if p.is_file():
            p.unlink()
    shutil.rmtree(TMP, ignore_errors=True)

    print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
