"""音视频引擎适配器：FFmpeg 编解码 + ffprobe 时长探测。

要点（见架构文档第十二章）：
- 容器与编码分离：目标扩展名只是外壳，编码预设由 preset["profile"] 决定
  （compat 通用兼容 / compact 高清省空间 / web 网页优先 / fastcopy 极速换容器）。
- 四套预设替代一堆参数；极速换容器使用 -c copy，不重编码、秒级完成。
- 进度：ffmpeg -progress pipe:1 输出 key=value，按 ffprobe 时长换算百分比。
- 取消：preset 传入 cancel_event（threading.Event），置位后终止进程。
- 错误：把 ffmpeg stderr 转成可读中文原因，而不是把整段日志甩给用户。
- 引擎位置：环境变量 FFMPEG_PATH / FFPROBE_PATH → 工程 tools/ffmpeg/ → PATH。
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from domain.model import Job, Result

VIDEO_CONTAINERS = (
    "mp4", "mkv", "webm", "mov",
    "avi", "wmv", "flv", "ts", "mpg", "mpeg", "3gp", "m4v",
    "ogv", "vob", "asf", "mxf", "m2ts", "3g2",
)
AUDIO_TARGETS = (
    "mp3", "wav", "flac", "m4a", "alac", "ogg",
    "aac", "opus", "wma", "aiff",
    "mka", "amr", "ac3", "eac3", "dts", "wv",
)

# 响度标准化目标：-16 LUFS 是播客/短视频平台的通用取值
LOUDNORM_TARGET = "loudnorm=I=-16:TP=-1.5:LRA=11"

# 编码预设（界面展示顺序即此顺序）
PROFILES = {
    "compat": "通用兼容（H.264 + AAC）",
    "compact": "高清省空间（H.265 + AAC）",
    "web": "网页优先（VP9 + Opus）",
    "fastcopy": "极速换容器（不重编码）",
}

_PROGRESS_KEYS = {
    "frame", "fps", "stream_0_0_q", "bitrate", "total_size", "out_time_us",
    "out_time_ms", "out_time", "dup_frames", "drop_frames", "speed",
    "progress",
}


def find_tool(name: str) -> str | None:
    """定位 ffmpeg / ffprobe：环境变量 → 可写根/包内 tools/ffmpeg → PATH。"""
    env = os.environ.get(f"{name.upper()}_PATH")
    if env and Path(env).is_file():
        return env
    from paths import tool_roots

    for root in tool_roots():
        for cand in (
            root / "tools" / "ffmpeg" / f"{name}.exe",
            root / "tools" / "ffmpeg" / name,
        ):
            if cand.is_file():
                return str(cand)
    return shutil.which(name)


class MediaEngine:
    """音视频引擎：领域层不知道背后是 FFmpeg。"""

    def __init__(self) -> None:
        self.ffmpeg = find_tool("ffmpeg")
        self.ffprobe = find_tool("ffprobe")

    def available(self) -> bool:
        return bool(self.ffmpeg)

    def plan_error(self, job: Job) -> str | None:
        """只跑参数校验（_media_plan），不碰 ffmpeg 可执行文件。"""
        preset = dict(job.preset or {})
        target = job.target_format.ext.lower()
        profile = (preset.get("profile") or "compat").lower()
        _, error = self._media_plan(preset, target, profile)
        return error

    # ---------------------------------------------------------------- 入口
    def run(self, job: Job, preset: dict, output: Path) -> Result:
        if not self.ffmpeg:
            # 文案由错误码渲染（locales/*/messages.json 的
            # engine.ffmpeg_missing）；这里的中文只作没有该词条时的兜底。
            return Result.failure(
                "未找到 FFmpeg：请把 ffmpeg 与 ffprobe 放入 tools/ffmpeg/、"
                "加入 PATH，或用系统包管理器安装（Linux：apt install ffmpeg）。",
                code="engine.ffmpeg_missing",
            )
        src = job.primary_source
        target = job.target_format.ext.lower()
        profile = (preset.get("profile") or "compat").lower()
        quality = int(preset.get("quality", 85) or 85)

        media, media_err = self._media_plan(preset, target, profile)
        if media_err:
            return Result.failure(media_err)

        if target == "frame":
            return self._extract_frame(job, preset, output)

        if target == "frames":
            return self._extract_even_frames(job, preset, output)

        if target == "storyboard":
            return self._make_storyboard(job, preset, output)

        codec_args, err = self._build_codec_args(target, profile, quality, media)
        if err:
            return Result.failure(err)

        # DSF 是 1bit/2.8MHz DSD，FFmpeg 默认解成 352.8kHz PCM；无损目标降到
        # 88.2kHz，否则文件体积翻四倍；有损目标统一到 48kHz（AMR 固定 8kHz 除外）。
        if src.suffix.lower() == ".dsf" and target in AUDIO_TARGETS:
            if target in ("wav", "flac", "aiff", "mka", "wv", "alac"):
                codec_args.extend(["-ar", "88200"])
            elif target != "amr":
                codec_args.extend(["-ar", "48000"])

        # 用户显式给的采样率/声道/码率要压过容器默认值，所以放在 DSF 默认之后
        if media["audio_args"]:
            codec_args = self._strip_pairs(codec_args, ("-ar", "-ac"))
            codec_args = [*codec_args, *media["audio_args"]]
        if media["abitrate"]:
            codec_args = self._strip_pairs(codec_args, ("-b:a",))
            codec_args = [*codec_args, "-b:a", f"{media['abitrate']}k"]
        if media["bitrate"]:
            # CRF 与固定码率互斥：先摘掉编码器自带的码率/质量参数，再写 -b:v
            codec_args = self._strip_pairs(
                codec_args, ("-crf", "-q:v", "-qscale:v", "-qp", "-b:v")
            )
            codec_args = [*codec_args, "-b:v", f"{media['bitrate']}k"]
        if media["no_audio"]:
            codec_args = self._strip_pairs(
                codec_args, ("-c:a", "-b:a", "-ar", "-ac", "-af")
            )
            codec_args = [*codec_args, "-an"]

        duration = self._probe_duration(src)
        trim_args, clip_duration, trim_err = self._trim_span(preset, duration)
        if trim_err:
            return Result.failure(trim_err)
        if trim_args:
            # 截取片段时进度分母用片段时长，否则进度条永远到不了 100%
            duration = clip_duration or duration

        filters: list[str] = []
        video_filters: list[str] = list(media["video_filters"])
        subtitle_path = preset.get("subtitle")
        if subtitle_path not in (None, ""):
            if target not in VIDEO_CONTAINERS:
                return Result.failure(
                    "字幕烧录只支持视频输出，请选择 mp4 / mkv / mov 等视频格式。",
                    code="media.burn_video_only",
                )
            if profile == "fastcopy":
                return Result.failure(
                    "字幕烧录需要重新编码，不能使用「极速换容器」预设。",
                    code="media.burn_needs_encode",
                )
            sub_err = self._check_subtitle_file(Path(str(subtitle_path)))
            if sub_err:
                return Result.failure(sub_err)
            video_filters.append(self._subtitle_filter(Path(str(subtitle_path))))
        if preset.get("loudnorm") and target in AUDIO_TARGETS:
            filt = self._loudnorm_filter(src, trim_args)
            if filt:
                filters.append(filt)
        if target in AUDIO_TARGETS:
            level, level_err = self._level_filters(preset)
            if level_err:
                return Result.failure(level_err)
            filters.extend(level)
            fade_start = 0.0
            raw_start = preset.get("trim_start")
            if raw_start not in (None, ""):
                # 此时 _trim_span 已校验过，能安全转 float
                fade_start = float(raw_start)
            fade, fade_err = self._fade_filter(preset, duration, fade_start)
            if fade_err:
                return Result.failure(fade_err)
            if fade:
                filters.append(fade)
        if media["volume"] is not None and not media["no_audio"]:
            filters.append(f"volume={media['volume']}dB")
        if filters:
            # 响度、淡入淡出与音量共用一条 -af，避免后一个 -af 覆盖前一个
            codec_args = ["-af", ",".join(filters), *codec_args]

        if video_filters:
            codec_args = ["-vf", ",".join(video_filters), *codec_args]

        streams = self._probe_streams(src)
        cancel = preset.get("cancel_event")

        output.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-y", "-i", str(src),
            *trim_args,
            *self._mapping_args(target, profile, streams,
                                burn=bool(video_filters)),
            *codec_args,
            "-map_metadata", "0",
            "-progress", "pipe:1", "-nostats",
            str(output),
        ]

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
        except OSError as exc:
            return Result.failure(
                f"无法启动 FFmpeg：{exc}",
                code="media.spawn_failed",
                params={"detail": str(exc)},
            )

        err_lines: list[str] = []
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.strip()
                if cancel is not None and cancel.is_set():
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    output.unlink(missing_ok=True)
                    return Result.failure("已取消", code="common.canceled")
                if "=" in line:
                    key, _, val = line.partition("=")
                    if key in _PROGRESS_KEYS:
                        if key == "out_time_us" and duration:
                            try:
                                us = int(val)
                                job.progress = max(0.0, min(0.99, us / 1e6 / duration))
                            except ValueError:
                                pass
                        continue
                if line:
                    err_lines.append(line)
            proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()

        if proc.returncode != 0:
            output.unlink(missing_ok=True)
            message, code, params = self._humanize_error(err_lines, profile)
            return Result.failure(message, code=code, params=params)
        if not output.exists() or output.stat().st_size == 0:
            return Result.failure(
                "FFmpeg 未产出有效文件，请检查源文件是否损坏。",
                code="media.no_output",
            )

        job.progress = 1.0
        return Result.success(output)

    # ---------------------------------------------------------------- 参数
    # ------------------------------------------------------------ 重编码参数
    # 分辨率 / 帧率 / 码率 / 采样率 / 声道 / 音量 / 去音轨。
    # 只有重新编码才谈得上这些：-c copy 一个都改不了，所以 fastcopy 直接拒绝。
    _SIZE_ALIASES = {
        "360p": 360, "480p": 480, "540p": 540, "720p": 720,
        "1080p": 1080, "1440p": 1440, "2160p": 2160,
    }
    _MEDIA_KEYS = (
        "media_size", "media_fps", "media_bitrate", "media_abrate",
        "media_arate", "media_channels", "media_volume", "media_no_audio",
    )
    # 无损/未压缩目标谈码率没有意义：FFmpeg 会忽略或直接报错
    _LOSSLESS_AUDIO = ("wav", "flac", "aiff", "alac", "mka", "wv", "dts")

    @staticmethod
    def _strip_pairs(args: list[str], flags: tuple[str, ...]) -> list[str]:
        """从 ffmpeg 参数里摘掉指定开关及其取值（只对带一个值的开关有效）。"""
        out: list[str] = []
        i = 0
        while i < len(args):
            if args[i] in flags and i + 1 < len(args):
                i += 2
                continue
            out.append(args[i])
            i += 1
        return out

    @staticmethod
    def _scale_expr(media: dict) -> str | None:
        """把宽高翻成 scale 表达式；只给高时宽度按 -2 自动补偶数。"""
        w, h = media.get("width"), media.get("height")
        if w and h:
            return f"scale={w}:{h}:flags=lanczos"
        if h:
            return f"scale=-2:{h}:flags=lanczos"
        if w:
            return f"scale={w}:-2:flags=lanczos"
        return None

    def _media_plan(self, preset: dict, target: str, profile: str
                    ) -> tuple[dict, str | None]:
        """校验并翻译媒体参数；任何一项不合法都在动手前返回中文原因。"""
        plan: dict = {
            "video_filters": [], "audio_args": [], "bitrate": None,
            "abitrate": None, "no_audio": False, "volume": None,
            "width": None, "height": None, "fps": None,
        }
        requested = [
            k for k in self._MEDIA_KEYS
            if preset.get(k) not in (None, "", False)
        ]
        if not requested:
            return plan, None
        if target in ("frame", "frames", "storyboard"):
            return plan, "抽帧目标不重编码整段视频，不能用画面或音轨参数。"
        if profile == "fastcopy":
            return plan, (
                "「极速换容器」不重新编码，改不了分辨率、帧率、码率、采样率、"
                "声道或音量；请改用「通用兼容」或「轻量压缩」预设。"
            )
        if target not in AUDIO_TARGETS and target not in VIDEO_CONTAINERS \
                and target not in ("gif", "webp"):
            return plan, f"{target.upper()} 不是音视频目标，这些参数用不上。"

        # 分辨率
        raw = str(preset.get("media_size") or "").strip().lower()
        if raw:
            if target in AUDIO_TARGETS:
                return plan, "音频目标没有画面，不能用「分辨率」。"
            if raw in self._SIZE_ALIASES:
                plan["height"] = self._SIZE_ALIASES[raw]
            else:
                m = re.fullmatch(r"(\d{2,5})\s*[x×*]\s*(\d{2,5})", raw)
                if not m:
                    return plan, ("分辨率要写成 1280x720，"
                                  "或 1080p / 720p / 480p / 360p。")
                w, h = int(m.group(1)), int(m.group(2))
                if not (16 <= w <= 16384 and 16 <= h <= 16384):
                    return plan, "分辨率范围 16–16384 像素。"
                if w % 2 or h % 2:
                    return plan, "H.264 要求宽高都是偶数，请改成偶数分辨率。"
                plan["width"], plan["height"] = w, h

        # 帧率
        raw = preset.get("media_fps")
        if raw not in (None, ""):
            if target in AUDIO_TARGETS:
                return plan, "音频目标没有画面，不能用「帧率」。"
            try:
                fps = int(float(raw))
            except (TypeError, ValueError):
                return plan, "帧率要填数字，如 24 / 25 / 30 / 60。"
            if not 1 <= fps <= 120:
                return plan, "帧率要在 1–120 之间。"
            if target == "mxf" and fps != 25:
                return plan, "MXF 标准要求 25fps，不能改成其他帧率。"
            plan["fps"] = fps

        # 视频码率
        raw = preset.get("media_bitrate")
        if raw not in (None, ""):
            if target in AUDIO_TARGETS:
                return plan, "音频目标没有画面，不能用「视频码率」。"
            if target in ("gif", "webp"):
                return plan, ("GIF / 动图 WebP 不使用视频码率，"
                              "请调分辨率、帧率或质量。")
            try:
                vbr = int(float(raw))
            except (TypeError, ValueError):
                return plan, "视频码率要填数字（kbps），如 2500。"
            if not 100 <= vbr <= 100000:
                return plan, "视频码率要在 100–100000 kbps 之间。"
            plan["bitrate"] = vbr

        # 音频码率
        raw = preset.get("media_abrate")
        if raw not in (None, ""):
            if target in self._LOSSLESS_AUDIO:
                return plan, "无损目标不设音频码率，请改用采样率或声道。"
            if target in ("gif", "webp"):
                return plan, "GIF / 动图 WebP 不保留音轨，不能用「音频码率」。"
            try:
                abr = int(float(raw))
            except (TypeError, ValueError):
                return plan, "音频码率要填数字（kbps），如 128。"
            if not 16 <= abr <= 512:
                return plan, "音频码率要在 16–512 kbps 之间。"
            plan["abitrate"] = abr

        # 采样率
        raw = preset.get("media_arate")
        if raw not in (None, ""):
            try:
                arate = int(float(raw))
            except (TypeError, ValueError):
                return plan, "采样率要填数字（Hz），如 44100 或 48000。"
            if not 8000 <= arate <= 192000:
                return plan, "采样率要在 8000–192000 Hz 之间。"
            if target == "amr" and arate != 8000:
                return plan, "AMR-NB 固定 8kHz，不能改采样率。"
            if target == "mxf" and arate != 48000:
                return plan, "MXF 要求 48kHz 音频，不能改采样率。"
            plan["audio_args"].extend(["-ar", str(arate)])

        # 声道
        raw = preset.get("media_channels")
        if raw not in (None, ""):
            try:
                ch = int(float(raw))
            except (TypeError, ValueError):
                return plan, "声道只能填 1（单声道）或 2（立体声）。"
            if ch not in (1, 2):
                return plan, "声道只能填 1（单声道）或 2（立体声）。"
            if target == "amr" and ch != 1:
                return plan, "AMR-NB 固定单声道，不能改声道。"
            plan["audio_args"].extend(["-ac", str(ch)])

        # 音量
        raw = preset.get("media_volume")
        if raw not in (None, ""):
            try:
                vol = round(float(raw), 2)
            except (TypeError, ValueError):
                return plan, "音量要填 dB 数值，如 3 或 -6。"
            if not -30 <= vol <= 30:
                return plan, "音量增益要在 -30–30 dB 之间。"
            plan["volume"] = vol

        # 去音轨
        if preset.get("media_no_audio"):
            if target in AUDIO_TARGETS:
                return plan, "音频目标本身就是纯音频，不能用「去掉音轨」。"
            if plan["volume"] is not None:
                return plan, "「去掉音轨」和「音量」互相矛盾，只能留一个。"
            if plan["abitrate"]:
                return plan, "「去掉音轨」和「音频码率」互相矛盾，只能留一个。"
            plan["no_audio"] = True
            plan["audio_args"] = []

        # GIF / 动图 WebP 的画面参数在 _build_codec_args 里合进 filter_complex，
        # 这里再挂一条 -vf 会与复杂滤镜冲突（simple 与 complex 不能同时用）
        if target in ("gif", "webp"):
            return plan, None
        # 画面滤镜顺序：先缩放、再改帧率，最后才压字幕
        scale = self._scale_expr(plan)
        if scale:
            plan["video_filters"].append(scale)
        if plan["fps"]:
            plan["video_filters"].append(f"fps={plan['fps']}")
        return plan, None

    # ---------------------------------------------------------------- 抽帧
    def _extract_frame(self, job: Job, preset: dict, output: Path) -> Result:
        """按时间点抽取一帧为 PNG。

        时间用输出侧 -ss，落到精确帧而不是最近关键帧；长视频会从头上解码，
        但只解一帧就停，代价可接受。frame_at 支持秒数或 HH:MM:SS(.ms)。
        """
        raw = preset.get("frame_at", 0)
        at, err = self._parse_timestamp(raw)
        if err:
            return Result.failure(err)

        duration = self._probe_duration(job.primary_source)
        if duration is not None:
            if at >= duration:
                return Result.failure(
                    f"抽帧时间超出视频时长（源仅 {duration:.1f} 秒）。",
                    code="media.frame_beyond_duration",
                    params={"duration": f"{duration:.1f}"},
                )
        if at < 0:
            return Result.failure(
                "抽帧时间不能为负数。",
                code="media.frame_negative_time",
            )

        output.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-y", "-i", str(job.primary_source),
            "-map", "0:v:0", "-ss", f"{at:.3f}",
            "-frames:v", "1", "-an", "-sn", "-dn",
            "-update", "1", str(output),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
        except OSError as exc:
            return Result.failure(
                f"无法启动 FFmpeg：{exc}",
                code="media.spawn_failed",
                params={"detail": str(exc)},
            )

        cancel = preset.get("cancel_event")
        job.progress = 0.2
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                output.unlink(missing_ok=True)
                return Result.failure("已取消", code="common.canceled")
            try:
                proc.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
        _, stderr = proc.communicate()
        if proc.returncode != 0:
            output.unlink(missing_ok=True)
            tail = (stderr or "").strip().splitlines()[-1:] or ["FFmpeg 返回非零退出码"]
            return Result.failure(
                f"抽取视频帧失败：{tail[0]}",
                code="media.frame_extract_failed",
                params={"detail": tail[0]},
            )
        if not output.exists() or output.stat().st_size == 0:
            output.unlink(missing_ok=True)
            return Result.failure(
                "未抽取到视频帧，请检查时间点是否在视频范围内。",
                code="media.frame_empty",
            )
        job.progress = 1.0
        return Result.success(output)

    def _extract_even_frames(self, job: Job, preset: dict,
                             output: Path) -> Result:
        """按总时长均匀抽取 N 帧，输出 PNG 序列目录。"""
        count, _, err = self._frame_options(preset)
        if err:
            return Result.failure(err)
        if not any(s.get("codec_type") == "video" for s in self._probe_streams(
                job.primary_source)):
            return Result.failure(
                "源文件没有视频画面，不能均匀抽帧。",
                code="media.frame_no_video",
            )
        duration = self._probe_duration(job.primary_source)
        if duration is None or duration <= 0:
            return Result.failure(
                "无法读取视频时长，不能均匀抽帧。",
                code="media.frame_no_duration",
            )

        output.mkdir(parents=True, exist_ok=True)
        cancel = preset.get("cancel_event")
        for i, at in enumerate(self._frame_times(duration, count), start=1):
            if cancel is not None and cancel.is_set():
                shutil.rmtree(output, ignore_errors=True)
                return Result.failure("已取消", code="common.canceled")
            path = output / f"frame-{i:03d}.png"
            err = self._grab_frame(job.primary_source, at, path, cancel,
                                   label=f"第 {i} 帧")
            if err:
                shutil.rmtree(output, ignore_errors=True)
                return Result.failure(
                    err,
                    code="common.canceled" if err == "已取消" else None,
                )
            job.progress = min(0.95, 0.1 + 0.85 * i / count)
        job.progress = 1.0
        return Result.success(output)

    def _make_storyboard(self, job: Job, preset: dict,
                         output: Path) -> Result:
        """均匀抽帧后拼成一张带时间码的缩略图联系表。"""
        count, cols, err = self._frame_options(preset)
        if err:
            return Result.failure(err)
        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(
            prefix=f".{output.stem}-frames-", dir=str(output.parent)
        ))
        try:
            frames = self._extract_even_frames(job, preset, tmp)
            if not frames.ok:
                return frames
            duration = self._probe_duration(job.primary_source) or 0.0
            images = sorted(tmp.glob("frame-*.png"))
            if not images:
                return Result.failure("没有抽取到可用于拼版的帧。")
            first = images[0]
            with Image.open(first) as probe:
                ratio = probe.height / max(1, probe.width)
            thumb_w = 320
            thumb_h = max(90, round(thumb_w * ratio))
            cap_h, gap, pad = 24, 12, 16
            cols = max(1, min(cols, len(images)))
            rows = math.ceil(len(images) / cols)
            sheet = Image.new(
                "RGB",
                (pad * 2 + cols * thumb_w + (cols - 1) * gap,
                 pad * 2 + rows * (thumb_h + cap_h) + (rows - 1) * gap),
                (18, 18, 22),
            )
            draw = ImageDraw.Draw(sheet)
            font = self._font(14)
            times = self._frame_times(duration, len(images))
            for idx, path in enumerate(images):
                row, col = divmod(idx, cols)
                x = pad + col * (thumb_w + gap)
                y = pad + row * (thumb_h + cap_h + gap)
                draw.rectangle([x, y, x + thumb_w, y + thumb_h], fill=(32, 32, 38))
                with Image.open(path) as frame:
                    thumb = ImageOps.contain(frame.convert("RGB"),
                                            (thumb_w, thumb_h))
                ox = x + (thumb_w - thumb.width) // 2
                oy = y + (thumb_h - thumb.height) // 2
                sheet.paste(thumb, (ox, oy))
                label = self._timecode(times[idx]) if idx < len(times) else ""
                draw.text((x + 4, y + thumb_h + 4), label,
                          fill=(190, 190, 200), font=font)
                job.progress = min(0.95, 0.85 + 0.1 * (idx + 1) / len(images))
            sheet.save(output, format="PNG")
            job.progress = 1.0
            return Result.success(output)
        except OSError as exc:
            output.unlink(missing_ok=True)
            return Result.failure(f"生成缩略图拼版失败：{exc}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _grab_frame(self, src: Path, at: float, output: Path,
                    cancel, label: str = "") -> str | None:
        """抽单帧到指定路径；成功返回 None，失败返回中文原因。"""
        output.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-y", "-i", str(src), "-map", "0:v:0", "-ss", f"{at:.3f}",
            "-frames:v", "1", "-an", "-sn", "-dn",
            "-update", "1", str(output),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=creationflags,
            )
        except OSError as exc:
            return f"无法启动 FFmpeg：{exc}"
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                output.unlink(missing_ok=True)
                return "已取消"
            try:
                proc.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
        _, stderr = proc.communicate()
        if proc.returncode != 0:
            output.unlink(missing_ok=True)
            tail = (stderr or "").strip().splitlines()[-1:] or ["FFmpeg 返回非零退出码"]
            return f"抽取{label or '视频帧'}失败：{tail[0]}"
        if not output.exists() or output.stat().st_size == 0:
            output.unlink(missing_ok=True)
            return f"未抽取到{label or '视频帧'}，请检查源视频是否可解码。"
        return None

    @staticmethod
    def _frame_options(preset: dict) -> tuple[int, int, str | None]:
        raw_count = preset.get("frame_count", 12)
        raw_cols = preset.get("frame_columns", 4)
        try:
            count = int(raw_count)
            cols = int(raw_cols)
        except (TypeError, ValueError):
            return 0, 0, "帧数量与每行帧数必须是整数。"
        if not 1 <= count <= 120:
            return 0, 0, "帧数量需在 1–120 之间。"
        if not 1 <= cols <= 10:
            return 0, 0, "每行帧数需在 1–10 之间。"
        return count, cols, None

    @staticmethod
    def _frame_times(duration: float, count: int) -> list[float]:
        """均匀取段首：0、duration/count、…，最后一帧不贴片尾。"""
        return [duration * i / count for i in range(count)]

    @staticmethod
    def _timecode(seconds: float) -> str:
        total = max(0, int(seconds))
        return f"{total // 60:02d}:{total % 60:02d}"

    @staticmethod
    def _font(size: int):
        for name in ("arial.ttf", "DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(name, size)
            except OSError:
                continue
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()

    @staticmethod
    def _parse_timestamp(raw: object) -> tuple[float, str | None]:
        """解析秒数或 HH:MM:SS(.ms)，返回 (秒, 错误)。"""
        if raw in (None, ""):
            return 0.0, None
        text = str(raw).strip()
        try:
            if ":" in text:
                parts = text.split(":")
                if len(parts) > 3:
                    raise ValueError
                total = 0.0
                for part in parts:
                    total = total * 60 + float(part)
                at = total
            else:
                at = float(text)
        except (TypeError, ValueError):
            return 0.0, "抽帧时间格式无效，请填秒数（如 12.5）或 HH:MM:SS。"
        if not math.isfinite(at):
            return 0.0, "抽帧时间必须是有限数字。"
        return at, None

    # ---------------------------------------------------------------- 字幕烧录
    SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".ssa"}

    @classmethod
    def _check_subtitle_file(cls, path: Path) -> str | None:
        if not path.is_file():
            return f"字幕文件不存在：{path}"
        if path.suffix.lower() not in cls.SUBTITLE_EXTS:
            return "字幕烧录仅支持 SRT / WebVTT / ASS / SSA；其他字幕请先转换为这几种格式。"
        try:
            if path.stat().st_size == 0:
                return "字幕文件是空的，无法烧录。"
        except OSError as exc:
            return f"无法读取字幕文件：{exc}"
        return None

    @staticmethod
    def _subtitle_filter(path: Path) -> str:
        """构造 libass 字幕滤镜；Windows 盘符与单引号都要按 FFmpeg 规则转义。"""
        raw = str(path.resolve()).replace("\\", "/")
        raw = raw.replace(":", r"\:").replace("'", r"\'")
        style = "FontSize=20,Outline=2,Shadow=0,MarginV=24,Alignment=2"
        return f"subtitles=filename='{raw}':force_style='{style}'"

    @staticmethod
    def _trim_span(preset: dict, duration: float | None):
        """解析起止秒，返回 (FFmpeg 参数, 片段时长, 错误)。

        用输出侧 `-ss`（放在 -i 之后）而不是输入端快进：前者逐帧解码后丢弃，
        切点是准的；后者按关键帧跳，短视频会多出半秒内容。
        """
        raw_start = preset.get("trim_start")
        raw_end = preset.get("trim_end")
        if raw_start in (None, "") and raw_end in (None, ""):
            return [], None, None
        try:
            start = float(raw_start) if raw_start not in (None, "") else 0.0
            end = float(raw_end) if raw_end not in (None, "") else None
        except (TypeError, ValueError):
            return [], None, "截取时间必须是数字（单位：秒）。"
        if start < 0 or (end is not None and end < 0):
            return [], None, "截取时间不能为负数。"
        if end is not None and end <= start:
            return [], None, "截取终点必须大于起点。"
        if duration and start >= duration:
            return [], None, f"截取起点超出时长（源仅 {duration:.1f} 秒）。"
        if duration and end is not None:
            end = min(end, duration)

        args: list[str] = []
        if start > 0:
            args += ["-ss", f"{start:.3f}"]
        clip = None
        if end is not None:
            clip = end - start
            args += ["-t", f"{clip:.3f}"]
        elif duration:
            clip = max(0.0, duration - start)
        return args, clip, None

    @staticmethod
    def _fade_filter(preset: dict, duration: float | None, start: float = 0.0):
        """解析淡入淡出秒数，返回 (滤镜, 错误)。

        淡出起点依赖有效时长（截取后用片段时长），无法探测时不猜。
        `-ss` 是输出侧参数，滤镜看到的是源时间轴，所以截取时淡入要从
        `start` 开始，否则淡入会被 `-ss` 丢掉、只剩后半段淡出。
        """
        raw = preset.get("fade")
        if raw in (None, ""):
            return None, None
        try:
            seconds = float(raw)
        except (TypeError, ValueError):
            return None, "淡入淡出时长必须是数字（单位：秒）。"
        if not math.isfinite(seconds):
            return None, "淡入淡出时长必须是有限数字（单位：秒）。"
        if seconds <= 0:
            return None, "淡入淡出时长必须大于 0 秒。"
        if seconds > 30:
            return None, "淡入淡出时长过长，请控制在 30 秒以内。"
        if not duration:
            return None, "无法读取音频时长，暂不能添加淡入淡出。"
        if seconds * 2 > duration:
            return None, (
                f"淡入淡出各 {seconds:.1f} 秒，超过音频总时长 "
                f"{duration:.1f} 秒的一半。"
            )
        return (
            f"afade=t=in:st={start:.2f}:d={seconds:.2f},"
            f"afade=t=out:st={start + duration - seconds:.2f}:d={seconds:.2f}"
        ), None

    @staticmethod
    def _level_filters(preset: dict):
        """解析音量增益与峰值限制，返回 (滤镜列表, 错误)。

        增益用 `volume` 直接乘；限制用 `alimiter`，`level=false` 表示只削峰、
        不把整体音量再自动拉回来，否则增益会被抵消。
        """
        filters: list[str] = []
        raw_gain = preset.get("gain")
        if raw_gain not in (None, ""):
            try:
                gain = float(raw_gain)
            except (TypeError, ValueError):
                return [], "音量增益必须是数字（单位：dB）。"
            if not math.isfinite(gain):
                return [], "音量增益必须是有限数字（单位：dB）。"
            if not -30 <= gain <= 30:
                return [], "音量增益请在 -30 到 +30 dB 之间。"
            if gain:
                filters.append(f"volume={gain:.1f}dB")

        raw_limit = preset.get("limit")
        if raw_limit not in (None, ""):
            try:
                limit = float(raw_limit)
            except (TypeError, ValueError):
                return [], "峰值限制必须是数字（单位：dB）。"
            if not math.isfinite(limit):
                return [], "峰值限制必须是有限数字（单位：dB）。"
            if not -20 <= limit <= 0:
                return [], "峰值限制请在 -20 到 0 dB 之间。"
            linear = 10 ** (limit / 20)
            filters.append(f"alimiter=limit={linear:.6f}:level=false")
        return filters, None

    def _loudnorm_filter(self, src: Path, trim_args: list[str] | None = None) -> str:
        """两遍响度标准化：先测量，再把实测值喂给第二遍。

        只做一遍 dynamic 也能压到目标附近，但会随素材起伏；两遍用
        measured_* + linear=true 才真正把整段拉到同一响度。
        """
        measured = self._measure_loudness(src, trim_args or [])
        if not measured:
            return LOUDNORM_TARGET
        return (
            f"{LOUDNORM_TARGET}"
            f":measured_I={measured['input_i']}"
            f":measured_TP={measured['input_tp']}"
            f":measured_LRA={measured['input_lra']}"
            f":measured_thresh={measured['input_thresh']}"
            f":offset={measured['target_offset']}"
            ":linear=true"
        )

    def _measure_loudness(self, src: Path,
                          trim_args: list[str] | None = None) -> dict | None:
        """跑一遍空输出，从 stderr 末尾的 JSON 取实测响度；失败则退回单遍。"""
        if not self.ffmpeg:
            return None
        cmd = [
            self.ffmpeg, "-hide_banner", "-nostdin", "-i", str(src),
            *(trim_args or []),
            "-map", "0:a:0", "-af", f"{LOUDNORM_TARGET}:print_format=json",
            "-f", "null", "-",
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=180, creationflags=creationflags,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        blocks = re.findall(r"\{[^{}]*\}", proc.stderr or "")
        for block in reversed(blocks):
            try:
                data = json.loads(block)
            except ValueError:
                continue
            if "input_i" not in data:
                continue
            try:
                return {
                    key: str(float(data[key]))
                    for key in ("input_i", "input_tp", "input_lra",
                                "input_thresh", "target_offset")
                }
            except (KeyError, ValueError):
                return None
        return None

    @staticmethod
    def _build_codec_args(target: str, profile: str, quality: int,
                          media: dict | None = None
                          ) -> tuple[list[str], str | None]:
        """把「目标容器 + 预设」翻译成 FFmpeg 参数；不可行组合提前返回原因。"""
        q = max(1, min(100, quality))
        media = media or {}

        # 音频目标：从任意音视频源提取/转码
        if target in AUDIO_TARGETS:
            if target == "mp3":
                qa = max(0, min(9, round(6 - q * 0.05)))
                return ["-vn", "-c:a", "libmp3lame", "-q:a", str(qa)], None
            if target == "wav":
                return ["-vn", "-c:a", "pcm_s16le"], None
            if target == "flac":
                return ["-vn", "-c:a", "flac"], None
            if target == "m4a":
                br = max(64, min(320, int(q * 2.4)))
                return ["-vn", "-c:a", "aac", "-b:a", f"{br}k"], None
            if target == "alac":
                # ALAC 是无损编码，不设码率；封装仍是 MP4/M4A
                return ["-vn", "-c:a", "alac", "-movflags", "+faststart"], None
            if target == "aac":
                br = max(64, min(320, int(q * 2.4)))
                return ["-vn", "-c:a", "aac", "-b:a", f"{br}k", "-f", "adts"], None
            if target == "opus":
                return ["-vn", "-c:a", "libopus", "-b:a", "96k"], None
            if target == "wma":
                return ["-vn", "-c:a", "wmav2", "-b:a", "192k"], None
            if target == "aiff":
                return ["-vn", "-c:a", "pcm_s16be"], None
            if target == "mka":
                return ["-vn", "-c:a", "flac"], None
            if target == "amr":
                # AMR-NB 固定 8kHz 单声道；码率只接受 4.75–12.2k
                return ["-vn", "-c:a", "libopencore_amrnb", "-ar", "8000",
                        "-ac", "1", "-b:a", "12.2k"], None
            if target == "ac3":
                return ["-vn", "-c:a", "ac3", "-b:a", "192k"], None
            if target == "eac3":
                return ["-vn", "-c:a", "eac3", "-b:a", "192k"], None
            if target == "dts":
                return ["-vn", "-c:a", "dca", "-strict", "-2"], None
            if target == "wv":
                return ["-vn", "-c:a", "wavpack"], None
            return ["-vn", "-c:a", "libvorbis", "-q:a", "5"], None

        # 视频 → GIF：调色板两遍法，宽 480、12fps，去掉音轨
        if target == "gif":
            if profile == "fastcopy":
                return [], "导出 GIF 需要重新编码，不能使用「极速换容器」预设。"
            scale = MediaEngine._scale_expr(media) or "scale=480:-1:flags=lanczos"
            fps_value = media.get("fps") or 12
            vf = (f"fps={fps_value},{scale},split[s0][s1];"
                  "[s0]palettegen=max_colors=256[p];"
                  "[s1][p]paletteuse=dither=bayer:bayer_scale=3[out]")
            return ["-an", "-filter_complex", vf, "-map", "[out]",
                    "-loop", "0"], None

        # 视频 → 动图 WebP：宽 480、12fps，libwebp_anim 直接写多帧
        if target == "webp":
            if profile == "fastcopy":
                return [], "导出动图 WebP 需要重新编码，不能使用「极速换容器」预设。"
            scale = MediaEngine._scale_expr(media) or "scale=480:-1:flags=lanczos"
            fps_value = media.get("fps") or 12
            return ["-an", "-vf", f"fps={fps_value},{scale}",
                    "-c:v", "libwebp_anim", "-lossless", "0",
                    "-q:v", str(q), "-loop", "0"], None

        # 视频目标
        if target not in VIDEO_CONTAINERS:
            return [], f"不支持的音视频目标格式：{target}"

        if profile == "fastcopy":
            if target in ("webm", "ogv", "vob", "asf", "mxf"):
                return [], (
                    f"极速换容器不支持 {target.upper()}（编码不兼容），"
                    "请改用「通用兼容」预设。"
                )
            return ["-c", "copy"], None

        if target == "webm":
            # WebM 只能用 VP8/VP9 + Vorbis/Opus，任何非 copy 预设都落到 VP9 + Opus
            return [
                "-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0",
                "-deadline", "realtime", "-cpu-used", "5",
                "-c:a", "libopus", "-b:a", "96k",
            ], None

        if target == "ogv":
            # Ogg 视频容器只有 Theora + Vorbis 这条稳定组合
            qv = max(0, min(10, round(q / 10)))
            return [
                "-c:v", "libtheora", "-q:v", str(qv),
                "-c:a", "libvorbis", "-q:a", "5",
            ], None

        # 兼容型容器：编码选择优先考虑老播放器，而不是一味追 H.265
        if target == "avi":
            qv = "6" if profile == "compact" else "4"
            return [
                "-c:v", "mpeg4", "-q:v", qv,
                "-c:a", "libmp3lame", "-q:a", "2",
            ], None
        if target == "wmv" or target == "asf":
            return [
                "-c:v", "wmv2", "-b:v", "2M", "-pix_fmt", "yuv420p",
                "-c:a", "wmav2", "-b:a", "192k",
            ], None
        if target == "mxf":
            # MXF 对帧率和音频采样率有硬性要求：25fps + 48kHz PCM
            return [
                "-c:v", "mpeg2video", "-q:v", "4", "-r", "25",
                "-c:a", "pcm_s16le", "-ar", "48000",
            ], None
        if target == "flv":
            return [
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
            ], None
        if target in ("ts", "m2ts"):
            return [
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
            ], None
        if target in ("mpg", "mpeg", "vob"):
            return [
                "-c:v", "mpeg2video", "-q:v", "4",
                "-c:a", "mp2", "-b:a", "192k",
            ], None
        if target in ("3gp", "3g2"):
            return [
                "-c:v", "libx264", "-profile:v", "baseline", "-level", "3.0",
                "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "96k", "-ar", "44100",
            ], None
        if target == "m4v":
            # M4V 按 Apple 的习惯只保留视频轨，音频另存或后续再封装
            return [
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-pix_fmt", "yuv420p", "-an",
            ], None

        extra: list[str] = []
        if profile == "compact":
            video = ["-c:v", "libx265", "-preset", "veryfast", "-crf", "28"]
            if target == "mp4":
                video += ["-tag:v", "hvc1"]
        else:
            video = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                     "-pix_fmt", "yuv420p"]
        if target in ("mp4", "mov"):
            extra = ["-movflags", "+faststart"]
        return video + ["-c:a", "aac", "-b:a", "128k"] + extra, None

    # ---------------------------------------------------------------- 探测
    TEXT_SUBTITLE_CODECS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}

    def _probe_streams(self, src: Path) -> list[dict]:
        """读出所有流：用于保留多音轨与字幕（默认映射只会取一路音频）。"""
        if not self.ffprobe:
            return []
        cmd = [
            self.ffprobe, "-v", "error",
            "-show_entries", "stream=index,codec_type,codec_name",
            "-of", "json", str(src),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=20,
                                 creationflags=creationflags)
            return json.loads(out.stdout or "{}").get("streams", [])
        except (OSError, ValueError, subprocess.SubprocessError):
            return []

    def _mapping_args(self, target: str, profile: str, streams: list[dict],
                      burn: bool = False) -> list[str]:
        """显式映射：视频取第一路，音频全保留，字幕按容器能力保留。

        不写 -map 时 FFmpeg 每种类型只挑一路，双语音轨/字幕会静默丢失。
        """
        if target in AUDIO_TARGETS:
            return []                       # 音频目标靠 -vn 处理
        if target == "gif":
            return []                       # 映射由 filter_complex 的 [out] 指定
        if target == "webp":
            return []                       # 单路视频滤镜 + -an，交给默认选择
        if target == "m4v":
            return ["-map", "0:v:0?"]        # M4V 只输出视频轨
        if target in ("avi", "wmv", "flv", "ts", "mpg", "mpeg", "3gp",
                      "ogv", "vob", "asf", "mxf", "m2ts", "3g2"):
            # 老容器通常只认一条音轨，多音轨会导致其中一条“没收到包”而失败
            return ["-map", "0:v:0?", "-map", "0:a:0?"]

        if profile == "fastcopy":
            return ["-map", "0:v:0?", "-map", "0:a?", "-map", "0:s?"]

        args = ["-map", "0:v:0?", "-map", "0:a?"]
        if burn:
            return args                     # 字幕已烧进画面，不再保留字幕轨
        subs = [s for s in streams if s.get("codec_type") == "subtitle"]
        if not subs or target == "webm":
            return args                     # WebM 不带字幕

        # 逐条字幕映射并单独指定编码：整组 -c:s copy 遇到容器不认的字幕
        # （如 mp4 的 mov_text 进 mkv）会让整次转换失败。
        out_index = 0
        for s in subs:
            codec = s.get("codec_name") or ""
            if target == "mkv":
                out_codec = "srt" if codec in ("mov_text", "text") else "copy"
            elif target in ("mp4", "mov"):
                if codec not in self.TEXT_SUBTITLE_CODECS:
                    continue                # 位图字幕（PGS/DVD）无法转成 mov_text
                out_codec = "mov_text"
            else:
                continue
            args += ["-map", f"0:{s['index']}", f"-c:s:{out_index}", out_codec]
            out_index += 1
        return args

    def _probe_duration(self, src: Path) -> float | None:
        if not self.ffprobe:
            return None
        cmd = [
            self.ffprobe, "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(src),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            out = subprocess.run(
                cmd, capture_output=True, text=True, timeout=20,
                creationflags=creationflags,
            )
            return float(out.stdout.strip())
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    # ---------------------------------------------------------------- 错误
    @staticmethod
    def _humanize_error(lines: list[str], profile: str
                        ) -> tuple[str, str, dict]:
        """把 FFmpeg 的英文报错归成 (中文兜底文案, 错误码, 参数)。

        中文文案保持原样（CLI/日志直接可读，现有断言依赖这些子串），
        错误码交给接口层按语言重画。
        """
        text = "\n".join(lines)
        low = text.lower()
        if profile == "fastcopy" and (
            "could not find tag for codec" in low
            or "not supported in container" in low
            or "could not write header" in low
            or "only VP8 or VP9" in low
        ):
            return ("所选容器与源编码不兼容，极速换容器失败；请改用「通用兼容」预设重新编码。",
                    "media.container_incompatible", {})
        if "no such filter" in low and "subtitles" in low:
            return ("当前 FFmpeg 未编译 libass，无法烧录字幕；请更换完整版本的 FFmpeg。",
                    "media.subtitles_filter_missing", {})
        if "does not contain any stream" in low:
            return ("源文件不包含所需的内容流，请检查文件是否完整。",
                    "media.no_stream", {})
        # 顺序要紧：坏 mp4 会同时报 moov atom 与 "Error opening input"，先判损坏。
        if "invalid data found" in low or "moov atom not found" in low:
            return ("源文件已损坏或不是有效的音视频文件。",
                    "media.corrupt_input", {})
        if "error opening input" in low or "unable to open" in low:
            if "subtitle" in low:
                return ("字幕文件无法读取，请确认文件未损坏且路径可访问。",
                        "media.subtitle_unreadable", {})
            if "no such file or directory" in low:
                return ("源文件不存在或路径不可访问，请重新选择文件。",
                        "media.input_missing", {})
            return ("源文件已损坏或不是有效的音视频文件。",
                    "media.corrupt_input", {})
        if "unknown encoder" in low:
            return ("当前 FFmpeg 缺少所需编码器，请更换完整版本的 FFmpeg。",
                    "media.unknown_encoder", {})
        if "permission denied" in low:
            return ("输出文件被占用或没有写入权限，请关闭相关程序后重试。",
                    "media.output_locked", {})
        # 兜底：取最后一条有效错误行
        tail = [ln for ln in lines if ln.strip()][-1:] or ["未知错误"]
        msg = tail[0]
        if len(msg) > 160:
            msg = msg[:157] + "…"
        return f"音视频转换失败：{msg}", "media.convert_failed", {"detail": msg}
