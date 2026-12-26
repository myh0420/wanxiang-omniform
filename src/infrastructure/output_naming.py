"""输出文件名后缀的本地化。

后缀词条放在各语言包的 ``messages.json``（``name.*``），而不是写死在插件里。
插件只传稳定的语义 key 与中文兜底；语言包缺词时沿回退链取英文/中文，不会让
文件名变成空串。CLI 不经过请求语言，默认仍是中文。
"""
from __future__ import annotations

from infrastructure.locales import LocaleService

_FALLBACK = {
    "merge": "合并",
    "insert": "插入",
    "range": "提取",
    "delete": "删页",
    "reorder": "重排",
    "decrypt": "解密",
    "crop": "裁剪",
    "watermark": "水印",
    "rotate": "旋转",
    "compress": "压缩",
    "fields": "表单字段",
    "form_create": "新建表单",
    "forms": "表单",
    "info": "PDF信息",
    "metadata": "元数据",
    "stamp": "盖章",
    "pagenum": "页码",
    "toc": "书签",
    "encrypt": "加密",
    "nup": "拼版",
    "grid": "拼图",
    "ocr": "OCR",
    "booklet": "小册子",
    "flatten": "压平",
    "shrink": "瘦身",
    "split_toc": "书签拆分",
    "split_parts": "分卷",
    "attachments": "附件",
    "resize": "改纸张",
    "autocrop": "自动裁边",
    "cropbox_reset": "还原裁边",
    "page_labels": "页码标签",
    "link_report": "链接清单",
    "outline_shift": "书签校准",
    "check_report": "体检报告",
    "redact": "涂黑",
    "form_values": "表单值",
    "clean_blank": "去空白页",
    "strip_meta": "清元数据",
    "outline_generate": "自动书签",
    "watermark_tile": "平铺水印",
    "annots": "批注",
    "annots_summary": "批注统计",
    "outline_number": "书签编号",
    "find": "检索",
    "compare": "对比报告",
    "forms_import": "表单回填",
    "font": "字体清单",
    "attach_add": "加附件",
    "bates": "卷宗编号",
    "outline": "书签清单",
    "outline_import": "书签回填",
    "bookmark_copy": "书签移植",
    "raster": "纯图",
    "long": "长图",
    "margin": "加边",
    "tiff": "多页",
    "thumbs": "缩略图",
    "crop_marks": "裁切标记",
    "signature": "折手",
    "bleed": "出血",
    "fold": "折页标记",
    "registration": "套准标记",
    "print_check": "印前体检",
    "color_report": "颜色清单",
    "tile": "分块打印",
    "tile_guide": "拼贴示意",
    "mirror_bleed": "镜像出血",
    "binding": "装订标记",
    "gutter": "加订口",
    "spine": "书脊",
    "pptx_editable": "可编辑",
    "split": "split",
    "pages": "pages",
    "images": "图片",
    "layers": "图层",
    "frame": "帧",
    "frames": "frames",
    "storyboard": "缩略图",
    "slides": "幻灯片",
    "volumes": "volumes",
    "archive_bundle": "压缩包",
}

_SERVICE = LocaleService()


def output_label(language: str | None, key: str,
                 fallback: str | None = None) -> str:
    """取不带连字符的后缀文案；未知 key 用调用方兜底或内置中文。"""
    default = fallback if fallback is not None else _FALLBACK.get(key, key)
    value = _SERVICE.translate(language or _SERVICE.default,
                               f"name.{key}", fallback=default)
    return value or default


def output_suffix(language: str | None, key: str,
                  fallback: str | None = None) -> str:
    """取以 ``-`` 开头的文件名后缀，如 ``-compressed`` / ``-ضغط``。"""
    return "-" + output_label(language, key, fallback).lstrip("-")
