"""文件头探测器：按魔数识别真实格式，不信任扩展名。

优先级：魔数 > 扩展名兜底。
"""
from __future__ import annotations

import re
from pathlib import Path

from domain.model import FONT, MEDIA, Format, Formats


class HeaderDetector:
    """图片格式魔数探测。"""

    # (偏移, 字节序列, Format)
    MAGIC = [
        (0, b"\x89PNG\r\n\x1a\n", Formats.PNG),
        (0, b"\xff\xd8\xff", Formats.JPG),
        (0, b"GIF87a", Formats.GIF),
        (0, b"GIF89a", Formats.GIF),
        (0, b"BM", Formats.BMP),
        (0, b"\x00\x00\x01\x00", Format("ico", "image")),  # ICO 图标
        (0, b"II*\x00", Formats.TIFF),
        (0, b"MM\x00*", Formats.TIFF),
        (0, b"8BPS", Formats.PSD),
        (0, b"DDS ", Formats.DDS),
        (0, b"\x00\x00\x00\x0cjP  \r\n\x87\n", Formats.JP2),
        (0, b"\x00\x00\x00\x0cJXL \r\n\x87\n", Formats.JXL),
        (0, b"v/1\x01", Formats.EXR),
        (0, b"#?RADIANCE", Formats.HDR),
        (0, b"#?RGBE", Formats.HDR),
        (0, b"MAC ", Format("ape", MEDIA)),
        (0, b"DSD ", Format("dsf", MEDIA)),
        (0, b"\xff\x4f\xff\x51", Formats.JP2),
        (0, b"%PDF", None),  # PDF，特殊处理
        (0, b"PK\x03\x04", None),  # ZIP 家族：docx/xlsx/zip，需看内部结构
        (0, b"RIFF", None),  # WebP/AVI，需再看偏移 8
    ]

    # 扩展名兜底表（魔数未命中时用）
    EXT_MAP = {
        "png": Formats.PNG, "jpg": Formats.JPG, "jpeg": Formats.JPEG,
        "webp": Formats.WEBP, "gif": Formats.GIF, "tiff": Formats.TIFF,
        "tif": Formats.TIFF, "bmp": Formats.BMP,
        "heic": Formats.HEIC, "heif": Formats.HEIC, "avif": Formats.AVIF,
        "tga": Formats.TGA, "ppm": Formats.PPM, "pgm": Formats.PGM,
        "pnm": Formats.PPM, "jp2": Formats.JP2, "j2k": Formats.JP2,
        "jxl": Formats.JXL,
        "exr": Formats.EXR, "hdr": Formats.HDR,
        "pcx": Formats.PCX, "psd": Formats.PSD, "dds": Formats.DDS,
        "ico": Format("ico", "image"),
        "svg": Format("svg", "image"),
        "mp4": Formats.MP4, "mkv": Formats.MKV, "mp3": Formats.MP3,
        "wav": Formats.WAV, "flac": Formats.FLAC, "zip": Formats.ZIP,
        # 音视频域扩展名（含目标扩展名，供接口层反查类别）
        "webm": Format("webm", MEDIA), "mov": Format("mov", MEDIA),
        "avi": Format("avi", MEDIA), "m4v": Format("m4v", MEDIA),
        "flv": Format("flv", MEDIA), "wmv": Format("wmv", MEDIA),
        "ts": Format("ts", MEDIA), "3gp": Format("3gp", MEDIA),
        "mpg": Format("mpg", MEDIA), "mpeg": Format("mpeg", MEDIA),
        "m2ts": Format("m2ts", MEDIA), "ogv": Format("ogv", MEDIA),
        "vob": Format("vob", MEDIA), "asf": Format("asf", MEDIA),
        "mxf": Format("mxf", MEDIA), "3g2": Format("3g2", MEDIA),
        "m4a": Format("m4a", MEDIA), "aac": Format("aac", MEDIA),
        "ogg": Format("ogg", MEDIA), "opus": Format("opus", MEDIA),
        "wma": Format("wma", MEDIA), "aiff": Format("aiff", MEDIA),
        "aif": Format("aif", MEDIA), "mka": Format("mka", MEDIA),
        "amr": Format("amr", MEDIA), "ac3": Format("ac3", MEDIA),
        "eac3": Format("eac3", MEDIA), "dts": Format("dts", MEDIA),
        "wv": Format("wv", MEDIA),
        # 只读音频源：Monkey's Audio 与 DSD Stream File
        "ape": Format("ape", MEDIA), "dsf": Format("dsf", MEDIA),
        "pdf": Format("pdf", "document"), "docx": Format("docx", "document"),
        "eml": Formats.EML, "msg": Formats.MSG,
        "epub": Formats.EPUB,
        # 日历 / 名片：文本型结构化数据
        "ics": Format("ics", "data"), "ical": Format("ics", "data"),
        "vcf": Format("vcf", "data"), "vcard": Format("vcf", "data"),
        # Office/OpenDocument 源格式：统一交给 LibreOffice 转 PDF
        "doc": Format("doc", "document"),
        "ppt": Format("ppt", "document"),
        "pptx": Format("pptx", "document"),
        "odt": Format("odt", "document"),
        "odp": Format("odp", "document"),
        "rtf": Format("rtf", "document"),
        "txt": Format("txt", "document"),
        "md": Format("md", "document"), "markdown": Format("md", "document"),
        "html": Format("html", "document"), "htm": Format("html", "document"),
        "xls": Format("xls", "data"),
        "ods": Format("ods", "data"),
        "dbf": Format("dbf", "data"),
        # SQLite 单文件数据库：db / sqlite / sqlite3 都归一到 sqlite
        "sqlite": Format("sqlite", "data"),
        "sqlite3": Format("sqlite", "data"),
        "db": Format("sqlite", "data"),
        # Avro Object Container File：Obj\x01 魔数，扩展名 .avro
        "avro": Format("avro", "data"),
        # 列式表格：Parquet / ORC 依赖可选 PyArrow 引擎
        "parquet": Format("parquet", "data"),
        "pq": Format("parquet", "data"),
        "orc": Format("orc", "data"),
        # 字幕域：SRT / WebVTT / ASS（SSA 归一到 ASS，输出仍用 ass 扩展名）
        "srt": Format("srt", "subtitle"),
        "vtt": Format("vtt", "subtitle"),
        "ass": Format("ass", "subtitle"),
        "ssa": Format("ass", "subtitle"),
        # 扩展字幕：DFXP/SMI 归一到规范输出名 TTML/SAMI
        "ttml": Format("ttml", "subtitle"),
        "dfxp": Format("ttml", "subtitle"),
        "sbv": Format("sbv", "subtitle"),
        "sami": Format("sami", "subtitle"),
        "smi": Format("sami", "subtitle"),
        "lrc": Format("lrc", "subtitle"),
        # PDF 拆分类伪目标（仅作为输出目标，不参与魔数探测）
        "pdf-split": Format("pdf-split", "document"),
        "pdf-pages": Format("pdf-pages", "document"),
        "pdf-merge": Format("pdf-merge", "document"),   # 伪目标：合并 PDF
        "pdf-insert": Format("pdf-insert", "document"), # 伪目标：插入 PDF 页面
        "pdf-range": Format("pdf-range", "document"),   # 伪目标：按页码提取
        "pdf-delete": Format("pdf-delete", "document"), # 伪目标：删除指定页
        "pdf-reorder": Format("pdf-reorder", "document"), # 伪目标：按新页序重排
        "pdf-decrypt": Format("pdf-decrypt", "document"), # 伪目标：解除密码
        "pdf-crop": Format("pdf-crop", "document"),      # 伪目标：按边距裁剪
        "pdf-watermark": Format("pdf-watermark", "document"), # 伪目标：文字水印
        "pdf-rotate": Format("pdf-rotate", "document"), # 伪目标：页面旋转
        "pdf-images": Format("pdf-images", "document"), # 伪目标：提取内嵌图片
        "pdf-compress": Format("pdf-compress", "document"), # 无损重写压缩
        "pdf-fields": Format("pdf-fields", "document"),     # 伪目标：列出表单字段
        "pdf-form-create": Format("pdf-form-create", "document"), # 伪目标：新建表单
        "pdf-forms": Format("pdf-forms", "document"),       # 伪目标：填写表单
        "pdf-info": Format("pdf-info", "document"),         # 伪目标：输出结构概览 JSON
        "pdf-metadata": Format("pdf-metadata", "document"), # 伪目标：写入元数据
        "pdf-stamp": Format("pdf-stamp", "document"),       # 伪目标：签名图片/文字盖章
        "pdf-pagenum": Format("pdf-pagenum", "document"),   # 伪目标：加页码
        "pdf-toc": Format("pdf-toc", "document"),           # 伪目标：写入书签目录
        "pdf-encrypt": Format("pdf-encrypt", "document"),   # 伪目标：AES-256 加密与权限
        "pdf-nup": Format("pdf-nup", "document"),           # 伪目标：每版 2/4/6/9 页拼版
        "pdf-booklet": Format("pdf-booklet", "document"),   # 伪目标：骑马订小册子
        "pdf-split-toc": Format("pdf-split-toc", "document"), # 伪目标：按书签拆分
        "pdf-flatten": Format("pdf-flatten", "document"),   # 伪目标：压平批注/表单
        "pdf-shrink": Format("pdf-shrink", "document"),     # 伪目标：图片降采样瘦身
        "pdf-a": Format("pdf-a", "document"),               # 伪目标：PDF/A 归档
        "pdf-split-parts": Format("pdf-split-parts", "document"), # 伪目标：按份数/页数分卷
        "pdf-resize": Format("pdf-resize", "document"),     # 伪目标：统一纸张尺寸
        "pdf-autocrop": Format("pdf-autocrop", "document"), # 伪目标：自动裁白边
        "pdf-attachments": Format("pdf-attachments", "document"), # 伪目标：导出内嵌附件
        "pdf-cropbox-reset": Format("pdf-cropbox-reset", "document"), # 伪目标：还原裁边
        "pdf-page-labels": Format("pdf-page-labels", "document"), # 伪目标：页码标签
        "pdf-link-report": Format("pdf-link-report", "document"), # 伪目标：链接清单
        "pdf-outline-shift": Format("pdf-outline-shift", "document"), # 伪目标：书签校准
        "pdf-check": Format("pdf-check", "document"), # 伪目标：交付前体检
        "pdf-redact": Format("pdf-redact", "document"), # 伪目标：关键词涂黑
        "pdf-forms-export": Format("pdf-forms-export", "document"), # 伪目标：表单值导出
        "pdf-clean-blank": Format("pdf-clean-blank", "document"), # 伪目标：删空白页
        "pdf-metadata-strip": Format("pdf-metadata-strip", "document"), # 伪目标：清元数据
        "pdf-outline-generate": Format("pdf-outline-generate", "document"), # 伪目标：自动生成书签
        "pdf-watermark-tile": Format("pdf-watermark-tile", "document"), # 伪目标：平铺水印
        "pdf-annots-export": Format("pdf-annots-export", "document"), # 伪目标：批注导出
        "pdf-annot-summary": Format("pdf-annot-summary", "document"), # 伪目标：批注统计
        "pdf-outline-number": Format("pdf-outline-number", "document"), # 伪目标：书签编号
        "pdf-text-find": Format("pdf-text-find", "document"), # 伪目标：关键词检索
        "pdf-compare": Format("pdf-compare", "document"), # 伪目标：两版对比
        "pdf-forms-import": Format("pdf-forms-import", "document"), # 伪目标：CSV 回填
        "pdf-font-report": Format("pdf-font-report", "document"), # 伪目标：字体清单
        "pdf-attach-add": Format("pdf-attach-add", "document"), # 伪目标：加附件
        "pdf-bates-number": Format("pdf-bates-number", "document"), # 伪目标：卷宗编号
        "pdf-outline-export": Format("pdf-outline-export", "document"), # 伪目标：书签导出
        "pdf-outline-import": Format("pdf-outline-import", "document"), # 伪目标：书签回填
    "pdf-rasterize": Format("pdf-rasterize", "document"), # 伪目标：纯图 PDF
    "pdf-longimage": Format("pdf-longimage", "document"), # 伪目标：多页拼长图
    "pdf-margin": Format("pdf-margin", "document"), # 伪目标：四周加白边
    "pdf-to-tiff": Format("pdf-to-tiff", "document"), # 伪目标：多页 TIFF
    "pdf-thumbnails": Format("pdf-thumbnails", "document"), # 伪目标：缩略图总览
    "pdf-crop-marks": Format("pdf-crop-marks", "document"), # 伪目标：裁切标记
    "pdf-signature": Format("pdf-signature", "document"), # 伪目标：按印张拆分
    "pdf-bleed-add": Format("pdf-bleed-add", "document"), # 伪目标：加出血
    "pdf-fold-marks": Format("pdf-fold-marks", "document"), # 伪目标：折页标记
    "pdf-registration-marks": Format(
        "pdf-registration-marks", "document"), # 伪目标：套准与色标
    "pdf-print-check": Format(
        "pdf-print-check", "document"), # 伪目标：印前体检
    "pdf-color-report": Format(
        "pdf-color-report", "document"), # 伪目标：颜色清单
    "pdf-tile-poster": Format(
        "pdf-tile-poster", "document"), # 伪目标：分块打印
    "pdf-tile-guide": Format(
        "pdf-tile-guide", "document"),  # 伪目标：拼贴示意
    "pdf-bleed-mirror": Format(
        "pdf-bleed-mirror", "document"), # 伪目标：镜像出血
    "pdf-binding-marks": Format(
        "pdf-binding-marks", "document"), # 伪目标：装订标记
    "pdf-gutter-add": Format(
        "pdf-gutter-add", "document"),    # 伪目标：加订口
    "pdf-spine": Format(
        "pdf-spine", "document"),         # 伪目标：书脊条
    "pptx-editable": Format(
        "pptx-editable", "document"),     # 伪目标：PDF 文字层还原成可编辑文本框
        "pdf-bookmark-copy": Format("pdf-bookmark-copy", "document"), # 伪目标：书签移植
        # 演示文稿逐页转图（伪目标，输出目录）
        "slides-png": Format("slides-png", "document"),
        "slides-jpg": Format("slides-jpg", "document"),
        # 数据表格域（纯文本格式靠扩展名识别；xlsx 先经 ZIP 魔数再读内部结构）
        "xlsx": Formats.XLSX, "csv": Formats.CSV, "tsv": Formats.TSV,
        "json": Formats.JSON, "jsonl": Formats.JSONL, "ndjson": Formats.JSONL,
        "xml": Formats.XML, "yaml": Formats.YAML, "yml": Formats.YAML,
        "toml": Formats.TOML, "ini": Formats.INI, "cfg": Formats.INI,
        "properties": Formats.PROPERTIES,
        "tar": Formats.TAR, "tar.gz": Formats.TAR_GZ, "tgz": Formats.TAR_GZ,
        "tar.xz": Formats.TAR_XZ, "txz": Formats.TAR_XZ,
        "gz": Format("gz", "archive"), "xz": Format("xz", "archive"),
        "bz2": Format("bz2", "archive"), "tar.bz2": Format("tar.bz2", "archive"),
        "tar.zst": Format("tar.zst", "archive"), "tzst": Format("tar.zst", "archive"),
        "zst": Format("zst", "archive"), "br": Format("br", "archive"),
        "lz4": Format("lz4", "archive"),
        "7z": Formats.SEVEN_Z, "rar": Formats.RAR,
        # 字体域：ttf/otf 是裸 sfnt，woff/woff2 是压缩容器，ttc 是集合（仅读入）
        "ttf": Formats.TTF, "otf": Formats.OTF,
        "woff": Formats.WOFF, "woff2": Formats.WOFF2,
        "ttc": Format("ttc", FONT),
        # 分卷压缩（伪目标，产物是目录：<名称>-volumes/*.zip.001）
        "zip-split": Format("zip-split", "archive"),
        "7z-split": Format("7z-split", "archive"),
    }

    def detect(self, path: Path) -> Format:
        if path.is_dir():
            return Format("dir", "unknown")

        with open(path, "rb") as f:
            head = f.read(65536)
        # UTF-8 BOM 会挡在 ICS/VCF/HTML 等文本头前面，先去 BOM 再判断
        if head.startswith(b"\xef\xbb\xbf"):
            head = head[3:]

        # 字体：sfnt 版本号决定轮廓家族，容器靠 4 字节签名区分
        # （改扩展名也认，避免 .woff2 被当未知文件）
        if head[:4] in (b"\x00\x01\x00\x00", b"true", b"typ1"):
            return Formats.TTF
        if head[:4] == b"OTTO":
            return Formats.OTF
        if head[:4] == b"wOFF":
            return Formats.WOFF
        if head[:4] == b"wOF2":
            return Formats.WOFF2
        if head[:4] == b"ttcf":
            return Format("ttc", FONT)     # 字体集合：只作读入源，取第一份字体

        # RIFF 容器：区分 WebP / AVI / WAV
        if head[:4] == b"RIFF" and len(head) >= 12:
            if head[8:12] == b"WEBP":
                return Formats.WEBP
            if head[8:12] == b"AVI ":
                return Format("avi", "media")
            if head[8:12] == b"WAVE":
                return Format("wav", "media")

        if head[:4] == b"%PDF":
            return Format("pdf", "document")

        # SQLite 有固定 16 字节文件头；.db 常被改名或复用，魔数优先于扩展名
        if head.startswith(b"SQLite format 3\x00"):
            return Format("sqlite", "data")

        # Avro Object Container File 以 Obj\x01 开头，改扩展名仍能识别
        if head.startswith(b"Obj\x01"):
            return Format("avro", "data")

        # Parquet 文件头尾都是 PAR1；ORC 头只有 3 字节，必须配合扩展名，
        # 否则任何以 ORC 开头的普通文本都会误判。
        if head[:4] == b"PAR1":
            return Format("parquet", "data")
        if (head[:3] == b"ORC"
                and path.suffix.lower().lstrip(".") in ("orc",)):
            return Format("orc", "data")

        # 旧版 Office（.doc/.xls/.ppt）是 OLE 复合文档，必须读目录项才能区分
        if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            return self._detect_ole_family(path)

        # dBASE / FoxPro：按版本、日期、表头/记录长度做结构校验，改名也能认
        if self._looks_dbf(head):
            return Format("dbf", "data")

        # RTF / HTML 是文本型文档，没有稳定魔数，按开头标记识别
        if head[:5] == b"{\\rtf":
            return Format("rtf", "document")
        stripped = head.lstrip().lower()
        if stripped.startswith(b"<svg") or (
            stripped.startswith(b"<?xml") and b"<svg" in stripped
        ):
            return Format("svg", "image")
        if stripped.startswith(b"<!doctype html") or stripped.startswith(b"<html"):
            return Format("html", "document")
        # SAMI 字幕是 HTML 近亲，必须先于通用 XML 判断
        if stripped.startswith(b"<sami"):
            return Format("sami", "subtitle")
        # 日历 / 名片：RFC 5545 / 6350 的文本头，优先于通用 XML / 文本判断
        if stripped.startswith(b"begin:vcalendar"):
            return Format("ics", "data")
        if stripped.startswith(b"begin:vcard"):
            return Format("vcf", "data")
        # EML：标准邮件以 From / Return-Path / Received 开头，且通常带 MIME 头
        if (stripped.startswith((b"from:", b"return-path:", b"received:"))
                and b"subject:" in stripped[:512].lower()):
            return Formats.EML
        # 带 XML 声明的数据文件；SVG 已在上面优先拦走
        if stripped.startswith(b"<?xml"):
            if b"<tt" in stripped or b"www.w3.org/ns/ttml" in stripped:
                return Format("ttml", "subtitle")
            return Format("xml", "data")

        # 字幕：VTT / ASS 有稳定头，SRT 用时间轴箭头兜底
        if stripped.startswith(b"webvtt"):
            return Format("vtt", "subtitle")
        if stripped.startswith(b"[script info]"):
            return Format("ass", "subtitle")
        if b"-->" in head and b":" in head:
            return Format("srt", "subtitle")

        # 老式位图：PPM/PGM 的 P2/P3/P5/P6，PCX 的 0x0A 头
        if len(head) >= 2 and head[:1] == b"P" and head[1:2] in b"2356":
            return Formats.PGM if head[1:2] in b"25" else Formats.PPM
        if (len(head) >= 4 and head[0] == 0x0A
                and head[1] in (0, 2, 3, 4, 5)
                and head[2] in (0, 1)
                and head[3] in (1, 2, 4, 8)):
            return Formats.PCX

        # ASF / MXF 的容器头
        if head[:16] == b"\x30\x26\xb2\x75\x8e\x66\xcf\x11\xa6\xd9\x00\xaa\x00\x62\xce\x6c":
            return Format("asf", MEDIA)
        if head[:14] == b"\x06\x0e\x2b\x34\x02\x05\x01\x01\x0d\x01\x02\x01\x01\x02":
            return Format("mxf", MEDIA)

        # ISO BMFF（MP4/MOV/M4A/3GP）：偏移 4 的 ftyp 盒 + 品牌码
        if len(head) >= 12 and head[4:8] == b"ftyp":
            brand = head[8:12]
            if brand in (b"M4A ", b"M4B "):
                return Format("m4a", MEDIA)
            if brand == b"qt  ":
                return Format("mov", MEDIA)
            if brand.startswith(b"3gp"):
                return Format("3gp", MEDIA)
            if brand.startswith(b"3g2"):
                return Format("3g2", MEDIA)
            # HEIF/AVIF 同为 ISO BMFF：品牌码决定是不是图片
            if brand in (b"heic", b"heix", b"heim", b"heis", b"hevc",
                         b"hevx", b"mif1", b"msf1", b"mif2"):
                return Formats.HEIC
            if brand in (b"avif", b"avis"):
                return Formats.AVIF
            return Format("mp4", MEDIA)

        # Matroska 家族：EBML 头 + 内部 DocType 区分 webm / mkv / mka
        if head[:4] == b"\x1a\x45\xdf\xa3":
            if path.suffix.lower() == ".mka":
                return Format("mka", MEDIA)
            return Format("webm" if b"webm" in head[:64] else "mkv", MEDIA)

        if head[:4] == b"fLaC":
            return Format("flac", MEDIA)
        if head[:4] == b"OggS":
            # Ogg 可能装音频（Vorbis/Opus）或视频（Theora）；看第一个页里有没有 theora
            if path.suffix.lower() == ".ogv" or b"theora" in head:
                return Format("ogv", MEDIA)
            return Format("ogg", MEDIA)
        if head.startswith(b"#!AMR\n"):
            return Format("amr", MEDIA)
        if head[:2] == b"\x0b\x77":
            # AC-3 / E-AC-3 共用 0x0B77；E-AC3 的比特流标识为 0x0B77 + 0x77
            return Format("eac3" if path.suffix.lower() == ".eac3" else "ac3", MEDIA)
        if head[:4] == b"wvpk":
            return Format("wv", MEDIA)
        if head[:4] == b"\x7f\xfe\x80\x01":
            return Format("dts", MEDIA)
        # MP3：ID3 标签，或无标签的帧同步字节（排除 JPEG 的 FF D8）
        if head[:3] == b"ID3":
            return Format("mp3", MEDIA)
        if (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
                and (head[1] & 0x06) != 0):
            return Format("mp3", MEDIA)

        # MPEG-PS / MPEG-TS：扩展名区分 vob / mpg 与 ts / m2ts
        if head[:4] == b"\x00\x00\x01\xba":
            return Format("vob" if path.suffix.lower() == ".vob" else "mpg", MEDIA)
        if (head[:1] == b"\x47" and len(head) > 188
                and head[188:189] == b"\x47"):
            return Format("m2ts" if path.suffix.lower() == ".m2ts" else "ts", MEDIA)

        # ZIP 家族：docx/xlsx/zip 都是 ZIP 包，读内部文件名判断
        if head[:4] == b"PK\x03\x04":
            return self._detect_zip_family(path)

        # 归档容器
        if head[:4] == b"\x28\xb5\x2f\xfd":
            suffix = path.suffix.lower()
            return Format("tar.zst" if suffix in (".zst", ".tzst")
                          and path.name.lower().endswith((".tar.zst", ".tzst"))
                          else "zst", "archive")
        if head[:2] == b"\x1f\x8b":
            return (Formats.TAR_GZ if self._compressed_is_tar(path, "gz")
                    else Format("gz", "archive"))
        if head[:6] == b"\xfd7zXZ\x00":
            return (Formats.TAR_XZ if self._compressed_is_tar(path, "xz")
                    else Format("xz", "archive"))
        if head[:3] == b"BZh":
            return (Format("tar.bz2", "archive") if self._compressed_is_tar(path, "bz2")
                    else Format("bz2", "archive"))
        if len(head) > 262 and head[257:262] == b"ustar":
            return Formats.TAR
        if head[:6] == b"7z\xbc\xaf\x27\x1c":
            return Formats.SEVEN_Z
        if head[:6] == b"Rar!\x1a\x07":   # RAR4 (\x07\x00) 与 RAR5 (\x07\x01\x00)
            return Formats.RAR

        # LZ4 frame 魔数：改名的 .lz4 也要能识别
        if head[:4] == b"\x04\x22\x4d\x18":
            return Format("lz4", "archive")

        for offset, magic, fmt in self.MAGIC:
            if fmt is None:
                continue
            if head[offset:offset + len(magic)] == magic:
                return fmt

        # 分卷包：.zip.001/.7z.001 起，后续卷不一定带完整魔数，按命名识别。
        # 卷号位数 1–6 位都认：7-Zip / WinRAR 用 .001，HJSplit 与部分老工具用 .1。
        volume = re.match(r"^.+\.(?P<kind>zip|7z)\.\d{1,6}$",
                          path.name, re.I)
        if volume:
            return Format(volume.group("kind").lower(), "archive")

        # 兜底：复合扩展名优先，再单扩展名
        name = path.name.lower()
        if name.endswith((".tar.gz", ".tgz")):
            return Formats.TAR_GZ
        if name.endswith((".tar.xz", ".txz")):
            return Formats.TAR_XZ
        ext = path.suffix.lower().lstrip(".")
        if ext in self.EXT_MAP:
            return self.EXT_MAP[ext]
        return Format(ext or "unknown", "unknown")

    @staticmethod
    def _looks_dbf(head: bytes) -> bool:
        """DBF 头结构校验：版本、日期、表头长度、记录长度、字段区终止符。"""
        if len(head) < 33:
            return False
        if head[0] not in (0x02, 0x03, 0x04, 0x05, 0x30, 0x31, 0x32,
                           0x43, 0x63, 0x83, 0x8B, 0xCB, 0xF5):
            return False
        month, day = head[2], head[3]
        if not (1 <= month <= 12 and 1 <= day <= 31):
            return False
        header_len = int.from_bytes(head[8:10], "little")
        record_len = int.from_bytes(head[10:12], "little")
        if not (33 <= header_len <= 65535 and 1 <= record_len <= 65535):
            return False
        if header_len > len(head):
            # 探测头最多读 64 KiB，放不下完整字段区时不做魔数判定
            return False
        return head[header_len - 1] == 0x0D

    @staticmethod
    def _compressed_is_tar(path: Path, kind: str) -> bool:
        """判断 .gz / .xz / .bz2 内部是否是 tar（解出前 512 字节看 ustar 魔数）。"""
        try:
            if kind == "gz":
                import gzip
                with gzip.open(path, "rb") as f:
                    head = f.read(512)
            elif kind == "bz2":
                import bz2
                with bz2.open(path, "rb") as f:
                    head = f.read(512)
            else:
                import lzma
                with lzma.open(path, "rb") as f:
                    head = f.read(512)
        except Exception:
            return False
        return len(head) > 262 and head[257:262] == b"ustar"

    def _detect_zip_family(self, path: Path) -> Format:
        """ZIP 包内部探测：docx / xlsx / pptx / ODF / 普通 zip。"""
        import zipfile
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
                try:
                    mimetype = zf.read("mimetype").decode("ascii", "ignore").strip()
                except KeyError:
                    mimetype = ""
        except Exception:
            return Format("zip", "archive")
        if mimetype == "application/epub+zip":
            return Formats.EPUB
        if "META-INF/container.xml" in names and any(
                name.startswith("OEBPS/") for name in names):
            return Formats.EPUB
        if "word/document.xml" in names:
            return Format("docx", "document")
        if "xl/workbook.xml" in names:
            return Format("xlsx", "data")
        if "ppt/presentation.xml" in names:
            return Format("pptx", "document")

        odf = {
            "application/vnd.oasis.opendocument.text": ("odt", "document"),
            "application/vnd.oasis.opendocument.spreadsheet": ("ods", "data"),
            "application/vnd.oasis.opendocument.presentation": ("odp", "document"),
        }
        if mimetype in odf:
            ext, category = odf[mimetype]
            return Format(ext, category)
        # 有些生成器不写 mimetype；用 ODF 固定结构 + 扩展名兜底
        if "content.xml" in names and "META-INF/manifest.xml" in names:
            suffix = path.suffix.lower().lstrip(".")
            if suffix in ("odt", "ods", "odp"):
                return Format(suffix, "data" if suffix == "ods" else "document")
        return Format("zip", "archive")

    @staticmethod
    def _detect_ole_family(path: Path) -> Format:
        """区分旧版 Word / Excel / PowerPoint 的 OLE 复合文档。

        只读 OLE 目录项，不解析正文；olefile 缺失时退回扩展名，避免
        “装依赖前完全不可用”。
        """
        try:
            import olefile
            with olefile.OleFileIO(str(path)) as ole:
                # Outlook MSG 也有 OLE 头；先看它特有的属性流，避免误判成 doc/xls
                if ole.exists("__properties_version1.0") or ole.exists("__nameid_version1.0"):
                    return Formats.MSG
                if ole.exists("WordDocument"):
                    return Format("doc", "document")
                if ole.exists("PowerPoint Document"):
                    return Format("ppt", "document")
                if ole.exists("Workbook") or ole.exists("Book"):
                    return Format("xls", "data")
        except Exception:
            pass

        suffix = path.suffix.lower().lstrip(".")
        if suffix == "doc":
            return Format("doc", "document")
        if suffix == "ppt":
            return Format("ppt", "document")
        if suffix == "xls":
            return Format("xls", "data")
        return Format("ole", "unknown")
