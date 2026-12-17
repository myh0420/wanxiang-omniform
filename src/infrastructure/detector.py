"""文件头探测器：按魔数识别真实格式，不信任扩展名。

优先级：魔数 > 扩展名兜底。
"""
from __future__ import annotations

from pathlib import Path

from domain.model import MEDIA, Format, Formats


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
        "ico": Format("ico", "image"),
        "mp4": Formats.MP4, "mkv": Formats.MKV, "mp3": Formats.MP3,
        "wav": Formats.WAV, "flac": Formats.FLAC, "zip": Formats.ZIP,
        # 音视频域扩展名（含目标扩展名，供接口层反查类别）
        "webm": Format("webm", MEDIA), "mov": Format("mov", MEDIA),
        "avi": Format("avi", MEDIA), "m4v": Format("m4v", MEDIA),
        "flv": Format("flv", MEDIA), "wmv": Format("wmv", MEDIA),
        "ts": Format("ts", MEDIA), "3gp": Format("3gp", MEDIA),
        "mpg": Format("mpg", MEDIA), "mpeg": Format("mpeg", MEDIA),
        "m2ts": Format("m2ts", MEDIA),
        "m4a": Format("m4a", MEDIA), "aac": Format("aac", MEDIA),
        "ogg": Format("ogg", MEDIA), "opus": Format("opus", MEDIA),
        "wma": Format("wma", MEDIA), "aiff": Format("aiff", MEDIA),
        "aif": Format("aif", MEDIA), "mka": Format("mka", MEDIA),
        "amr": Format("amr", MEDIA),
        "pdf": Format("pdf", "document"), "docx": Format("docx", "document"),
        # PDF 拆分类伪目标（仅作为输出目标，不参与魔数探测）
        "pdf-split": Format("pdf-split", "document"),
        "pdf-pages": Format("pdf-pages", "document"),
        "pdf-merge": Format("pdf-merge", "document"),   # 伪目标：合并 PDF
        "pdf-range": Format("pdf-range", "document"),   # 伪目标：按页码提取
        "pdf-rotate": Format("pdf-rotate", "document"), # 伪目标：页面旋转
        "pdf-images": Format("pdf-images", "document"), # 伪目标：提取内嵌图片
        "pdf-compress": Format("pdf-compress", "document"), # 无损重写压缩
        # 数据表格域（纯文本格式靠扩展名识别；xlsx 先经 ZIP 魔数再读内部结构）
        "xlsx": Formats.XLSX, "csv": Formats.CSV, "tsv": Formats.TSV,
        "json": Formats.JSON, "jsonl": Formats.JSONL, "ndjson": Formats.JSONL,
        "tar": Formats.TAR, "tar.gz": Formats.TAR_GZ, "tgz": Formats.TAR_GZ,
        "tar.xz": Formats.TAR_XZ, "txz": Formats.TAR_XZ,
        "gz": Formats.TAR_GZ, "xz": Formats.TAR_XZ,
        "bz2": Format("bz2", "archive"), "tar.bz2": Format("tar.bz2", "archive"),
        "7z": Formats.SEVEN_Z, "rar": Formats.RAR,
    }

    def detect(self, path: Path) -> Format:
        if path.is_dir():
            return Format("dir", "unknown")

        with open(path, "rb") as f:
            head = f.read(512)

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

        # ISO BMFF（MP4/MOV/M4A/3GP）：偏移 4 的 ftyp 盒 + 品牌码
        if len(head) >= 12 and head[4:8] == b"ftyp":
            brand = head[8:12]
            if brand in (b"M4A ", b"M4B "):
                return Format("m4a", MEDIA)
            if brand == b"qt  ":
                return Format("mov", MEDIA)
            if brand.startswith(b"3gp"):
                return Format("3gp", MEDIA)
            # HEIF/AVIF 同为 ISO BMFF：品牌码决定是不是图片
            if brand in (b"heic", b"heix", b"heim", b"heis", b"hevc",
                         b"hevx", b"mif1", b"msf1", b"mif2"):
                return Formats.HEIC
            if brand in (b"avif", b"avis"):
                return Formats.AVIF
            return Format("mp4", MEDIA)

        # Matroska 家族：EBML 头 + 内部 DocType 区分 webm / mkv
        if head[:4] == b"\x1a\x45\xdf\xa3":
            return Format("webm" if b"webm" in head[:64] else "mkv", MEDIA)

        if head[:4] == b"fLaC":
            return Format("flac", MEDIA)
        if head[:4] == b"OggS":
            return Format("ogg", MEDIA)
        # MP3：ID3 标签，或无标签的帧同步字节（排除 JPEG 的 FF D8）
        if head[:3] == b"ID3":
            return Format("mp3", MEDIA)
        if (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
                and (head[1] & 0x06) != 0):
            return Format("mp3", MEDIA)

        # ZIP 家族：docx/xlsx/zip 都是 ZIP 包，读内部文件名判断
        if head[:4] == b"PK\x03\x04":
            return self._detect_zip_family(path)

        # 归档容器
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

        for offset, magic, fmt in self.MAGIC:
            if fmt is None:
                continue
            if head[offset:offset + len(magic)] == magic:
                return fmt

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
        """ZIP 包内部探测：docx / xlsx / pptx / 普通 zip。"""
        import zipfile
        try:
            with zipfile.ZipFile(path) as zf:
                names = set(zf.namelist())
        except Exception:
            return Format("zip", "archive")
        if "word/document.xml" in names:
            return Format("docx", "document")
        if "xl/workbook.xml" in names:
            return Format("xlsx", "data")
        if "ppt/presentation.xml" in names:
            return Format("pptx", "document")
        return Format("zip", "archive")
