"""图片域插件：JPG/PNG/WebP/GIF/TIFF/BMP 互转。

策略：声明支持的格式对；差异步骤只做"调引擎 + 规划输出"。
jpg / jpeg 是同一格式的两种扩展名，比较格式对时按别名归一，避免
"jpg → jpeg 不支持"这种自相矛盾的结果。
"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DOCUMENT, IMAGE, Format, Formats, Job, Result
from domain.ports import Engine
from infrastructure.output_naming import output_suffix

# 同一格式的别名：目标扩展名按主名比较
_ALIASES = {"jpeg": "jpg", "heif": "heic", "j2k": "jp2"}


def _jxl_ready() -> bool:
    """JPEG XL 是可选引擎：未装时不给源码用户展示 JXL 目标。"""
    try:
        from infrastructure.engines.jxl import available

        return available()
    except Exception:
        return False


def _hdr_ready(ext: str) -> bool:
    """HDR / EXR 读写器是否就位；缺失时只隐藏对应的目标。"""
    try:
        from infrastructure.engines.hdr import available

        return available(ext)
    except Exception:
        return False


def _canon(ext: str) -> str:
    ext = ext.lower()
    return _ALIASES.get(ext, ext)


class ImageConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return IMAGE

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != IMAGE:
            return []
        # SVG 是矢量格式，渲染交给专门的 SvgConverter，避免 PIL 直接报错
        if src.ext.lower() == "svg":
            return []
        image_formats = [Formats.PNG, Formats.JPG, Formats.WEBP,
                         Formats.GIF, Formats.TIFF, Formats.BMP,
                         Formats.HEIC, Formats.AVIF,
                         Formats.TGA, Formats.PPM, Formats.PGM,
                         Formats.JP2, Formats.PCX, Formats.DDS,
                         Format("ico", IMAGE)]   # 网站图标：多尺寸单文件
        # HDR / EXR 走独立读写器；缺失时只隐藏对应目标，不影响普通图片。
        for fmt, ext in ((Formats.EXR, "exr"), (Formats.HDR, "hdr")):
            if _hdr_ready(ext):
                image_formats.append(fmt)
        # JPEG XL 依赖可选插件：未安装时不把目标放出去，
        # 避免用户点了才看到安装提示；JXL 作为源仍会给出读取提示。
        if src.ext.lower() == "jxl" or _jxl_ready():
            image_formats.append(Formats.JXL)
        # 同格式也保留：质量、长边缩放、EXIF 转正都需要重新编码，
        # 不能因为扩展名相同就一律判成“无需转换”。
        targets = list(image_formats)
        # 多张图片可合成一个多页 PDF（单张也成立，产物是单页 PDF）
        targets.append(Format("pdf", DOCUMENT))
        # 多张图片拼成一张联系表 / 九宫格
        targets.append(Format("image-grid", IMAGE))
        # 单图 OCR 出文本
        targets.append(Format("image-ocr", IMAGE))
        # PSD 额外支持分层导出：每层 PNG + layers.json
        if src.ext.lower() == "psd":
            targets.append(Format("psd-layers", IMAGE))
        return targets

    def supports(self, src: Format, dst: Format) -> bool:
        if src.category != IMAGE:
            return False
        if src.ext.lower() == "svg":
            return False
        if dst.ext.lower() == "pdf" and dst.category == DOCUMENT:
            return True
        if dst.category != IMAGE:
            return False
        same_format = _canon(dst.ext) == _canon(src.ext)
        if same_format:
            # jpg → jpeg 是换扩展名；jpg → jpg 是重新压缩/缩放。
            # 两者都允许，真正无参数的同格式转换由调用方自行决定是否提交。
            return True
        return any(_canon(f.ext) == _canon(dst.ext)
                   for f in self.supported_targets(src))

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        # 基础设施职责：规划输出路径（命名冲突处理）
        if job.target_format.ext == "image-ocr":
            output = self.storage.plan_output(
                job.primary_source, "txt",
                name=job.primary_source.stem
                + output_suffix(job.language, "ocr", "OCR"),
            )
        elif job.target_format.ext == "image-grid":
            # 拼图产物固定 PNG：无损、可带透明底，不因质量参数反复编码
            output = self.storage.plan_output(
                job.primary_source, "png",
                name=job.primary_source.stem
                + output_suffix(job.language, "grid", "拼图"),
            )
        elif job.target_format.ext == "psd-layers":
            output = self.storage.plan_output_dir(
                job.primary_source,
                suffix=output_suffix(job.language, "layers", "图层"),
            )
        else:
            output = self.storage.plan_output(
                job.primary_source, job.target_format.ext
            )
        # 引擎适配器执行；图片引擎不涉及进度回调，进度由队列兜底
        try:
            result = engine.run(job, job.preset, output)
            if not result.ok:
                # 失败不残留半成品（PSD 分层可能已经写了前几层）
                try:
                    if output.is_dir():
                        import shutil
                        shutil.rmtree(output, ignore_errors=True)
                    elif output.is_file():
                        output.unlink()
                except OSError:
                    pass
            return result
        finally:
            # 预约只覆盖本次转换，成功后文件名已存在，失败时允许下次复用
            self.storage.release_reservation(output)
