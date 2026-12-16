"""CLI 入口：argparse。

用法：
  python cli.py convert <文件/文件夹...> <目标格式> [-q 质量]
  python cli.py targets <文件/文件夹>

目标格式示例：webp / png / docx / zip / 7z / tar.gz / tar.xz / unzip
  - 压缩：convert 文件夹或文件... zip
  - 解压：convert 压缩包.zip unzip
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bootstrap import build_service  # noqa: E402
from domain.model import ARCHIVE, Format, Formats  # noqa: E402
from application.events import Events  # noqa: E402


def cmd_targets(args) -> None:
    svc = build_service()
    src = Path(args.file)
    if not src.exists():
        print(f"文件不存在：{src}")
        return
    targets = svc.targets_for(src)
    # 与 Web 端一致：单个普通文件不展示压缩选项（未知类型除外，压缩始终成立）
    if src.is_file():
        try:
            real = svc.detector.detect(src)
        except Exception:
            real = None
        if real is not None and real.category not in (ARCHIVE, "unknown"):
            targets = [t for t in targets if t.category != ARCHIVE]
    print(f"{src.name} 可转换为：")
    for f in targets:
        print(f"  - {f.ext}")


def cmd_convert(args) -> None:
    svc = build_service()
    sources = [Path(p) for p in args.files]

    missing = [str(p) for p in sources if not p.exists()]
    if missing:
        print("文件不存在：" + ", ".join(missing))
        sys.exit(1)

    ext = args.target.lower().lstrip(".")
    if ext == "unzip":
        target = Formats.UNZIP
    elif ext == "gif" and all(
        svc.detector.detect(s).category == "media" for s in sources
    ):
        # 视频转 GIF：gif 默认是图片格式，源为音视频时按 MEDIA 目标处理
        target = Format("gif", "media")
    elif ext == "webp" and all(
        svc.detector.detect(s).category == "media" for s in sources
    ):
        # 视频转动图 WebP：同上，避免被图片插件接手
        target = Format("webp", "media")
    elif ext == "txt" and all(
        svc.detector.detect(s).category == "document" for s in sources
    ):
        # PDF / docx 提取文本
        target = Format("txt", "document")
    elif ext == "md" and all(
        svc.detector.detect(s).category == "document" for s in sources
    ):
        # docx 转 Markdown
        target = Format("md", "document")
    elif ext == "md" and all(
        svc.detector.detect(s).category == "data" for s in sources
    ):
        # 表格导出 Markdown
        target = Format("md", "data")
    else:
        known = svc.detector.EXT_MAP.get(ext)
        target = Format(ext, known.category) if known else Format(ext, "image")

    # 订阅进度事件
    svc.subscribe(Events.DONE,
                  lambda job_id, job, result: print(f"[完成] {result.output}"))
    svc.subscribe(Events.FAILED,
                  lambda job_id, job, error: print(f"[失败] {error}"))

    preset = {"quality": args.quality, "profile": getattr(args, "profile", "compat")}
    if getattr(args, "normalize", False):
        preset["loudnorm"] = True
    if getattr(args, "fade", None) is not None:
        preset["fade"] = args.fade
    if getattr(args, "gain", None) is not None:
        preset["gain"] = args.gain
    if getattr(args, "limit", None) is not None:
        preset["limit"] = args.limit
    if getattr(args, "start", None) is not None:
        preset["trim_start"] = args.start
    if getattr(args, "end", None) is not None:
        preset["trim_end"] = args.end
    if getattr(args, "max_edge", None) is not None:
        preset["max_edge"] = args.max_edge
    if getattr(args, "pages", None):
        preset["pages"] = args.pages
    if getattr(args, "rotate", None) is not None:
        preset["rotate"] = args.rotate
    if getattr(args, "sheet", None):
        preset["sheet"] = args.sheet
    if getattr(args, "password", None):
        preset["password"] = args.password
    if target.category == ARCHIVE:
        # 压缩：多源合成一个包；解压：取第一个压缩包
        job_ids = [svc.convert(
            sources if ext != "unzip" else [sources[0]], target, preset=preset
        )]
    elif ext == "pdf-merge":
        # PDF 合并：全部源文件一次性交给同一个任务
        job_ids = [svc.convert(sources, target, preset=preset)]
    elif ext == "pdf" and len(sources) > 1 and all(
        svc.detector.detect(s).category == "image" for s in sources
    ):
        # 多张图片合成一个 PDF
        job_ids = [svc.convert(sources, target, preset=preset)]
    else:
        # 普通转换：每个源文件一个任务（批量）
        job_ids = [svc.convert([src], target, preset=preset) for src in sources]
    svc.wait_all()

    failed = any(
        (job := svc.status(jid)) is not None and job.status == "failed"
        for jid in job_ids
    )
    if failed:
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="万象 OmniForm", description="跨平台文件格式转换器"
    )
    sub = parser.add_subparsers(dest="command")

    p_targets = sub.add_parser("targets", help="查看文件可转换的目标格式")
    p_targets.add_argument("file", help="源文件路径")
    p_targets.set_defaults(func=cmd_targets)

    p_conv = sub.add_parser("convert", help="转换文件")
    p_conv.add_argument("files", nargs="+", help="源文件（可多个）")
    p_conv.add_argument("target", help="目标格式，如 webp")
    p_conv.add_argument("-q", "--quality", type=int, default=85, help="质量 1-100")
    p_conv.add_argument(
        "--profile", default="compat",
        choices=["compat", "compact", "web", "fastcopy"],
        help="音视频编码预设：compat 兼容 / compact 省空间 / web 网页 / fastcopy 换容器",
    )
    p_conv.add_argument(
        "--start", type=float, default=None,
        help="截取起点（秒），音视频目标有效",
    )
    p_conv.add_argument(
        "--end", type=float, default=None,
        help="截取终点（秒），省略则到片尾",
    )
    p_conv.add_argument(
        "--max-edge", type=int, default=None,
        help="图片目标：长边缩放到指定像素（等比、不放大），如 1920",
    )
    p_conv.add_argument(
        "--pages", default=None,
        help="pdf-range 目标：要提取的页码，如 1-3,5（从 1 开始）",
    )
    p_conv.add_argument(
        "--rotate", type=int, default=None,
        help="pdf-rotate 目标：顺时针旋转角度（90 / 180 / 270）",
    )
    p_conv.add_argument(
        "--normalize", action="store_true",
        help="音频目标：两遍响度标准化到 -16 LUFS（播客/短视频通用）",
    )
    p_conv.add_argument(
        "--fade", type=float, default=None,
        help="音频目标：首尾各淡入淡出指定秒数，如 1.5",
    )
    p_conv.add_argument(
        "--gain", type=float, default=None,
        help="音频目标：整体音量增益，单位 dB，如 3 或 -6",
    )
    p_conv.add_argument(
        "--limit", type=float, default=None,
        help="音频目标：峰值限制上限，单位 dB，如 -1（防止削波）",
    )
    p_conv.add_argument(
        "--sheet", default=None,
        help="xlsx 源文件要读取的工作表名（默认活动工作表）",
    )
    p_conv.add_argument(
        "--password", default=None,
        help="加密压缩包（ZIP / 7Z / RAR）的解压密码，仅 unzip 使用",
    )
    p_conv.set_defaults(func=cmd_convert)

    args = parser.parse_args()
    if hasattr(args, "func"):
        args.func(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
