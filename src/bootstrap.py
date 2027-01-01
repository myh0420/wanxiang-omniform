"""组装根（Composition Root）：唯一把各层具体实现拼起来的地方。

三个入口都调这里，拿到的都是同一个 ConversionService。
领域层依旧不知道具体引擎是谁。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 支持直接运行 src/ 下的脚本：把 src 加入 sys.path
SRC = Path(__file__).resolve().parent
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from application.events import EventBus  # noqa: E402
from application.facade import ConversionService  # noqa: E402
from application.queue import FILES_WORKERS_MAX, FILES_WORKERS_MIN, default_files_workers  # noqa: E402
from application.registry import ConverterRegistry  # noqa: E402
from infrastructure.config import ConfigStore  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402
from infrastructure.engines.archive import ArchiveEngine  # noqa: E402
from infrastructure.engines.document import DocumentEngine  # noqa: E402
from infrastructure.engines.ffmpeg import MediaEngine  # noqa: E402
from infrastructure.engines.font import FontEngine  # noqa: E402
from infrastructure.engines.mail import MailEngine  # noqa: E402
from infrastructure.engines.office import OfficeEngine  # noqa: E402
from infrastructure.engines.pillow import PillowEngine  # noqa: E402
from infrastructure.engines.structured import StructuredEngine  # noqa: E402
from infrastructure.engines.subtitle import SubtitleEngine  # noqa: E402
from infrastructure.engines.svg import SvgEngine  # noqa: E402
from infrastructure.engines.tabular import DataEngine  # noqa: E402
from infrastructure.engines.text import TextEngine  # noqa: E402
from infrastructure.job_history import HistoryStore  # noqa: E402
from infrastructure.storage import OutputStorage  # noqa: E402
from paths import BASE_ROOT, default_output_root  # noqa: E402
from plugins.archive import ArchiveConverter  # noqa: E402
from plugins.data import DataConverter  # noqa: E402
from plugins.document import DocumentConverter  # noqa: E402
from plugins.font import FontConverter  # noqa: E402
from plugins.image import ImageConverter  # noqa: E402
from plugins.mail import MailConverter  # noqa: E402
from plugins.media import MediaConverter  # noqa: E402
from plugins.office import OfficeConverter  # noqa: E402
from plugins.print import PrintConverter  # noqa: E402
from plugins.structured import StructuredConverter  # noqa: E402
from plugins.subtitle import SubtitleConverter  # noqa: E402
from plugins.svg import SvgConverter  # noqa: E402
from plugins.text import TextConverter  # noqa: E402

ROOT = BASE_ROOT     # 打包后是 exe 所在目录的上一级；源码运行时是仓库根


def build_service(max_jobs: int = 0, job_retries: int | None = None,
                  max_hops: int | None = None,
                  verify: bool | None = None,
                  files_workers: int | None = None) -> ConversionService:
    """组装并返回 ConversionService。

    max_jobs：任务表保留上限（0 = 不限）。Web/桌面常驻服务传小值避免无限增长，
    CLI 保持默认，批量转换后仍能回查每个任务的结果。
    输出目录优先读 data/config.json 的 output_dir（设置页写入），没有定制时用
    「文档/OmniForm/output」（见 default_output_root）。
    job_retries / max_hops 未显式传入时读同一个配置文件的 job_retries、max_hops。
    verify：True/False 强制开关产物抽检；None 表示跟随设置页（CLI `--no-verify` 传 False）。
    """
    cfg = build_config()
    if job_retries is None:
        job_retries = _config_int(cfg, "job_retries", 1, 0, 5)
    if max_hops is None:
        max_hops = _config_int(cfg, "max_hops", 3, 1, 8)
    if files_workers is None:
        # 单文件池（图片/文本/表格…）能同时转几个：设置页可改，没设过就按核数给
        files_workers = _config_int(cfg, "files_workers",
                                    default_files_workers(),
                                    FILES_WORKERS_MIN, FILES_WORKERS_MAX)
    detector = HeaderDetector()
    storage = OutputStorage(_configured_output_dir(),
                            subdirs=str(cfg.get("output_subdirs") or "none"),
                            conflict=str(cfg.get("conflict") or "rename"))
    bus = EventBus()
    registry = ConverterRegistry()

    # 图片域：引擎 + 策略 + 注册（加格式只需在这里注册一行）
    pillow = PillowEngine()
    registry.register(ImageConverter(detector, pillow, storage))

    # SVG：矢量图 → PNG/PDF，交给 LibreOffice Draw 渲染
    svg_engine = SvgEngine()
    registry.register(SvgConverter(detector, svg_engine, storage))

    # 文档域：PDF → docx（pdf2docx）
    doc_engine = DocumentEngine()
    registry.register(DocumentConverter(detector, doc_engine, storage))

    # 邮件域：EML / MSG → HTML / TXT / PDF
    mail_engine = MailEngine()
    registry.register(MailConverter(detector, mail_engine, storage))

    # 办公文档域：Office/ODF/RTF/TXT/HTML → PDF/docx（复用 LibreOffice）
    office_engine = OfficeEngine()
    registry.register(OfficeConverter(detector, office_engine, storage))

    # 文本域：Markdown / HTML / TXT 轻量互转（纯 Python，不依赖 LibreOffice）
    text_engine = TextEngine()
    registry.register(TextConverter(detector, text_engine, storage))

    # 压缩归档域：ZIP/TAR 压缩与解压（标准库）
    archive_engine = ArchiveEngine()
    registry.register(ArchiveConverter(detector, archive_engine, storage))

    # 音视频域：FFmpeg 转码 / 提取音轨（容器 + 编码预设）
    media_engine = MediaEngine()
    registry.register(MediaConverter(detector, media_engine, storage))

    # 字幕域：SRT / WebVTT / ASS 互转（纯文本解析）
    subtitle_engine = SubtitleEngine()
    registry.register(SubtitleConverter(detector, subtitle_engine, storage))

    # 数据表格域：CSV/TSV/JSON/JSONL/XLSX/XLS/ODS（标准库 + openpyxl + xlrd）
    data_engine = DataEngine()
    registry.register(DataConverter(detector, data_engine, storage))

    # 结构化配置域：XML/YAML/TOML/INI/properties ↔ JSON
    structured_engine = StructuredEngine()
    registry.register(StructuredConverter(detector, structured_engine, storage))

    # 字体域：TTF / OTF / WOFF / WOFF2 同一份轮廓换容器（fontTools）
    font_engine = FontEngine()
    registry.register(FontConverter(detector, font_engine, storage))

    # 打印域：PDF / Word / PPT / Excel / 图片直接送打印机（Windows GDI）
    # 放在最后注册：它只认 print 这个伪目标，不会抢别的转换
    from infrastructure.printing import PrintEngine

    registry.register(PrintConverter(detector, PrintEngine(), storage))

    return ConversionService(detector, registry, bus, max_jobs=max_jobs,
                             max_workers=files_workers,
                             storage=storage, max_hops=max_hops,
                             job_retries=job_retries,
                             history=HistoryStore(_history_path(),
                                                  limit=_config_int(cfg, "history_limit",
                                                                    500, 20, 5000)),
                             verifier=None if verify is False else _verifier_for(cfg))


def _verifier_for(cfg: ConfigStore):
    """产物抽检开关：默认开，用户可在设置页关掉（关闭时返回 None）。

    返回的是可调用对象而不是布尔，queue 只需判断「有没有校验器」。
    """
    if cfg.get("verify_output", True) is False:
        return None
    from infrastructure.verify import verify_output

    return verify_output


def _config_int(cfg: ConfigStore, key: str, default: int,
                low: int, high: int) -> int:
    """读取整数配置并夹到安全范围；坏值回落默认值，不让启动失败。"""
    try:
        value = int(cfg.get(key, default))
    except (TypeError, ValueError):
        value = default
    return min(high, max(low, value))


def build_config() -> ConfigStore:
    """读设置文件：默认 data/config.json；OMNIFORM_CONFIG 可指向别处。

    端到端脚本要真跑一遍转换，又不能把测试用的输出目录、并发数写进用户
    真实配置，就把配置指到临时文件（OMNIFORM_HISTORY 早就是这个用法）。
    """
    override = os.environ.get("OMNIFORM_CONFIG", "").strip()
    if override:
        return ConfigStore(Path(override).expanduser())
    return ConfigStore(ROOT / "data" / "config.json")


def _history_path() -> Path:
    """历史落盘位置：默认 data/history.jsonl；OMNIFORM_HISTORY 可改（测试隔离用）。"""
    override = os.environ.get("OMNIFORM_HISTORY", "").strip()
    if override:
        return Path(override).expanduser()
    return ROOT / "data" / "history.jsonl"


def _legacy_output_dir() -> Path:
    """1.64.0 以前的内置默认输出：软件安装目录里的 `data/output`。"""
    return ROOT / "data" / "output"


def _configured_output_dir() -> Path:
    """读设置里的输出目录。

    默认值在 1.64.0 改成用户目录（文档/OmniForm/output，文档不可写会一路回退），
    这一版再改成非系统盘优先：产物动辄几百兆到几个 GB，堆在系统盘（通常 C）上
    迟早把盘塞满。以前默认落在软件安装目录里，装到 Program Files 时不可写、
    便携版又跟着安装目录被卸载清理。旧目录里的产物不搬也不删，历史记录里的
    路径照样能打开。

    `data/output` 这个旧内置默认迁一次并把新值写回配置，源码运行也迁：它就在
    仓库里，产物混在代码树里同样不是用户想要的。配置带 output_dir_migrated
    标记，迁过一次就不再动——用户之后手动把路径改回来照样尊重。

    `OMNIFORM_OUTPUT` 环境变量压过配置（见 paths.default_output_root）：测试
    套件靠它把产物关进仓库内临时目录，否则每跑一轮回归就往用户的真实产物目录
    里倒几百个文件，套件自己的清理还在清老目录。
    """
    override = os.environ.get("OMNIFORM_OUTPUT", "").strip()
    if override:
        path = Path(override).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path
    default = default_output_root()
    try:
        cfg = build_config()
        raw = cfg.get("output_dir")
        if raw:
            path = Path(str(raw)).expanduser()
            try:
                legacy = path.resolve() == _legacy_output_dir().resolve()
            except OSError:
                legacy = False
            if legacy and not cfg.get("output_dir_migrated"):
                cfg.set("output_dir", str(default))
                cfg.set("output_dir_migrated", True)
                path = default
            path.mkdir(parents=True, exist_ok=True)
            return path
    except OSError:
        pass
    return default
