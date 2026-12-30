"""按类型自动分派：给定一个文件，挑一个默认的目标格式。

规则只写这一份。网页格式墙那颗「✦ 按类型自动」和命令行 `convert … auto` 都从
这里取（网页走 `/api/auto-rules` 拿规则，命令行直接 import），以前规则散在前端
app.js 里，命令行想支持「一批不同格式各转各的」就得再抄一遍，两处迟早对不上。

分派原则：
- 一个类型一条链，取链上第一个「与源格式不同」的项。图片压 webp，webp 拖进来
  就往 jpg 走，不会原地再压一遍。
- 往哪儿转都说得通的类型（压缩包、字体、纯数据导出）不给默认动作，宁可让用户
  自己选，也不猜。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AutoRule:
    """一类文件的默认去向；chain 是候选目标，按优先级排。"""

    kind: str
    exts: tuple[str, ...]
    chain: tuple[str, ...]


AUTO_RULES: tuple[AutoRule, ...] = (
    AutoRule(
        "image",
        ("png", "jpg", "jpeg", "webp", "gif", "tiff", "tif", "bmp", "heic",
         "heif", "avif", "ico", "tga", "ppm", "pgm", "pnm", "pcx", "jp2",
         "j2k", "dds"),
        ("webp", "jpg", "png"),
    ),
    # PDF 反过来是想变可编辑，不是再压一遍
    AutoRule("pdf", ("pdf",), ("docx", "pdf-shrink")),
    AutoRule(
        "document",
        ("doc", "docx", "odt", "rtf", "wps", "pages", "txt", "md", "html",
         "htm"),
        ("pdf", "docx"),
    ),
    AutoRule(
        "sheet",
        ("xlsx", "xls", "xlsm", "ods", "csv", "tsv", "json", "xml", "yaml",
         "yml"),
        ("xlsx", "csv"),
    ),
    AutoRule("slides", ("pptx", "ppt", "odp", "key"), ("pdf", "pptx")),
    AutoRule(
        "video",
        ("mp4", "mov", "mkv", "avi", "wmv", "flv", "webm", "ts", "m4v", "mpg",
         "mpeg", "3gp", "vob"),
        ("mp4", "mkv"),
    ),
    AutoRule(
        "audio",
        ("mp3", "wav", "flac", "aac", "m4a", "ogg", "opus", "wma", "aiff",
         "alac"),
        ("mp3", "m4a"),
    ),
)

AUTO_TARGET = "auto"
"""目标位上写这个词就是「跟随类型」。网页监视项、格式墙胶囊、命令行
`convert … auto` 与 `watch --target auto` 都认它。"""

# 复合压缩包按整体识别：.tar.gz 不能只看末尾的 gz
_COMPOUND = (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst", ".tgz", ".txz")


def ext_of(name: str | Path) -> str:
    """规则匹配用的扩展名（不带点）；复合压缩包返回 tar.gz 这种整体。"""
    text = str(name).lower()
    for suffix in _COMPOUND:
        if text.endswith(suffix):
            return suffix.lstrip(".")
    tail = text.rsplit(".", 1)
    return tail[1] if len(tail) == 2 else ""


def auto_target(ext: str) -> str:
    """扩展名 → 默认目标；没有默认动作返回空串（调用方要如实告知用户）。"""
    needle = str(ext or "").lower().lstrip(".")
    if not needle:
        return ""
    for rule in AUTO_RULES:
        if needle in rule.exts:
            return next((item for item in rule.chain if item != needle), "")
    return ""


def auto_target_for(path: str | Path) -> str:
    return auto_target(ext_of(path))


def rules_payload() -> list[dict]:
    """给前端的形状：顺序即优先级，前端据此显示与分派。"""
    return [
        {"kind": rule.kind, "exts": list(rule.exts), "chain": list(rule.chain)}
        for rule in AUTO_RULES
    ]
