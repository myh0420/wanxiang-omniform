"""音视频域插件：视频/音频互转与提取音轨（FFmpeg）。

与其他域同构：策略声明支持的格式对，模板方法负责探测与校验，
差异步骤只有"规划输出路径 + 调引擎"。
编码预设通过 preset["profile"] 传给引擎（容器由目标扩展名表达）。
"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import MEDIA, Format, Job, Result
from domain.ports import Engine
from infrastructure.output_naming import output_suffix

VIDEO_INPUTS = {
    "mp4", "mkv", "webm", "mov", "avi", "flv", "wmv", "m4v", "ts",
    "3gp", "mpg", "mpeg", "m2ts",
    "ogv", "vob", "asf", "mxf", "3g2",
}
AUDIO_INPUTS = {
    "mp3", "wav", "flac", "m4a", "aac", "ogg", "opus", "wma",
    "aiff", "aif", "mka", "amr",
    "ac3", "eac3", "dts", "wv",
    # 只读源：Monkey's Audio 与 DSD（DSF）；FFmpeg 只提供解码器，
    # 没有 APE 编码器，DSF 也只做输入，不放进 AUDIO_OUTPUTS。
    "ape", "dsf",
}

VIDEO_OUTPUTS = (
    "mp4", "mkv", "webm", "mov",
    "avi", "wmv", "flv", "ts", "mpg", "mpeg", "3gp", "m4v",
    "ogv", "vob", "asf", "mxf", "m2ts", "3g2",
)
AUDIO_OUTPUTS = (
    "mp3", "wav", "flac", "m4a", "alac", "ogg", "aac", "opus", "wma", "aiff",
    "mka", "amr", "ac3", "eac3", "dts", "wv",
)


class MediaConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return MEDIA

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != MEDIA:
            return []
        ext = src.ext.lower()
        if ext in VIDEO_INPUTS:
            outs = list(VIDEO_OUTPUTS) + list(AUDIO_OUTPUTS) + [
                "gif", "webp", "frame", "frames", "storyboard",
            ]
            if ext in VIDEO_OUTPUTS:
                outs.insert(0, ext)      # 同容器重新编码（压缩/截取/换预设）
        elif ext in AUDIO_INPUTS:
            outs = list(AUDIO_OUTPUTS)
            if ext in AUDIO_OUTPUTS:
                outs.insert(0, ext)      # 同格式重新编码（响度/增益/淡入淡出）
        else:
            return []
        # 去重但保留自身：同扩展名不再被无条件排除
        out: list[Format] = []
        seen: set[str] = set()
        for x in outs:
            if x not in seen:
                seen.add(x)
                out.append(Format(x, MEDIA))
        return out

    def precheck(self, job: Job) -> Result | None:
        """音视频参数（分辨率/帧率/码率/淡入淡出…）不依赖 ffmpeg 在位。"""
        plan_error = getattr(self.engine, "plan_error", None)
        if plan_error is None:
            return None
        error = plan_error(job)
        return Result.failure(error) if error else None

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        if job.target_format.ext == "frame":
            # 抽帧产物固定 PNG，用 -帧 与普通图片转换区分开
            output = self.storage.plan_output(
                job.primary_source, "png",
                name=f"{job.primary_source.stem}"
                     f"{output_suffix(job.language, 'frame', '帧')}",
            )
        elif job.target_format.ext == "frames":
            # 均匀抽帧输出目录，命名 <stem>-frames
            output = self.storage.plan_output_dir(
                job.primary_source,
                suffix=output_suffix(job.language, "frames", "frames"),
            )
        elif job.target_format.ext == "storyboard":
            # 缩略图拼版输出单张 PNG
            output = self.storage.plan_output(
                job.primary_source, "png",
                name=f"{job.primary_source.stem}"
                     f"{output_suffix(job.language, 'storyboard', '缩略图')}",
            )
        else:
            # ALAC 是编码而不是容器：目标名用于界面选择，实际封装为 .m4a
            out_ext = "m4a" if job.target_format.ext == "alac" else job.target_format.ext
            output = self.storage.plan_output(
                job.primary_source, out_ext
            )
        try:
            return engine.run(job, job.preset, output)
        finally:
            self.storage.release_reservation(output)
