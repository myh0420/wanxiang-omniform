"""领域模型：值对象与实体。

这里只描述"一次转换是什么"，不含任何怎么转换的细节。
领域层禁止 import 第三方库。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from domain.errors import classify_failure

# 五类格式域
IMAGE = "image"
DOCUMENT = "document"
MEDIA = "media"
SUBTITLE = "subtitle"
DATA = "data"
ARCHIVE = "archive"
FONT = "font"


@dataclass(frozen=True)
class Format:
    """一种文件格式。

    ext: 扩展名（不含点），如 "png" / "mp4"
    category: 所属域，见上方常量
    codec: 音视频专用编码组合，如 "h264+aac"（第十二章）；其他域为 None
    """

    ext: str
    category: str
    codec: str | None = None

    def __str__(self) -> str:
        base = self.ext.lower()
        return f"{base}[{self.codec}]" if self.codec else base


def elapsed_seconds(started_at: float | None,
                    finished_at: float | None) -> float | None:
    """两次时间戳之间的秒数（两位小数）；任一端缺失就是 None。

    排队阶段没有 started_at，所以「等队列」不计入用时；自动重试的等待
    发生在 started_at 之后，会被算进去——那确实是用户等的时间。
    """
    if started_at is None or finished_at is None:
        return None
    if finished_at < started_at:
        return None
    return round(finished_at - started_at, 2)


@dataclass
class Job:
    """命令对象：一次转换的完整描述。

    sources 为列表，普通转换只有一项；压缩域可多源或目录。
    这样压缩/解压复用同一模型，不必另起一套。
    """

    sources: list[Path]
    target_format: Format
    preset: dict[str, Any] = field(default_factory=dict)
    language: str = "zh-CN"       # 产物命名与错误渲染使用的界面语言
    status: str = "pending"       # pending / running / done / failed / canceled
    progress: float = 0.0
    output: Path | None = None
    error: str | None = None
    # 可本地化的错误身份：error 始终保留原始兜底文案，前端/接口按 code+params 翻译。
    error_code: str | None = None
    error_params: dict[str, Any] = field(default_factory=dict)
    # 长任务的分阶段提示（不是错误，也不是进度数字）：界面在「运行中」旁边补一句
    # 「用 LibreOffice 排版，第一次要几十秒」，而不是让用户盯着 0% 猜是不是卡住了。
    # 打印最需要它：Word/Excel/PPT 首次要几十秒，PDF 几百页也要慢慢渲染。
    stage_code: str | None = None
    stage_params: dict[str, Any] = field(default_factory=dict)
    # 成功后的补充说明（不是错误）：服务端按 code + params 渲染成本地化文本。
    # 例如 xls 行超上限被自动拆成多张工作表，用户得知道产物为什么多了两张表。
    note_code: str | None = None
    note_params: dict[str, Any] = field(default_factory=dict)
    # 产物抽检结果（不是错误）：转完再验一遍结构，坏了就别装作完成。
    # 只有转换成功且抽检不合格时才填；通过或没验都是 None。
    verify_code: str | None = None
    verify_params: dict[str, Any] = field(default_factory=dict)
    attempt: int = 0              # 当前第几次执行（1 基；服务端自动重试用）
    max_attempts: int = 1
    retry_preset: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    # 第一次真正开始执行的时刻：排队时间不算在「用时」里，但重试等待算
    started_at: float | None = None
    finished_at: float | None = None

    @property
    def primary_source(self) -> Path:
        return self.sources[0]

    @property
    def duration(self) -> float | None:
        """从开始执行到结束的秒数；排队中/执行中为 None。"""
        return elapsed_seconds(self.started_at, self.finished_at)


@dataclass
class Result:
    """一次转换的结果（值对象）。"""

    output: Path | None
    ok: bool
    error: str | None = None
    error_code: str | None = None
    error_params: dict[str, Any] = field(default_factory=dict)
    # 成功也可以带一句说明（不是错误）：按 code + params 交给接口层本地化
    note_code: str | None = None
    note_params: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def success(cls, output: Path, *, note_code: str | None = None,
                note_params: dict[str, Any] | None = None) -> Result:
        clean = {
            key: value if isinstance(value, (str, int, float, bool))
            else str(value)
            for key, value in (note_params or {}).items()
        }
        return cls(output=output, ok=True, error=None, note_code=note_code,
                   note_params=clean)

    @classmethod
    def failure(cls, error: str, *, code: str | None = None,
                params: dict[str, Any] | None = None) -> Result:
        if code is None:
            # 没显式给码时按文案兜底归纳（加密/无页面/页码越界等整句家族），
            # 让老代码里的中文失败也能被接口层翻译；认不出就保持 None。
            code, inferred = classify_failure(error)
            if inferred:
                params = {**inferred, **(params or {})}
        clean = {
            key: value if isinstance(value, (str, int, float, bool))
            else str(value)
            for key, value in (params or {}).items()
        }
        return cls(output=None, ok=False, error=error, error_code=code,
                   error_params=clean)

    @property
    def error_kind(self) -> str:
        """失败类别（input / engine / io / format / canceled / unknown）。"""
        from domain.errors import failure_kind

        return failure_kind(self.error_code) if not self.ok else "unknown"


# 常用格式常量（供注册表与插件声明）
class Formats:
    PNG = Format("png", IMAGE)
    JPG = Format("jpg", IMAGE)
    JPEG = Format("jpeg", IMAGE)
    WEBP = Format("webp", IMAGE)
    GIF = Format("gif", IMAGE)
    TIFF = Format("tiff", IMAGE)
    BMP = Format("bmp", IMAGE)
    HEIC = Format("heic", IMAGE)
    AVIF = Format("avif", IMAGE)
    TGA = Format("tga", IMAGE)
    PPM = Format("ppm", IMAGE)
    PGM = Format("pgm", IMAGE)
    JP2 = Format("jp2", IMAGE)
    JXL = Format("jxl", IMAGE)
    EXR = Format("exr", IMAGE)
    HDR = Format("hdr", IMAGE)
    PCX = Format("pcx", IMAGE)
    PSD = Format("psd", IMAGE)
    DDS = Format("dds", IMAGE)

    # 邮件域：EML 是标准 MIME 文本，MSG 是 Outlook 复合文档
    EML = Format("eml", DOCUMENT)
    MSG = Format("msg", DOCUMENT)

    # 文档输出域：PDF 版面还原为幻灯片 / 表格 / 电子书
    PPTX = Format("pptx", DOCUMENT)
    EPUB = Format("epub", DOCUMENT)

    MP4 = Format("mp4", MEDIA)
    MKV = Format("mkv", MEDIA)
    MP3 = Format("mp3", MEDIA)
    WAV = Format("wav", MEDIA)
    FLAC = Format("flac", MEDIA)

    ZIP = Format("zip", ARCHIVE)
    SEVEN_Z = Format("7z", ARCHIVE)
    RAR = Format("rar", ARCHIVE)  # 仅作解压源；RAR 为专有格式，不提供压缩输出
    TAR = Format("tar", ARCHIVE)
    TAR_GZ = Format("tar.gz", ARCHIVE)
    TAR_XZ = Format("tar.xz", ARCHIVE)
    TAR_BZ2 = Format("tar.bz2", ARCHIVE)
    TAR_ZST = Format("tar.zst", ARCHIVE)
    GZ = Format("gz", ARCHIVE)
    XZ = Format("xz", ARCHIVE)
    BZ2 = Format("bz2", ARCHIVE)
    ZST = Format("zst", ARCHIVE)
    BR = Format("br", ARCHIVE)
    LZ4 = Format("lz4", ARCHIVE)
    # 解压到文件夹（伪目标格式，仅压缩域使用）
    UNZIP = Format("unzip", ARCHIVE)
    # 分卷压缩（伪目标：产物是目录，内含 .zip.001/.7z.001 等分卷）
    ZIP_SPLIT = Format("zip-split", ARCHIVE)
    SEVEN_Z_SPLIT = Format("7z-split", ARCHIVE)

    # 数据表格域
    CSV = Format("csv", DATA)
    TSV = Format("tsv", DATA)
    JSON = Format("json", DATA)
    JSONL = Format("jsonl", DATA)
    XLSX = Format("xlsx", DATA)
    XLS = Format("xls", DATA)
    ODS = Format("ods", DATA)
    XML = Format("xml", DATA)
    YAML = Format("yaml", DATA)
    TOML = Format("toml", DATA)
    INI = Format("ini", DATA)
    PROPERTIES = Format("properties", DATA)

    # 字体域：同一份轮廓换容器（ttf/woff/woff2 装 glyf，otf/woff/woff2 装 CFF）
    TTF = Format("ttf", FONT)
    OTF = Format("otf", FONT)
    WOFF = Format("woff", FONT)
    WOFF2 = Format("woff2", FONT)

    # 文档域伪目标：演示文稿逐页转图（输出目录）
    SLIDES_PNG = Format("slides-png", DOCUMENT)
    SLIDES_JPG = Format("slides-jpg", DOCUMENT)

    @staticmethod
    def of(ext: str, category: str, codec: str | None = None) -> Format:
        return Format(ext.lower().lstrip("."), category, codec)
