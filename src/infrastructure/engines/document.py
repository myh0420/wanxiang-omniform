"""文档引擎适配器：PDF ↔ Word。

PDF→docx 用 pdf2docx（基于 PyMuPDF，纯 Python）。
docx→pdf 用 LibreOffice 无头模式（工程内置 tools/libreoffice 便携版，
或系统已安装的 LibreOffice / SOFFICE_PATH 环境变量）。

统一成 Engine 协议的 run(job, preset, output)。
"""
from __future__ import annotations

import base64
import contextlib
import html as html_lib
import io
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
import uuid
import warnings
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from domain.model import Job, Result

from .manager import find_soffice as _find_soffice

# 进程内串行 + 跨进程（Web 服务/CLI/tests）串行：共享同一个 LibreOffice 用户配置目录，
# 避免多实例同时启动时互相抢配置锁导致"无产物"或卡死
_SOFFICE_LOCK = threading.Lock()
_SOFFICE_LOCK_TIMEOUT = 240.0

# 中文列表的段首编号：1. / 1、/ （1） / ① / a. / 一、
_LIST_NUMBER = re.compile(
    r"^\s*(?:"
    r"[（(]\s*\d{1,3}\s*[)）]"
    r"|\d{1,3}\s*[.、．)）]"
    r"|[①-⑳]"
    r"|[a-zA-Z]\s*[.)）]"
    r"|[一二三四五六七八九十]{1,3}\s*[、.．]"
    r")\s*$"
)

# PDF 里的字体名 → Word 里装得到的中文字体。查不到的一律不填（交给兜底字体），
# 不硬塞一个本机没有的厂商字体名让 Word 再回退一次。
_FONT_ALIASES = {
    "simsun": "宋体",
    "songti": "宋体",
    "stsong": "宋体",
    "songtisc": "宋体",
    "nsimsun": "新宋体",
    "simhei": "黑体",
    "heiti": "黑体",
    "stheiti": "黑体",
    "heitisc": "黑体",
    "fangsong": "仿宋",
    "stfangsong": "仿宋",
    "fangsonggb2312": "仿宋",
    "kaiti": "楷体",
    "simkai": "楷体",
    "kaitisc": "楷体",
    "stkaiti": "楷体",
    "kaitigb2312": "楷体",
    "microsoftyahei": "微软雅黑",
    "msyh": "微软雅黑",
    "yahei": "微软雅黑",
    "dengxian": "等线",
    # 苹方：macOS 中文默认无衬线，Windows 上不存在。字面比例与微软雅黑最接近，
    # 直接落微软雅黑，比交给兜底的宋体像得多（宋体是宋，观感差一截）。
    "pingfangsc": "微软雅黑",
    "pingfang": "微软雅黑",
    "pingfangtc": "微软正黑体",
    "pingfanghk": "微软正黑体",
    "arial": "Arial",
    "arialmt": "Arial",
    "helvetica": "Arial",
    "helveticaneue": "Arial",
    "timesnewroman": "Times New Roman",
    "timesnewromanpsmt": "Times New Roman",
    "timesroman": "Times New Roman",
    "calibri": "Calibri",
    "calibrilight": "Calibri",
    "couriernew": "Courier New",
    "couriernewpsmt": "Courier New",
    "segoeui": "Segoe UI",
    "verdana": "Verdana",
    "tahoma": "Tahoma",
    "georgia": "Georgia",
}

# 运行时字体映射覆盖：用户在「字体缺失」对话框里选过的方案存进配置，启动与保存
# 设置时灌进来。键是归一后的字体名，值是要写进 docx 的字体名。
# 放模块级而不是塞进每个 Job 的 preset，是因为 PDF→docx 的字体补齐发生在
# _normalize_pdf_docx 这个不带 preset 的静态方法里，为了一个映射去改一串签名
# 不划算；代价是不支持「同一个进程里两个任务用两套映射」，而本产品是单用户
# 桌面工具，这个限制不存在。
_FONT_OVERRIDES: dict[str, str] = {}


def set_font_overrides(mapping: dict[str, str] | None) -> None:
    """替换运行时字体映射（传 None 即清空，回到内置别名表）。"""
    global _FONT_OVERRIDES
    clean: dict[str, str] = {}
    for key, value in (mapping or {}).items():
        norm = re.sub(r"[\W_]+", "", str(key or "").lower())
        target = str(value or "").strip()
        if norm and target:
            clean[norm] = target
    _FONT_OVERRIDES = clean


def get_font_overrides() -> dict[str, str]:
    """当前生效的运行时字体映射（拷贝，改返回值不影响内部状态）。"""
    return dict(_FONT_OVERRIDES)

# 「CJK 部首补充」（U+2E80–U+2EFF）→ 正常汉字。这一区没有 NFKC 兼容分解，
# 只能靠表还原；表里没有的字符原样保留（宁可不动，也不要改成错字）。
# 这些字符来自 PDF 生成器写坏的 ToUnicode：字体子集把「民」这类字映射成了
# 部首码位，Word 里就按部首字形排版 —— 字面比汉字小一圈、基线下沉，看着就是
# 「同一行里有字大、有字小」。只收简体中文里会遇到的部首形。
_RADICAL_SUPP = {
    "\u2e81": "厂",   # ⺁
    "\u2e85": "亻",   # ⺅
    "\u2e86": "冂",   # ⺆
    "\u2e88": "刀",   # ⺈
    "\u2e8a": "卜",   # ⺊
    "\u2e8c": "小",   # ⺌
    "\u2e8d": "小",   # ⺍
    "\u2e8e": "尢",   # ⺎
    "\u2e8f": "尢",   # ⺏
    "\u2e90": "尢",   # ⺐
    "\u2e92": "巳",   # ⺒
    "\u2e93": "幺",   # ⺓
    "\u2e94": "彑",   # ⺔
    "\u2e96": "忄",   # ⺖
    "\u2e97": "心",   # ⺗
    "\u2e98": "扌",   # ⺘
    "\u2e99": "攵",   # ⺙
    "\u2e9c": "日",   # ⺜
    "\u2e9d": "月",   # ⺝
    "\u2e9e": "歹",   # ⺞
    "\u2e9f": "母",   # ⺟
    "\u2ea0": "民",   # ⺠
    "\u2ea1": "氵",   # ⺡
    "\u2ea2": "水",   # ⺢
    "\u2ea3": "灬",   # ⺣
    "\u2ea4": "爫",   # ⺤
    "\u2ea5": "爫",   # ⺥
    "\u2ea6": "丬",   # ⺦
    "\u2ea7": "牛",   # ⺧
    "\u2ea8": "犭",   # ⺨
    "\u2ea9": "王",   # ⺩
    "\u2eaa": "疋",   # ⺪
    "\u2eab": "目",   # ⺫
    "\u2eac": "示",   # ⺬
    "\u2ead": "礻",   # ⺭
    "\u2eae": "竹",   # ⺮
    "\u2eaf": "糸",   # ⺯
    "\u2eb0": "纟",   # ⺰
    "\u2eb1": "网",   # ⺱
    "\u2eb2": "网",   # ⺲
    "\u2eb3": "网",   # ⺳
    "\u2eb4": "网",   # ⺴
    "\u2eb5": "网",   # ⺵
    "\u2eb6": "羊",   # ⺶
    "\u2eb7": "羊",   # ⺷
    "\u2eb8": "羊",   # ⺸
    "\u2eb9": "耂",   # ⺹
    "\u2eba": "肀",   # ⺺
    "\u2ebb": "聿",   # ⺻
    "\u2ebc": "月",   # ⺼
    "\u2ebd": "臼",   # ⺽
    "\u2ebe": "艹",   # ⺾
    "\u2ebf": "艹",   # ⺿
    "\u2ec0": "艹",   # ⻀
    "\u2ec1": "虎",   # ⻁
    "\u2ec2": "衤",   # ⻂
    "\u2ec3": "西",   # ⻃
    "\u2ec4": "西",   # ⻄
    "\u2ec5": "见",   # ⻅
    "\u2ec6": "角",   # ⻆
    "\u2ec8": "讠",   # ⻈
    "\u2ec9": "贝",   # ⻉
    "\u2eca": "足",   # ⻊
    "\u2ecb": "车",   # ⻋
    "\u2ecc": "辶",   # ⻌
    "\u2ecd": "辶",   # ⻍
    "\u2ece": "辶",   # ⻎
    "\u2ecf": "阝",   # ⻏
    "\u2ed0": "钅",   # ⻐
    "\u2ed1": "長",   # ⻑
    "\u2ed3": "长",   # ⻓
    "\u2ed4": "门",   # ⻔
    "\u2ed6": "阝",   # ⻖
    "\u2ed7": "雨",   # ⻗
    "\u2ed8": "青",   # ⻘
    "\u2ed9": "韦",   # ⻙
    "\u2eda": "页",   # ⻚
    "\u2edb": "风",   # ⻛
    "\u2edc": "飞",   # ⻜
    "\u2edd": "食",   # ⻝
    "\u2ede": "食",   # ⻞
    "\u2edf": "食",   # ⻟
    "\u2ee2": "马",   # ⻢
    "\u2ee3": "骨",   # ⻣
    "\u2ee4": "鬼",   # ⻤
    "\u2ee5": "鱼",   # ⻥
    "\u2ee6": "鸟",   # ⻦
    "\u2ee7": "卤",   # ⻧
    "\u2ee8": "麦",   # ⻨
    "\u2ee9": "黄",   # ⻩
    "\u2eea": "黾",   # ⻪
    "\u2eeb": "斉",   # ⻫
    "\u2eec": "齐",   # ⻬
    "\u2eed": "歯",   # ⻭
    "\u2eee": "齿",   # ⻮
    "\u2eef": "竜",   # ⻯
    "\u2ef0": "龙",   # ⻰
    "\u2ef1": "龜",   # ⻱
    "\u2ef2": "亀",   # ⻲
    "\u2ef3": "龟",   # ⻳
}


def _load_pdf2docx():
    """导入 pdf2docx；它内部仍 `import fitz`，会打一条 FutureWarning，这里只压这条。"""
    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", category=FutureWarning,
            message=r".*`fitz` API is deprecated.*",
        )
        import pdf2docx
    return pdf2docx


class _Markdown:
    """docx 结构 → Markdown 的小工具，避免把格式判断塞进主流程。"""

    @staticmethod
    def inline(para) -> str:
        """拼段落内文本：粗体/斜体用 Markdown 标记，保留原有顺序。"""
        parts = []
        for run in para.runs:
            text = run.text
            if not text:
                continue
            if run.bold:
                text = f"**{text}**"
            if run.italic:
                text = f"*{text}*"
            parts.append(text)
        return "".join(parts).strip() or (para.text or "").strip()

    @staticmethod
    def heading_level(style_name: str) -> int:
        name = (style_name or "").strip()
        if name.lower() == "title":
            return 1
        if name.lower().startswith("heading "):
            tail = name.split(" ", 1)[1]
            if tail.isdigit():
                return max(1, min(6, int(tail)))
        return 0

    @staticmethod
    def list_marker(style_name: str) -> str:
        name = (style_name or "").lower()
        if "list number" in name:
            return "1. "
        if "list bullet" in name or name == "list paragraph":
            return "- "
        return ""

    @staticmethod
    def table(table) -> str:
        rows = []
        for row in table.rows:
            cells = [(c.text or "").replace("\n", "<br>").replace("|", r"\|").strip()
                     for c in row.cells]
            if any(cells):
                rows.append(cells)
        if not rows:
            return ""
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        lines = ["| " + " | ".join(rows[0]) + " |",
                 "| " + " | ".join(["---"] * width) + " |"]
        lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
        return "\n".join(lines)


def _lock_file(fh, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    if os.name == "nt":
        import msvcrt
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待 LibreOffice 空闲超时") from None
                time.sleep(0.2)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)


def _unlock_file(fh) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@contextlib.contextmanager
def _soffice_run_lock(root: Path):
    """跨进程互斥锁：锁文件放在工程 .runtime/soffice.lock。"""
    lock_path = root / ".runtime" / "soffice.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _SOFFICE_LOCK:
        with open(lock_path, "a+b") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            _lock_file(fh, _SOFFICE_LOCK_TIMEOUT)
            try:
                yield
            finally:
                _unlock_file(fh)


def _is_real_docx(src: Path) -> bool:
    """确认源文件是有效 docx（OOXML 包内含 word/document.xml）。"""
    try:
        with zipfile.ZipFile(src) as zf:
            return "word/document.xml" in zf.namelist()
    except (zipfile.BadZipFile, OSError):
        return False


def _clean_detail(text: str, limit: int = 200,
                  default: str = "未生成 PDF 文件") -> str:
    """把 LibreOffice 输出压缩成一句可读的错误说明。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    joined = " / ".join(lines[-2:]) if lines else ""
    return joined[:limit] if joined else default


class DocumentEngine:
    """文档引擎：领域层不知道背后是 pdf2docx 还是 LibreOffice。"""

    def available(self) -> bool:
        try:
            _load_pdf2docx()
            return True
        except ImportError:
            pass
        return _find_soffice() is not None

    def run(self, job: Job, preset: dict, output) -> Result:
        src = job.primary_source
        target_ext = job.target_format.ext.lower()
        try:
            # 目标格式与源格式一一对应（探测已在模板方法里做完），按目标分派即可
            if target_ext == "docx":
                if Path(src).suffix.lower() == ".epub":
                    return self._epub_to_office(job, Path(src), Path(output), "docx")
                return self._pdf_to_docx(Path(src), Path(output))
            if target_ext == "pdf":
                if Path(src).suffix.lower() == ".epub":
                    return self._epub_to_office(job, Path(src), Path(output), "pdf")
                return self._docx_to_pdf(job, Path(src), Path(output), preset)
            if target_ext in ("pdf-split", "pdf-pages"):
                return self._split_pdf(job, Path(src), Path(output), target_ext)
            if target_ext == "pdf-merge":
                return self._merge_pdfs(job, Path(output))
            if target_ext == "pdf-insert":
                return self._insert_pdf_pages(
                    job, Path(output), preset.get("at")
                )
            if target_ext == "pdf-range":
                return self._extract_pdf_pages(
                    job, Path(src), Path(output), preset.get("pages")
                )
            if target_ext == "pdf-delete":
                return self._delete_pdf_pages(
                    job, Path(src), Path(output), preset.get("pages")
                )
            if target_ext == "pdf-reorder":
                return self._reorder_pdf_pages(
                    job, Path(src), Path(output), preset.get("pages")
                )
            if target_ext == "pdf-decrypt":
                return self._decrypt_pdf(
                    job, Path(src), Path(output), preset.get("password")
                )
            if target_ext == "pdf-crop":
                return self._crop_pdf(
                    job, Path(src), Path(output), preset.get("crop")
                )
            if target_ext == "pdf-watermark":
                return self._watermark_pdf(
                    job, Path(src), Path(output), preset.get("watermark")
                )
            if target_ext == "pdf-images":
                return self._extract_pdf_images(
                    job, Path(src), Path(output),
                    preset.get("image_per_page"),
                    preset.get("image_min_size"),
                )
            if target_ext == "pdf-rotate":
                return self._rotate_pdf(
                    job, Path(src), Path(output), preset.get("rotate")
                )
            if target_ext == "pdf-compress":
                return self._compress_pdf(job, Path(src), Path(output))
            if target_ext == "pdf-fields":
                return self._list_pdf_fields(Path(src), Path(output))
            if target_ext == "pdf-form-create":
                return self._create_pdf_form(
                    job, Path(src), Path(output), preset.get("form_spec"),
                )
            if target_ext == "pdf-forms":
                return self._fill_pdf_form(
                    job, Path(src), Path(output), preset.get("form"),
                    preset.get("flatten"),
                )
            if target_ext == "pdf-info":
                return self._pdf_info(Path(src), Path(output))
            if target_ext == "pdf-metadata":
                return self._set_pdf_metadata(
                    job, Path(src), Path(output), preset.get("meta")
                )
            if target_ext == "pdf-stamp":
                return self._stamp_pdf(
                    job, Path(src), Path(output), preset or {}
                )
            if target_ext == "pdf-pagenum":
                return self._add_page_numbers(
                    job, Path(src), Path(output), preset.get("pagenum_at"),
                    preset.get("pagenum_format"), preset.get("pagenum_size"),
                    preset.get("pagenum_start"), preset.get("pages"),
                )
            if target_ext == "pdf-toc":
                return self._write_pdf_toc(
                    job, Path(src), Path(output), preset.get("toc")
                )
            if target_ext == "pdf-encrypt":
                return self._encrypt_pdf(
                    job, Path(src), Path(output),
                    preset.get("pdf_user_password"),
                    preset.get("pdf_owner_password"),
                    preset.get("pdf_permissions"),
                )
            if target_ext == "pdf-nup":
                return self._nup_pdf(
                    job, Path(src), Path(output), preset.get("nup"),
                    preset.get("nup_paper"), preset.get("nup_gap"),
                    preset.get("nup_order"),
                )
            if target_ext == "pdf-booklet":
                return self._booklet_pdf(
                    job, Path(src), Path(output), preset.get("booklet_paper"),
                    preset.get("booklet_gap"),
                )
            if target_ext == "pdf-split-toc":
                return self._split_by_toc(
                    job, Path(src), Path(output), preset.get("split_level")
                )
            if target_ext == "pdf-flatten":
                return self._flatten_pdf(
                    job, Path(src), Path(output), preset.get("flatten_scope")
                )
            if target_ext == "pdf-ocr":
                return self._ocr_pdf(job, Path(src), Path(output), preset,
                                     text_only=False)
            if target_ext == "pdf-ocr-text":
                return self._ocr_pdf(job, Path(src), Path(output), preset,
                                     text_only=True)
            if target_ext == "pdf-a":
                return self._pdfa_archive(job, Path(src), Path(output),
                                          preset.get("pdfa_part"))
            if target_ext == "pdf-shrink":
                if preset.get("target_kb") not in (None, ""):
                    return self._shrink_pdf_target(
                        job, Path(src), Path(output), preset.get("target_kb"))
                return self._shrink_pdf(
                    job, Path(src), Path(output), preset.get("shrink_dpi"),
                    preset.get("shrink_quality"),
                )
            if target_ext == "pdf-split-parts":
                return self._split_parts(
                    job, Path(src), Path(output), preset.get("split_parts"),
                    preset.get("split_every"),
                )
            if target_ext == "pdf-resize":
                return self._resize_pdf(
                    job, Path(src), Path(output), preset.get("resize_paper"),
                    preset.get("resize_mode"),
                )
            if target_ext == "pdf-autocrop":
                return self._autocrop_pdf(
                    job, Path(src), Path(output), preset.get("autocrop_margin"),
                    preset.get("autocrop_threshold"),
                )
            if target_ext == "pdf-attachments":
                return self._extract_attachments(
                    job, Path(src), Path(output)
                )
            if target_ext == "pdf-cropbox-reset":
                return self._restore_cropbox(job, Path(src), Path(output))
            if target_ext == "pdf-page-labels":
                return self._set_page_labels(
                    job, Path(src), Path(output),
                    preset.get("label_starts_at"), preset.get("label_start"),
                    preset.get("label_style"), preset.get("label_prefix"),
                    preset.get("label_front"),
                )
            if target_ext == "pdf-link-report":
                return self._link_report(Path(src), Path(output))
            if target_ext == "pdf-outline-shift":
                return self._shift_outline(
                    job, Path(src), Path(output), preset.get("toc_shift"),
                    preset.get("toc_shift_drop"),
                )
            if target_ext == "pdf-check":
                return self._pdf_check(
                    Path(src), Path(output), preset.get("check_dpi")
                )
            if target_ext == "pdf-redact":
                return self._redact_pdf(
                    job, Path(src), Path(output), preset.get("redact_text"),
                    preset.get("redact_pages"), preset.get("redact_fill"),
                )
            if target_ext == "pdf-forms-export":
                return self._export_form_values(Path(src), Path(output))
            if target_ext == "pdf-clean-blank":
                return self._remove_blank_pages(
                    job, Path(src), Path(output), preset.get("blank_threshold")
                )
            if target_ext == "pdf-metadata-strip":
                return self._strip_metadata(Path(src), Path(output))
            if target_ext == "pdf-outline-generate":
                return self._generate_outline(
                    job, Path(src), Path(output), preset.get("outline_ratio"),
                    preset.get("outline_max_level"),
                    preset.get("outline_overwrite"),
                )
            if target_ext == "pdf-watermark-tile":
                return self._tile_watermark(
                    job, Path(src), Path(output), preset.get("tile_text"),
                    preset.get("tile_angle"), preset.get("tile_size"),
                    preset.get("tile_gap"), preset.get("tile_opacity"),
                )
            if target_ext == "pdf-annots-export":
                return self._export_annotations(
                    Path(src), Path(output), preset.get("annots_format")
                )
            if target_ext == "pdf-annot-summary":
                return self._summarize_annotations(Path(src), Path(output))
            if target_ext == "pdf-outline-number":
                return self._number_outline(
                    job, Path(src), Path(output),
                    preset.get("outline_number_sep"),
                    preset.get("outline_number_suffix"),
                    preset.get("outline_number_force"),
                )
            if target_ext == "pdf-text-find":
                return self._find_text(
                    job, Path(src), Path(output), preset.get("find_text"),
                    preset.get("find_context"), preset.get("find_format"),
                )
            if target_ext == "pdf-compare":
                return self._compare_pdfs(
                    job, Path(output), preset.get("compare_threshold"))
            if target_ext == "pdf-forms-import":
                return self._import_form_values(
                    job, Path(output), preset.get("flatten"))
            if target_ext == "pdf-font-report":
                return self._report_fonts(
                    job, Path(src), Path(output), preset.get("font_format"))
            if target_ext == "pdf-attach-add":
                return self._attach_files(
                    job, Path(src), Path(output), preset.get("attach_files"),
                    preset.get("attach_desc"))
            if target_ext == "pdf-bates-number":
                return self._bates_number(
                    job, Path(src), Path(output), preset.get("bates_prefix"),
                    preset.get("bates_start"), preset.get("bates_digits"),
                    preset.get("bates_suffix"), preset.get("bates_at"),
                    preset.get("bates_size"))
            if target_ext == "pdf-outline-export":
                return self._export_outline(
                    job, Path(src), Path(output), preset.get("outline_format"))
            if target_ext == "pdf-outline-import":
                return self._import_outline(
                    job, Path(output), preset.get("outline_overwrite"))
            if target_ext == "pdf-bookmark-copy":
                return self._copy_outline(
                    job, Path(output), preset.get("outline_overwrite"))
            if target_ext == "pdf-rasterize":
                return self._rasterize_pdf(
                    job, Path(src), Path(output), preset.get("raster_dpi"),
                    preset.get("raster_color"))
            if target_ext == "pdf-longimage":
                return self._long_image(
                    job, Path(src), Path(output), preset.get("long_dpi"),
                    preset.get("long_gap"), preset.get("long_max_height"))
            if target_ext == "pdf-margin":
                return self._add_page_margin(
                    job, Path(src), Path(output), preset.get("margin_size"),
                    preset.get("margin_gutter"))
            if target_ext == "pdf-to-tiff":
                return self._to_tiff(
                    job, Path(src), Path(output), preset.get("tiff_dpi"),
                    preset.get("tiff_color"), preset.get("tiff_compress"),
                    preset.get("pages"))
            if target_ext == "pdf-thumbnails":
                return self._contact_sheet(
                    job, Path(src), Path(output), preset.get("thumb_cols"),
                    preset.get("thumb_width"), preset.get("thumb_gap"))
            if target_ext == "pdf-crop-marks":
                return self._crop_marks(
                    job, Path(src), Path(output), preset.get("marks_bleed"),
                    preset.get("marks_length"), preset.get("marks_offset"))
            if target_ext == "pdf-signature":
                return self._signature(
                    job, Path(src), Path(output), preset.get("signature_size"),
                    preset.get("signature_pad"))
            if target_ext == "pdf-bleed-add":
                return self._bleed_add(
                    job, Path(src), Path(output), preset.get("bleed_size"))
            if target_ext == "pdf-fold-marks":
                return self._fold_marks(
                    job, Path(src), Path(output), preset.get("fold_cols"),
                    preset.get("fold_rows"), preset.get("fold_length"),
                    preset.get("fold_style"))
            if target_ext == "pdf-registration-marks":
                return self._registration_marks(
                    job, Path(src), Path(output), preset.get("reg_offset"),
                    preset.get("reg_length"), preset.get("reg_bars"))
            if target_ext == "pdf-print-check":
                return self._print_check(
                    job, Path(src), Path(output), preset.get("pc_dpi"),
                    preset.get("pc_bleed"))
            if target_ext == "pdf-color-report":
                return self._color_report(
                    job, Path(src), Path(output), preset.get("color_format"))
            if target_ext == "pdf-tile-poster":
                return self._tile_poster(
                    job, Path(src), Path(output), preset.get("tile_paper"),
                    preset.get("tile_overlap"), preset.get("tile_marks"))
            if target_ext == "pdf-tile-guide":
                return self._tile_guide(
                    job, Path(src), Path(output), preset.get("guide_paper"),
                    preset.get("guide_overlap"), preset.get("guide_width"))
            if target_ext == "pdf-bleed-mirror":
                return self._bleed_mirror(
                    job, Path(src), Path(output), preset.get("mirror_size"),
                    preset.get("mirror_dpi"))
            if target_ext == "pdf-binding-marks":
                return self._binding_marks(
                    job, Path(src), Path(output), preset.get("bind_side"),
                    preset.get("bind_margin"), preset.get("bind_holes"),
                    preset.get("bind_hole_gap"), preset.get("bind_hole_size"),
                    preset.get("bind_line"))
            if target_ext == "pdf-gutter-add":
                return self._gutter_add(
                    job, Path(src), Path(output), preset.get("gutter_side"),
                    preset.get("gutter_size"))
            if target_ext == "pdf-spine":
                return self._spine_strip(
                    job, Path(src), Path(output), preset.get("spine_pages"),
                    preset.get("spine_paper"), preset.get("spine_thickness"),
                    preset.get("spine_text"), preset.get("spine_bleed"),
                    preset.get("spine_marks"))
            if target_ext == "txt":
                return self._extract_text(job, Path(src), Path(output))
            if target_ext == "md":
                if Path(src).suffix.lower() == ".epub":
                    return self._epub_markdown(job, Path(src), Path(output))
                return self._docx_markdown(Path(src), Path(output))
            if target_ext == "html":
                if Path(src).suffix.lower() == ".pdf":
                    return self._pdf_html(job, Path(src), Path(output))
                if Path(src).suffix.lower() == ".epub":
                    return self._epub_html(job, Path(src), Path(output))
                return self._docx_html(job, Path(src), Path(output))
            if target_ext == "pptx":
                return self._pdf_pptx(job, Path(src), Path(output))
            if target_ext == "pptx-editable":
                return self._pdf_pptx_editable(job, Path(src), Path(output))
            if target_ext == "xlsx":
                return self._pdf_xlsx(job, Path(src), Path(output))
            if target_ext == "epub":
                return self._pdf_epub(job, Path(src), Path(output))
            return Result.failure(
                f"文档转换 {src.suffix.lstrip('.') or '未知'} → {target_ext} 暂未实现"
            )
        except Exception as exc:
            return Result.failure(
                f"文档转换出错：{exc}", code="convert.failed",
                params={"detail": _clean_detail(str(exc))})

    def _split_pdf(self, job: Job, src: Path, output: Path,
                   mode: str) -> Result:
        """PDF 拆分：mode=pdf-split 每页一个 PDF，mode=pdf-pages 每页一张 PNG。"""
        try:
            try:
                import pymupdf as fitz  # PyMuPDF 1.24+ 推荐入口
            except ImportError:
                import fitz  # 旧版兼容
        except ImportError:
            return Result.failure(
                "PDF 拆分需要 PyMuPDF，请先运行 安装依赖.bat / install.sh 安装依赖。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再拆分。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可拆分的页面。")

            # 页码范围是可选收窄：不给就拆全部页。给了只拆所选页，命名仍用
            # 原页码（第 2-3 页拆出来还是 -p02/-p03），不会错位成 -p01/-p02——
            # 「按页拆分」的产物要能对回原文件，页号就是唯一的线索。
            spec = str(getattr(job, "preset", {}).get("pages") or "").strip()
            if spec:
                picked, problem = self._parse_pages(spec, total)
                if problem:
                    return Result.failure(problem)
                indexes = [page_no - 1 for page_no in picked]
            else:
                indexes = list(range(total))

            output.mkdir(parents=True, exist_ok=True)
            stem = src.stem
            for done, i in enumerate(indexes, start=1):
                if mode == "pdf-split":
                    page_doc = fitz.open()
                    try:
                        page_doc.insert_pdf(doc, from_page=i, to_page=i)
                        page_doc.save(str(output / f"{stem}-p{i + 1:02d}.pdf"))
                    finally:
                        page_doc.close()
                else:
                    page = doc.load_page(i)
                    # 150 DPI：屏幕阅读与打印预览都够清晰，体积可控
                    pix = page.get_pixmap(matrix=fitz.Matrix(150 / 72, 150 / 72))
                    pix.save(str(output / f"{stem}-p{i + 1:02d}.png"))
                job.progress = done / len(indexes)
        finally:
            doc.close()

        return Result.success(output)

    def _merge_pdfs(self, job: Job, output: Path) -> Result:
        """多份 PDF 按选择顺序合并为一份。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 合并需要 PyMuPDF，请先运行 安装依赖.bat / install.sh 安装依赖。"
            )

        sources = [Path(p) for p in (getattr(job, "sources", None) or
                                     [job.primary_source])]
        if len(sources) < 2:
            return Result.failure("PDF 合并至少需要 2 个 PDF 文件。")

        merged = fitz.open()
        try:
            for i, path in enumerate(sources):
                try:
                    part = fitz.open(str(path))
                except Exception as exc:
                    return Result.failure(f"打开 {path.name} 失败：{exc}")
                try:
                    if part.needs_pass:
                        return Result.failure(
                            f"{path.name} 已加密，请先解除密码后再合并。"
                        )
                    if part.page_count == 0:
                        return Result.failure(f"{path.name} 没有可合并的页面。")
                    merged.insert_pdf(part)
                finally:
                    part.close()
                job.progress = (i + 1) / len(sources)
            merged.save(str(output), garbage=3, deflate=True)
        finally:
            merged.close()
        return Result.success(output)

    @staticmethod
    def _parse_pages(spec, total: int,
                     dedupe: bool = True) -> tuple[list[int], str | None]:
        """解析「1-3,5」为 1 基页码列表；dedupe=True 时重复页码只保留首次出现。

        页面重排需要保留重复页码并据此报错，因此调用方可以关闭去重。
        """
        raw = str(spec or "").strip().replace("，", ",").replace("、", ",")
        if not raw:
            return [], "请填写要提取的页码，例如 1-3,5。"
        pages: list[int] = []
        seen: set[int] = set()
        for token in raw.replace(" ", ",").split(","):
            token = token.strip()
            if not token:
                continue
            parts = token.split("-")
            if len(parts) > 2 or not all(p.strip().isdigit() for p in parts):
                return [], f"页码格式不正确：{token}（示例：1-3,5）"
            start = int(parts[0])
            end = int(parts[1]) if len(parts) == 2 else start
            if start < 1 or end < 1:
                return [], "页码从 1 开始，不能小于 1。"
            if end < start:
                return [], f"页码范围写反了：{token}（应为 {end}-{start}）"
            if start > total or end > total:
                return [], f"页码超出范围：{token}（源共 {total} 页）"
            for page in range(start, end + 1):
                if not dedupe or page not in seen:
                    seen.add(page)
                    pages.append(page)
        if not pages:
            return [], "没有解析到有效页码。"
        return pages, None

    def _insert_pdf_pages(self, job: Job, output: Path, at) -> Result:
        """把后续 PDF 的全部页面插入到第一份 PDF 的指定位置。

        at=0 表示插到最前，at=N 表示插到第 N 页之后，留空表示追加到末尾。
        """
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 插入页面需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        sources = [Path(p) for p in (getattr(job, "sources", None) or
                                     [job.primary_source])]
        if len(sources) < 2:
            return Result.failure("PDF 插入页面至少需要 2 个 PDF：第一份是底稿，其余是要插入的内容。")

        base = fitz.open(str(sources[0]))
        try:
            if base.needs_pass:
                return Result.failure(f"{sources[0].name} 已加密，请先解密后再插入页面。")
            total = base.page_count
            if total == 0:
                return Result.failure(f"{sources[0].name} 没有可作为底稿的页面。")

            raw = str(at if at is not None else "").strip()
            if not raw:
                position = total
            else:
                try:
                    position = int(raw)
                except (TypeError, ValueError):
                    return Result.failure("插入位置必须是整数：0 表示最前，N 表示第 N 页之后。")
                if position < 0 or position > total:
                    return Result.failure(
                        f"插入位置超出范围：{position}（底稿共 {total} 页，可填 0–{total}）。"
                    )

            merged = fitz.open()
            try:
                if position > 0:
                    merged.insert_pdf(base, from_page=0, to_page=position - 1)
                for i, path in enumerate(sources[1:]):
                    try:
                        part = fitz.open(str(path))
                    except Exception as exc:
                        return Result.failure(f"打开 {path.name} 失败：{exc}")
                    try:
                        if part.needs_pass:
                            return Result.failure(
                                f"{path.name} 已加密，请先解密后再插入页面。"
                            )
                        if part.page_count == 0:
                            return Result.failure(f"{path.name} 没有可插入的页面。")
                        merged.insert_pdf(part)
                    finally:
                        part.close()
                    job.progress = (i + 1) / max(1, len(sources) - 1)
                if position < total:
                    merged.insert_pdf(base, from_page=position, to_page=total - 1)
                merged.save(str(output), garbage=3, deflate=True)
            finally:
                merged.close()
        finally:
            base.close()
        return Result.success(output)

    def _extract_pdf_pages(self, job: Job, src: Path, output: Path,
                           spec) -> Result:
        """按页码提取为新 PDF：顺序按用户书写，重复页只取一次。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 页码提取需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再提取页码。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可提取的页面。")
            pages, err = self._parse_pages(spec, total)
            if err:
                return Result.failure(err)

            picked = fitz.open()
            try:
                for i, page_no in enumerate(pages):
                    picked.insert_pdf(doc, from_page=page_no - 1, to_page=page_no - 1)
                    job.progress = (i + 1) / len(pages)
                picked.save(str(output), garbage=3, deflate=True)
            finally:
                picked.close()
        finally:
            doc.close()
        return Result.success(output)

    def _delete_pdf_pages(self, job: Job, src: Path, output: Path,
                          spec) -> Result:
        """按页码删除页面，保留其余页面的原始顺序。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 删页需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再删页。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可删除的页面。")
            pages, err = self._parse_pages(spec, total)
            if err:
                return Result.failure(err)
            removed = set(pages)
            if len(removed) >= total:
                return Result.failure("不能删除全部页面，请至少保留 1 页。")

            kept = [i for i in range(1, total + 1) if i not in removed]
            picked = fitz.open()
            try:
                for i, page_no in enumerate(kept):
                    picked.insert_pdf(doc, from_page=page_no - 1,
                                      to_page=page_no - 1)
                    job.progress = (i + 1) / len(kept)
                picked.save(str(output), garbage=3, deflate=True)
            finally:
                picked.close()
        finally:
            doc.close()
        return Result.success(output)

    def _reorder_pdf_pages(self, job: Job, src: Path, output: Path,
                           spec) -> Result:
        """按用户给出的页序重排整份 PDF，必须恰好覆盖每一页一次。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 页面重排需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再重排。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可重排的页面。")
            pages, err = self._parse_pages(spec, total, dedupe=False)
            if err:
                return Result.failure(err)
            expected = set(range(1, total + 1))
            if len(pages) != total or set(pages) != expected:
                missing = sorted(expected - set(pages))
                hint = f"，缺少第 {'、'.join(map(str, missing))} 页" if missing else ""
                return Result.failure(
                    f"新页序必须恰好包含全部 {total} 页、每页一次{hint}。"
                )

            picked = fitz.open()
            try:
                for i, page_no in enumerate(pages):
                    picked.insert_pdf(doc, from_page=page_no - 1,
                                      to_page=page_no - 1)
                    job.progress = (i + 1) / total
                picked.save(str(output), garbage=3, deflate=True)
            finally:
                picked.close()
        finally:
            doc.close()
        return Result.success(output)

    def _decrypt_pdf(self, job: Job, src: Path, output: Path,
                     password) -> Result:
        """解除 PDF 密码保护：验证密码后以无加密方式重写。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 解密需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                pwd = str(password or "")
                if not pwd:
                    return Result.failure("这个 PDF 已加密，请填写打开密码后再解密。")
                if not doc.authenticate(pwd):
                    return Result.failure("PDF 密码不正确，无法解密。")
            elif not doc.is_encrypted:
                return Result.failure("这个 PDF 没有加密，无需解密。")
            job.progress = 0.5
            doc.save(str(output), garbage=3, deflate=True,
                     encryption=fitz.PDF_ENCRYPT_NONE)
        finally:
            doc.close()
        return Result.success(output)

    def _crop_pdf(self, job: Job, src: Path, output: Path, spec) -> Result:
        """按毫米边距裁剪页面：支持单值（四边相同）或 上,右,下,左 四个值。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 裁剪需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        raw = str(spec or "").strip().replace("，", ",")
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        if not parts:
            return Result.failure("请填写裁剪边距（毫米），例如 10 或 10,5,10,5。")
        try:
            values = [float(p) for p in parts]
        except ValueError:
            return Result.failure("裁剪边距必须是数字（单位毫米），例如 10 或 10,5,10,5。")
        if len(values) not in (1, 4):
            return Result.failure("裁剪边距请填 1 个值（四边相同）或 4 个值（上,右,下,左）。")
        if any(v < 0 for v in values):
            return Result.failure("裁剪边距不能为负数。")
        if len(values) == 1:
            values = values * 4
        top, right, bottom, left = values
        if max(values) <= 0:
            return Result.failure("裁剪边距不能全为 0。")

        factor = 72 / 25.4  # 毫米 → PDF 点
        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再裁剪。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可裁剪的页面。")

            for page_no in range(total):
                page = doc.load_page(page_no)
                # cropbox 使用未旋转的页面坐标；page.rect 已按 rotation 变换，
                # 直接拿它算边距会让横版扫描件的上下左右错位。
                rect = page.cropbox
                new_rect = fitz.Rect(
                    rect.x0 + left * factor,
                    rect.y0 + top * factor,
                    rect.x1 - right * factor,
                    rect.y1 - bottom * factor,
                )
                if new_rect.width <= 1 or new_rect.height <= 1:
                    return Result.failure(
                        f"第 {page_no + 1} 页裁剪边距过大，裁剪后页面没有有效内容。"
                    )
                page.set_cropbox(new_rect)
                job.progress = (page_no + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _watermark_pdf(self, job: Job, src: Path, output: Path, spec) -> Result:
        """在每页中央叠加半透明文字水印，不改变原页面内容。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 加水印需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        text = str(spec or "").strip()
        if not text:
            return Result.failure("请填写水印文字，例如「内部资料」。")
        if len(text) > 200:
            return Result.failure("水印文字过长，请控制在 200 字以内。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再加水印。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可加水印的页面。")

            for page_no in range(total):
                page = doc.load_page(page_no)
                rect = page.rect
                # 初始字号按页高估计，再按可用宽度收紧，避免长文本溢出页面。
                size = max(12.0, min(72.0, rect.height / 6))
                width = fitz.get_text_length(
                    text, fontname="china-s", fontsize=size
                )
                max_width = rect.width * 0.88
                if width > max_width:
                    size = max(6.0, size * max_width / width)
                    width = fitz.get_text_length(
                        text, fontname="china-s", fontsize=size
                    )
                point = fitz.Point(
                    rect.x0 + (rect.width - width) / 2,
                    rect.y0 + rect.height / 2 + size * 0.35,
                )
                page.insert_text(
                    point, text, fontname="china-s", fontsize=size,
                    color=(0.45, 0.45, 0.45), fill_opacity=0.18,
                )
                job.progress = (page_no + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _rotate_pdf(self, job: Job, src: Path, output: Path, angle) -> Result:
        """整份 PDF 顺时针旋转：在原页面 rotation 上累加，保留已有旋转。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 旋转需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        raw = str(angle if angle is not None else "").strip()
        try:
            degrees = int(raw)
        except (TypeError, ValueError):
            degrees = 0
        if degrees not in (90, 180, 270):
            return Result.failure(
                "旋转角度只支持 90、180 或 270，当前收到 {value}。".format(
                    value=raw or "空"),
                code="param.rotate_choices",
                params={"value": raw or "空"},
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再旋转。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可旋转的页面。")
            for page_no in range(total):
                page = doc.load_page(page_no)
                page.set_rotation((page.rotation + degrees) % 360)
                job.progress = (page_no + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _compress_pdf(self, job: Job, src: Path, output: Path) -> Result:
        """PDF 无损重写：清理未引用对象、压缩字体与内容流，不降图片分辨率。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 压缩需要 PyMuPDF，请先运行 安装依赖.bat / install.sh 安装依赖。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再压缩。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有可压缩的页面。")
            job.progress = 0.2
            # 子集化只保留实际用到的字形；不是所有字体都能子集化，失败就跳过
            try:
                doc.subset_fonts()
            except Exception:
                pass
            doc.save(str(output), garbage=4, deflate=True, clean=True)
            job.progress = 0.95
        finally:
            doc.close()
        return Result.success(output)

    @staticmethod
    def _pypdf_modules():
        try:
            from pypdf import PdfReader, PdfWriter
        except ImportError as exc:
            raise RuntimeError(
                "PDF 表单功能需要 pypdf，请先运行 安装依赖.bat / install.sh 安装依赖。"
            ) from exc
        return PdfReader, PdfWriter

    @staticmethod
    def _pdf_field_value(value: object) -> object:
        if value is None:
            return ""
        if isinstance(value, (list, tuple)):
            return [str(v) for v in value]
        return str(value)

    def _list_pdf_fields(self, src: Path, output: Path) -> Result:
        """列出 AcroForm 字段，供填写前确认字段名。"""
        PdfReader, _ = self._pypdf_modules()
        try:
            reader = PdfReader(str(src))
            if reader.is_encrypted:
                return Result.failure("PDF 已加密，请先解除密码后再读取表单字段。")
            fields = reader.get_fields() or {}
        except Exception as exc:
            return Result.failure(f"读取 PDF 表单字段失败：{exc}")
        if not fields:
            return Result.failure("这个 PDF 没有 AcroForm 表单字段（可能是纯扫描件或普通 PDF）。")

        items = []
        for name, field in fields.items():
            items.append({
                "name": str(name),
                "type": str(field.get("/FT") or ""),
                "value": self._pdf_field_value(field.get("/V")),
                "alternate": str(field.get("/TU") or ""),
            })
        output.write_text(
            json.dumps(items, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return Result.success(output)

    @staticmethod
    def _form_pairs(raw: object) -> dict[str, object]:
        """把 CLI 重复 --form、Web 多行文本或 dict 统一成字段映射。"""
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items()}
        if isinstance(raw, (list, tuple)):
            items = [str(x) for x in raw]
        elif isinstance(raw, str):
            text = raw.replace("\r\n", "\n").replace("\r", "\n")
            items = [line for line in text.split("\n") if line.strip()]
            if len(items) == 1 and ";" in items[0] and "=" in items[0]:
                items = [part for part in items[0].split(";") if part.strip()]
        else:
            items = []
        pairs: dict[str, object] = {}
        for item in items:
            if "=" not in item:
                raise ValueError(f"表单值格式应为 字段名=值：{item}")
            key, value = item.split("=", 1)
            key = key.strip()
            if not key:
                raise ValueError(f"表单字段名不能为空：{item}")
            pairs[key] = value
        return pairs

    @staticmethod
    def _pdf_name_text(key: object) -> str:
        """把 PDF 名字对象还原成可读文本（处理 #XX 转义与 UTF-8/GBK 编码）。"""
        raw = str(key or "")
        if raw.startswith("/"):
            raw = raw[1:]
        data = bytearray()
        index = 0
        while index < len(raw):
            char = raw[index]
            if char == "#" and index + 3 <= len(raw):
                try:
                    data.append(int(raw[index + 1:index + 3], 16))
                except ValueError:
                    data.extend(char.encode("latin-1", "ignore"))
                else:
                    index += 3
                    continue
            data.extend(char.encode("utf-8", "ignore"))
            index += 1
        for codec in ("utf-8", "gb18030"):
            try:
                return data.decode(codec)
            except UnicodeDecodeError:
                continue
        return raw

    def _fill_pdf_form(self, job: Job, src: Path, output: Path,
                       raw_form: object, flatten: object = False) -> Result:
        """填写 AcroForm 文本/选择字段；不创建签名，也不做 PDF/A。"""
        PdfReader, PdfWriter = self._pypdf_modules()
        try:
            values = self._form_pairs(raw_form)
        except ValueError as exc:
            return Result.failure(str(exc))
        if not values:
            return Result.failure(
                "没有提供要填写的字段。请用 --form 字段名=值 指定，"
                "可先用 pdf-fields 查看字段名。"
            )

        try:
            reader = PdfReader(str(src))
            if reader.is_encrypted:
                return Result.failure("PDF 已加密，请先解除密码后再填写表单。")
            fields = reader.get_fields() or {}
            if not fields:
                return Result.failure("这个 PDF 没有 AcroForm 表单字段，无法填写。")
            unknown = [name for name in values if name not in fields]
            if unknown:
                available = "、".join(str(name) for name in fields)
                return Result.failure(
                    f"找不到表单字段：{'、'.join(unknown)}；可用字段：{available}"
                )
            # 新建的单选组用 ASCII 状态名（/0、/1），/Opt 保存中文标签。
            # pypdf 处理单选组时会逐个 Widget 设置 /AS，后一个会把前一个
            # 覆盖成 /Off；这里把单选组单独拿出来，更新完文本字段后再统一设为
            # 选中状态。
            radio_updates: dict[str, str] = {}
            radio_labels: dict[str, str] = {}
            text_values = dict(values)
            for name, value in values.items():
                field = fields.get(name)
                if not isinstance(field, dict) or str(field.get("/FT")) != "/Btn":
                    continue
                if isinstance(value, (list, tuple)):
                    continue
                options = [
                    str(item) for item in (field.get("/Opt") or [])
                ]
                states = [
                    str(item) for item in (field.get("/_States_") or [])
                ]
                radio_labels[name] = value
                if options and value in options and value not in states:
                    index_state = str(options.index(value))
                    if index_state in states:
                        value = index_state
                radio_updates[name] = value
                text_values.pop(name, None)
            writer = PdfWriter()
            writer.append(reader)
            job.progress = 0.4
            if text_values:
                writer.update_page_form_field_values(
                    None, text_values, auto_regenerate=True,
                    flatten=bool(flatten),
                )
            if radio_updates:
                from pypdf.generic import NameObject

                acro = writer._root_object["/AcroForm"]
                roots = acro["/Fields"].get_object()
                for name, state in radio_updates.items():
                    target = None
                    for ref in roots:
                        field = ref.get_object()
                        if str(field.get("/T")) == name:
                            target = field
                            break
                    if target is None:
                        continue
                    kids = target.get("/Kids")
                    kid_refs = list(kids.get_object()) if kids else []
                    # 历史 PDF（Word / Acrobat 另存）常把状态名直接写成中文，
                    # 并转义成 /#E7#94#B7 这种形式；先还原成文本再比对，
                    # 才能让用户填的「男/女」命中真实状态，而不是一律 /Off。
                    states: dict[str, str] = {}
                    for ref in kid_refs:
                        widget = ref.get_object()
                        appearance = widget.get("/AP")
                        normal = (appearance.get_object().get("/N")
                                  if appearance else None)
                        for key in (normal.get_object() if normal else {}):
                            if str(key) == "/Off":
                                continue
                            states.setdefault(
                                self._pdf_name_text(key), str(key)
                            )
                    label = radio_labels.get(name, state)
                    if label in states:
                        state = label
                    elif state not in states and str(state) not in states:
                        state = next(iter(states), state)
                    state_name = NameObject("/" + state)
                    target[NameObject("/V")] = state_name
                    for ref in kid_refs:
                        widget = ref.get_object()
                        appearance = widget.get("/AP")
                        normal = (appearance.get_object().get("/N")
                                  if appearance else None)
                        texts = {
                            self._pdf_name_text(key)
                            for key in (normal.get_object() if normal else {})
                        }
                        widget[NameObject("/AS")] = (
                            state_name
                            if state in texts or str(state_name)[1:] in texts
                            else NameObject("/Off")
                        )
            with open(output, "wb") as fh:
                writer.write(fh)
            job.progress = 0.95
            return Result.success(output)
        except Exception as exc:
            return Result.failure(f"填写 PDF 表单失败：{exc}")

    def _pdf_info(self, src: Path, output: Path) -> Result:
        """输出 PDF 结构概览：页数、尺寸、元数据、书签、附件、是否可填。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "读取 PDF 信息需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再读取信息。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有页面。")
            first = doc.load_page(0)
            width_pt, height_pt = first.rect.width, first.rect.height
            # 大文件逐页取文本很慢，抽样前 5 页判断“有没有文字层”足够
            sampled = min(doc.page_count, 5)
            has_text = any(
                doc.load_page(index).get_text("text").strip()
                for index in range(sampled)
            )
            outline = doc.get_toc(simple=True) or []
            info = {
                "file": src.name,
                "pages": doc.page_count,
                "page_size": {
                    "width_pt": round(width_pt, 2),
                    "height_pt": round(height_pt, 2),
                    "width_mm": round(width_pt / 72 * 25.4, 1),
                    "height_mm": round(height_pt / 72 * 25.4, 1),
                },
                "first_page_rotation": first.rotation,
                "encrypted": False,
                "metadata": {
                    str(key): str(value)
                    for key, value in (doc.metadata or {}).items() if value
                },
                "bookmarks": len(outline),
                "outline_titles": [str(item[1]) for item in outline[:20]],
                "attachments": list(doc.embfile_names() or []),
                "has_form": bool(doc.is_form_pdf),
                "has_text": has_text,
                "text_sampled_pages": sampled,
            }
        finally:
            doc.close()
        output.write_text(
            json.dumps(info, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return Result.success(output)

    # 元数据只开放这六项：其余键（creationDate/format/encryption）由阅读器
    # 或本次重写决定，让用户改容易出现自相矛盾的文件头。
    _META_KEYS = ("title", "author", "subject", "keywords",
                  "creator", "producer")

    def _set_pdf_metadata(self, job: Job, src: Path, output: Path,
                          raw_meta: object) -> Result:
        """写入 PDF 文档元数据；未指定的键保持原值。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "写入 PDF 元数据需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            pairs = self._form_pairs(raw_meta)
        except ValueError as exc:
            return Result.failure(str(exc))
        if not pairs:
            return Result.failure(
                "没有要写入的元数据。请用 --meta 标题=... 指定，"
                "可用键：title / author / subject / keywords / creator / producer。"
            )

        updates: dict[str, str] = {}
        for key, value in pairs.items():
            name = str(key).strip().lower()
            if name not in self._META_KEYS:
                return Result.failure(
                    f"不支持的元数据键：{key}；可用键："
                    + " / ".join(self._META_KEYS)
                )
            text = str(value)
            if len(text) > 500:
                return Result.failure(f"元数据「{name}」过长，请控制在 500 字以内。")
            if any(ch in text for ch in "\r\n\x00"):
                return Result.failure(f"元数据「{name}」不能包含换行或控制字符。")
            updates[name] = text

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再写入元数据。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有页面。")
            meta = {str(k): v for k, v in (doc.metadata or {}).items()}
            for name, text in updates.items():
                meta[name] = text
            doc.set_metadata(meta)
            job.progress = 0.7
            doc.save(str(output), garbage=3, deflate=True)
            job.progress = 0.95
        finally:
            doc.close()
        return Result.success(output)

    @staticmethod
    def _stamp_mm(raw: object, default: float, label: str) -> tuple[float, str | None]:
        text = str(raw if raw is not None else "").strip()
        if not text:
            return default, None
        try:
            value = float(text)
        except ValueError:
            return 0.0, f"{label}必须是数字（毫米），当前：{text}"
        return value, None

    @staticmethod
    def _draw_stamp_text(page, text: str, fitz, anchor, opacity: float) -> bool:
        """在 anchor 内右对齐画盖章文字，放不下就逐档缩小。

        `get_text_length` 测的是内置 CJK 字体名义宽度，和真正落笔的替代字体
        有偏差（实测「已审阅」在 36pt 下名义 108pt、实际 154pt），所以这里
        用 `insert_textbox` 的返回值判断是否真的放得下。
        """
        # 内置 CJK 字体的行高约为字号的 1.57 倍，盒子留到 1.75 倍才放得下
        size = max(7.0, min(20.0, anchor.height / 1.75))
        while size >= 5.5:
            box = fitz.Rect(anchor.x0, anchor.y1 - size * 1.75,
                            anchor.x1, anchor.y1)
            options = {"fontname": "china-s", "fontsize": size, "align": 2,
                       "color": (0.72, 0.10, 0.12)}
            try:
                leftover = page.insert_textbox(box, text,
                                               fill_opacity=opacity, **options)
            except TypeError:
                leftover = page.insert_textbox(box, text, **options)
            except Exception:
                return False
            if leftover >= 0:
                return True
            size -= 0.5
        return False

    def _stamp_pdf(self, job: Job, src: Path, output: Path,
                   preset: dict) -> Result:
        """把签名图片 / 文字盖到指定页面；这是视觉叠加，不是数字签名。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 盖章需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        image_raw = str(preset.get("stamp_image") or "").strip()
        text = str(preset.get("stamp_text") or "").strip()
        if not image_raw and not text:
            return Result.failure(
                "请提供签名图片（--stamp-image）或盖章文字（--stamp-text）。"
            )
        if len(text) > 100:
            return Result.failure("盖章文字过长，请控制在 100 字以内。")
        width_mm, error = self._stamp_mm(preset.get("stamp_width"), 40.0,
                                         "盖章宽度")
        if error:
            return Result.failure(error)
        if width_mm < 5 or width_mm > 300:
            return Result.failure("盖章宽度需在 5-300 毫米之间。")
        opacity_raw, error = self._stamp_mm(preset.get("stamp_opacity"), 100.0,
                                            "不透明度")
        if error:
            return Result.failure(error)
        if opacity_raw <= 0 or opacity_raw > 100:
            return Result.failure("不透明度需在 1-100 之间。")
        opacity = opacity_raw / 100

        at_raw = str(preset.get("stamp_at") or "").strip()
        at: tuple[float, float] | None = None
        if at_raw:
            parts = [p.strip() for p in at_raw.replace("，", ",").split(",")]
            if len(parts) != 2:
                return Result.failure("盖章位置应写成「左,上」，单位毫米，例如 120,260。")
            try:
                at = (float(parts[0]), float(parts[1]))
            except ValueError:
                return Result.failure(f"盖章位置不是数字：{at_raw}")
            if at[0] < 0 or at[1] < 0:
                return Result.failure("盖章位置不能是负数。")

        image_path: Path | None = None
        if image_raw:
            image_path = Path(image_raw).expanduser()
            if not image_path.is_file():
                return Result.failure(f"找不到签名图片：{image_raw}")
            if image_path.suffix.lower() not in (".png", ".jpg", ".jpeg",
                                                 ".webp", ".bmp"):
                return Result.failure("签名图片只支持 PNG / JPG / WebP / BMP。")

        doc = fitz.open(str(src))
        tmp_image: Path | None = None
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再盖章。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可盖章的页面。")
            pages_spec = str(preset.get("pages") or "").strip()
            if pages_spec:
                pages, error = self._parse_pages(pages_spec, total)
                if error:
                    return Result.failure(error)
            else:
                pages = list(range(1, total + 1))

            # 图片透明度：PyMuPDF 插图不带 opacity，先用 Pillow 把 alpha 乘下去
            stamp_png: Path | None = None
            if image_path is not None:
                if opacity >= 0.999:
                    stamp_png = image_path
                else:
                    from PIL import Image

                    with Image.open(image_path) as img:
                        rgba = img.convert("RGBA")
                        alpha = rgba.getchannel("A").point(
                            lambda value: int(value * opacity)
                        )
                        rgba.putalpha(alpha)
                        tmp_image = output.with_name(
                            f".{output.stem}.{uuid.uuid4().hex}.stamp.png"
                        )
                        rgba.save(tmp_image, format="PNG")
                    stamp_png = tmp_image

            # 图片宽高比只探一次，避免每页都开一遍图片
            image_ratio = 1.0
            if stamp_png is not None:
                probe = fitz.open(str(stamp_png))
                try:
                    image_rect = probe[0].rect
                    if image_rect.width:
                        image_ratio = image_rect.height / image_rect.width
                finally:
                    probe.close()

            offset = 15 / 25.4 * 72
            for index, page_no in enumerate(pages):
                page = doc.load_page(page_no - 1)
                rect = page.rect
                box_w = min(width_mm / 25.4 * 72, max(rect.width - offset * 2, 1.0))
                box_h = box_w * image_ratio if stamp_png is not None else 0.0
                if at is None:
                    x0 = rect.x1 - offset - box_w
                    y0 = rect.y1 - offset - box_h
                else:
                    x0 = at[0] / 25.4 * 72
                    y0 = at[1] / 25.4 * 72
                # 越界时向内钳制，保证整枚章都落在页边距以内
                margin = min(offset, rect.width / 4, rect.height / 4)
                x0 = min(max(x0, rect.x0 + margin),
                         max(rect.x0 + margin, rect.x1 - margin - box_w))
                if stamp_png is not None:
                    y0 = min(max(y0, rect.y0 + margin),
                             max(rect.y0 + margin, rect.y1 - margin - box_h))
                    page.insert_image(
                        fitz.Rect(x0, y0, x0 + box_w, y0 + box_h),
                        filename=str(stamp_png), overlay=True,
                    )
                if text:
                    anchor_h = max(14.0, min(46.0, box_w * 0.4))
                    if stamp_png is not None:
                        anchor = fitz.Rect(x0, y0 - anchor_h - 2,
                                           x0 + box_w, y0 - 2)
                        if anchor.y0 < rect.y0 + margin:
                            anchor = fitz.Rect(x0, y0 + box_h + 2, x0 + box_w,
                                               y0 + box_h + 2 + anchor_h)
                    else:
                        anchor = fitz.Rect(x0, y0 - anchor_h, x0 + box_w, y0)
                    # 文字框同样必须完整落在页边距内，否则 insert_textbox 会直接放弃
                    if anchor.y1 > rect.y1 - margin:
                        anchor = fitz.Rect(anchor.x0, rect.y1 - margin - anchor_h,
                                           anchor.x1, rect.y1 - margin)
                    if anchor.y0 < rect.y0 + margin:
                        anchor = fitz.Rect(anchor.x0, rect.y0 + margin,
                                           anchor.x1,
                                           rect.y0 + margin + anchor_h)
                    self._draw_stamp_text(page, text, fitz, anchor, opacity)
                job.progress = (index + 1) / len(pages)

            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
            if tmp_image is not None:
                tmp_image.unlink(missing_ok=True)
        return Result.success(output)

    _PAGENUM_AT = {
        "bottom-center": (0.5, "center", True),
        "bottom-left": (0.0, "left", True),
        "bottom-right": (1.0, "right", True),
        "top-center": (0.5, "center", False),
        "top-left": (0.0, "left", False),
        "top-right": (1.0, "right", False),
    }

    def _add_page_numbers(self, job: Job, src: Path, output: Path,
                          at: object, fmt: object, size: object,
                          start: object, pages_spec: object) -> Result:
        """加页码：位置、格式、起始页码、字号与页范围可配。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 加页码需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        where = str(at or "bottom-center").strip().lower()
        if where not in self._PAGENUM_AT:
            options = " / ".join(self._PAGENUM_AT)
            return Result.failure(f"页码位置不支持：{where}；可用：{options}。")
        ratio, align_name, at_bottom = self._PAGENUM_AT[where]

        pattern = str(fmt or "").strip() or "{n} / {total}"
        if "{n}" not in pattern:
            return Result.failure("页码格式必须包含 {n}，例如「第 {n} 页 / 共 {total} 页」。")
        if len(pattern) > 80:
            return Result.failure("页码格式过长，请控制在 80 字以内。")

        try:
            font_size = float(size if size not in (None, "") else 10)
        except (TypeError, ValueError):
            return Result.failure(f"页码字号必须是数字，当前：{size}")
        if font_size < 6 or font_size > 36:
            return Result.failure("页码字号需在 6-36 之间。")

        try:
            first_no = int(str(start if start not in (None, "") else "1"))
        except ValueError:
            return Result.failure(f"起始页码必须是整数，当前：{start}")
        if first_no < 0 or first_no > 100000:
            return Result.failure("起始页码需在 0-100000 之间。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再加页码。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可加页码的页面。")
            raw_pages = str(pages_spec or "").strip()
            pages = list(range(1, total + 1))
            if raw_pages:
                pages, error = self._parse_pages(raw_pages, total)
                if error:
                    return Result.failure(error)

            margin = 10 / 25.4 * 72
            box_w = 90 / 25.4 * 72
            align_code = {"left": 0, "center": 1, "right": 2}[align_name]
            for index, page_no in enumerate(pages):
                page = doc.load_page(page_no - 1)
                rect = page.rect
                width = min(box_w, max(rect.width - margin * 2, 10.0))
                x0 = (rect.width - width) * ratio + rect.x0
                x1 = x0 + width
                height = font_size * 1.9
                if at_bottom:
                    box = fitz.Rect(x0, rect.y1 - margin - height, x1, rect.y1 - margin)
                else:
                    box = fitz.Rect(x0, rect.y0 + margin, x1,
                                    rect.y0 + margin + height)
                text = (pattern.replace("{n}", str(first_no + index))
                        .replace("{total}", str(total))
                        .replace("{page}", str(page_no)))
                font_name = "china-s" if self._has_cjk(text) else "helv"
                try:
                    page.insert_textbox(box, text, fontname=font_name,
                                        fontsize=font_size, align=align_code,
                                        color=(0.15, 0.15, 0.15))
                except Exception:
                    # 页码画不上不该毁掉整份文件，至少让其余页继续
                    continue
                job.progress = (index + 1) / len(pages)

            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _write_pdf_toc(self, job: Job, src: Path, output: Path, spec) -> Result:
        """把 JSON 书签清单写进 PDF（层级、标题、目标页）。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 书签需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        raw = str(spec or "").strip()
        if not raw:
            return Result.failure(
                "请提供书签清单（JSON），例如 "
                '[[1,"第一章",1],[2,"1.1 背景",3]]。'
            )
        if not raw.lstrip().startswith(("[", "{")):
            path = Path(raw).expanduser()
            if not path.is_file():
                return Result.failure(f"找不到书签清单文件：{raw}")
            raw = path.read_text(encoding="utf-8", errors="replace").strip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            return Result.failure(f"书签清单不是合法 JSON：{exc.msg}")
        if isinstance(data, dict):
            data = data.get("toc") or data.get("items") or []
        if not isinstance(data, list) or not data:
            return Result.failure("书签清单应为非空数组，例如 [[1,\"第一章\",1]]。")
        if len(data) > 500:
            return Result.failure("书签条目过多（上限 500 条）。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再写书签。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有页面。")
            toc: list[list] = []
            for index, item in enumerate(data, start=1):
                if isinstance(item, dict):
                    level = item.get("level", 1)
                    title = item.get("title", "")
                    page_no = item.get("page", 1)
                elif isinstance(item, (list, tuple)) and len(item) >= 3:
                    level, title, page_no = item[0], item[1], item[2]
                else:
                    return Result.failure(
                        f"第 {index} 条书签格式不对，应为 [层级, 标题, 页码]。"
                    )
                try:
                    level = int(level)
                    page_no = int(page_no)
                except (TypeError, ValueError):
                    return Result.failure(f"第 {index} 条书签的层级或页码不是整数。")
                if level < 1 or level > 6:
                    return Result.failure(f"第 {index} 条书签层级需在 1-6 之间。")
                clean_title = str(title).replace("\r", " ").replace("\n", " ").strip()
                if not clean_title:
                    return Result.failure(f"第 {index} 条书签标题为空。")
                if len(clean_title) > 200:
                    return Result.failure(f"第 {index} 条书签标题过长（上限 200 字）。")
                if page_no < 1 or page_no > total:
                    return Result.failure(
                        f"第 {index} 条书签页码超出范围：{page_no}（源共 {total} 页）。"
                    )
                if toc and level > toc[-1][0] + 1:
                    return Result.failure(
                        f"第 {index} 条书签层级跳级了（上一级是 {toc[-1][0]}）。"
                    )
                toc.append([level, clean_title, page_no])
                job.progress = 0.2 + 0.6 * index / len(data)
            doc.set_toc(toc)
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    _PERM_BITS = {
        "print": 4,
        "modify": 8,
        "copy": 16,
        "annotate": 32,
        "form": 256,
        "accessibility": 512,
        "assemble": 1024,
        "print-hq": 2048,
    }

    def _encrypt_pdf(self, job: Job, src: Path, output: Path,
                     user_pw, owner_pw, permissions) -> Result:
        """AES-256 加密并限定权限；user 密码用于打开，owner 密码用于改权限。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 加密需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        user = str(user_pw or "")
        owner = str(owner_pw or "")
        if not user and not owner:
            return Result.failure(
                "请至少提供一个密码：用户密码（--pdf-user-password）"
                "或所有者密码（--pdf-owner-password）。"
            )
        for label, value in (("用户密码", user), ("所有者密码", owner)):
            if len(value) > 128:
                return Result.failure(f"{label}过长，请控制在 128 字以内。")
            if any(ch in value for ch in "\r\n\x00"):
                return Result.failure(f"{label}不能包含换行或控制字符。")

        raw_perms = str(permissions or "").strip().lower()
        if raw_perms in ("", "all", "*"):
            keys = list(self._PERM_BITS)
        else:
            keys = [p.strip() for p in raw_perms.replace("，", ",").split(",")
                    if p.strip()]
            unknown = [k for k in keys if k not in self._PERM_BITS]
            if unknown:
                return Result.failure(
                    f"不认识的权限：{'、'.join(unknown)}；可用："
                    f"{' / '.join(self._PERM_BITS)}，或 all。"
                )
            if not keys:
                return Result.failure(
                    "权限列表为空；如要全部允许请写 all。"
                )
        bits = 0
        for key in keys:
            bits |= self._PERM_BITS[key]

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure(
                    "PDF 已加密，请先解密后再重新加密（否则会覆盖原密码）。"
                )
            if doc.page_count == 0:
                return Result.failure("PDF 没有页面。")
            job.progress = 0.5
            doc.save(
                str(output), garbage=3, deflate=True,
                encryption=fitz.PDF_ENCRYPT_AES_256,
                owner_pw=owner or user, user_pw=user, permissions=bits,
            )
        finally:
            doc.close()
        return Result.success(output)

    def _nup_pdf(self, job: Job, src: Path, output: Path,
                 nup, paper, gap, order) -> Result:
        """多页拼一版（2/4/6/9 页）：常用讲义、草稿省纸打印。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 拼版需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            per_sheet = int(str(nup if nup not in (None, "") else "2"))
        except ValueError:
            return Result.failure(f"每版页数必须是整数，当前：{nup}")
        grids = {2: (2, 1), 4: (2, 2), 6: (2, 3), 9: (3, 3)}
        if per_sheet not in grids:
            return Result.failure("每版页数只支持 2 / 4 / 6 / 9。")

        paper_name = str(paper or "a4").strip().lower()
        papers = {"a4": (595.0, 842.0), "a3": (842.0, 1191.0),
                  "letter": (612.0, 792.0)}
        if paper_name not in papers:
            return Result.failure("纸张只支持 a4 / a3 / letter。")

        try:
            gap_mm = float(str(gap if gap not in (None, "") else "5"))
        except ValueError:
            return Result.failure(f"页间距必须是数字（毫米），当前：{gap}")
        if gap_mm < 0 or gap_mm > 30:
            return Result.failure("页间距需在 0-30 毫米之间。")

        direct = str(order or "row").strip().lower()
        if direct not in ("row", "col"):
            return Result.failure("排布顺序只支持 row（先行后列）或 col（先列后行）。")

        cols, rows = grids[per_sheet]
        base_w, base_h = papers[paper_name]
        # 2 页一版横向更接近常见讲义版式，其余按纵向
        sheet_w, sheet_h = (base_h, base_w) if cols > rows else (base_w, base_h)
        gap = gap_mm / 25.4 * 72
        cell_w = (sheet_w - gap * (cols + 1)) / cols
        cell_h = (sheet_h - gap * (rows + 1)) / rows
        if cell_w <= 10 or cell_h <= 10:
            return Result.failure("页间距过大，版面上放不下内容。")

        doc = fitz.open(str(src))
        out_doc = fitz.open()
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再拼版。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可拼版的页面。")
            sheets = (total + per_sheet - 1) // per_sheet
            for sheet_index in range(sheets):
                out_page = out_doc.new_page(width=sheet_w, height=sheet_h)
                for slot in range(per_sheet):
                    page_index = sheet_index * per_sheet + slot
                    if page_index >= total:
                        break
                    if direct == "row":
                        col, row = slot % cols, slot // cols
                    else:
                        row, col = slot % rows, slot // rows
                    x0 = gap + col * (cell_w + gap)
                    y0 = gap + row * (cell_h + gap)
                    src_page = doc.load_page(page_index)
                    src_rect = src_page.rect
                    if not src_rect.width or not src_rect.height:
                        continue
                    scale = min(cell_w / src_rect.width, cell_h / src_rect.height)
                    draw_w = src_rect.width * scale
                    draw_h = src_rect.height * scale
                    target = fitz.Rect(
                        x0 + (cell_w - draw_w) / 2,
                        y0 + (cell_h - draw_h) / 2,
                        x0 + (cell_w + draw_w) / 2,
                        y0 + (cell_h + draw_h) / 2,
                    )
                    out_page.show_pdf_page(target, doc, page_index)
                job.progress = (sheet_index + 1) / sheets
            out_doc.save(str(output), garbage=3, deflate=True)
        finally:
            out_doc.close()
            doc.close()
        return Result.success(output)

    def _booklet_pdf(self, job: Job, src: Path, output: Path,
                     paper, gap) -> Result:
        """骑马订小册子：按 4 页一组正反排，打印后对折即成册。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 小册子需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        paper_name = str(paper or "a4").strip().lower()
        papers = {"a4": (595.0, 842.0), "a3": (842.0, 1191.0),
                  "letter": (612.0, 792.0)}
        if paper_name not in papers:
            return Result.failure("小册子纸张只支持 a4 / a3 / letter。")
        try:
            gap_mm = float(str(gap if gap not in (None, "") else "5"))
        except ValueError:
            return Result.failure(f"页间距必须是数字（毫米），当前：{gap}")
        if gap_mm < 0 or gap_mm > 30:
            return Result.failure("页间距需在 0-30 毫米之间。")

        doc = fitz.open(str(src))
        out_doc = fitz.open()
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再做小册子。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可排版的页面。")
            if total > 2000:
                return Result.failure("页数过多（上限 2000 页）。")

            padded = ((total + 3) // 4) * 4
            sheets = padded // 4
            sheet_w, sheet_h = papers[paper_name]
            gap = gap_mm / 25.4 * 72
            cell_w = (sheet_w - gap * 3) / 2
            cell_h = sheet_h - gap * 2
            if cell_w <= 10 or cell_h <= 10:
                return Result.failure("页间距过大，版面上放不下内容。")

            def draw(out_page, index: int, left: bool) -> None:
                if index >= total:
                    return
                src_page = doc.load_page(index)
                rect = src_page.rect
                if not rect.width or not rect.height:
                    return
                x0 = gap + (0 if left else cell_w + gap)
                y0 = gap
                scale = min(cell_w / rect.width, cell_h / rect.height)
                draw_w = rect.width * scale
                draw_h = rect.height * scale
                target = fitz.Rect(
                    x0 + (cell_w - draw_w) / 2,
                    y0 + (cell_h - draw_h) / 2,
                    x0 + (cell_w + draw_w) / 2,
                    y0 + (cell_h + draw_h) / 2,
                )
                out_page.show_pdf_page(target, doc, index)

            for sheet in range(sheets):
                first = sheet * 2
                last = padded - 1 - sheet * 2
                front = out_doc.new_page(width=sheet_w, height=sheet_h)
                draw(front, last, True)
                draw(front, first, False)
                back = out_doc.new_page(width=sheet_w, height=sheet_h)
                draw(back, first + 1, True)
                draw(back, last - 1, False)
                job.progress = (sheet + 1) / sheets
            out_doc.save(str(output), garbage=3, deflate=True)
        finally:
            out_doc.close()
            doc.close()
        return Result.success(output)

    @staticmethod
    def _safe_section_name(title: str, fallback: str) -> str:
        clean = str(title or "").replace("\r", " ").replace("\n", " ")
        for ch in '\\/:*?"<>|':
            clean = clean.replace(ch, "-")
        clean = " ".join(clean.split()).strip(" .-")
        if not clean:
            clean = fallback
        return clean[:60]

    def _split_by_toc(self, job: Job, src: Path, output: Path, level) -> Result:
        """按书签层级把一份 PDF 拆成多份，每份文件名取书签标题。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "按书签拆分需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            split_level = int(str(level if level not in (None, "") else "1"))
        except ValueError:
            return Result.failure(f"书签层级必须是整数，当前：{level}")
        if split_level < 1 or split_level > 6:
            return Result.failure("书签层级需在 1-6 之间。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再拆分。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可拆分的页面。")
            toc = doc.get_toc(simple=True) or []
            if not toc:
                return Result.failure("PDF 没有书签，无法按书签拆分。")
            marks = []
            for entry in toc:
                if len(entry) < 3:
                    continue
                entry_level, title, page_no = entry[0], entry[1], entry[2]
                if int(entry_level) != split_level:
                    continue
                page = int(page_no)
                if page < 1 or page > total:
                    continue
                marks.append((str(title), page - 1))
            if not marks:
                return Result.failure(
                    f"没有 {split_level} 级书签，无法按该层级拆分。"
                )
            if len(marks) > 300:
                return Result.failure("书签分节过多（上限 300 节）。")

            sections: list[tuple[str, int, int]] = []
            for index, (title, start) in enumerate(marks):
                end = marks[index + 1][1] - 1 if index + 1 < len(marks) else total - 1
                if end < start:
                    end = total - 1
                sections.append((title, start, end))

            output.mkdir(parents=True, exist_ok=True)
            digits = max(2, len(str(len(sections))))
            total_parts = len(sections) + (1 if marks[0][1] > 0 else 0)
            done = 0

            def write_part(name: str, start: int, end: int) -> None:
                nonlocal done
                part = fitz.open()
                try:
                    part.insert_pdf(doc, from_page=start, to_page=end)
                    part.save(str(output / name))
                finally:
                    part.close()
                done += 1
                job.progress = done / total_parts

            if marks[0][1] > 0:
                write_part("00-前言.pdf", 0, marks[0][1] - 1)
            for index, (title, start, end) in enumerate(sections, start=1):
                safe = self._safe_section_name(title, f"section-{index}")
                write_part(f"{index:0{digits}d}-{safe}.pdf", start, end)
        finally:
            doc.close()
        return Result.success(output)

    def _flatten_pdf(self, job: Job, src: Path, output: Path, scope) -> Result:
        """把批注/表单外观烧进页面内容，之后不可再编辑。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 压平需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        mode = str(scope or "all").strip().lower()
        if mode not in ("all", "annots", "forms"):
            return Result.failure("压平范围只支持 all / annots / forms。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再压平。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有可处理的页面。")
            has_annots = any(page.first_annot is not None for page in doc)
            has_forms = bool(doc.is_form_pdf)
            if mode == "annots" and not has_annots:
                return Result.failure("PDF 中没有批注可压平。")
            if mode == "forms" and not has_forms:
                return Result.failure("PDF 中没有表单字段可压平。")
            if mode == "all" and not has_annots and not has_forms:
                return Result.failure("PDF 中没有批注或表单可压平。")
            job.progress = 0.3
            doc.bake(annots=mode in ("all", "annots"),
                     widgets=mode in ("all", "forms"))
            job.progress = 0.9
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    # ------------------------------------------------------------ OCR
    def _ocr_params(self, preset: dict):
        """解析 OCR 参数，返回 (dpi, lang, min_chars, pages, 错误)。"""
        def _num(key: str, label: str, default: int, low: int, high: int):
            raw = preset.get(key)
            if raw in (None, ""):
                return default, None
            try:
                value = int(str(raw).strip())
            except ValueError:
                return None, f"{label}必须是整数，当前：{raw}"
            if value < low or value > high:
                return None, f"{label}需在 {low}-{high} 之间。"
            return value, None

        dpi, err = _num("ocr_dpi", "识别 DPI", 200, 100, 400)
        if err:
            return None, None, None, None, err
        min_chars, err = _num("ocr_min_chars", "跳过阈值", 30, 0, 10000)
        if err:
            return None, None, None, None, err
        lang = str(preset.get("ocr_lang") or "auto").strip().lower()
        if lang not in ("auto", "ch", "en", "chi_sim", "eng"):
            return None, None, None, None, (
                f"识别语言只能是 auto / ch / en，当前：{lang}"
            )
        return dpi, lang, min_chars, preset.get("ocr_pages"), None

    def _ocr_pdf(self, job: Job, src: Path, output: Path, preset: dict,
                 *, text_only: bool) -> Result:
        """给扫描页叠不可见文字层（可搜索 PDF），或直接产出 OCR 文本。

        - 已有足够文字层的页面默认跳过（min_chars 可调，0 表示全部重做）；
        - 识别按「页面渲染 → OCR → 按行写回」进行，坐标按 dpi 折算回 PDF 点；
        - 文字层用 render_mode=3（不可见）：看着还是原扫描件，但能选、能搜。
        """
        try:
            import pymupdf as fitz
        except ImportError:
            try:
                import fitz  # type: ignore
            except ImportError:
                return Result.failure(
                    "PDF OCR 需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
                )
        from PIL import Image

        from . import ocr

        dpi, lang, min_chars, spec, err = self._ocr_params(preset)
        if err:
            return Result.failure(err)
        if ocr.available() is None:
            return Result.failure(ocr.hint())

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再做 OCR。")
            total = doc.page_count
            if not total:
                return Result.failure("PDF 没有可识别的页面。")
            if spec in (None, ""):
                indexes = list(range(total))
            else:
                parsed, page_err = self._parse_pages(spec, total)
                if page_err:
                    return Result.failure(page_err)
                # _parse_pages 给的是 1 基页码，doc[page] 要 0 基
                indexes = [i - 1 for i in parsed if 1 <= i <= total]
                if not indexes:
                    return Result.failure("指定的页码超出文档范围。")

            updated = empty = reused = 0
            chunks: list[str] = []
            for step, index in enumerate(indexes):
                page = doc[index]
                existing = (page.get_text() or "").strip()
                if min_chars > 0 and existing and len(existing) >= min_chars:
                    reused += 1
                    if text_only:
                        chunks.append(existing)
                    job.progress = 0.1 + 0.85 * (step + 1) / len(indexes)
                    continue

                pix = page.get_pixmap(dpi=dpi, annots=True)
                mode = "RGB" if pix.n >= 3 else "L"
                image = Image.frombytes(mode, (pix.width, pix.height),
                                        pix.samples)
                lines, kind, ocr_err = ocr.recognize(image, lang)
                if ocr_err:
                    return Result.failure(f"识别失败：{ocr_err}")
                if not lines:
                    empty += 1
                    job.progress = 0.1 + 0.85 * (step + 1) / len(indexes)
                    continue

                if text_only:
                    chunks.append("\n".join(ln.text for ln in lines))
                else:
                    scale = 72.0 / dpi
                    for ln in lines:
                        size = max(4.0, min(ln.height * scale * 0.85, 200.0))
                        x = ln.x0 * scale
                        y = ln.y1 * scale - size * 0.18
                        fontname = "china-s" if self._has_cjk(ln.text) \
                            else "helv"
                        try:
                            page.insert_text(
                                (x, y), ln.text, fontname=fontname,
                                fontsize=size, render_mode=3, overlay=True,
                            )
                        except Exception:
                            continue      # 单行写不进不影响整页
                updated += 1
                job.progress = 0.1 + 0.85 * (step + 1) / len(indexes)

            if text_only:
                text = "\n\n".join(c.strip() for c in chunks if c.strip())
                if not text.strip():
                    return Result.failure(
                        "OCR 没有识别到文字（扫描过于模糊？可把识别 DPI 调到 300 "
                        "再试）。"
                    )
                try:
                    Path(output).write_text(text + "\n", encoding="utf-8")
                except OSError as exc:
                    return Result.failure(f"写入文本失败：{exc}")
                job.progress = 1.0
                return Result.success(output)

            if updated == 0:
                if reused:
                    return Result.failure(
                        f"这份 PDF 已含文字层（{reused} 页达标，阈值 {min_chars} "
                        "字符），无需 OCR；想强制重做可把「跳过阈值」设为 0，"
                        "或直接用「PDF 提取文本」。"
                    )
                return Result.failure(
                    "OCR 没有识别到文字（扫描过于模糊？可把识别 DPI 调到 300 再试）。"
                )
            try:
                doc.save(str(output), garbage=4, deflate=True)
            except Exception as exc:
                return Result.failure(f"写出可搜索 PDF 失败：{exc}")
            job.progress = 1.0
            return Result.success(output)
        finally:
            doc.close()

    def _shrink_pdf_target(self, job: Job, src: Path, output: Path,
                           target_kb) -> Result:
        """按目标体积压 PDF：多档 DPI × 质量逐级试，取第一个达标的。

        每一档都写到临时文件，达标才替换到正式产物；全部试完仍不达标时，
        如实报出实测最小体积，而不是留一个「看起来成功」的文件。
        """
        try:
            target = int(str(target_kb).strip())
        except ValueError:
            return Result.failure(f"目标体积必须是整数（KB），当前：{target_kb}")
        if target < 10 or target > 512000:
            return Result.failure("PDF 目标体积需在 10-512000 KB 之间。")

        limit = target * 1024
        try:
            current = src.stat().st_size
        except OSError as exc:
            return Result.failure(f"读取源文件大小失败：{exc}")
        if current <= limit:
            # 本来就在目标以内：原样复制，别为了「压过」反而把字压糊
            try:
                import shutil

                shutil.copyfile(src, output)
            except OSError as exc:
                return Result.failure(f"复制原文件失败：{exc}")
            job.progress = 1.0
            return Result.success(output)

        tmp = output.with_name(output.stem + ".trying.pdf")
        best_kb: float | None = None
        best_plan = ""
        try:
            plans = [(d, q) for d in (300, 250, 200, 150, 120, 96, 72)
                     for q in (75, 60, 45, 30)]
            for dpi, quality in plans:
                step = self._shrink_pdf(job, src, tmp, dpi, quality)
                if not step.ok:
                    # 高档位常见「图片分辨率都不高于 N DPI」——这是正常的：
                    # 本档没图可降不等于更低 DPI 也压不动，继续往下试。
                    continue
                size = tmp.stat().st_size if tmp.exists() else 0
                if not size:
                    continue
                size_kb = size / 1024
                if best_kb is None or size_kb < best_kb:
                    best_kb = size_kb
                    best_plan = f"{dpi} DPI / 质量 {quality}"
                if size <= limit:
                    tmp.replace(output)
                    job.progress = 1.0
                    return Result.success(output)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

        if best_kb is None:
            return Result.failure(
                "这份 PDF 没有可降采样的图片（矢量或纯文本稿），压体积无从下手；"
                "可改用「PDF 压缩」做结构化瘦身，或先删空白页。"
            )
        return Result.failure(
            f"压到 {target} KB 做不到：最小只能到 {best_kb:.0f} KB"
            f"（{best_plan}）。可先删空白页/拆卷，或把目标体积调大。"
        )

    def _pdfa_archive(self, job: Job, src: Path, output: Path,
                      part) -> Result:
        """PDF/A 归档：Ghostscript 真转，转完做自检。

        自检不过时不谎报成功：产物仍然登记在 job 上（用户能直接取用），
        但任务判失败并说明缺哪一项——「以为归档合规」比「明确不合格」危险。
        """
        from . import pdfa as pdfa_engine

        version = str(part or "2").strip()
        if version not in ("1", "2", "3"):
            return Result.failure(
                f"PDF/A 分部只支持 1 / 2 / 3，当前：{version}",
                code="pdfa.part_unsupported", params={"value": version})

        job.progress = 0.2
        ok, detail = pdfa_engine.convert(src, output, part=version)
        if not ok:
            if detail == "missing":
                return Result.failure(
                    "PDF/A 归档需要 Ghostscript：装上它，或用 GS_PATH 指向可执行文件，"
                    "或把便携版放到 tools/ghostscript/。",
                    code="engine.ghostscript_missing",
                    params={"cmd": pdfa_engine.platform_hint()})
            kind, _, rest = detail.partition(":")
            if kind == "timeout":
                return Result.failure(
                    f"Ghostscript 归档超时（超过 {rest} 秒），"
                    "请检查文档页数或图片是否过大。",
                    code="pdfa.timeout", params={"seconds": rest})
            if kind == "spawn":
                return Result.failure(
                    f"无法启动 Ghostscript：{rest}",
                    code="io.engine_start_failed",
                    params={"engine": "Ghostscript", "error": rest})
            return Result.failure(
                f"Ghostscript 归档失败：{rest}",
                code="pdfa.failed", params={"detail": rest})

        job.progress = 0.8
        try:
            report = pdfa_engine.inspect(output)
        except Exception as exc:            # 自检自己崩了也不能说产物合格
            return Result(
                output=output, ok=False,
                error=f"PDF 已生成，但自检读不了它：{exc}",
                error_code="pdfa.inspect_failed",
                error_params={"detail": str(exc)},
            )

        failed = [check["key"] for check in report["checks"] if not check["ok"]]
        if failed:
            items = "、".join(failed)
            return Result(
                output=output, ok=False,
                error=f"已生成 PDF，但自检未通过：{items}。文件在输出目录，可直接取用。",
                error_code="pdfa.selfcheck_failed",
                error_params={"items": items},
            )
        return Result.success(output)

    def _shrink_pdf(self, job: Job, src: Path, output: Path,
                    dpi, quality) -> Result:
        """按目标 DPI 降采样内嵌图片，体积换清晰度（有损）。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 瘦身需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            target_dpi = int(str(dpi if dpi not in (None, "") else "150"))
        except ValueError:
            return Result.failure(f"目标 DPI 必须是整数，当前：{dpi}")
        if target_dpi < 72 or target_dpi > 600:
            return Result.failure("目标 DPI 需在 72-600 之间。")
        try:
            jpeg_quality = int(str(quality if quality not in (None, "") else "75"))
        except ValueError:
            return Result.failure(f"图片质量必须是整数，当前：{quality}")
        if jpeg_quality < 1 or jpeg_quality > 100:
            return Result.failure("图片质量需在 1-100 之间。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再瘦身。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有可处理的页面。")
            # 同一个图片对象可能被多页复用：按“最大的显示尺寸”换算有效 DPI，
            # 这样替换后在最显眼的那一处也仍有目标清晰度。
            best: dict[int, float] = {}
            for page in doc:
                for item in page.get_image_info(xrefs=True):
                    xref = int(item.get("xref") or 0)
                    pix_w = int(item.get("width") or 0)
                    bbox = item.get("bbox") or ()
                    if xref <= 0 or pix_w <= 0 or len(bbox) != 4:
                        continue
                    display_pt = abs(float(bbox[2]) - float(bbox[0]))
                    if display_pt <= 1:
                        continue
                    dpi_now = pix_w / (display_pt / 72)
                    if xref not in best or dpi_now < best[xref]:
                        best[xref] = dpi_now
            if not best:
                return Result.failure("PDF 中没有可降采样的图片。")
            candidates = {x: d for x, d in best.items() if d > target_dpi + 1}
            if not candidates:
                return Result.failure(
                    f"图片分辨率都不高于 {target_dpi} DPI，无需瘦身。"
                )

            try:
                import io

                from PIL import Image
            except ImportError:
                return Result.failure(
                    "PDF 瘦身需要 Pillow，请先运行 安装依赖.bat / install.sh。"
                )

            job.progress = 0.15
            replaced = 0
            for index, (xref, dpi_now) in enumerate(candidates.items(), start=1):
                info = doc.extract_image(xref)
                raw = info.get("image") or b""
                if not raw:
                    continue
                scale = target_dpi / dpi_now
                try:
                    image = Image.open(io.BytesIO(raw))
                    image.load()
                    new_w = max(1, round(image.width * scale))
                    new_h = max(1, round(image.height * scale))
                    if new_w >= image.width:
                        continue
                    page_for_xref = next(
                        (p for p in doc
                         if any(int(i.get("xref") or 0) == xref
                                for i in p.get_image_info(xrefs=True))),
                        None,
                    )
                    if page_for_xref is None:
                        continue
                    smask = int(info.get("smask") or 0)
                    has_alpha = image.mode in ("RGBA", "LA") or smask > 0
                    if image.mode == "1" or has_alpha:
                        mode = "L" if image.mode in ("L", "1", "LA") else "RGB"
                        resized = image.convert(mode).resize(
                            (new_w, new_h), Image.LANCZOS)
                        buf = io.BytesIO()
                        resized.save(buf, format="PNG", optimize=True)
                        page_for_xref.replace_image(xref, stream=buf.getvalue())
                        if smask > 0:
                            mask_info = doc.extract_image(smask)
                            mask = Image.open(
                                io.BytesIO(mask_info.get("image") or b""))
                            mask = mask.convert("L").resize(
                                (new_w, new_h), Image.LANCZOS)
                            mbuf = io.BytesIO()
                            mask.save(mbuf, format="PNG", optimize=True)
                            page_for_xref.replace_image(
                                smask, stream=mbuf.getvalue())
                    else:
                        resized = image.convert("RGB").resize(
                            (new_w, new_h), Image.LANCZOS)
                        buf = io.BytesIO()
                        resized.save(buf, format="JPEG", quality=jpeg_quality,
                                     optimize=True)
                        page_for_xref.replace_image(xref, stream=buf.getvalue())
                    replaced += 1
                except Exception:
                    continue          # 单张图失败不影响整份文件
                job.progress = 0.15 + 0.7 * index / len(candidates)
            if not replaced:
                return Result.failure("没有图片被成功降采样，未生成新文件。")
            job.progress = 0.9
            doc.save(str(output), garbage=4, deflate=True, clean=True)
        finally:
            doc.close()
        return Result.success(output)

    def _split_parts(self, job: Job, src: Path, output: Path,
                     parts, every) -> Result:
        """按“每份页数”或“总份数”把 PDF 拆成多份，文件名带页码范围。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 分卷需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再分卷。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可拆分的页面。")

            raw_every = str(every if every not in (None, "") else "").strip()
            raw_parts = str(parts if parts not in (None, "") else "").strip()
            if raw_every:
                try:
                    step = int(raw_every)
                except ValueError:
                    return Result.failure(f"每份页数必须是整数，当前：{every}")
                if step < 1 or step > 500:
                    return Result.failure("每份页数需在 1-500 之间。")
            else:
                try:
                    count = int(raw_parts or "2")
                except ValueError:
                    return Result.failure(f"分卷份数必须是整数，当前：{parts}")
                if count < 2 or count > 100:
                    return Result.failure("分卷份数需在 2-100 之间。")
                count = min(count, total)
                step = -(-total // count)      # 向上取整，保证份数不超
                if step < 1:
                    step = 1

            ranges = [(start, min(start + step, total))
                      for start in range(0, total, step)]
            output.mkdir(parents=True, exist_ok=True)
            digits = max(2, len(str(len(ranges))))
            stem_width = len(str(total))
            for index, (start, end) in enumerate(ranges, start=1):
                part = fitz.open()
                try:
                    part.insert_pdf(doc, from_page=start, to_page=end - 1)
                    name = (f"{index:0{digits}d}-"
                            f"p{start + 1:0{stem_width}d}-{end:0{stem_width}d}.pdf")
                    part.save(str(output / name))
                finally:
                    part.close()
                job.progress = index / len(ranges)
        finally:
            doc.close()
        return Result.success(output)

    @staticmethod
    def _paper_size(paper: str) -> tuple[float, float] | None:
        return {
            "a3": (842.0, 1191.0),
            "a4": (595.0, 842.0),
            "a5": (420.0, 595.0),
            "letter": (612.0, 792.0),
        }.get(paper)

    def _resize_pdf(self, job: Job, src: Path, output: Path,
                    paper, mode) -> Result:
        """把所有页面统一到一种纸张：按比例缩放居中，或拉伸填满。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 改纸张需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        paper_name = str(paper or "a4").strip().lower()
        size = self._paper_size(paper_name)
        if size is None:
            return Result.failure("目标纸张只支持 a3 / a4 / a5 / letter。")
        fit_mode = str(mode or "fit").strip().lower()
        if fit_mode not in ("fit", "stretch"):
            return Result.failure("缩放方式只支持 fit（等比居中）或 stretch（拉伸填满）。")

        sheet_w, sheet_h = size
        doc = fitz.open(str(src))
        out_doc = fitz.open()
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再改纸张。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")
            if total > 5000:
                return Result.failure("页数过多（上限 5000 页）。")

            for index in range(total):
                new_page = out_doc.new_page(width=sheet_w, height=sheet_h)
                src_page = doc.load_page(index)
                rect = src_page.rect
                if not rect.width or not rect.height:
                    continue
                if fit_mode == "stretch":
                    target = fitz.Rect(0, 0, sheet_w, sheet_h)
                else:
                    scale = min(sheet_w / rect.width, sheet_h / rect.height)
                    draw_w = rect.width * scale
                    draw_h = rect.height * scale
                    target = fitz.Rect(
                        (sheet_w - draw_w) / 2, (sheet_h - draw_h) / 2,
                        (sheet_w + draw_w) / 2, (sheet_h + draw_h) / 2,
                    )
                new_page.show_pdf_page(target, doc, index)
                job.progress = (index + 1) / total
            out_doc.save(str(output), garbage=3, deflate=True)
        finally:
            out_doc.close()
            doc.close()
        return Result.success(output)

    def _autocrop_pdf(self, job: Job, src: Path, output: Path,
                      margin, threshold) -> Result:
        """自动裁掉扫描件四周白边：按像素找出内容包围盒，再留指定白边。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 自动裁边需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            margin_mm = float(str(margin if margin not in (None, "") else "3"))
        except ValueError:
            return Result.failure(f"白边必须是数字（毫米），当前：{margin}")
        if margin_mm < 0 or margin_mm > 30:
            return Result.failure("预留白边需在 0-30 毫米之间。")
        try:
            white_level = int(str(threshold if threshold not in (None, "") else "245"))
        except ValueError:
            return Result.failure(f"白度阈值必须是整数，当前：{threshold}")
        if white_level < 1 or white_level > 255:
            return Result.failure("白度阈值需在 1-255 之间。")

        doc = fitz.open(str(src))
        cropped = 0
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再裁边。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")
            margin = margin_mm / 25.4 * 72

            for index in range(total):
                page = doc.load_page(index)
                page_rect = page.rect
                if page_rect.width <= 1 or page_rect.height <= 1:
                    continue
                pix = page.get_pixmap(dpi=100, colorspace=fitz.csGRAY)
                width, height = pix.width, pix.height
                if width < 4 or height < 4:
                    continue
                # 交给 Pillow 的 C 实现找包围盒，比逐像素 Python 循环快一个量级
                try:
                    from PIL import Image

                    gray = Image.frombytes("L", (width, height), pix.samples)
                    mask = gray.point(lambda v: 255 if v < white_level else 0)
                    box = mask.getbbox()
                except ImportError:
                    return Result.failure(
                        "PDF 自动裁边需要 Pillow，请先运行 安装依赖.bat / install.sh。"
                    )
                if not box:
                    continue                      # 整页纯白，保持原样
                min_x, min_y, right, bottom = box
                scale_x = page_rect.width / width
                scale_y = page_rect.height / height
                content = fitz.Rect(
                    page_rect.x0 + min_x * scale_x,
                    page_rect.y0 + min_y * scale_y,
                    page_rect.x0 + right * scale_x,
                    page_rect.y0 + bottom * scale_y,
                )
                new_rect = fitz.Rect(
                    content.x0 - margin, content.y0 - margin,
                    content.x1 + margin, content.y1 + margin,
                ) & page_rect
                if (new_rect.width <= 1 or new_rect.height <= 1
                        or new_rect.width < 20 or new_rect.height < 20):
                    continue
                if (page_rect.width - new_rect.width < 2
                        and page_rect.height - new_rect.height < 2):
                    continue                      # 几乎没有白边
                if page.rotation:
                    # cropbox 用未旋转坐标：把旋转坐标系下的矩形转回去
                    points = [new_rect.tl * page.derotation_matrix,
                              new_rect.br * page.derotation_matrix]
                    xs = [p.x for p in points]
                    ys = [p.y for p in points]
                    new_rect = fitz.Rect(min(xs), min(ys), max(xs), max(ys))
                page.set_cropbox(new_rect)
                cropped += 1
                job.progress = (index + 1) / total
            if cropped == 0:
                return Result.failure("所有页面都没有可裁的白边，未生成新文件。")
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    @staticmethod
    def _repair_attachment_name(name: str) -> str:
        """附件名在 PDF 里按字节存：中文常被按 latin-1 解成乱码，这里还原一次。"""
        if not name:
            return name
        try:
            fixed = name.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return name
        return fixed or name

    def _extract_attachments(self, job: Job, src: Path, output: Path) -> Result:
        """把 PDF 里内嵌的附件全部导出到一个目录。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 附件需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再导出附件。")
            names = list(doc.embfile_names() or [])
            if not names:
                return Result.failure("PDF 中没有内嵌附件。")
            output.mkdir(parents=True, exist_ok=True)
            used: set[str] = set()
            written = 0
            for index, name in enumerate(names, start=1):
                try:
                    raw = doc.embfile_get(name)
                except Exception:
                    continue
                if not raw:
                    continue
                display = self._repair_attachment_name(str(name))
                base = Path(display.replace("\\", "/")).name
                base = self._safe_section_name(base, f"attachment-{index}")
                candidate = base
                counter = 2
                while candidate in used:
                    stem = Path(base).stem
                    suffix = Path(base).suffix
                    candidate = f"{stem}-{counter}{suffix}"
                    counter += 1
                used.add(candidate)
                (output / candidate).write_bytes(raw)
                written += 1
                job.progress = index / len(names)
            if written == 0:
                return Result.failure("附件都无法读取，未导出任何文件。")
        finally:
            doc.close()
        return Result.success(output)

    def _restore_cropbox(self, job: Job, src: Path, output: Path) -> Result:
        """把每页 CropBox 还原成 MediaBox：某些 PDF 的历史裁边会吃掉页边内容。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 还原裁边需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        restored = 0
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再还原裁边。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            for index in range(total):
                page = doc.load_page(index)
                crop = page.cropbox
                media = page.mediabox
                # CropBox 与 MediaBox 差不到 0.01pt 视为本来就没裁
                if (abs(crop.x0 - media.x0) < 0.01
                        and abs(crop.y0 - media.y0) < 0.01
                        and abs(crop.x1 - media.x1) < 0.01
                        and abs(crop.y1 - media.y1) < 0.01):
                    continue
                page.set_cropbox(media)
                restored += 1
                job.progress = (index + 1) / total

            if restored == 0:
                return Result.failure("所有页面都没有裁剪区域，无需还原。")
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    # PDF 页码标签样式：PyMuPDF 用 PDF 规范的样式字符
    _LABEL_STYLES = {
        "decimal": "D",
        "roman": "r",
        "roman-upper": "R",
        "letter": "a",
        "letter-upper": "A",
    }

    def _set_page_labels(self, job: Job, src: Path, output: Path,
                         starts_at, start, style, prefix, front) -> Result:
        """写 PDF 页码标签：正文十进制，前置页可自动用罗马数字。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 页码标签需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            first_page = int(str(starts_at if starts_at not in (None, "") else "1"))
        except ValueError:
            return Result.failure(f"编号起始页必须是整数，当前：{starts_at}")
        try:
            first_number = int(str(start if start not in (None, "") else "1"))
        except ValueError:
            return Result.failure(f"起始页码必须是整数，当前：{start}")
        if first_number < 1 or first_number > 99999:
            return Result.failure("起始页码需在 1-99999 之间。")

        style_key = str(style or "decimal").strip().lower()
        if style_key not in self._LABEL_STYLES:
            return Result.failure(
                "页码样式只支持 decimal / roman / roman-upper / letter / letter-upper。"
            )
        label_prefix = str(prefix or "")
        if len(label_prefix) > 32:
            return Result.failure("页码前缀最长 32 个字符。")
        front_key = str(front or "roman").strip().lower()
        if front_key not in ("roman", "none"):
            return Result.failure("前置页编号只支持 roman（小写罗马数字）或 none。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再写页码标签。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")
            if first_page < 1 or first_page > total:
                return Result.failure(
                    f"编号起始页需在 1-{total} 之间，当前：{first_page}"
                )

            rules: list[dict] = []
            if first_page > 1 and front_key == "roman":
                rules.append({"startpage": 0, "prefix": "",
                              "style": "r", "firstpagenum": 1})
            rules.append({
                "startpage": first_page - 1,
                "prefix": label_prefix,
                "style": self._LABEL_STYLES[style_key],
                "firstpagenum": first_number,
            })
            if list(doc.get_page_labels() or []) == rules:
                return Result.failure("页码标签已经是这个规则，无需重写。")
            doc.set_page_labels(rules)
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _link_report(self, src: Path, output: Path) -> Result:
        """导出书签、内部跳转、外部链接与命名目标为一张 CSV 清单。"""
        try:
            import csv

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 链接清单需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        rows: list[list[str]] = []
        kinds = {
            getattr(fitz, "LINK_GOTO", 1): "内部跳转",
            getattr(fitz, "LINK_URI", 2): "外部网址",
            getattr(fitz, "LINK_LAUNCH", 3): "打开文件",
            getattr(fitz, "LINK_NAMED", 4): "命名目标",
            getattr(fitz, "LINK_GOTOR", 5): "远程跳转",
        }
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再导出链接。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            def label_of(page_no: int) -> str:
                if 1 <= page_no <= total:
                    return str(doc.load_page(page_no - 1).get_label() or "")
                return ""

            for level, title, page_no in doc.get_toc(simple=True) or []:
                rows.append([
                    "书签", str(page_no), str(level), str(title),
                    str(page_no), label_of(page_no), "",
                    "", "", "", "",
                ])
            for index in range(total):
                page = doc.load_page(index)
                for order, link in enumerate(page.get_links() or [], start=1):
                    kind = kinds.get(link.get("kind"), "其他")
                    target = link.get("page")
                    target_page = ""
                    if isinstance(target, int) and target >= 0:
                        target_page = str(target + 1)
                    text = ""
                    if kind == "外部网址":
                        text = str(link.get("uri") or "")
                    elif kind == "打开文件":
                        text = str(link.get("file") or "")
                    elif kind in ("命名目标", "远程跳转"):
                        text = str(link.get("nameddest")
                                   or link.get("name") or "")
                    rect = link.get("from")
                    rows.append([
                        kind, str(index + 1), str(order), text,
                        target_page, label_of(target + 1)
                        if target_page else "", str(link.get("uri") or ""),
                        f"{rect.x0:.1f}" if rect else "",
                        f"{rect.y0:.1f}" if rect else "",
                        f"{rect.x1:.1f}" if rect else "",
                        f"{rect.y1:.1f}" if rect else "",
                    ])
            try:
                named = doc.resolve_names() or {}
            except Exception:
                named = {}
            for name, dest in sorted(named.items()):
                page_no = ""
                if isinstance(dest, (tuple, list)) and dest:
                    page_no = str(int(dest[0]) + 1)
                rows.append([
                    "命名目标", page_no, "", str(name), page_no,
                    label_of(int(page_no)) if page_no else "", "",
                    "", "", "", "",
                ])
            if not rows:
                return Result.failure("这个 PDF 没有书签、链接或命名目标。")
        finally:
            doc.close()

        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(["类型", "页", "序号", "内容", "目标页",
                             "目标页码标签", "URI", "左", "上", "右", "下"])
            writer.writerows(rows)
        return Result.success(output)

    def _shift_outline(self, job: Job, src: Path, output: Path,
                       shift, drop) -> Result:
        """整体平移书签字标页码：重排/删页后书签还能对得上。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 书签校准需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            offset = int(str(shift if shift not in (None, "") else "0"))
        except ValueError:
            return Result.failure(f"书签页码偏移量必须是整数，当前：{shift}")
        if offset == 0:
            return Result.failure("书签页码偏移量为 0，无需校准。")
        if offset < -9999 or offset > 9999:
            return Result.failure("书签页码偏移量需在 -9999 到 9999 之间。")
        drop_outside = bool(drop) and str(drop).strip().lower() not in (
            "", "0", "false", "none")

        doc = fitz.open(str(src))
        dropped = 0
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再校准书签。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")
            toc = doc.get_toc(simple=True) or []
            if not toc:
                return Result.failure("这个 PDF 没有书签，无法校准。")

            rebuilt: list[list] = []
            skip_level = 0                 # 父书签被丢弃时，子书签一起丢
            for level, title, page in toc:
                level = int(level)
                if skip_level and level > skip_level:
                    dropped += 1
                    continue
                skip_level = 0
                target = int(page) + offset
                if target < 1 or target > total:
                    if drop_outside:
                        dropped += 1
                        skip_level = level
                        continue
                    target = min(max(target, 1), total)
                rebuilt.append([level, str(title), target])
            if not rebuilt:
                return Result.failure("所有书签平移后都超出页面范围，已放弃。")
            doc.set_toc(rebuilt)
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _pdf_check(self, src: Path, output: Path, dpi) -> Result:
        """交付前体检：混排纸张、未嵌入字体、低清图片、无文字层与空白页。"""
        try:
            import json

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 体检需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            min_dpi = int(str(dpi if dpi not in (None, "") else "96"))
        except ValueError:
            return Result.failure(f"图片 DPI 阈值必须是整数，当前：{dpi}")
        if min_dpi < 30 or min_dpi > 600:
            return Result.failure("图片 DPI 阈值需在 30-600 之间。")

        doc = fitz.open(str(src))
        issues: list[dict] = []
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再体检。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            sizes: dict[str, int] = {}
            rotations = 0
            fonts: dict[str, int] = {}
            not_embedded: dict[str, list[int]] = {}
            image_xrefs: set[int] = set()
            low_dpi: list[str] = []
            low_dpi_count = 0
            no_text_pages: list[int] = []
            blank_pages: list[int] = []
            image_pages: dict[int, int] = {}

            for index in range(total):
                page = doc.load_page(index)
                key = f"{round(page.rect.width)}×{round(page.rect.height)} pt"
                sizes[key] = sizes.get(key, 0) + 1
                if page.rotation:
                    rotations += 1

                page_fonts = page.get_fonts(full=True) or []
                for font in page_fonts:
                    basefont = str(font[3])
                    fonts[basefont] = fonts.get(basefont, 0) + 1
                    ext = str(font[1]).lower()
                    # PDF 标准 14 字体不嵌入也能正确显示，不算问题
                    if ext in ("n/a", "") and not basefont.lower().startswith(
                            ("helvetica", "helv", "times", "tiro", "courier",
                             "cour", "symbol", "syma", "zapfdingbats", "zadb")):
                        if basefont not in not_embedded:
                            not_embedded[basefont] = []
                        if len(not_embedded[basefont]) < 5:
                            not_embedded[basefont].append(index + 1)

                infos = page.get_image_info(xrefs=True) or []
                for info in infos:
                    xref = info.get("xref")
                    if xref is not None:
                        image_xrefs.add(int(xref))
                    box = info.get("bbox") or ()
                    if len(box) != 4:
                        continue
                    display_w = float(box[2]) - float(box[0])
                    if display_w <= 1:
                        continue
                    effective = float(info.get("width") or 0) / (display_w / 72)
                    if effective < min_dpi:
                        low_dpi_count += 1
                        if len(low_dpi) < 5:
                            low_dpi.append(
                                f"第 {index + 1} 页 {int(effective)} DPI"
                            )
                if infos:
                    image_pages[index + 1] = len(infos)

                text = page.get_text("text").strip()
                if not text:
                    no_text_pages.append(index + 1)
                    if not infos:
                        blank_pages.append(index + 1)

            if len(sizes) > 1:
                issues.append({
                    "code": "page_size_mixed",
                    "level": "warn",
                    "message": "页面尺寸不一致，打印或拼版前需统一",
                    "count": len(sizes),
                    "samples": [f"{name}：{count} 页"
                                for name, count in sorted(
                                    sizes.items(), key=lambda kv: -kv[1])][:5],
                })
            if not_embedded:
                issues.append({
                    "code": "font_not_embedded",
                    "level": "warn",
                    "message": "有字体没有嵌入，换设备打开可能变形",
                    "count": len(not_embedded),
                    "samples": [f"{name}（首次见于第 "
                                f"{min(pages)} 页）" if pages else name
                                for name, pages in list(not_embedded.items())[:5]],
                })
            if low_dpi_count:
                issues.append({
                    "code": "image_low_dpi",
                    "level": "warn",
                    "message": f"图片有效分辨率低于 {min_dpi} DPI，印刷会发虚",
                    "count": low_dpi_count,
                    "samples": low_dpi,
                })
            if no_text_pages and not blank_pages:
                issues.append({
                    "code": "no_text_layer",
                    "level": "info",
                    "message": "有页面没有文字层（可能是扫描页），需要 OCR 才能检索",
                    "count": len(no_text_pages),
                    "samples": [f"第 {page} 页" for page in no_text_pages[:5]],
                })
            if blank_pages:
                issues.append({
                    "code": "blank_page",
                    "level": "warn",
                    "message": "疑似空白页，打印前建议删除",
                    "count": len(blank_pages),
                    "samples": [f"第 {page} 页" for page in blank_pages[:5]],
                })
            if rotations:
                issues.append({
                    "code": "rotated_pages",
                    "level": "info",
                    "message": "有页面带旋转角，下游工具需按显示方向处理",
                    "count": rotations,
                    "samples": [],
                })

            report = {
                "file": src.name,
                "pages": total,
                "summary": {
                    "page_sizes": sizes,
                    "rotated_pages": rotations,
                    "fonts": len(fonts),
                    "images": len(image_xrefs),
                    "pages_with_images": len(image_pages),
                    "bookmarks": len(doc.get_toc(simple=True) or []),
                    "attachments": len(doc.embfile_names() or []),
                    "has_form": bool(doc.is_form_pdf),
                },
                "issues": issues,
                "ok": not any(item["level"] == "warn" for item in issues),
            }
        finally:
            doc.close()

        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
        return Result.success(output)

    _REDACT_FILLS = {"black": (0, 0, 0), "white": (1, 1, 1),
                     "gray": (0.5, 0.5, 0.5)}

    def _redact_pdf(self, job: Job, src: Path, output: Path,
                    text, pages, fill) -> Result:
        """按关键词涂黑：真正删除命中区域的文字，而不是盖一层色块。"""
        try:
            import re

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 涂黑需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        keywords: list[str] = []
        for token in re.split(r"[,，、;；\n]+", str(text or "")):
            token = token.strip()
            if token and token not in keywords:
                keywords.append(token)
        if not keywords:
            return Result.failure("请填写要涂黑的关键词，多个用逗号分隔。")
        if len(keywords) > 50:
            return Result.failure("一次最多处理 50 个关键词。")
        if any(len(word) > 200 for word in keywords):
            return Result.failure("单个关键词最长 200 个字符。")

        fill_name = str(fill or "black").strip().lower()
        if fill_name not in self._REDACT_FILLS:
            return Result.failure("涂黑底色只支持 black / white / gray。")
        color = self._REDACT_FILLS[fill_name]

        doc = fitz.open(str(src))
        hits = 0
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再涂黑。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            if str(pages or "").strip():
                target_pages, error = self._parse_pages(pages, total)
                if error:
                    return Result.failure(error)
            else:
                target_pages = list(range(1, total + 1))

            for order, page_no in enumerate(target_pages, start=1):
                page = doc.load_page(page_no - 1)
                page_hits = 0
                for word in keywords:
                    for rect in page.search_for(word) or []:
                        page.add_redact_annot(rect, fill=color)
                        page_hits += 1
                if page_hits:
                    page.apply_redactions(images=0, graphics=0, text=0)
                    hits += page_hits
                job.progress = order / len(target_pages)

            if hits == 0:
                return Result.failure(
                    "在这些页面里没有找到任何关键词，未生成文件。"
                )
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _export_form_values(self, src: Path, output: Path) -> Result:
        """把 AcroForm 字段的当前值导出成 CSV，方便批量核对或回填。"""
        try:
            import csv

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "导出表单值需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        rows: list[list[str]] = []
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再导出表单值。")
            if not doc.is_form_pdf:
                return Result.failure("这个 PDF 没有 AcroForm 表单字段。")

            for page in doc:
                for widget in page.widgets() or []:
                    try:
                        choices = " | ".join(
                            str(item) for item in (widget.choice_values or []))
                    except Exception:
                        choices = ""
                    flags = int(getattr(widget, "field_flags", 0) or 0)
                    rows.append([
                        str(page.number + 1),
                        str(widget.field_name or ""),
                        str(widget.field_type_string or ""),
                        "" if widget.field_value is None
                        else str(widget.field_value),
                        choices,
                        "是" if flags & 2 else "",
                        "是" if flags & 1 else "",
                    ])
            if not rows:
                return Result.failure("这个 PDF 没有可填写的表单字段。")
        finally:
            doc.close()

        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(["页", "字段名", "类型", "当前值", "备选值",
                             "必填", "只读"])
            writer.writerows(rows)
        return Result.success(output)

    def _remove_blank_pages(self, job: Job, src: Path, output: Path,
                            threshold) -> Result:
        """删掉近似纯白的页面：按 72 DPI 灰度渲染取最暗像素判断。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 去空白页需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            white_level = int(str(threshold if threshold not in (None, "")
                                 else "250"))
        except ValueError:
            return Result.failure(f"白度阈值必须是整数，当前：{threshold}")
        if white_level < 1 or white_level > 255:
            return Result.failure("白度阈值需在 1-255 之间。")

        doc = fitz.open(str(src))
        blank: list[int] = []
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再删空白页。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")
            if total > 5000:
                return Result.failure("页数过多（上限 5000 页）。")

            for index in range(total):
                page = doc.load_page(index)
                rect = page.rect
                if rect.width <= 1 or rect.height <= 1:
                    continue
                pix = page.get_pixmap(dpi=72, colorspace=fitz.csGRAY)
                if not pix.samples:
                    continue
                # 最暗像素仍不低于阈值，说明整页接近纯白
                if min(pix.samples) >= white_level:
                    blank.append(index)
                job.progress = (index + 1) / total * 0.8

            if not blank:
                return Result.failure(
                    f"没有发现接近纯白的页面（阈值 {white_level}），未生成文件。"
                )
            keep = [index for index in range(total) if index not in set(blank)]
            if not keep:
                return Result.failure("所有页面都是空白页，已放弃。")
            doc.select(keep)
            doc.save(str(output), garbage=3, deflate=True)
            job.progress = 1.0
        finally:
            doc.close()
        return Result.success(output)

    def _strip_metadata(self, src: Path, output: Path) -> Result:
        """清掉文档信息字典与 XMP 元数据，交付时不留作者/软件痕迹。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "清除元数据需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再清除元数据。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有可处理的页面。")

            before = {key: value for key, value in (doc.metadata or {}).items()
                      if value and key not in ("format", "encryption")}
            try:
                xmp_before = bool(doc.get_xml_metadata())
            except Exception:
                xmp_before = False
            if not before and not xmp_before:
                return Result.failure("这个 PDF 没有可清除的元数据。")

            doc.set_metadata({})
            try:
                doc.del_xml_metadata()
            except Exception:
                pass
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _generate_outline(self, job: Job, src: Path, output: Path,
                          ratio, max_level, overwrite) -> Result:
        """按字号识别标题并写入书签：正文最大字数对应的字号作为基准。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "自动生成书签需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            ratio_value = float(str(ratio if ratio not in (None, "") else "1.2"))
        except ValueError:
            return Result.failure(f"标题倍率必须是数字，当前：{ratio}")
        if ratio_value < 1.05 or ratio_value > 3.0:
            return Result.failure("标题倍率需在 1.05-3.0 之间（越大识别出的标题越少）。")

        try:
            level_value = int(str(max_level if max_level not in (None, "")
                                  else "3"))
        except ValueError:
            return Result.failure(f"书签层级必须是整数，当前：{max_level}")
        if level_value < 1 or level_value > 4:
            return Result.failure("书签层级需在 1-4 之间。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再生成书签。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可分析的页面。")
            if total > 3000:
                return Result.failure("页数过多（上限 3000 页），请先拆分。")
            if doc.get_toc() and overwrite not in (True, "1", "true", "on"):
                return Result.failure(
                    "这个 PDF 已有书签，自动生成会整体覆盖；"
                    "确认覆盖请加 --outline-overwrite。"
                )

            lines: list[tuple[int, float, str]] = []
            for page in doc:
                data = page.get_text("dict")
                for block in data.get("blocks", []):
                    if block.get("type") != 0:
                        continue
                    for line in block.get("lines", []):
                        spans = [span for span in line.get("spans", [])
                                 if str(span.get("text", "")).strip()]
                        if not spans:
                            continue
                        text = "".join(str(span.get("text", ""))
                                       for span in spans).strip()
                        if not text:
                            continue
                        size = max(float(span.get("size", 0) or 0)
                                   for span in spans)
                        lines.append((page.number + 1, size, text))
                job.progress = (page.number + 1) / total * 0.6

            if not lines:
                return Result.failure("这个 PDF 没有文字层，无法识别标题。")

            # 正文基准字号 = 覆盖字符数最多的字号
            weights: dict[float, int] = {}
            for _, size, text in lines:
                key = round(size * 2) / 2
                weights[key] = weights.get(key, 0) + len(text)
            body = max(weights.items(), key=lambda item: item[1])[0]
            threshold = body * ratio_value

            candidates = [
                (page_no, size, text) for page_no, size, text in lines
                if size >= threshold and len(text) <= 120
            ]
            if not candidates:
                return Result.failure(
                    f"没有识别出标题：正文字号约 {body:g}pt，"
                    f"阈值 {threshold:.1f}pt。可调低 --outline-ratio。"
                )

            # 页眉页脚会在多数页面重复出现，按出现次数剔除
            counts: dict[str, int] = {}
            for _, _, text in candidates:
                key = " ".join(text.split())
                counts[key] = counts.get(key, 0) + 1
            repeated = {key for key, count in counts.items()
                        if count >= 3 and count >= total * 0.5}
            if repeated:
                candidates = [item for item in candidates
                              if " ".join(item[2].split()) not in repeated]
            if not candidates:
                return Result.failure("识别到的文字都是重复的页眉页脚，没有可用标题。")

            sizes = sorted({round(size, 1) for _, size, _ in candidates},
                           reverse=True)
            rank = {size: index for index, size in enumerate(sizes)}
            toc: list[list] = []
            previous = 1
            for page_no, size, text in candidates:
                level = min(rank[round(size, 1)] + 1, level_value)
                # 首条必须是 1 级，且层级只能逐级加一，否则 set_toc 会拒绝
                level = min(level, previous + 1)
                if not toc:
                    level = 1
                toc.append([level, " ".join(text.split()), page_no])
                previous = level

            if len(toc) > 2000:
                return Result.failure("识别到的标题超过 2000 条，请调高 --outline-ratio。")
            doc.set_toc(toc)
            job.progress = 0.95
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _tile_watermark(self, job: Job, src: Path, output: Path, text,
                        angle, size, gap, opacity) -> Result:
        """斜向平铺文字水印：整页铺满，章节页/合同页更难被裁掉。"""
        try:
            import math

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "平铺水印需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        label = str(text or "").strip()
        if not label:
            return Result.failure("请填写平铺水印文字，例如「内部资料」。")
        if len(label) > 100:
            return Result.failure("平铺水印文字过长，请控制在 100 字以内。")

        def number(raw, default, low, high, name):
            try:
                value = float(str(raw if raw not in (None, "") else default))
            except ValueError:
                return None, f"{name}必须是数字，当前：{raw}"
            if value < low or value > high:
                return None, f"{name}需在 {low:g}-{high:g} 之间。"
            return value, None

        angle_value, error = number(angle, "30", -90, 90, "倾斜角度")
        if error:
            return Result.failure(error)
        size_value, error = number(size, "28", 8, 72, "字号")
        if error:
            return Result.failure(error)
        gap_value, error = number(gap, "90", 20, 300, "间距")
        if error:
            return Result.failure(error)
        opacity_value, error = number(opacity, "12", 1, 60, "不透明度")
        if error:
            return Result.failure(error)
        fill_opacity = opacity_value / 100

        radians = math.radians(angle_value)
        cosine, sine = math.cos(radians), math.sin(radians)

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再加平铺水印。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可加水印的页面。")

            for page_no in range(total):
                page = doc.load_page(page_no)
                rect = page.rect
                width = fitz.get_text_length(
                    label, fontname="china-s", fontsize=size_value)
                step_x = width + gap_value
                step_y = max(size_value * 1.6, gap_value * 0.9)
                start_y = rect.y0 - rect.height * 0.5
                end_y = rect.y1 + rect.height * 0.5
                start_x = rect.x0 - rect.width * 0.5
                end_x = rect.x1 + rect.width * 0.5
                inserts = 0
                row = 0
                y = start_y
                while y < end_y:
                    # 隔行错位半格，避免出现整齐的竖列
                    offset = step_x / 2 if row % 2 else 0.0
                    x = start_x + offset
                    while x < end_x:
                        pivot = fitz.Point(x, y)
                        page.insert_text(
                            pivot, label, fontname="china-s",
                            fontsize=size_value, color=(0.45, 0.45, 0.45),
                            fill_opacity=fill_opacity,
                            morph=(pivot, (cosine, sine, -sine, cosine, 0, 0)),
                        )
                        inserts += 1
                        x += step_x
                    y += step_y
                    row += 1
                    if inserts > 4000:
                        break
                job.progress = (page_no + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _export_annotations(self, src: Path, output: Path, fmt) -> Result:
        """导出批注与评论：审校意见清单，CSV 给表格，JSON 给程序。"""
        try:
            import csv
            import json

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "导出批注需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        style = str(fmt or "csv").strip().lower()
        if style not in ("csv", "json"):
            return Result.failure("导出格式只支持 csv / json。")

        doc = fitz.open(str(src))
        rows: list[dict] = []
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再导出批注。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有可检查的页面。")
            for page in doc:
                for annot in page.annots() or []:
                    info = annot.info or {}
                    rect = annot.rect
                    rows.append({
                        "page": page.number + 1,
                        "type": str(annot.type[1]) if annot.type else "",
                        "author": str(info.get("title", "") or ""),
                        "content": str(info.get("content", "") or ""),
                        "modified": str(info.get("modDate", "")
                                        or info.get("creationDate", "") or ""),
                        "rect": [round(rect.x0, 1), round(rect.y0, 1),
                                 round(rect.x1, 1), round(rect.y1, 1)],
                    })
            if not rows:
                return Result.failure("这个 PDF 没有批注或评论。")
        finally:
            doc.close()

        output.parent.mkdir(parents=True, exist_ok=True)
        if style == "json":
            payload = {"count": len(rows), "annotations": rows}
            output.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            with output.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["页", "类型", "作者", "内容", "修改时间",
                                 "左", "上", "右", "下"])
                for row in rows:
                    writer.writerow([row["page"], row["type"], row["author"],
                                     row["content"], row["modified"],
                                     *row["rect"]])
        return Result.success(output)

    def _summarize_annotations(self, src: Path, output: Path) -> Result:
        """统计批注：按类型、按作者、按页面汇总，供审校进度对账。"""
        try:
            import json

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "批注统计需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        by_type: dict[str, int] = {}
        by_author: dict[str, dict] = {}
        by_page: dict[int, int] = {}
        total = 0
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再统计批注。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有可检查的页面。")
            for page in doc:
                for annot in page.annots() or []:
                    kind = str(annot.type[1]) if annot.type else "Unknown"
                    info = annot.info or {}
                    author = str(info.get("title", "") or "").strip() or "（未署名）"
                    total += 1
                    by_type[kind] = by_type.get(kind, 0) + 1
                    by_page[page.number + 1] = by_page.get(page.number + 1, 0) + 1
                    entry = by_author.setdefault(
                        author, {"author": author, "count": 0, "types": {}})
                    entry["count"] += 1
                    entry["types"][kind] = entry["types"].get(kind, 0) + 1
            if total == 0:
                return Result.failure("这个 PDF 没有批注或评论。")
        finally:
            doc.close()

        payload = {
            "total": total,
            "page_count_with_annots": len(by_page),
            "by_type": [{"type": name, "count": count}
                        for name, count in sorted(by_type.items(),
                                                  key=lambda kv: (-kv[1], kv[0]))],
            "by_author": sorted(by_author.values(),
                                key=lambda item: (-item["count"],
                                                  item["author"])),
            "by_page": [{"page": page_no, "count": count}
                        for page_no, count in sorted(by_page.items())],
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                          encoding="utf-8")
        return Result.success(output)

    def _number_outline(self, job: Job, src: Path, output: Path, sep, suffix,
                        force) -> Result:
        """给书签标题加 1 / 1.1 / 1.1.1 编号；已有编号默认跳过，避免猜错正文。"""
        try:
            import re

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "书签编号需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        separator = str(sep if sep not in (None, "") else ".")
        if not 1 <= len(separator) <= 3 or separator.isspace():
            return Result.failure("编号分隔符需为 1-3 个非空白字符，如 . 或 - 或 、")
        tail = str(suffix if suffix is not None else " ")
        if len(tail) > 3:
            return Result.failure("编号后缀最多 3 个字符（通常是一个空格）。")
        keep_existing = force not in (True, "1", "true", "on")
        numbered = re.compile(r"^\d+(?:[.\u3001\uff0e-]\d+)*[.\u3001\uff0e]?\s")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再给书签编号。")
            toc = doc.get_toc(simple=True)
            if not toc:
                return Result.failure(
                    "这个 PDF 没有书签。可先用 pdf-outline-generate 自动生成，"
                    "或用 pdf-toc 写入目录。"
                )

            counters = [0] * 7
            result: list[list] = []
            skipped = 0
            for level, title, page_no in toc:
                depth = max(1, min(6, int(level or 1)))
                counters[depth] += 1
                for deeper in range(depth + 1, 7):
                    counters[deeper] = 0
                number = separator.join(str(counters[index])
                                        for index in range(1, depth + 1))
                clean = str(title or "")
                if keep_existing and numbered.match(clean):
                    skipped += 1
                    result.append([depth, clean, page_no])
                    continue
                if not keep_existing:
                    clean = numbered.sub("", clean).strip() or clean.strip()
                result.append([depth, f"{number}{tail}{clean.strip()}", page_no])

            if skipped == len(toc):
                return Result.failure(
                    "所有书签都已带编号，无需重排；确实要重新编号请勾选强制模式。"
                )
            doc.set_toc(result)
            job.progress = 1.0
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _find_text(self, job: Job, src: Path, output: Path, words, context,
                   fmt) -> Result:
        """在全文检索关键词：导出页码与上下文，交付前自己先定位一遍。"""
        try:
            import csv
            import json
            import re

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "关键词检索需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        keywords: list[str] = []
        for token in re.split(r"[,，、;；\n]+", str(words or "")):
            token = token.strip()
            if token and token not in keywords:
                keywords.append(token)
        if not keywords:
            return Result.failure("请填写要检索的关键词，多个用逗号分隔。")
        if len(keywords) > 50:
            return Result.failure("一次最多检索 50 个关键词。")

        try:
            span = int(str(context if context not in (None, "") else "30"))
        except ValueError:
            return Result.failure(f"上下文字数必须是整数，当前：{context}")
        if span < 0 or span > 100:
            return Result.failure("上下文字数需在 0-100 之间。")

        style = str(fmt or "csv").strip().lower()
        if style not in ("csv", "json"):
            return Result.failure("导出格式只支持 csv / json。")

        doc = fitz.open(str(src))
        hits: list[dict] = []
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再检索。")
            total_pages = doc.page_count
            if total_pages == 0:
                return Result.failure("PDF 没有可检索的页面。")
            for page in doc:
                text = " ".join(page.get_text().split())
                if not text:
                    continue
                page_no = page.number + 1
                for word in keywords:
                    start = text.find(word)
                    while start >= 0:
                        left = max(0, start - span)
                        right = min(len(text), start + len(word) + span)
                        hits.append({
                            "page": page_no,
                            "keyword": word,
                            "context": text[left:right],
                        })
                        if len(hits) > 5000:
                            return Result.failure(
                                "命中超过 5000 处，请缩小关键词范围后再试。"
                            )
                        start = text.find(word, start + len(word))
                job.progress = (page.number + 1) / total_pages
            if not hits:
                return Result.failure("全文没有找到这些关键词，未生成文件。")
        finally:
            doc.close()

        output.parent.mkdir(parents=True, exist_ok=True)
        if style == "json":
            payload = {"total": len(hits), "keywords": keywords,
                       "hits": hits}
            output.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        else:
            with output.open("w", newline="", encoding="utf-8-sig") as handle:
                writer = csv.writer(handle)
                writer.writerow(["页", "关键词", "上下文"])
                for hit in hits:
                    writer.writerow([hit["page"], hit["keyword"],
                                     hit["context"]])
        return Result.success(output)

    @staticmethod
    def _pair_sources(job: Job) -> list[Path]:
        """取本次任务的全部输入；单源任务也能拿到一份。"""
        raw = getattr(job, "sources", None) or [job.primary_source]
        return [Path(item) for item in raw]

    def _compare_pdfs(self, job: Job, output: Path, threshold) -> Result:
        """逐页对比两版 PDF：文本是否变化 + 像素差异百分比，输出 JSON 报告。"""
        try:
            import json

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "版本对比需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            limit = float(str(threshold if threshold not in (None, "") else "0.5"))
        except ValueError:
            return Result.failure(f"差异阈值必须是数字，当前：{threshold}")
        if limit < 0.01 or limit > 20:
            return Result.failure("差异阈值需在 0.01-20（百分比）之间。")

        sources = self._pair_sources(job)
        if len(sources) != 2:
            return Result.failure(
                "版本对比需要正好 2 个 PDF：第一份是原版，第二份是新版。"
            )
        old_path, new_path = sources
        for path in (old_path, new_path):
            if path.suffix.lower() != ".pdf":
                return Result.failure(f"{path.name} 不是 PDF，版本对比只接受两个 PDF。")

        old_doc = fitz.open(str(old_path))
        new_doc = fitz.open(str(new_path))
        try:
            for path, doc in ((old_path, old_doc), (new_path, new_doc)):
                if doc.needs_pass:
                    return Result.failure(f"{path.name} 已加密，请先解密后再对比。")
            total_old, total_new = old_doc.page_count, new_doc.page_count
            if total_old == 0 and total_new == 0:
                return Result.failure("两个 PDF 都没有页面。")
            if max(total_old, total_new) > 2000:
                return Result.failure("页数过多（上限 2000 页），请先拆分再对比。")

            pairs: list[dict] = []
            changed: list[int] = []
            same = added = removed = 0
            for index in range(max(total_old, total_new)):
                page_no = index + 1
                has_old, has_new = index < total_old, index < total_new
                if not has_old:
                    added += 1
                    pairs.append({"page": page_no, "status": "added",
                                  "pixel_diff_percent": 100.0,
                                  "text_changed": True, "chars_a": 0,
                                  "chars_b": len(" ".join(
                                      new_doc[index].get_text().split()))})
                    changed.append(page_no)
                    continue
                if not has_new:
                    removed += 1
                    pairs.append({"page": page_no, "status": "removed",
                                  "pixel_diff_percent": 100.0,
                                  "text_changed": True,
                                  "chars_a": len(" ".join(
                                      old_doc[index].get_text().split())),
                                  "chars_b": 0})
                    changed.append(page_no)
                    continue

                text_a = " ".join(old_doc[index].get_text().split())
                text_b = " ".join(new_doc[index].get_text().split())
                pixel_diff, error = self._page_pixel_diff(
                    old_doc[index], new_doc[index], fitz)
                if error:
                    return Result.failure(error)
                text_changed = text_a != text_b
                status = "same"
                if text_changed or pixel_diff > limit:
                    status = "changed"
                    changed.append(page_no)
                if status == "same":
                    same += 1
                pairs.append({
                    "page": page_no,
                    "status": status,
                    "pixel_diff_percent": round(pixel_diff, 3),
                    "text_changed": text_changed,
                    "chars_a": len(text_a),
                    "chars_b": len(text_b),
                })
                job.progress = page_no / max(total_old, total_new) * 0.9

            payload = {
                "old": old_path.name,
                "new": new_path.name,
                "pages_old": total_old,
                "pages_new": total_new,
                "threshold_percent": limit,
                "summary": {
                    "same": same,
                    "changed": len(changed) - added - removed,
                    "added": added,
                    "removed": removed,
                    "identical": not changed,
                    "changed_pages": changed,
                },
                "pages": pairs,
            }
        finally:
            old_doc.close()
            new_doc.close()

        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                          encoding="utf-8")
        job.progress = 1.0
        return Result.success(output)

    @staticmethod
    def _page_pixel_diff(page_a, page_b, fitz) -> tuple[float, str | None]:
        """72 DPI 灰度渲染两页，返回不一致像素占比（百分比）。"""
        try:
            if abs(page_a.rect.width - page_b.rect.width) > 1 or \
                    abs(page_a.rect.height - page_b.rect.height) > 1:
                return 100.0, None
            pix_a = page_a.get_pixmap(dpi=72, colorspace=fitz.csGRAY)
            pix_b = page_b.get_pixmap(dpi=72, colorspace=fitz.csGRAY)
        except Exception as exc:
            return 0.0, f"渲染页面失败：{exc}"
        if (pix_a.width, pix_a.height) != (pix_b.width, pix_b.height):
            return 100.0, None
        data_a, data_b = pix_a.samples, pix_b.samples
        if not data_a or not data_b or len(data_a) != len(data_b):
            return 100.0, None
        # 8 级灰度容差：抗锯齿与压缩噪声不算改动
        differing = sum(1 for left, right in zip(data_a, data_b, strict=False)
                        if abs(left - right) > 8)
        return differing * 100.0 / len(data_a), None

    def _import_form_values(self, job: Job, output: Path,
                            flatten) -> Result:
        """把 pdf-forms-export 导出的 CSV 回填进同名表单字段。"""
        try:
            import csv

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "表单回填需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        sources = self._pair_sources(job)
        pdf_path = next((p for p in sources if p.suffix.lower() == ".pdf"), None)
        csv_path = next((p for p in sources
                         if p.suffix.lower() in (".csv", ".txt")), None)
        if pdf_path is None or csv_path is None:
            return Result.failure(
                "表单回填需要 2 个文件：一份 PDF 表单 + 一份导出的表单值 CSV。"
            )

        rows: list[tuple[str, str]] = []
        try:
            with csv_path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle)
                header = next(reader, None)
                if not header:
                    return Result.failure(f"{csv_path.name} 是空文件。")
                names = [str(cell).strip() for cell in header]
                if "字段名" not in names:
                    return Result.failure(
                        f"{csv_path.name} 缺少「字段名」列；请用 pdf-forms-export 导出的表格。"
                    )
                name_index = names.index("字段名")
                value_index = names.index("当前值") if "当前值" in names else None
                if value_index is None:
                    return Result.failure(
                        f"{csv_path.name} 缺少「当前值」列；请用 pdf-forms-export 导出的表格。"
                    )
                for row in reader:
                    if len(row) <= max(name_index, value_index):
                        continue
                    field = str(row[name_index]).strip()
                    if not field:
                        continue
                    rows.append((field, str(row[value_index])))
        except UnicodeDecodeError:
            try:
                with csv_path.open(encoding="gbk", newline="") as handle:
                    reader = csv.reader(handle)
                    header = next(reader, None) or []
                    names = [str(cell).strip() for cell in header]
                    if "字段名" not in names or "当前值" not in names:
                        return Result.failure(
                            f"{csv_path.name} 需要「字段名」与「当前值」两列。"
                        )
                    name_index, value_index = names.index("字段名"), names.index("当前值")
                    for row in reader:
                        if len(row) <= max(name_index, value_index):
                            continue
                        field = str(row[name_index]).strip()
                        if field:
                            rows.append((field, str(row[value_index])))
            except Exception as exc:
                return Result.failure(f"读取 {csv_path.name} 失败：{exc}")

        if not rows:
            return Result.failure(f"{csv_path.name} 里没有可回填的字段行。")

        doc = fitz.open(str(pdf_path))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再回填表单。")
            if not doc.is_form_pdf:
                return Result.failure(f"{pdf_path.name} 没有 AcroForm 表单字段。")

            widgets: dict[str, list] = {}
            for page in doc:
                for widget in page.widgets() or []:
                    name = str(widget.field_name or "").strip()
                    if name:
                        widgets.setdefault(name, []).append(widget)
            if not widgets:
                return Result.failure(f"{pdf_path.name} 没有可填写的表单字段。")

            filled = 0
            missing: list[str] = []
            for field, value in rows:
                targets = widgets.get(field)
                if not targets:
                    missing.append(field)
                    continue
                for widget in targets:
                    try:
                        widget.field_value = value
                        widget.update()
                        filled += 1
                    except Exception:
                        missing.append(field)
            if filled == 0:
                sample = "、".join(missing[:5])
                return Result.failure(
                    f"CSV 里的字段在 PDF 中都不存在（如 {sample}），未生成文件。"
                )

            if flatten in (True, "1", "true", "on"):
                doc.bake()
            job.progress = 0.9
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _report_fonts(self, job: Job, src: Path, output: Path,
                      fmt) -> Result:
        """列出 PDF 用到的字体：类型、编码、是否嵌入、是否子集、出现在哪些页。"""
        try:
            import csv

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "字体清单需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        style = str(fmt or "csv").strip().lower()
        if style not in ("csv", "json"):
            return Result.failure(f"字体清单格式只支持 csv / json，当前：{fmt}")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再列字体。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可检查的页面。")

            fonts: dict[tuple, dict] = {}
            for index in range(total):
                page = doc.load_page(index)
                try:
                    entries = page.get_fonts(full=True) or []
                except Exception:
                    continue
                for entry in entries:
                    if len(entry) < 6:
                        continue
                    xref = entry[0]
                    ext = str(entry[1] or "")
                    ftype = str(entry[2] or "")
                    basefont = str(entry[3] or "").strip()
                    refname = str(entry[4] or "").strip()
                    encoding = str(entry[5] or "").strip()
                    base = basefont or refname
                    if not base:
                        continue
                    embedded = False
                    if xref:
                        try:
                            info = doc.extract_font(xref)
                            embedded = bool(info and len(info) > 3 and info[3])
                        except Exception:
                            embedded = False
                    # 子集字体名形如 ABCDEF+Arial：六位大写字母前缀
                    subset = False
                    if "+" in base:
                        prefix = base.split("+", 1)[0]
                        subset = (len(prefix) == 6 and prefix.isalpha()
                                  and prefix.isupper())
                    key = (base, ftype, embedded, subset)
                    item = fonts.setdefault(key, {
                        "name": base,
                        "full_name": basefont or refname,
                        "type": ftype,
                        "encoding": encoding,
                        "ext": ext,
                        "embedded": embedded,
                        "subset": subset,
                        "pages": set(),
                    })
                    item["pages"].add(index + 1)
                    if not item["encoding"] and encoding:
                        item["encoding"] = encoding
                job.progress = (index + 1) / total * 0.9

            if not fonts:
                return Result.failure(
                    "这份 PDF 没有可提取的字体（可能是纯图片扫描件，先用 OCR 加文字层）。"
                )

            rows = []
            for item in fonts.values():
                pages = sorted(item["pages"])
                rows.append({
                    "name": item["name"],
                    "full_name": item["full_name"],
                    "type": item["type"],
                    "encoding": item["encoding"],
                    "embedded": item["embedded"],
                    "subset": item["subset"],
                    "page_count": len(pages),
                    "pages": pages,
                })
            rows.sort(key=lambda row: (-row["page_count"], row["name"]))

            if style == "csv":
                with output.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.writer(handle)
                    writer.writerow(["字体名", "类型", "编码", "嵌入",
                                     "子集", "页数", "出现页"])
                    for row in rows:
                        writer.writerow([
                            row["name"], row["type"], row["encoding"],
                            "是" if row["embedded"] else "否",
                            "是" if row["subset"] else "否",
                            row["page_count"],
                            " ".join(str(page) for page in row["pages"]),
                        ])
            else:
                payload = {
                    "page_count": total,
                    "font_count": len(rows),
                    "unembedded_count": sum(
                        1 for row in rows if not row["embedded"]),
                    "fonts": rows,
                }
                output.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
        finally:
            doc.close()
        job.progress = 1.0
        return Result.success(output)

    def _attach_files(self, job: Job, src: Path, output: Path,
                      spec, desc) -> Result:
        """把本地文件作为内嵌附件写进 PDF；名称可用「显示名=路径」指定。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 添加附件需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        raw = str(spec or "").strip()
        items = [part.strip() for part in re.split(r"[,;\n，；]", raw)
                 if part.strip()] if raw else []
        # 网页端把“多选的其余文件”当作附件一起传进来，与 CLI 的路径参数等价
        extra_sources = self._pair_sources(job)[1:]
        if not items and not extra_sources:
            return Result.failure(
                "请用 --attach-files 指定要嵌入的文件，多个用逗号分隔；"
                "网页里则多选几个文件，第一个当 PDF、其余当附件。"
            )
        if len(items) + len(extra_sources) > 20:
            return Result.failure("一次最多嵌入 20 个文件。")

        total_bytes = 0
        payloads: list[tuple[str, bytes]] = []
        for extra in extra_sources:
            if not extra.is_file():
                return Result.failure(f"找不到附件文件：{extra.name}")
            size = extra.stat().st_size
            if size > 50 * 1024 * 1024:
                return Result.failure(
                    f"{extra.name} 超过 50 MB，PDF 附件不适合塞这么大的文件。")
            total_bytes += size
            if total_bytes > 200 * 1024 * 1024:
                return Result.failure("附件合计超过 200 MB，请改用外部网盘链接。")
            payloads.append((extra.name, extra.read_bytes()))
        for item in items:
            display = ""
            raw_path = item
            if "=" in item:
                display, raw_path = item.split("=", 1)
                display, raw_path = display.strip(), raw_path.strip()
            path = Path(raw_path).expanduser()
            if not path.is_absolute():
                path = (src.parent / path) if not path.is_file() else path
            if not path.is_file():
                return Result.failure(f"找不到附件文件：{raw_path}")
            size = path.stat().st_size
            if size > 50 * 1024 * 1024:
                return Result.failure(
                    f"{path.name} 超过 50 MB，PDF 附件不适合塞这么大的文件。")
            total_bytes += size
            if total_bytes > 200 * 1024 * 1024:
                return Result.failure("附件合计超过 200 MB，请改用外部网盘链接。")
            name = (display or path.name).replace("\\", "/").split("/")[-1]
            payloads.append((name or f"附件-{len(payloads) + 1}", path.read_bytes()))

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再添加附件。")
            existing = {self._repair_attachment_name(str(name)).lower()
                        for name in (doc.embfile_names() or [])}
            added = 0
            for name, data in payloads:
                candidate = name
                counter = 2
                while candidate.lower() in existing:
                    stem = Path(name).stem
                    suffix = Path(name).suffix
                    candidate = f"{stem}-{counter}{suffix}"
                    counter += 1
                existing.add(candidate.lower())
                try:
                    doc.embfile_add(candidate, data,
                                    desc=str(desc).strip() or None)
                except Exception as exc:
                    return Result.failure(f"嵌入 {candidate} 失败：{exc}")
                added += 1
                job.progress = added / len(payloads) * 0.9
            if added == 0:
                return Result.failure("没有写入任何附件。")
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _bates_number(self, job: Job, src: Path, output: Path, prefix,
                      start, digits, suffix, at, size) -> Result:
        """卷宗连续编号：固定位数 + 前缀后缀，位置与字号可配。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "卷宗编号需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        where = str(at or "bottom-right").strip().lower()
        if where not in self._PAGENUM_AT:
            options = " / ".join(self._PAGENUM_AT)
            return Result.failure(f"编号位置不支持：{where}；可用：{options}。")
        ratio, align_name, at_bottom = self._PAGENUM_AT[where]

        head = str(prefix or "")
        tail = str(suffix or "")
        if len(head) > 20 or len(tail) > 20:
            return Result.failure("编号前缀/后缀请控制在 20 字以内。")

        try:
            width = int(str(digits if digits not in (None, "") else "6"))
        except ValueError:
            return Result.failure(f"编号位数必须是整数，当前：{digits}")
        if width < 3 or width > 9:
            return Result.failure("编号位数需在 3-9 之间（如 6 位 → 000123）。")

        try:
            first = int(str(start if start not in (None, "") else "1"))
        except ValueError:
            return Result.failure(f"起始编号必须是整数，当前：{start}")
        if first < 0 or first > 999999999:
            return Result.failure("起始编号需在 0-999999999 之间。")

        try:
            font_size = float(size if size not in (None, "") else 10)
        except (TypeError, ValueError):
            return Result.failure(f"编号字号必须是数字，当前：{size}")
        if font_size < 6 or font_size > 36:
            return Result.failure("编号字号需在 6-36 之间。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再编号。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可编号的页面。")

            margin = 10 / 25.4 * 72
            align_code = {"left": 0, "center": 1, "right": 2}[align_name]
            for index in range(total):
                page = doc.load_page(index)
                rect = page.rect
                text = f"{head}{first + index:0{width}d}{tail}"
                box_w = min(max(font_size * len(text) * 0.62, 40.0),
                            max(rect.width - margin * 2, 40.0))
                x0 = (rect.width - box_w) * ratio + rect.x0
                height = font_size * 1.9
                if at_bottom:
                    box = fitz.Rect(x0, rect.y1 - margin - height,
                                    x0 + box_w, rect.y1 - margin)
                else:
                    box = fitz.Rect(x0, rect.y0 + margin,
                                    x0 + box_w, rect.y0 + margin + height)
                font_name = "china-s" if self._has_cjk(text) else "helv"
                try:
                    page.insert_textbox(box, text, fontname=font_name,
                                        fontsize=font_size, align=align_code,
                                        color=(0.1, 0.1, 0.1))
                except Exception:
                    continue
                job.progress = (index + 1) / total * 0.95

            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _export_outline(self, job: Job, src: Path, output: Path,
                        fmt) -> Result:
        """把书签树导成 CSV / JSON，供人工修订后再回填。"""
        try:
            import csv

            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "书签导出需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        style = str(fmt or "csv").strip().lower()
        if style not in ("csv", "json"):
            return Result.failure(f"书签导出格式只支持 csv / json，当前：{fmt}")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再导出书签。")
            total = doc.page_count
            items = [list(item) for item in (doc.get_toc(simple=True) or [])]
        finally:
            doc.close()
        if not items:
            return Result.failure(
                "这份 PDF 没有书签，先用 pdf-outline-generate 自动生成或 pdf-toc 手工写入。"
            )

        if style == "csv":
            with output.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["层级", "标题", "页码"])
                for level, title, page in items:
                    writer.writerow([level, title, page])
        else:
            payload = {
                "page_count": total,
                "outline_count": len(items),
                "items": [
                    {"level": level, "title": title, "page": page}
                    for level, title, page in items
                ],
            }
            output.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8")
        job.progress = 1.0
        return Result.success(output)

    @staticmethod
    def _outline_rows(path: Path) -> tuple[list[list], str | None]:
        """读书签表：CSV 需含「层级/标题/页码」列，JSON 接受 items 或三元组数组。"""
        import csv

        suffix = path.suffix.lower()
        if suffix == ".json":
            try:
                data = json.loads(path.read_text(encoding="utf-8",
                                                 errors="replace"))
            except json.JSONDecodeError as exc:
                return [], f"{path.name} 不是合法 JSON：{exc.msg}"
            if isinstance(data, dict):
                data = data.get("items") or data.get("toc") or []
            if not isinstance(data, list):
                return [], f"{path.name} 里应是书签数组。"
            rows = []
            for item in data:
                if isinstance(item, dict):
                    rows.append([item.get("level"), item.get("title"),
                                 item.get("page")])
                elif isinstance(item, (list, tuple)) and len(item) >= 3:
                    rows.append([item[0], item[1], item[2]])
                else:
                    return [], f"{path.name} 里有无法识别的书签条目：{item}"
            return rows, None

        rows = []
        try:
            with path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.reader(handle)
                header = next(reader, None)
                if not header:
                    return [], f"{path.name} 是空文件。"
                names = [str(cell).strip() for cell in header]
                index = {}
                for label, aliases in (
                        ("level", ("层级", "级别", "level")),
                        ("title", ("标题", "书签名", "title")),
                        ("page", ("页码", "页", "page"))):
                    for alias in aliases:
                        if alias in names:
                            index[label] = names.index(alias)
                            break
                missing = [key for key in ("level", "title", "page")
                           if key not in index]
                if missing:
                    return [], (
                        f"{path.name} 缺少「层级」「标题」「页码」列；"
                        "可直接用 pdf-outline-export 导出的表格。")
                for row in reader:
                    if len(row) <= max(index.values()):
                        continue
                    rows.append([row[index["level"]], row[index["title"]],
                                 row[index["page"]]])
        except UnicodeDecodeError:
            with path.open(encoding="gbk", newline="") as handle:
                reader = csv.reader(handle)
                header = next(reader, None) or []
                names = [str(cell).strip() for cell in header]
                if not all(label in names for label in ("层级", "标题", "页码")):
                    return [], f"{path.name} 需要「层级」「标题」「页码」三列。"
                li, ti, pi = (names.index("层级"), names.index("标题"),
                              names.index("页码"))
                for row in reader:
                    if len(row) <= max(li, ti, pi):
                        continue
                    rows.append([row[li], row[ti], row[pi]])
        except Exception as exc:
            return [], f"读取 {path.name} 失败：{exc}"
        return rows, None

    def _import_outline(self, job: Job, output: Path, overwrite) -> Result:
        """用导出的书签表回填书签（层级/标题/页码）。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "书签回填需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        sources = self._pair_sources(job)
        src = sources[0]
        table = next((p for p in sources[1:]
                      if p.suffix.lower() in (".csv", ".json", ".txt")), None)
        if table is None:
            return Result.failure(
                "书签回填需要 2 个文件：要写入的 PDF + 书签表（CSV/JSON）。"
            )

        rows, error = self._outline_rows(table)
        if error:
            return Result.failure(error)
        if not rows:
            return Result.failure(f"{table.name} 里没有书签条目。")
        if len(rows) > 2000:
            return Result.failure("书签条目过多（上限 2000 条）。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再回填书签。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有页面，无法写书签。")
            existing = doc.get_toc(simple=True) or []
            if existing and str(overwrite) not in ("1", "true", "True", "on"):
                return Result.failure(
                    f"这份 PDF 已有 {len(existing)} 条书签，确认替换请加 "
                    "--outline-overwrite（网页端勾选「覆盖已有书签」）。")

            toc: list[list] = []
            previous = 0
            for index, row in enumerate(rows, start=1):
                try:
                    level = int(str(row[0]).strip())
                except (TypeError, ValueError):
                    return Result.failure(
                        f"第 {index} 条书签的层级不是数字：{row[0]}")
                title = str(row[1] if len(row) > 1 else "").strip()
                if not title:
                    return Result.failure(f"第 {index} 条书签没有标题。")
                if len(title) > 300:
                    return Result.failure(
                        f"第 {index} 条书签标题过长（上限 300 字）。")
                try:
                    page = int(float(str(row[2]).strip()))
                except (TypeError, ValueError):
                    return Result.failure(
                        f"第 {index} 条书签的页码不是数字：{row[2]}")
                if level < 1 or level > 6:
                    return Result.failure(
                        f"第 {index} 条书签层级需在 1-6，当前：{level}")
                if index == 1 and level != 1:
                    return Result.failure(
                        "第一条书签必须是 1 级（PDF 目录树不允许直接以子级开头）。")
                if level > previous + 1:
                    return Result.failure(
                        f"第 {index} 条书签从 {previous} 级跳到 {level} 级；"
                        "层级只能逐级加深。")
                if page < 1 or page > total:
                    return Result.failure(
                        f"第 {index} 条书签页码 {page} 超出范围（1-{total}）。")
                toc.append([level, title, page])
                previous = level

            doc.set_toc(toc)
            job.progress = 0.9
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _copy_outline(self, job: Job, output: Path, overwrite) -> Result:
        """把一份 PDF 的书签搬到另一份结构相近的 PDF 上，越界页码夹到末页。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "书签移植需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        sources = self._pair_sources(job)
        if len(sources) != 2:
            return Result.failure(
                "书签移植需要正好 2 个 PDF：第一份是要写入的目标，"
                "第二份是带书签的母版。"
            )
        target, master = sources
        for path in (target, master):
            if path.suffix.lower() != ".pdf":
                return Result.failure(f"{path.name} 不是 PDF，书签移植只接受 PDF。")

        master_doc = fitz.open(str(master))
        try:
            if master_doc.needs_pass:
                return Result.failure(f"{master.name} 已加密，请先解密。")
            toc = [list(item) for item in (master_doc.get_toc(simple=True) or [])]
        finally:
            master_doc.close()
        if not toc:
            return Result.failure(
                f"{master.name} 没有书签，先用 pdf-outline-generate 生成一份。")

        doc = fitz.open(str(target))
        try:
            if doc.needs_pass:
                return Result.failure(f"{target.name} 已加密，请先解密。")
            total = doc.page_count
            if total == 0:
                return Result.failure(f"{target.name} 没有页面。")
            existing = doc.get_toc(simple=True) or []
            if existing and str(overwrite) not in ("1", "true", "True", "on"):
                return Result.failure(
                    f"{target.name} 已有 {len(existing)} 条书签，确认替换请加 "
                    "--outline-overwrite（网页端勾选「覆盖已有书签」）。")

            adjusted = []
            clamped = 0
            for level, title, page in toc:
                fixed = page if 1 <= page <= total else total if page > total else 1
                if fixed != page:
                    clamped += 1
                adjusted.append([level, title, fixed])
            doc.set_toc(adjusted)
            job.progress = 0.9
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _rasterize_pdf(self, job: Job, src: Path, output: Path,
                       dpi, color) -> Result:
        """把每页渲染成图片再装回 PDF：彻底摆脱字体依赖，代价是文字不可复制。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "纯图 PDF 需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            render_dpi = int(str(dpi if dpi not in (None, "") else "150"))
        except ValueError:
            return Result.failure(f"渲染精度必须是整数，当前：{dpi}")
        if render_dpi < 72 or render_dpi > 600:
            return Result.failure("渲染精度需在 72-600 DPI 之间。")
        mode = str(color if color not in (None, "") else "rgb").strip().lower()
        if mode not in ("rgb", "gray"):
            return Result.failure(f"色彩模式只能是 rgb / gray，当前：{color}")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再转纯图。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可渲染的页面。")
            space = fitz.csGRAY if mode == "gray" else fitz.csRGB
            out = fitz.open()
            try:
                for index in range(total):
                    page = doc.load_page(index)
                    pix = page.get_pixmap(dpi=render_dpi, colorspace=space,
                                          alpha=False)
                    if pix.width < 2 or pix.height < 2:
                        continue
                    # 纸张尺寸沿用原页（已经含旋转），图片拉伸不到 0.1% 看不出来
                    sheet = out.new_page(width=page.rect.width,
                                         height=page.rect.height)
                    sheet.insert_image(
                        sheet.rect,
                        stream=pix.tobytes("jpeg", jpg_quality=82),
                        keep_proportion=False,
                    )
                    job.progress = (index + 1) / total
                if out.page_count == 0:
                    return Result.failure("所有页面都渲染失败，未生成新文件。")
                toc = doc.get_toc(simple=True) or []
                if toc:
                    out.set_toc(toc)          # 页号不变，书签照搬
                meta = {key: value for key, value in (doc.metadata or {}).items()
                        if value}
                if meta:
                    out.set_metadata(meta)
                out.save(str(output), garbage=3, deflate=True)
            finally:
                out.close()
        finally:
            doc.close()
        return Result.success(output)

    def _long_image(self, job: Job, src: Path, output: Path,
                    dpi, gap, max_height) -> Result:
        """把多页纵向拼成一张长图；超过高度上限时自动分片。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 转长图需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )
        try:
            from PIL import Image
        except ImportError:
            return Result.failure(
                "PDF 转长图需要 Pillow，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            render_dpi = int(str(dpi if dpi not in (None, "") else "120"))
        except ValueError:
            return Result.failure(f"渲染精度必须是整数，当前：{dpi}")
        if render_dpi < 72 or render_dpi > 300:
            return Result.failure("渲染精度需在 72-300 DPI 之间。")
        try:
            gap_px = int(str(gap if gap not in (None, "") else "12"))
        except ValueError:
            return Result.failure(f"页间距必须是整数，当前：{gap}")
        if gap_px < 0 or gap_px > 40:
            return Result.failure("页间距需在 0-40 像素之间。")
        try:
            limit_px = int(str(max_height if max_height not in (None, "")
                               else "20000"))
        except ValueError:
            return Result.failure(f"最大高度必须是整数，当前：{max_height}")
        if limit_px < 2000 or limit_px > 40000:
            return Result.failure("最大高度需在 2000-40000 像素之间。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再转长图。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可渲染的页面。")

            pages = []
            width = 0
            for index in range(total):
                page = doc.load_page(index)
                pix = page.get_pixmap(dpi=render_dpi, colorspace=fitz.csRGB,
                                      alpha=False)
                img = Image.frombytes("RGB", (pix.width, pix.height),
                                      pix.samples)
                width = max(width, img.width)
                pages.append(img)
                job.progress = (index + 1) / total * 0.7        # 渲染占七成
            if width < 2:
                return Result.failure("页面尺寸异常，未生成长图。")

            # 页宽不一致时统一到最宽页，等比缩放，不裁切
            normalized = []
            for img in pages:
                if img.width != width:
                    ratio = width / img.width
                    height = max(1, int(round(img.height * ratio)))
                    img = img.resize((width, height), Image.LANCZOS)
                normalized.append(img)

            chunks: list[list] = []
            current: list = []
            current_height = 0
            for img in normalized:
                extra = img.height + (gap_px if current else 0)
                # 单页自身超过上限时仍单独成片，否则会死循环
                if current and current_height + extra > limit_px:
                    chunks.append(current)
                    current, current_height = [img], img.height
                else:
                    current.append(img)
                    current_height += extra
            if current:
                chunks.append(current)

            multi = len(chunks) > 1
            folder = output.with_suffix("") if multi else None
            if folder is not None:
                folder.mkdir(parents=True, exist_ok=True)
            digits = max(2, len(str(len(chunks))))
            for chunk_index, chunk in enumerate(chunks):
                height = sum(item.height for item in chunk)
                height += gap_px * max(0, len(chunk) - 1)
                if height > 40000:
                    return Result.failure(
                        f"长图高度 {height} 像素过大，请降低精度或调小最大高度。")
                canvas = Image.new("RGB", (width, height), (255, 255, 255))
                offset = 0
                for item in chunk:
                    canvas.paste(item, (0, offset))
                    offset += item.height + gap_px
                if folder is None:
                    target = output
                else:
                    target = folder / (f"{chunk_index + 1:0{digits}d}"
                                       f"{output.suffix}")
                canvas.save(str(target), "PNG", optimize=False)
                canvas.close()
                job.progress = 0.7 + (chunk_index + 1) / len(chunks) * 0.3
        finally:
            doc.close()
        if multi:
            return Result.success(folder)
        return Result.success(output)

    def _add_page_margin(self, job: Job, src: Path, output: Path,
                         margin, gutter) -> Result:
        """给每页四周加白边（可选左侧加装订边），页面变大、内容不缩放。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 加白边需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            margin_mm = float(str(margin if margin not in (None, "") else "10"))
        except ValueError:
            return Result.failure(f"边距必须是数字（毫米），当前：{margin}")
        if margin_mm < 0 or margin_mm > 50:
            return Result.failure("四周边距需在 0-50 毫米之间。")
        try:
            gutter_mm = float(str(gutter if gutter not in (None, "") else "0"))
        except ValueError:
            return Result.failure(f"装订边必须是数字（毫米），当前：{gutter}")
        if gutter_mm < 0 or gutter_mm > 50:
            return Result.failure("装订边需在 0-50 毫米之间。")
        if margin_mm == 0 and gutter_mm == 0:
            return Result.failure("四周边距和装订边都是 0，页面不会有变化。")

        unit = 25.4 / 72.0        # 1pt = 25.4/72 mm
        base = margin_mm / unit
        extra_left = gutter_mm / unit

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再加白边。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")
            def expand(raw: str) -> str:
                """把 "[x0 y0 x1 y1]" 四周外扩；PDF 空间 x 不翻转，y 上下对称扩。"""
                try:
                    x0, y0, x1, y1 = [float(v) for v in raw.strip("[] ").split()]
                except ValueError:
                    return raw
                left = x0 - base - extra_left
                bottom = y0 - base
                right = x1 + base
                top = y1 + base
                return f"[{left:.4f} {bottom:.4f} {right:.4f} {top:.4f}]"

            for index in range(total):
                page = doc.load_page(index)
                if page.rect.width <= 1 or page.rect.height <= 1:
                    continue
                xref = page.xref
                kind, media = doc.xref_get_key(xref, "MediaBox")
                if kind != "array" or not media:
                    continue
                doc.xref_set_key(xref, "MediaBox", expand(media))
                # CropBox 也要跟着外扩，否则可视区域不变或落在 MediaBox 之外
                kind, crop = doc.xref_get_key(xref, "CropBox")
                if kind == "array" and crop:
                    doc.xref_set_key(xref, "CropBox", expand(crop))
                job.progress = (index + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    @staticmethod
    def _image_color_space(doc, xref) -> str:
        """按 ColorSpace 字典判断灰度 / RGB / CMYK，不读取像素数据。"""
        kind, value = doc.xref_get_key(xref, "ColorSpace")
        chunks = [value or ""]
        if kind == "xref":
            for number in re.findall(r"(\d+)\s+0\s+R", value or ""):
                chunks.append(doc.xref_object(int(number)))
                for nested in re.findall(r"(\d+)\s+0\s+R", chunks[-1]):
                    if nested != number:
                        chunks.append(doc.xref_object(int(nested)))
        text_value = " ".join(chunks).upper().replace("\n", " ")
        for name, label in (("DEVICECMYK", "cmyk"), ("DEVICEGRAY", "gray"),
                            ("DEVICERGB", "rgb"), ("CALCMYK", "cmyk"),
                            ("CALGRAY", "gray"), ("CALRGB", "rgb"),
                            ("SEPARATION", "cmyk"), ("DEVICEN", "cmyk")):
            if name in text_value:
                return label
        if "ICCBASED" in text_value:
            for number, label in ((4, "cmyk"), (1, "gray"), (3, "rgb")):
                if re.search(rf"/N\s+{number}\b", text_value):
                    return label
        return ""

    def _registration_marks(self, job: Job, src: Path, output: Path,
                           offset, length, bars) -> Result:
        """加套准标记与色标条：印厂上机前对位、看墨色的基准件。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "套准标记需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        def millimetres(value, label: str, default: str) -> tuple[float, str]:
            raw = str(value if value not in (None, "") else default)
            try:
                number = float(raw)
            except ValueError:
                return -1.0, f"{label}必须是数字（毫米），当前：{value}"
            if number <= 0 or number > 30:
                return -1.0, f"{label}需在 0.1-30 毫米之间。"
            return number, ""

        offset_mm, error = millimetres(offset, "成品线到标记的距离", "5")
        if error:
            return Result.failure(error)
        length_mm, error = millimetres(length, "标记长度", "6")
        if error:
            return Result.failure(error)
        mode = str(bars if bars not in (None, "") else "cmyk").strip().lower()
        if mode not in ("cmyk", "none"):
            return Result.failure(
                f"色标选项只能是 cmyk / none，当前：{bars}")

        unit = 25.4 / 72.0
        offset_pt = offset_mm / unit
        length_pt = length_mm / unit
        bar_height = 5.0 / unit
        bar_width = 8.0 / unit
        # 标记中心离成品线 offset，十字各伸出半个长度，色标还要再占 5 毫米
        outer = offset_pt + max(length_pt / 2, bar_height + offset_pt)

        patches = []
        if mode == "cmyk":
            for ink in ((1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0),
                        (0, 0, 0, 1)):
                patches.append(ink)
                patches.append(tuple(v * 0.5 for v in ink))

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再加套准标记。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            def expand(raw: str) -> str:
                try:
                    x0, y0, x1, y1 = [float(v) for v in raw.strip("[] ").split()]
                except ValueError:
                    return raw
                return (f"[{x0 - outer:.4f} {y0 - outer:.4f} "
                        f"{x1 + outer:.4f} {y1 + outer:.4f}]")

            for index in range(total):
                page = doc.load_page(index)
                if page.rect.width <= 1 or page.rect.height <= 1:
                    continue
                xref = page.xref
                kind, media = doc.xref_get_key(xref, "MediaBox")
                if kind != "array" or not media:
                    continue
                doc.xref_set_key(xref, "MediaBox", expand(media))
                kind, crop = doc.xref_get_key(xref, "CropBox")
                if kind == "array" and crop:
                    doc.xref_set_key(xref, "CropBox", expand(crop))

                rect = page.rect
                trim_x0 = rect.x0 + outer
                trim_y0 = rect.y0 + outer
                trim_x1 = rect.x1 - outer
                trim_y1 = rect.y1 - outer
                if trim_x1 - trim_x0 < 20 or trim_y1 - trim_y0 < 20:
                    continue
                ink = {"color": (0, 0, 0), "width": 0.5}
                half = length_pt / 2
                for cx, cy in ((trim_x0 - offset_pt, trim_y0 - offset_pt),
                               (trim_x1 + offset_pt, trim_y0 - offset_pt),
                               (trim_x0 - offset_pt, trim_y1 + offset_pt),
                               (trim_x1 + offset_pt, trim_y1 + offset_pt)):
                    page.draw_line((cx - half, cy), (cx + half, cy), **ink)
                    page.draw_line((cx, cy - half), (cx, cy + half), **ink)
                    page.draw_circle((cx, cy), half * 0.55,
                                     color=(0, 0, 0), width=0.4)
                if patches and rect.width > trim_x1 - trim_x0 + 8:
                    left = trim_x0
                    top = trim_y1 + offset_pt
                    if top + bar_height <= rect.y1 - 0.5:
                        for order, fill in enumerate(patches):
                            x0 = left + order * bar_width
                            x1 = x0 + bar_width
                            if x1 > trim_x1:
                                break
                            page.draw_rect(
                                fitz.Rect(x0, top, x1, top + bar_height),
                                color=None, fill=fill)
                job.progress = (index + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _binding_marks(self, job: Job, src: Path, output: Path,
                       side, margin, holes, gap, size, line) -> Result:
        """画装订标记：订口线 + 钻孔位，交给印后工序照着压线/打孔。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "装订标记需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        unit = 25.4 / 72.0
        where = str(side if side not in (None, "") else "left").strip().lower()
        if where not in ("left", "right", "top"):
            return Result.failure(
                f"装订边只能是 left / right / top，当前：{side}")
        try:
            margin_mm = float(str(margin if margin not in (None, "") else "10"))
        except ValueError:
            return Result.failure(f"订口距离必须是数字（毫米），当前：{margin}")
        if margin_mm < 2 or margin_mm > 50:
            return Result.failure("订口距离需在 2-50 毫米之间。")
        try:
            hole_count = int(str(holes if holes not in (None, "") else "0"))
        except ValueError:
            return Result.failure(f"钻孔数量必须是整数，当前：{holes}")
        if hole_count < 0 or hole_count > 10:
            return Result.failure("钻孔数量需在 0-10 之间（0 表示只画订口线）。")
        try:
            gap_mm = float(str(gap if gap not in (None, "") else "60"))
        except ValueError:
            return Result.failure(f"孔距必须是数字（毫米），当前：{gap}")
        if gap_mm < 10 or gap_mm > 200:
            return Result.failure("孔距需在 10-200 毫米之间。")
        try:
            hole_mm = float(str(size if size not in (None, "") else "6"))
        except ValueError:
            return Result.failure(f"孔径必须是数字（毫米），当前：{size}")
        if hole_mm < 2 or hole_mm > 12:
            return Result.failure("孔径需在 2-12 毫米之间。")
        draw_line = str(line if line not in (None, "") else "on").strip().lower()
        if draw_line not in ("on", "off"):
            return Result.failure(f"订口线只能是 on / off，当前：{line}")

        margin_pt = margin_mm / unit
        gap_pt = gap_mm / unit
        radius = hole_mm / unit / 2
        # 孔心放在订口线外侧，离纸边至少半个孔径 + 2 毫米，避免孔压到订口线
        hole_pt = max(margin_pt / 2, radius + 2.0 / unit)
        ink = {"color": (0.45, 0.45, 0.45), "width": 0.4, "dashes": "[2 2] 0"}
        solid = {"color": (0.45, 0.45, 0.45), "width": 0.4}

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再画装订标记。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            for index in range(total):
                page = doc.load_page(index)
                rect = page.rect
                if rect.width <= 24 or rect.height <= 24:
                    continue
                if where == "left":
                    line_x = rect.x0 + margin_pt
                    if draw_line == "on":
                        page.draw_line((line_x, rect.y0 + 8 / unit),
                                       (line_x, rect.y1 - 8 / unit), **ink)
                    if hole_count:
                        center = (rect.y0 + rect.y1) / 2
                        for order in range(hole_count):
                            y = center + (order - (hole_count - 1) / 2) * gap_pt
                            if y - radius < rect.y0 or y + radius > rect.y1:
                                continue
                            cx = rect.x0 + hole_pt
                            page.draw_circle((cx, y), radius, **solid)
                            page.draw_line((cx - radius, y), (cx + radius, y),
                                           **solid)
                            page.draw_line((cx, y - radius), (cx, y + radius),
                                           **solid)
                elif where == "right":
                    line_x = rect.x1 - margin_pt
                    if draw_line == "on":
                        page.draw_line((line_x, rect.y0 + 8 / unit),
                                       (line_x, rect.y1 - 8 / unit), **ink)
                    if hole_count:
                        center = (rect.y0 + rect.y1) / 2
                        for order in range(hole_count):
                            y = center + (order - (hole_count - 1) / 2) * gap_pt
                            if y - radius < rect.y0 or y + radius > rect.y1:
                                continue
                            cx = rect.x1 - hole_pt
                            page.draw_circle((cx, y), radius, **solid)
                            page.draw_line((cx - radius, y), (cx + radius, y),
                                           **solid)
                            page.draw_line((cx, y - radius), (cx, y + radius),
                                           **solid)
                else:
                    line_y = rect.y0 + margin_pt
                    if draw_line == "on":
                        page.draw_line((rect.x0 + 8 / unit, line_y),
                                       (rect.x1 - 8 / unit, line_y), **ink)
                    if hole_count:
                        center = (rect.x0 + rect.x1) / 2
                        for order in range(hole_count):
                            x = center + (order - (hole_count - 1) / 2) * gap_pt
                            if x - radius < rect.x0 or x + radius > rect.x1:
                                continue
                            cy = rect.y0 + hole_pt
                            page.draw_circle((x, cy), radius, **solid)
                            page.draw_line((x - radius, cy), (x + radius, cy),
                                           **solid)
                            page.draw_line((x, cy - radius), (x, cy + radius),
                                           **solid)
                job.progress = (index + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _gutter_add(self, job: Job, src: Path, output: Path,
                    side, gutter) -> Result:
        """在装订侧加订口白边：纸面单向外扩，内容不缩放、只相对成品移动。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "加订口需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        unit = 25.4 / 72.0
        where = str(side if side not in (None, "") else "left").strip().lower()
        if where not in ("left", "right", "top", "bottom"):
            return Result.failure(
                f"订口方向只能是 left / right / top / bottom，当前：{side}")
        try:
            gutter_mm = float(str(gutter if gutter not in (None, "") else "3"))
        except ValueError:
            return Result.failure(f"订口宽度必须是数字（毫米），当前：{gutter}")
        if gutter_mm < 0.1 or gutter_mm > 50:
            return Result.failure("订口宽度需在 0.1-50 毫米之间。")
        offset = gutter_mm / unit

        def grow(raw: str) -> str:
            try:
                x0, y0, x1, y1 = [float(v) for v in raw.strip("[] ").split()]
            except ValueError:
                return raw
            # PDF 原生坐标里 y 轴朝上：y1 是纸面上沿，加在上边要抬 y1，
            # 这样成品内容整体相对纸面向下移，才真的留出天头订口
            if where == "left":
                x0 -= offset
            elif where == "right":
                x1 += offset
            elif where == "top":
                y1 += offset
            else:
                y0 -= offset
            return f"[{x0:.4f} {y0:.4f} {x1:.4f} {y1:.4f}]"

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再加订口。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")
            for index in range(total):
                page = doc.load_page(index)
                xref = page.xref
                kind, media = doc.xref_get_key(xref, "MediaBox")
                if kind != "array" or not media:
                    continue
                # 加过的那一侧是纸面，原来的纸面才是成品：记录成 TrimBox
                doc.xref_set_key(xref, "TrimBox", media)
                doc.xref_set_key(xref, "MediaBox", grow(media))
                kind, crop = doc.xref_get_key(xref, "CropBox")
                if kind == "array" and crop:
                    doc.xref_set_key(xref, "CropBox", grow(crop))
                job.progress = (index + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _spine_strip(self, job: Job, src: Path, output: Path,
                     pages, paper, thickness, text, bleed, marks) -> Result:
        """生成书脊条：厚度由页数与纸张克重估算，文字旋转 90° 竖排。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "书脊条需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        unit = 25.4 / 72.0
        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再做书脊。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有可处理的页面。")
            first = doc.load_page(0)
            # 成品高度决定书脊条长度；宽度只用于提示，不进产物
            trim_h = first.rect.height * unit
        finally:
            doc.close()
        if trim_h < 20:
            return Result.failure("首页高度过小，无法作为书脊高度。")

        try:
            total_pages = int(str(pages if pages not in (None, "") else "0"))
        except ValueError:
            return Result.failure(f"总页数必须是整数，当前：{pages}")
        if total_pages == 0:
            # 未指定时按源文件页数推断；一页 PDF 往往只是封面，给个可读提示
            ctx = fitz.open(str(src))
            try:
                total_pages = ctx.page_count
            finally:
                ctx.close()
        if total_pages < 2 or total_pages > 4000:
            return Result.failure("总页数需在 2-4000 之间。")

        try:
            gsm = float(str(paper if paper not in (None, "") else "80"))
        except ValueError:
            return Result.failure(f"纸张克重必须是数字，当前：{paper}")
        if gsm < 50 or gsm > 250:
            return Result.failure("纸张克重需在 50-250 g/m² 之间。")

        if thickness not in (None, ""):
            try:
                spine_mm = float(str(thickness))
            except ValueError:
                return Result.failure(f"书脊厚度必须是数字（毫米），当前：{thickness}")
        else:
            # 单张纸厚 ≈ 克重 × 0.00125 毫米（80g 胶版纸约 0.1mm），
            # 书脊 = 张数 × 单张厚度，张数 = 页数 ÷ 2
            spine_mm = total_pages / 2 * gsm * 0.00125
        if spine_mm < 1 or spine_mm > 60:
            return Result.failure(
                f"推算书脊厚度 {spine_mm:.1f} 毫米超出 1-60 范围，"
                "请直接用「书脊厚度」指定。")

        try:
            bleed_mm = float(str(bleed if bleed not in (None, "") else "3"))
        except ValueError:
            return Result.failure(f"出血必须是数字（毫米），当前：{bleed}")
        if bleed_mm < 0 or bleed_mm > 10:
            return Result.failure("书脊出血需在 0-10 毫米之间。")
        with_marks = str(marks if marks not in (None, "") else "on").strip().lower()
        if with_marks not in ("on", "off"):
            return Result.failure(f"裁切标记只能是 on / off，当前：{marks}")

        label = str(text or "").strip()
        if len(label) > 80:
            return Result.failure("书脊文字最多 80 个字符。")

        width = (spine_mm + bleed_mm * 2) / unit
        height = (trim_h + bleed_mm * 2) / unit
        strip = fitz.open()
        page = strip.new_page(width=width, height=height)
        page.draw_rect(page.rect, color=None, fill=(1, 1, 1))

        left = bleed_mm / unit
        top = bleed_mm / unit
        right = width - left
        bottom = height - top

        if with_marks == "on":
            tick = 4.0 / unit
            ink = {"color": (0.45, 0.45, 0.45), "width": 0.4}
            for cx in (left, right):
                for cy in (top, bottom):
                    page.draw_line((cx - tick, cy), (cx + tick, cy), **ink)
                    page.draw_line((cx, cy - tick), (cx, cy + tick), **ink)
            # 成品边界淡线，方便核对书脊宽度
            guide = {"color": (0.8, 0.8, 0.8), "width": 0.3}
            page.draw_line((left, top), (left, bottom), **guide)
            page.draw_line((right, top), (right, bottom), **guide)

        if label:
            center_x = width / 2
            # 竖排可用长度就是成品高度；中文字脊是“字正立、从上往下”，
            # 每个字单独落位，行距按 1.2 倍字高，字号不超过 16pt
            usable = max(10.0, trim_h / unit - 12.0)
            size_pt = min(16.0, max(6.0, usable / max(1, len(label)) / 1.2))
            top_pt = top + 8.0 / unit          # 天头留 8 毫米，书名不贴裁切线
            if self._has_cjk(label):
                font_name = "china-s"
                for order, char in enumerate(label):
                    if char.strip() == "":
                        continue
                    glyph = fitz.get_text_length(char, fontname=font_name,
                                                 fontsize=size_pt)
                    page.insert_text(
                        (center_x - glyph / 2,
                         top_pt + size_pt * (1.0 + order * 1.2)),
                        char, fontsize=size_pt, fontname=font_name,
                        color=(0, 0, 0),
                    )
            else:
                # 西文书脊是顺时针转 90°：自上而下读，读者把头向右偏
                # rotate=90（逆时针）在 PyMuPDF 里会把字送到纸面外，实测只剩首字
                baseline_x = center_x + size_pt * 0.36
                page.insert_text(
                    (baseline_x, top_pt), label, fontsize=size_pt,
                    fontname="helv", rotate=270, color=(0, 0, 0),
                )

        strip.save(str(output), garbage=3, deflate=True)
        strip.close()
        job.progress = 1.0
        return Result.success(output)

    def _print_check(self, job: Job, src: Path, output: Path,
                     min_dpi, min_bleed) -> Result:
        """印前体检：成品尺寸、出血、图像精度、字体嵌入、颜色空间。"""
        import json
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "印前体检需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            dpi_floor = int(str(min_dpi if min_dpi not in (None, "")
                                else "300"))
        except ValueError:
            return Result.failure(f"图像精度下限必须是整数，当前：{min_dpi}")
        if dpi_floor < 72 or dpi_floor > 1200:
            return Result.failure("图像精度下限需在 72-1200 之间。")
        try:
            bleed_floor = float(str(min_bleed if min_bleed not in (None, "")
                                    else "3"))
        except ValueError:
            return Result.failure(f"最小出血必须是数字（毫米），当前：{min_bleed}")
        if bleed_floor < 0 or bleed_floor > 20:
            return Result.failure("最小出血需在 0-20 毫米之间。")

        unit = 25.4 / 72.0
        colour_names = {"gray": "gray", "rgb": "rgb", "cmyk": "cmyk"}
        doc = fitz.open(str(src))
        issues: list[dict] = []
        pages: list[dict] = []
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再做印前体检。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可检查的页面。")

            sizes: dict[str, list[int]] = {}
            lowest_dpi = None
            smallest_bleed = None
            for index in range(total):
                page = doc.load_page(index)
                rect = page.rect
                width_mm = rect.width * unit
                height_mm = rect.height * unit
                label = f"{round(width_mm)}x{round(height_mm)}"
                sizes.setdefault(label, []).append(index + 1)

                kind, trim = doc.xref_get_key(page.xref, "TrimBox")
                bleed_mm = None
                if kind == "array" and trim:
                    try:
                        tx1 = float(trim.strip("[] ").split()[2])
                        bleed_mm = (rect.width - tx1) / 2 * unit
                    except (ValueError, IndexError):
                        bleed_mm = None
                if bleed_mm is not None:
                    if smallest_bleed is None or bleed_mm < smallest_bleed:
                        smallest_bleed = bleed_mm
                    if bleed_mm < bleed_floor:
                        issues.append({
                            "code": "small_bleed", "page": index + 1,
                            "message": (f"第 {index + 1} 页出血只有 "
                                        f"{bleed_mm:.1f} 毫米，"
                                        f"低于 {bleed_floor:g} 毫米")})
                elif bleed_floor > 0:
                    issues.append({
                        "code": "no_bleed", "page": index + 1,
                        "message": (f"第 {index + 1} 页没有 TrimBox / 出血，"
                                    "上机裁切会有白边风险")})

                spaces: set[str] = set()
                page_dpi = None
                images = page.get_images(full=True)
                for item in images:
                    xref = item[0]
                    width_px = item[2]
                    space = self._image_color_space(doc, xref)
                    if space:
                        spaces.add(colour_names[space])
                    try:
                        boxes = page.get_image_rects(xref)
                    except Exception:      # noqa: BLE001 - 个别掩码取不到框
                        boxes = []
                    if not boxes or not width_px:
                        continue
                    for box in boxes:
                        if box.width < 1:
                            continue
                        dpi = width_px / (box.width / 72)
                        if page_dpi is None or dpi < page_dpi:
                            page_dpi = dpi
                if page_dpi is not None:
                    if lowest_dpi is None or page_dpi < lowest_dpi:
                        lowest_dpi = page_dpi
                    if page_dpi < dpi_floor:
                        issues.append({
                            "code": "low_dpi", "page": index + 1,
                            "message": (f"第 {index + 1} 页有图像有效精度 "
                                        f"{page_dpi:.0f} DPI，"
                                        f"低于 {dpi_floor}")})
                if "rgb" in spaces:
                    issues.append({
                        "code": "image_rgb", "page": index + 1,
                        "message": (f"第 {index + 1} 页含 RGB 图像，"
                                    "印厂通常要求 CMYK 或灰度")})

                missing: list[str] = []
                for font in page.get_fonts(full=True):
                    basefont = font[3] or font[4] or "?"
                    ext = (font[1] or "").lower()
                    if ext in ("", "n/a"):
                        try:
                            if not doc.extract_font(font[0])[3]:
                                missing.append(str(basefont))
                        except Exception:   # noqa: BLE001 - 取不到就按缺失
                            missing.append(str(basefont))
                for basefont in sorted(set(missing)):
                    issues.append({
                        "code": "font_not_embedded", "page": index + 1,
                        "message": (f"第 {index + 1} 页字体 {basefont} "
                                    "没有嵌入")})

                pages.append({
                    "page": index + 1,
                    "width_mm": round(width_mm, 1),
                    "height_mm": round(height_mm, 1),
                    "size": label,
                    "bleed_mm": (round(bleed_mm, 1)
                                 if bleed_mm is not None else None),
                    "min_image_dpi": (round(page_dpi) if page_dpi else None),
                    "images": len(images),
                    "color_spaces": sorted(spaces),
                    "fonts_missing": sorted(set(missing)),
                })
                job.progress = (index + 1) / total * 0.9

            if len(sizes) > 1:
                detail = "、".join(f"{key}（{len(value)} 页）"
                                  for key, value in sizes.items())
                issues.append({
                    "code": "mixed_size", "page": 0,
                    "message": f"成品尺寸不统一：{detail}"})
            if total % 2 == 1:
                issues.append({
                    "code": "odd_pages", "page": 0,
                    "message": f"总页数 {total} 是奇数，骑马钉或配页需要偶数页"})

            report = {
                "file": src.name,
                "page_count": total,
                "ok": not issues,
                "min_image_dpi": (round(lowest_dpi) if lowest_dpi else None),
                "min_bleed_mm": (round(smallest_bleed, 1)
                                 if smallest_bleed is not None else None),
                "issue_count": len(issues),
                "issues": issues,
                "pages": pages,
            }
            output.write_text(
                json.dumps(report, ensure_ascii=False, indent=2),
                encoding="utf-8")
            job.progress = 1.0
        finally:
            doc.close()
        return Result.success(output)

    def _color_report(self, job: Job, src: Path, output: Path,
                      fmt) -> Result:
        """颜色清单：把用到的填充、描边、文字、图像颜色汇总成可核对的一页表。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "颜色清单需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )
        import csv
        import json

        how = str(fmt if fmt not in (None, "") else "csv").strip().lower()
        if how not in ("csv", "json"):
            return Result.failure(f"输出格式只能是 csv / json，当前：{fmt}")

        def describe(value) -> str:
            if value is None:
                return ""
            if isinstance(value, (int, float)):
                level = max(0, min(255, int(value)))
                return f"灰度 {level}"
            try:
                items = list(value)
            except TypeError:
                return str(value)
            if len(items) == 1:
                return f"灰度 {round(float(items[0]) * 100)}%"
            if len(items) == 3:
                rgb = [max(0, min(255, round(float(v) * 255)))
                       for v in items]
                return "#{:02X}{:02X}{:02X}".format(*rgb)
            if len(items) == 4:
                cmyk = [round(float(v) * 100) for v in items]
                return "CMYK({},{},{},{})".format(*cmyk)
            return str(value)

        doc = fitz.open(str(src))
        tally: dict[tuple[str, str], dict] = {}
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再做颜色清单。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可检查的页面。")

            def add(kind: str, colour: str, page_no: int) -> None:
                if not colour:
                    return
                slot = tally.setdefault(
                    (kind, colour), {"count": 0, "pages": []})
                slot["count"] += 1
                if page_no not in slot["pages"]:
                    slot["pages"].append(page_no)

            for index in range(total):
                page = doc.load_page(index)
                for item in page.get_drawings():
                    add("填充", describe(item.get("fill")), index + 1)
                    add("描边", describe(item.get("color")), index + 1)
                for block in page.get_text("dict").get("blocks", []):
                    if block.get("type") != 0:
                        continue
                    for line in block.get("lines", []):
                        for span in line.get("spans", []):
                            raw = span.get("color", 0)
                            if isinstance(raw, int):
                                rgb = ((raw >> 16) & 255, (raw >> 8) & 255,
                                       raw & 255)
                                add("文字",
                                    "#{:02X}{:02X}{:02X}".format(*rgb),
                                    index + 1)
                for item in page.get_images(full=True):
                    space = self._image_color_space(doc, item[0])
                    if space:
                        add("图像",
                            {"gray": "灰度", "rgb": "RGB",
                             "cmyk": "CMYK"}[space], index + 1)
                job.progress = (index + 1) / total * 0.9

            rows = []
            for (kind, colour), slot in tally.items():
                pages_listed = slot["pages"][:30]
                rows.append({
                    "kind": kind,
                    "color": colour,
                    "count": slot["count"],
                    "page_count": len(slot["pages"]),
                    "pages": pages_listed,
                    "pages_total": len(slot["pages"]),
                })
            rows.sort(key=lambda row: (-row["count"], row["kind"],
                                       row["color"]))
            if not rows:
                return Result.failure(
                    "没有扫描到任何颜色：页面可能是空的，或全是黑白线条。")
            if how == "json":
                payload = {"file": src.name, "page_count": total,
                           "color_count": len(rows), "colors": rows}
                output.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
            else:
                with output.open("w", encoding="utf-8-sig", newline="") as fh:
                    writer = csv.writer(fh)
                    writer.writerow(["类型", "颜色", "出现次数", "页数", "页码"])
                    for row in rows:
                        shown = ",".join(str(v) for v in row["pages"])
                        if row["pages_total"] > len(row["pages"]):
                            shown += f" 等 {row['pages_total']} 页"
                        writer.writerow([row["kind"], row["color"],
                                         row["count"], row["page_count"],
                                         shown])
            job.progress = 1.0
        finally:
            doc.close()
        return Result.success(output)

    @staticmethod
    def _tile_grid(page_w: float, page_h: float, sheet: tuple[float, float],
                   overlap: float) -> tuple[float, int, int, float, float]:
        """算出分块网格：缩放比、列数、行数、纸面与步长。"""
        import math

        sheet_w, sheet_h = sheet
        # 只在“整页比纸面小”时放大到纸面，绝不缩小（缩小用 pdf-resize）
        scale = min(sheet_w / page_w, sheet_h / page_h)
        if scale < 1:
            scale = 1.0
        scaled_w = page_w * scale
        scaled_h = page_h * scale
        step_x = max(1.0, sheet_w - overlap)
        step_y = max(1.0, sheet_h - overlap)
        cols = max(1, math.ceil((scaled_w - overlap) / step_x))
        rows = max(1, math.ceil((scaled_h - overlap) / step_y))
        return scale, cols, rows, step_x, step_y

    def _tile_poster(self, job: Job, src: Path, output: Path,
                     paper, overlap, marks) -> Result:
        """按纸面把大幅面页面切成若干块，每块一页，供拼贴成原大海报。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "分块打印需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        unit = 25.4 / 72.0
        paper_name = str(paper or "a4").strip().lower()
        sheet = self._paper_size(paper_name)
        if sheet is None:
            return Result.failure("分块打印的纸张只支持 a3 / a4 / a5 / letter。")
        raw_overlap = str(overlap if overlap not in (None, "") else "5")
        try:
            overlap_mm = float(raw_overlap)
        except ValueError:
            return Result.failure(f"重叠宽度必须是数字（毫米），当前：{overlap}")
        if overlap_mm < 0 or overlap_mm > 20:
            return Result.failure("重叠宽度需在 0-20 毫米之间。")
        mark_mode = str(marks if marks not in (None, "") else "cross").strip().lower()
        if mark_mode not in ("cross", "number", "none"):
            return Result.failure(
                f"对位标记只能是 cross / number / none，当前：{marks}")

        overlap_pt = overlap_mm / unit
        doc = fitz.open(str(src))
        out_doc = fitz.open()
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再分块打印。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            # 纸面方向按“块数最少”选，平手保持纵向
            portrait = sheet
            landscape = (sheet[1], sheet[0])
            first = doc.load_page(0)
            if first.rect.width <= 1 or first.rect.height <= 1:
                return Result.failure("首页尺寸异常，无法分块。")
            best = None
            best_sheet = portrait
            for candidate in (portrait, landscape):
                scale, cols, rows, step_x, step_y = self._tile_grid(
                    first.rect.width, first.rect.height, candidate, overlap_pt)
                if best is None or cols * rows < best[1] * best[2]:
                    best = (scale, cols, rows, step_x, step_y)
                    best_sheet = candidate
            scale, cols, rows, step_x, step_y = best
            sheet_w, sheet_h = best_sheet
            if cols * rows > 400:
                return Result.failure(
                    f"按 {paper_name} 会切成 {rows} 行 × {cols} 列 = {cols * rows} 块，"
                    "数量过多，请改用更大的纸张。")

            margin = 6.0 / unit
            arm = 4.0 / unit
            for index in range(total):
                page = doc.load_page(index)
                page_w = page.rect.width
                page_h = page.rect.height
                if page_w <= 1 or page_h <= 1:
                    continue
                page_scale = scale
                page_cols, page_rows = cols, rows
                if abs(page_w - first.rect.width) > 0.5 or abs(
                        page_h - first.rect.height) > 0.5:
                    page_scale, page_cols, page_rows, _, _ = self._tile_grid(
                        page_w, page_h, best_sheet, overlap_pt)
                scaled_w = page_w * page_scale
                scaled_h = page_h * page_scale
                for row in range(page_rows):
                    for col in range(page_cols):
                        tile = out_doc.new_page(width=sheet_w, height=sheet_h)
                        left = -col * step_x
                        top = -row * step_y
                        tile.show_pdf_page(
                            fitz.Rect(left, top, left + scaled_w, top + scaled_h),
                            doc, index)
                        if mark_mode != "none":
                            for cx, cy in ((margin, margin),
                                           (sheet_w - margin, margin),
                                           (margin, sheet_h - margin),
                                           (sheet_w - margin, sheet_h - margin)):
                                tile.draw_line((cx - arm, cy), (cx + arm, cy),
                                               color=(0.45, 0.45, 0.45),
                                               width=0.4)
                                tile.draw_line((cx, cy - arm), (cx, cy + arm),
                                               color=(0.45, 0.45, 0.45),
                                               width=0.4)
                            if mark_mode == "number":
                                tile.insert_text(
                                    (sheet_w - margin - 62, sheet_h - margin - 2),
                                    f"R{row + 1}C{col + 1}  {page_cols}x{page_rows}",
                                    fontsize=7,
                                    color=(0.45, 0.45, 0.45))
                job.progress = (index + 1) / total
            out_doc.save(str(output), garbage=3, deflate=True)
        finally:
            out_doc.close()
            doc.close()
        return Result.success(output)

    def _tile_guide(self, job: Job, src: Path, output: Path,
                    paper, overlap, width) -> Result:
        """画一张拼贴示意图：几行几列、每块编号、重叠多少、按 100% 打印。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "拼贴示意需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            return Result.failure(
                "拼贴示意需要 Pillow，请先运行 安装依赖.bat / install.sh。"
            )

        unit = 25.4 / 72.0
        paper_name = str(paper or "a4").strip().lower()
        sheet = self._paper_size(paper_name)
        if sheet is None:
            return Result.failure("拼贴示意的纸张只支持 a3 / a4 / a5 / letter。")
        raw_overlap = str(overlap if overlap not in (None, "") else "5")
        try:
            overlap_mm = float(raw_overlap)
        except ValueError:
            return Result.failure(f"重叠宽度必须是数字（毫米），当前：{overlap}")
        if overlap_mm < 0 or overlap_mm > 20:
            return Result.failure("重叠宽度需在 0-20 毫米之间。")
        try:
            block_width = int(str(width if width not in (None, "") else "220"))
        except ValueError:
            return Result.failure(f"每块宽度必须是整数，当前：{width}")
        if block_width < 80 or block_width > 600:
            return Result.failure("每块宽度需在 80-600 像素之间。")

        overlap_pt = overlap_mm / unit
        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再生成拼贴示意。")
            if doc.page_count == 0:
                return Result.failure("PDF 没有可处理的页面。")
            first = doc.load_page(0)
            page_w, page_h = first.rect.width, first.rect.height
            if page_w <= 1 or page_h <= 1:
                return Result.failure("首页尺寸异常，无法计算网格。")
            best = None
            best_sheet = sheet
            for candidate in (sheet, (sheet[1], sheet[0])):
                scale, cols, rows, step_x, step_y = self._tile_grid(
                    page_w, page_h, candidate, overlap_pt)
                if best is None or cols * rows < best[1] * best[2]:
                    best = (scale, cols, rows, step_x, step_y)
                    best_sheet = candidate
            scale, cols, rows, step_x, step_y = best
            sheet_w, sheet_h = best_sheet
            if cols * rows > 400:
                return Result.failure(
                    f"会切成 {rows} 行 × {cols} 列，数量过多，请改用更大的纸张。")
        finally:
            doc.close()

        block_h = max(40, int(round(block_width * sheet_h / sheet_w)))
        gap = 10
        pad = 16
        header = 34
        footer = 30
        canvas_w = pad * 2 + cols * block_width + (cols - 1) * gap
        canvas_h = pad * 2 + header + rows * block_h + (rows - 1) * gap + footer
        if canvas_w > 20000 or canvas_h > 20000 or (
                canvas_w * canvas_h > 80_000_000):
            return Result.failure(
                f"示意图 {canvas_w}x{canvas_h} 过大，请调小每块宽度。")

        font_path = self._cjk_font_path()
        try:
            title_font = (ImageFont.truetype(str(font_path), 16)
                          if font_path else ImageFont.load_default())
            label_font = (ImageFont.truetype(str(font_path), 11)
                          if font_path else ImageFont.load_default())
        except OSError:
            title_font = ImageFont.load_default()
            label_font = ImageFont.load_default()

        canvas = Image.new("RGB", (canvas_w, canvas_h), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        page_mm = (f"{page_w * unit:.0f}x{page_h * unit:.0f}mm")
        paper_mm = f"{sheet_w * unit:.0f}x{sheet_h * unit:.0f}mm"
        how = ("按原大" if scale == 1.0 else f"放大 {scale * 100:.0f}%")
        title = (f"{page_mm} -> {paper_name.upper()} {paper_mm} · "
                 f"{rows} 行 x {cols} 列 · 重叠 {overlap_mm:g}mm · {how}")
        if not font_path:
            title = (f"{page_mm} -> {paper_name.upper()} {paper_mm} | "
                     f"{rows}x{cols} | overlap {overlap_mm:g}mm")
        draw.text((pad, pad), title, fill=(32, 36, 44), font=title_font)

        top0 = pad + header
        for row in range(rows):
            for col in range(cols):
                left = pad + col * (block_width + gap)
                top = top0 + row * (block_h + gap)
                draw.rectangle([left, top, left + block_width, top + block_h],
                               outline=(120, 126, 136), width=2)
                draw.text((left + 5, top + 4), f"R{row + 1}C{col + 1}",
                          fill=(90, 96, 108), font=label_font)
                order = row * cols + col + 1
                draw.text((left + block_width - 5,
                           top + block_h - 16 + 2), f"#{order}",
                          fill=(150, 156, 166), font=label_font, anchor="ra")
                if col < cols - 1 and overlap_mm > 0:
                    mark_x = left + block_width
                    draw.line([mark_x, top + 6, mark_x, top + block_h - 6],
                              fill=(235, 196, 120), width=3)
        footer_text = ("打印时选「实际大小 / 100%」，不要选「适应页面」；"
                       "沿灰色边框裁掉多余白边，按 R/C 编号拼贴。")
        if not font_path:
            footer_text = ("Print at 100% (actual size), trim the white border, "
                           "then join by R/C numbers.")
        draw.text((pad, canvas_h - pad - footer + 8), footer_text,
                  fill=(90, 96, 108), font=label_font)
        canvas.save(str(output), "PNG")
        canvas.close()
        job.progress = 1.0
        return Result.success(output)

    def _bleed_mirror(self, job: Job, src: Path, output: Path,
                      bleed, dpi) -> Result:
        """镜像出血：把边缘内容镜像填进出血区，比留白更接近实际工艺。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "镜像出血需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )
        try:
            from PIL import Image
        except ImportError:
            return Result.failure(
                "镜像出血需要 Pillow，请先运行 安装依赖.bat / install.sh。"
            )

        unit = 25.4 / 72.0
        raw_bleed = str(bleed if bleed not in (None, "") else "3")
        try:
            bleed_mm = float(raw_bleed)
        except ValueError:
            return Result.failure(f"出血宽度必须是数字（毫米），当前：{bleed}")
        if bleed_mm <= 0 or bleed_mm > 20:
            return Result.failure("出血宽度需在 0.1-20 毫米之间。")
        try:
            resolution = int(str(dpi if dpi not in (None, "") else "300"))
        except ValueError:
            return Result.failure(f"精度必须是整数，当前：{dpi}")
        if resolution < 150 or resolution > 600:
            return Result.failure("精度需在 150-600 DPI 之间。")

        bleed_pt = bleed_mm / unit
        zoom = resolution / 72.0
        doc = fitz.open(str(src))
        out_doc = fitz.open()
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再加镜像出血。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            for index in range(total):
                page = doc.load_page(index)
                page_w = page.rect.width
                page_h = page.rect.height
                if page_w <= 1 or page_h <= 1 or page_w + bleed_pt > 5000:
                    continue
                tile = out_doc.new_page(width=page_w + bleed_pt * 2,
                                        height=page_h + bleed_pt * 2)
                # 正文保持矢量，整体右移下移一个出血宽度
                tile.show_pdf_page(
                    fitz.Rect(bleed_pt, bleed_pt, bleed_pt + page_w,
                              bleed_pt + page_h), doc, index)

                # 边缘条带：渲染后镜像贴进出血区（出血 3mm 在 300DPI 下仅 35px）
                strips = (
                    # (裁剪区域, 目标区域, 是否左右翻, 是否上下翻)
                    (fitz.Rect(0, 0, page_w, bleed_pt),
                     fitz.Rect(bleed_pt, 0, bleed_pt + page_w, bleed_pt),
                     False, True),
                    (fitz.Rect(0, page_h - bleed_pt, page_w, page_h),
                     fitz.Rect(bleed_pt, bleed_pt + page_h,
                               bleed_pt + page_w, page_h + bleed_pt * 2),
                     False, True),
                    (fitz.Rect(0, 0, bleed_pt, page_h),
                     fitz.Rect(0, bleed_pt, bleed_pt, bleed_pt + page_h),
                     True, False),
                    (fitz.Rect(page_w - bleed_pt, 0, page_w, page_h),
                     fitz.Rect(bleed_pt + page_w, bleed_pt,
                               page_w + bleed_pt * 2, bleed_pt + page_h),
                     True, False),
                    (fitz.Rect(0, 0, bleed_pt, bleed_pt),
                     fitz.Rect(0, 0, bleed_pt, bleed_pt), True, True),
                    (fitz.Rect(page_w - bleed_pt, 0, page_w, bleed_pt),
                     fitz.Rect(bleed_pt + page_w, 0,
                               page_w + bleed_pt * 2, bleed_pt), True, True),
                    (fitz.Rect(0, page_h - bleed_pt, bleed_pt, page_h),
                     fitz.Rect(0, bleed_pt + page_h, bleed_pt,
                               page_h + bleed_pt * 2), True, True),
                    (fitz.Rect(page_w - bleed_pt, page_h - bleed_pt,
                               page_w, page_h),
                     fitz.Rect(bleed_pt + page_w, bleed_pt + page_h,
                               page_w + bleed_pt * 2, page_h + bleed_pt * 2),
                     True, True),
                )
                for clip, target, flip_x, flip_y in strips:
                    if clip.width <= 0 or clip.height <= 0:
                        continue
                    pix = page.get_pixmap(clip=clip, matrix=fitz.Matrix(zoom, zoom),
                                          colorspace=fitz.csRGB, alpha=False)
                    image = Image.frombytes("RGB", (pix.width, pix.height),
                                            pix.samples)
                    if flip_x or flip_y:
                        image = image.transpose(
                            Image.FLIP_LEFT_RIGHT if flip_x and not flip_y
                            else Image.FLIP_TOP_BOTTOM if flip_y and not flip_x
                            else Image.ROTATE_180)
                    import io

                    buffer = io.BytesIO()
                    image.save(buffer, "PNG")
                    image.close()
                    tile.insert_image(target, stream=buffer.getvalue())

                # 盒子关系：原纸面写 TrimBox，BleedBox 与 MediaBox 外扩
                xref = tile.xref
                kind, media = doc.xref_get_key(page.xref, "MediaBox")
                if kind == "array" and media:
                    try:
                        x0, y0, x1, y1 = [float(v) for v in
                                          media.strip("[] ").split()]
                    except ValueError:
                        x0 = y0 = 0.0
                        x1, y1 = page_w, page_h
                    out_doc.xref_set_key(
                        xref, "TrimBox",
                        f"[{x0:.4f} {y0:.4f} {x1:.4f} {y1:.4f}]")
                    out_doc.xref_set_key(
                        xref, "BleedBox",
                        f"[{x0 - bleed_pt:.4f} {y0 - bleed_pt:.4f} "
                        f"{x1 + bleed_pt:.4f} {y1 + bleed_pt:.4f}]")
                job.progress = (index + 1) / total
            out_doc.save(str(output), garbage=3, deflate=True)
        finally:
            out_doc.close()
            doc.close()
        return Result.success(output)

    def _signature(self, job: Job, src: Path, output: Path,
                   size, pad) -> Result:
        """按印张（折手）把 PDF 拆成若干份，每份正好一个印张的页数。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "按印张拆分需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            per_signature = int(str(size if size not in (None, "") else "16"))
        except ValueError:
            return Result.failure(f"每个印张页数必须是整数，当前：{size}")
        if per_signature < 4 or per_signature > 64:
            return Result.failure("每个印张页数需在 4-64 之间。")
        if per_signature % 4 != 0:
            return Result.failure(
                "每个印张页数必须是 4 的倍数（一张全张纸最多折出 4 的倍数页）。")
        mode = str(pad if pad not in (None, "") else "none").strip().lower()
        if mode not in ("none", "blank"):
            return Result.failure(
                f"补齐方式只能是 none / blank，当前：{pad}")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再按印张拆分。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可拆分的页面。")

            blocks = [(start, min(start + per_signature, total))
                      for start in range(0, total, per_signature)]
            padded = []
            for start, end in blocks:
                missing = per_signature - (end - start)
                if mode == "blank" and missing:
                    padded.append((start, end, end + missing))
                else:
                    padded.append((start, end, end))

            output.mkdir(parents=True, exist_ok=True)
            digits = max(2, len(str(len(blocks))))
            width = max(len(str(total)), 4)
            last_width = doc[-1].rect.width
            last_height = doc[-1].rect.height
            for index, (start, end, end_padded) in enumerate(padded, start=1):
                part = fitz.open()
                try:
                    part.insert_pdf(doc, from_page=start, to_page=end - 1)
                    for _ in range(end_padded - end):
                        part.new_page(width=last_width, height=last_height)
                    name = (f"{index:0{digits}d}-"
                            f"p{start + 1:0{width}d}-{end_padded:0{width}d}.pdf")
                    part.save(str(output / name))
                finally:
                    part.close()
                job.progress = index / len(padded)
        finally:
            doc.close()
        return Result.success(output)

    def _bleed_add(self, job: Job, src: Path, output: Path, bleed) -> Result:
        """加出血：撑开纸面并写入 TrimBox / BleedBox，让印厂知道从哪下刀。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "加出血需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            bleed_mm = float(str(bleed if bleed not in (None, "") else "3"))
        except ValueError:
            return Result.failure(f"出血必须是数字（毫米），当前：{bleed}")
        if bleed_mm <= 0 or bleed_mm > 20:
            return Result.failure("出血需在 0.1-20 毫米之间。")

        offset = bleed_mm / (25.4 / 72.0)      # 毫米 → 点
        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再加出血。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            def grow(raw: str) -> str:
                try:
                    x0, y0, x1, y1 = [float(v) for v in raw.strip("[] ").split()]
                except ValueError:
                    return raw
                return (f"[{x0 - offset:.4f} {y0 - offset:.4f} "
                        f"{x1 + offset:.4f} {y1 + offset:.4f}]")

            for index in range(total):
                page = doc.load_page(index)
                if page.rect.width <= 1 or page.rect.height <= 1:
                    continue
                xref = page.xref
                kind, media = doc.xref_get_key(xref, "MediaBox")
                if kind != "array" or not media:
                    continue
                # 原来的纸面就是成品尺寸：先记成 TrimBox，再把纸面撑开
                doc.xref_set_key(xref, "TrimBox", media)
                doc.xref_set_key(xref, "BleedBox", grow(media))
                doc.xref_set_key(xref, "MediaBox", grow(media))
                kind, crop = doc.xref_get_key(xref, "CropBox")
                if kind == "array" and crop:
                    doc.xref_set_key(xref, "CropBox", grow(crop))
                job.progress = (index + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _fold_marks(self, job: Job, src: Path, output: Path,
                    cols, rows, length, style) -> Result:
        """画折页标记：告诉装订工序在哪里压痕/折页。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "折页标记需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        def whole(value, label: str, low: int, high: int) -> tuple[int, str]:
            try:
                number = int(str(value if value not in (None, "") else "0"))
            except ValueError:
                return -1, f"{label}必须是整数，当前：{value}"
            if number < low or number > high:
                return -1, f"{label}需在 {low}-{high} 之间。"
            return number, ""

        columns, error = whole(
            cols if cols not in (None, "") else "2", "纵向折数", 0, 8)
        if error:
            return Result.failure(error)
        bands, error = whole(
            rows if rows not in (None, "") else "1", "横向折数", 0, 8)
        if error:
            return Result.failure(error)
        if columns == 0 and bands == 0:
            return Result.failure("纵向与横向折数都为 0 时没有折页线可画。")
        try:
            length_mm = float(
                str(length if length not in (None, "") else "5"))
        except ValueError:
            return Result.failure(f"标记长度必须是数字（毫米），当前：{length}")
        if length_mm < 2 or length_mm > 20:
            return Result.failure("标记长度需在 2-20 毫米之间。")
        how = str(style if style not in (None, "") else "ticks").strip().lower()
        if how not in ("ticks", "lines"):
            return Result.failure(f"标记样式只能是 ticks / lines，当前：{style}")

        tick = length_mm / (25.4 / 72.0)
        ink = {"color": (0.45, 0.45, 0.45), "width": 0.4}
        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再画折页标记。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            for index in range(total):
                page = doc.load_page(index)
                rect = page.rect
                if rect.width <= 20 or rect.height <= 20:
                    continue
                for step in range(1, columns + 1):
                    x = rect.x0 + rect.width * step / (columns + 1)
                    if how == "lines":
                        page.draw_line((x, rect.y0), (x, rect.y1),
                                       dashes="[3 3] 0", **ink)
                    else:
                        page.draw_line((x, rect.y0), (x, rect.y0 + tick), **ink)
                        page.draw_line((x, rect.y1 - tick), (x, rect.y1), **ink)
                for step in range(1, bands + 1):
                    y = rect.y0 + rect.height * step / (bands + 1)
                    if how == "lines":
                        page.draw_line((rect.x0, y), (rect.x1, y),
                                       dashes="[3 3] 0", **ink)
                    else:
                        page.draw_line((rect.x0, y), (rect.x0 + tick, y), **ink)
                        page.draw_line((rect.x1 - tick, y), (rect.x1, y), **ink)
                job.progress = (index + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    def _to_tiff(self, job: Job, src: Path, output: Path,
                 dpi, color, compress, pages_spec) -> Result:
        """把每页渲染成多页 TIFF：印厂、传真、档案系统常用的交付格式。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "多页 TIFF 需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )
        try:
            from PIL import Image
        except ImportError:
            return Result.failure(
                "多页 TIFF 需要 Pillow，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            render_dpi = int(str(dpi if dpi not in (None, "") else "300"))
        except ValueError:
            return Result.failure(f"渲染精度必须是整数，当前：{dpi}")
        if render_dpi < 150 or render_dpi > 600:
            return Result.failure("渲染精度需在 150-600 DPI 之间。")
        mode = str(color if color not in (None, "") else "rgb").strip().lower()
        if mode not in ("rgb", "gray", "bw"):
            return Result.failure(f"色彩模式只能是 rgb / gray / bw，当前：{color}")
        pack = str(compress if compress not in (None, "") else "").strip().lower()
        if pack not in ("", "lzw", "group4", "none"):
            return Result.failure(
                f"压缩方式只能是 lzw / group4 / none，当前：{compress}")
        if pack == "group4" and mode != "bw":
            return Result.failure("group4 只适用于 bw（黑白二值），请改色彩模式。")
        if not pack:
            pack = "group4" if mode == "bw" else "lzw"

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再转 TIFF。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可渲染的页面。")
            if pages_spec:
                picked, error = self._parse_pages(pages_spec, total)
                if error:
                    return Result.failure(error)
            else:
                picked = list(range(1, total + 1))

            # 多页 TIFF 必须一次写盘，先把内存占用算清楚再决定做不做
            probe = doc.load_page(picked[0] - 1).get_pixmap(
                dpi=render_dpi, colorspace=fitz.csRGB, alpha=False)
            pixels = probe.width * probe.height
            probe = None
            channel = 1 if mode in ("gray", "bw") else 3
            estimate = pixels * channel * len(picked)
            if estimate > 900 * 1024 * 1024:
                return Result.failure(
                    f"预计占用约 {estimate // (1024 * 1024)} MB 内存，"
                    "超出安全上限。请降低精度，或用 --pages 分几批导出。")

            space = fitz.csGRAY if mode in ("gray", "bw") else fitz.csRGB
            pil_mode = "L" if mode in ("gray", "bw") else "RGB"
            frames = []
            for order, number in enumerate(picked):
                pix = doc.load_page(number - 1).get_pixmap(
                    dpi=render_dpi, colorspace=space, alpha=False)
                image = Image.frombytes(pil_mode, (pix.width, pix.height),
                                        pix.samples)
                if mode == "bw":
                    # 先按灰度做阈值再转二值，比直接抖动更能保住细笔画
                    image = image.point(lambda v: 255 if v > 160 else 0)
                    image = image.convert("1")
                frames.append(image)
                job.progress = (order + 1) / len(picked) * 0.9
            if not frames:
                return Result.failure("没有可导出的页面。")

            save_kwargs = {"save_all": True, "append_images": frames[1:],
                           "dpi": (render_dpi, render_dpi)}
            if pack == "none":
                save_kwargs["compression"] = "raw"
            elif pack == "group4":
                save_kwargs["compression"] = "group4"
            else:
                save_kwargs["compression"] = "tiff_lzw"
            frames[0].save(str(output), "TIFF", **save_kwargs)
            job.progress = 1.0
        finally:
            doc.close()
        return Result.success(output)

    def _contact_sheet(self, job: Job, src: Path, output: Path,
                       cols, width, gap) -> Result:
        """把每页缩略图拼成一张总览图，用来给客户过目或做纸质索引。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "缩略图总览需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            return Result.failure(
                "缩略图总览需要 Pillow，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            columns = int(str(cols if cols not in (None, "") else "4"))
        except ValueError:
            return Result.failure(f"每行列数必须是整数，当前：{cols}")
        if columns < 1 or columns > 8:
            return Result.failure("每行列数需在 1-8 之间。")
        try:
            thumb_width = int(str(width if width not in (None, "") else "220"))
        except ValueError:
            return Result.failure(f"缩略图宽度必须是整数，当前：{width}")
        if thumb_width < 80 or thumb_width > 600:
            return Result.failure("缩略图宽度需在 80-600 像素之间。")
        try:
            spacing = int(str(gap if gap not in (None, "") else "12"))
        except ValueError:
            return Result.failure(f"间距必须是整数，当前：{gap}")
        if spacing < 4 or spacing > 40:
            return Result.failure("间距需在 4-40 像素之间。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再生成缩略图。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可渲染的页面。")

            thumbs = []
            tallest = 0
            for index in range(total):
                page = doc.load_page(index)
                ratio = thumb_width / max(1.0, page.rect.width)
                thumb_height = max(1, int(round(page.rect.height * ratio)))
                pix = page.get_pixmap(matrix=fitz.Matrix(ratio, ratio),
                                      colorspace=fitz.csRGB, alpha=False)
                image = Image.frombytes("RGB", (pix.width, pix.height),
                                        pix.samples)
                if image.size != (thumb_width, thumb_height):
                    image = image.resize((thumb_width, thumb_height),
                                         Image.LANCZOS)
                thumbs.append(image)
                tallest = max(tallest, thumb_height)
                job.progress = (index + 1) / total * 0.85
            if not thumbs:
                return Result.failure("没有可渲染的页面。")

            rows = (len(thumbs) + columns - 1) // columns
            canvas_width = columns * thumb_width + (columns + 1) * spacing
            canvas_height = rows * tallest + (rows + 1) * spacing
            if (canvas_height > 30000
                    or canvas_width * canvas_height > 250_000_000):
                return Result.failure(
                    f"总览图 {canvas_width}x{canvas_height} 过大，"
                    "请调小缩略图宽度或分页处理。")
            canvas = Image.new("RGB", (canvas_width, canvas_height),
                               (255, 255, 255))
            draw = ImageDraw.Draw(canvas)
            for index, image in enumerate(thumbs):
                row, column = divmod(index, columns)
                left = spacing + column * (thumb_width + spacing)
                top = spacing + row * (tallest + spacing)
                canvas.paste(image, (left, top))     # 顶端对齐，短页下方留白
                draw.rectangle([left - 1, top - 1,
                                left + thumb_width, top + image.height],
                               outline=(205, 210, 216))
                draw.text((left + 4, top + 2), str(index + 1),
                          fill=(120, 126, 136))
            canvas.save(str(output), "PNG")
            canvas.close()
            job.progress = 1.0
        finally:
            doc.close()
        return Result.success(output)

    def _crop_marks(self, job: Job, src: Path, output: Path,
                    bleed, length, offset) -> Result:
        """加出血与裁切标记：告诉印厂从哪里下刀。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "裁切标记需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        def millimetres(value, label: str, limit: float) -> tuple[float, str]:
            try:
                number = float(str(value if value not in (None, "") else "0"))
            except ValueError:
                return -1.0, f"{label}必须是数字（毫米），当前：{value}"
            if number < 0 or number > limit:
                return -1.0, f"{label}需在 0-{limit:g} 毫米之间。"
            return number, ""

        bleed_mm, error = millimetres(
            bleed if bleed not in (None, "") else "3", "出血", 20)
        if error:
            return Result.failure(error)
        length_mm, error = millimetres(
            length if length not in (None, "") else "5", "标记长度", 20)
        if error:
            return Result.failure(error)
        offset_mm, error = millimetres(
            offset if offset not in (None, "") else "3", "标记与成品的距离", 20)
        if error:
            return Result.failure(error)
        if length_mm <= 0:
            return Result.failure("标记长度必须大于 0，否则画不出裁切线。")

        unit = 25.4 / 72.0                    # 1pt = 25.4/72 mm
        bleed_pt = bleed_mm / unit
        length_pt = length_mm / unit
        offset_pt = offset_mm / unit
        outer = bleed_pt + offset_pt + length_pt   # 四边各外扩多少

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解密后再加裁切标记。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可处理的页面。")

            def expand(raw: str) -> str:
                try:
                    x0, y0, x1, y1 = [float(v) for v in raw.strip("[] ").split()]
                except ValueError:
                    return raw
                return (f"[{x0 - outer:.4f} {y0 - outer:.4f} "
                        f"{x1 + outer:.4f} {y1 + outer:.4f}]")

            for index in range(total):
                page = doc.load_page(index)
                if page.rect.width <= 1 or page.rect.height <= 1:
                    continue
                xref = page.xref
                kind, media = doc.xref_get_key(xref, "MediaBox")
                if kind != "array" or not media:
                    continue
                # 先把纸面撑开，再按撑开后的视觉坐标画标记
                doc.xref_set_key(xref, "MediaBox", expand(media))
                kind, crop = doc.xref_get_key(xref, "CropBox")
                if kind == "array" and crop:
                    doc.xref_set_key(xref, "CropBox", expand(crop))

                rect = page.rect                 # 已含旋转，取视觉坐标
                trim_x0 = rect.x0 + outer
                trim_y0 = rect.y0 + outer
                trim_x1 = rect.x1 - outer
                trim_y1 = rect.y1 - outer
                if trim_x1 - trim_x0 < 10 or trim_y1 - trim_y0 < 10:
                    continue
                # 标记从成品线外侧留 offset 处起笔，长度由 length 决定
                up_marks = (trim_y0 - offset_pt, trim_y1 + offset_pt)
                side_marks = (trim_x0 - offset_pt, trim_x1 + offset_pt)
                line_style = {"color": (0, 0, 0), "width": 0.4}
                for start_x in side_marks:
                    for start_y, direction in ((up_marks[0], -1),
                                               (up_marks[1], 1)):
                        page.draw_line((start_x, start_y),
                                       (start_x,
                                        start_y + direction * length_pt),
                                       **line_style)
                for start_y in up_marks:
                    for start_x, direction in ((trim_x0 - offset_pt, -1),
                                               (trim_x1 + offset_pt, 1)):
                        page.draw_line((start_x, start_y),
                                       (start_x + direction * length_pt,
                                        start_y),
                                       **line_style)
                job.progress = (index + 1) / total
            doc.save(str(output), garbage=3, deflate=True)
        finally:
            doc.close()
        return Result.success(output)

    @staticmethod
    def _form_font(text: str) -> tuple[str, str | None]:
        """给表单外观选字体：CJK 用 MuPDF 内置，其他非 ASCII 找系统字体。"""
        value = str(text or "")
        if any("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff"
               for ch in value):
            return "china-s", None
        if any("\u0600" <= ch <= "\u06ff" for ch in value):
            candidates = [
                r"C:\Windows\Fonts\arial.ttf",
                r"C:\Windows\Fonts\segoeui.ttf",
                "/System/Library/Fonts/Supplemental/Arial.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf",
            ]
            for candidate in candidates:
                if Path(candidate).is_file():
                    return "OmniFormSans", candidate
        return "helv", None

    @classmethod
    def _draw_form_label(cls, page, text: object, point: tuple[float, float],
                         size: float) -> None:
        """在页面上画静态字段标签；失败不影响表单本身。"""
        label = str(text or "").replace("\r", " ").replace("\n", " ").strip()
        if not label:
            return
        font_name, font_file = cls._form_font(label)
        kwargs = {"fontsize": max(6.0, min(size, 11.0)),
                  "color": (0.18, 0.22, 0.26)}
        try:
            if font_file:
                page.insert_text(point, label, fontname=font_name,
                                 fontfile=font_file, **kwargs)
            else:
                page.insert_text(point, label, fontname=font_name, **kwargs)
        except Exception:
            return

    @staticmethod
    def _has_cjk(text: object) -> bool:
        value = str(text or "")
        return any(
            "\u3400" <= ch <= "\u9fff"
            or "\uf900" <= ch <= "\ufaff"
            or "\u3000" <= ch <= "\u303f"
            for ch in value
        )

    @staticmethod
    def _cjk_font_path() -> Path | None:
        """找一个带 TrueType 轮廓的中文字体，用于嵌入表单外观。"""
        candidates = [
            r"C:\Windows\Fonts\simhei.ttf",
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simsun.ttc",
            "/System/Library/Fonts/PingFang.ttc",
            "/System/Library/Fonts/Supplemental/Songti.ttc",
            "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
            "/usr/share/fonts/truetype/arphic/uming.ttc",
            "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        ]
        for candidate in candidates:
            path = Path(candidate)
            if path.is_file():
                return path
        return None

    @classmethod
    def _embed_cjk_form_font(cls, doc, text: str) -> tuple[int, dict[str, int]] | None:
        """把用到的汉字子集嵌入 PDF，返回字体 xref 与字符到 GID 的映射。

        PyMuPDF 的 Widget 只接受 Helv/Cour 等基础字体，中文外观会退回
        Mincho（日文字体），像「张」这样的简体字会缺字形。这里用 fontTools
        生成保留 GID 的 TrueType 子集，按 Identity-H 方式嵌入，再把外观流里
        的 UTF-16BE 文本改写成 GID，外观就不再依赖阅读器字体。
        """
        try:
            from fontTools import subset
            from fontTools.ttLib import TTFont
        except ImportError:
            return None
        path = cls._cjk_font_path()
        if path is None:
            return None
        chars = sorted({ch for ch in str(text) if ord(ch) >= 0x20})
        if not chars:
            return None
        try:
            font = TTFont(str(path), fontNumber=0)
            if "glyf" not in font:
                return None
            cmap = font.getBestCmap() or {}
            gids = {
                ch: font.getGlyphID(cmap.get(ord(ch), ".notdef"))
                for ch in chars
            }
            if not any(gids.values()):
                return None
            units = font["head"].unitsPerEm or 1000
            order = font.getGlyphOrder()
            widths = {
                gid: max(0, round(font["hmtx"][order[gid]][0] * 1000 / units))
                for gid in set(gids.values())
                if 0 <= gid < len(order)
            }
            bbox = [
                round(font["head"].xMin * 1000 / units),
                round(font["head"].yMin * 1000 / units),
                round(font["head"].xMax * 1000 / units),
                round(font["head"].yMax * 1000 / units),
            ]
            ascent = round(font["hhea"].ascent * 1000 / units)
            descent = round(font["hhea"].descent * 1000 / units)

            options = subset.Options()
            options.retain_gids = True
            options.notdef_outline = True
            options.recalc_timestamp = False
            options.name_IDs = ["*"]
            options.name_legacy = True
            options.name_languages = ["*"]
            if "meta" in font:
                options.drop_tables.append("meta")
            import logging

            logger = logging.getLogger("fontTools")
            old_level = logger.level
            logger.setLevel(logging.WARNING)
            try:
                subsetter = subset.Subsetter(options=options)
                subsetter.populate(text="".join(chars))
                subsetter.subset(font)
                buffer = io.BytesIO()
                font.save(buffer)
                data = buffer.getvalue()
            finally:
                logger.setLevel(old_level)
        except Exception:
            return None

        font_file = doc.get_new_xref()
        doc.update_object(
            font_file,
            f"<< /Length {len(data)} /Length1 {len(data)} >>",
        )
        doc.update_stream(font_file, data)
        descriptor = doc.get_new_xref()
        doc.update_object(
            descriptor,
            "<< /Type /FontDescriptor /FontName /OmniCJK /Flags 4 "
            f"/FontBBox [{' '.join(str(v) for v in bbox)}] "
            "/ItalicAngle 0 "
            f"/Ascent {ascent} /Descent {descent} "
            f"/CapHeight {ascent} /StemV 80 "
            f"/FontFile2 {font_file} 0 R >>",
        )
        width_array = " ".join(
            f"{gid} [{width}]" for gid, width in sorted(widths.items())
        )
        descendant = doc.get_new_xref()
        doc.update_object(
            descendant,
            "<< /Type /Font /Subtype /CIDFontType2 /BaseFont /OmniCJK "
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) "
            "/Supplement 0 >> "
            f"/FontDescriptor {descriptor} 0 R /CIDToGIDMap /Identity "
            f"/DW 1000 /W [{width_array}] >>",
        )
        font_xref = doc.get_new_xref()
        doc.update_object(
            font_xref,
            "<< /Type /Font /Subtype /Type0 /BaseFont /OmniCJK "
            f"/Encoding /Identity-H /DescendantFonts [{descendant} 0 R] >>",
        )
        return font_xref, gids

    @classmethod
    def _fix_pdf_form_cjk_appearance(cls, doc, fields: list[dict]) -> None:
        """把中文文本/选择字段的外观改成内嵌中文字体，避免缺字。"""
        targets = [
            field for field in fields
            if field.get("kind") in ("text", "dropdown", "listbox")
            and (
                cls._has_cjk(field.get("value"))
                or any(cls._has_cjk(option) for option in field.get("options", ()))
            )
        ]
        if not targets:
            return
        text = "".join(
            [str(field.get("value") or "") for field in targets]
            + [
                "".join(str(option) for option in field.get("options", ()))
                for field in targets
            ]
        )
        embedded = cls._embed_cjk_form_font(doc, text)
        if not embedded:
            return
        font_xref, gids = embedded

        def rewrite(match: re.Match) -> str:
            try:
                raw = bytes.fromhex(match.group(1)).decode("utf-16-be")
            except (ValueError, UnicodeDecodeError):
                return match.group(0)
            return "<" + "".join(f"{gids.get(ch, 0):04X}" for ch in raw) + ">"

        names = {str(field["name"]) for field in targets}
        sizes = {str(field["name"]): field.get("font_size", 11) for field in targets}
        for page in doc:
            for widget in page.widgets() or []:
                name = str(widget.field_name or "")
                if name not in names:
                    continue
                try:
                    key, value = doc.xref_get_key(widget.xref, "AP/N")
                    if key != "xref":
                        continue
                    appearance = int(value.split()[0])
                    stream = doc.xref_stream(appearance)
                    if not stream:
                        continue
                    text_stream = stream.decode("latin-1")
                    if "/Mincho" in text_stream:
                        text_stream = re.sub(
                            r"<([0-9A-Fa-f]+)>", rewrite, text_stream
                        )
                        doc.update_stream(
                            appearance, text_stream.encode("latin-1")
                        )
                        doc.xref_set_key(
                            appearance, "Resources/Font/Mincho",
                            f"{font_xref} 0 R",
                        )
                    parent_key, parent_value = doc.xref_get_key(
                        widget.xref, "Parent"
                    )
                    if parent_key == "xref":
                        parent = int(parent_value.split()[0])
                        size = float(sizes.get(name, 11))
                        doc.xref_set_key(
                            parent, "DA",
                            f"(0 0 0 rg /Mincho {size:g} Tf)",
                        )
                except Exception:
                    continue

    @staticmethod
    def _form_spec(raw: object, base_dir: Path | None = None) -> dict:
        """读取 JSON 文件/JSON 文本/dict，统一成表单规格对象。"""
        if isinstance(raw, dict):
            spec = raw
        elif isinstance(raw, str):
            text = raw.strip()
            if not text:
                raise ValueError(
                    "没有提供表单规格。请用 --form-spec 指定 JSON 文件，"
                    "或在网页「表单规格」里粘贴 JSON。"
                )
            if text.startswith("{") or text.startswith("["):
                try:
                    spec = json.loads(text)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"表单规格 JSON 解析失败：第 {exc.lineno} 行 {exc.msg}"
                    ) from exc
            else:
                path = Path(text).expanduser()
                if not path.is_absolute() and base_dir is not None:
                    path = base_dir / path
                if not path.is_file():
                    raise ValueError(f"找不到表单规格文件：{path}")
                try:
                    spec = json.loads(path.read_text(encoding="utf-8-sig"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ValueError(f"读取表单规格失败：{exc}") from exc
        else:
            raise ValueError("表单规格必须是 JSON 对象。")
        if not isinstance(spec, dict):
            raise ValueError("表单规格根节点必须是 JSON 对象，不能是数组。")
        fields = spec.get("fields")
        if not isinstance(fields, list) or not fields:
            raise ValueError("表单规格缺少非空的 fields 数组。")
        if len(fields) > 500:
            raise ValueError("一次最多新建 500 个字段。")
        return spec

    @staticmethod
    def _form_bool(value: object, default: bool = False) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on", "是")

    @staticmethod
    def _form_number(value: object, label: str) -> float:
        if isinstance(value, bool):
            raise ValueError(f"{label} 必须是数字。")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{label} 必须是数字：{value}") from exc
        if number != number or number in (float("inf"), float("-inf")):
            raise ValueError(f"{label} 必须是有限数字。")
        return number

    @staticmethod
    def _repair_pdf_form_names(src: Path, output: Path,
                               radio_values: dict[str, str] | None = None,
                               radio_options: dict[str, list[str]] | None = None) -> None:
        """修正 PyMuPDF 写出的中文字段名，并把重复的单选字段并成一组。

        PyMuPDF 的中文字段名按 UTF-8 写进 /T，pypdf 会按 PDFDocEncoding
        读成乱码；PDF 规范要求文本串用 PDFDocEncoding 或 UTF-16BE。这里用
        pypdf 把 UTF-8 原始字节还原成正确的 Unicode，再让 pypdf 以 UTF-16BE
        写出。单选按钮在 PyMuPDF 里会为每个选项生成一个同名字段，这里把
        Kids 合并到第一个父字段，并设置 /V 与各 Widget 的 /AS。
        """
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import (
            ArrayObject,
            ByteStringObject,
            DictionaryObject,
            NameObject,
            TextStringObject,
        )

        reader = PdfReader(str(src))
        if reader.is_encrypted:
            raise RuntimeError("生成的 PDF 意外加密，无法修复字段名。")
        writer = PdfWriter()
        writer.append(reader)
        root = writer._root_object
        acro = root.get("/AcroForm")
        if not acro:
            with open(output, "wb") as fh:
                writer.write(fh)
            return
        acro = acro.get_object()

        def raw_bytes(value) -> bytes | None:
            value = value.get_object() if hasattr(value, "get_object") else value
            if isinstance(value, ByteStringObject):
                return bytes(value)
            if isinstance(value, TextStringObject):
                return value.get_original_bytes()
            if isinstance(value, bytes):
                return value
            if isinstance(value, str):
                return value.encode("latin-1", errors="ignore")
            return None

        def fix_field(ref, seen: set[int]) -> None:
            field = ref.get_object() if hasattr(ref, "get_object") else ref
            marker = id(field)
            if marker in seen:
                return
            seen.add(marker)
            name = field.get("/T")
            if name is not None:
                raw = raw_bytes(name)
                if raw and not raw.startswith((b"\xfe\xff", b"\xff\xfe")):
                    try:
                        decoded = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        decoded = str(name)
                    if decoded and decoded != str(name):
                        field[NameObject("/T")] = TextStringObject(decoded)
            kids = field.get("/Kids")
            if kids:
                for kid in kids.get_object():
                    fix_field(kid, seen)

        fields = acro.get("/Fields")
        fields_arr = fields.get_object() if fields else None
        if fields_arr:
            seen: set[int] = set()
            for ref in fields_arr:
                fix_field(ref, seen)

        if radio_values and fields_arr:
            def page_of(widget, fallback_ref):
                page = widget.get("/P")
                if page:
                    return page.get_object()
                for candidate in writer.pages:
                    annots = candidate.get("/Annots")
                    if not annots:
                        continue
                    if any(getattr(item, "idnum", None) ==
                           getattr(fallback_ref, "idnum", None)
                           for item in annots.get_object()):
                        return candidate
                return None

            def replace_annot(page, old_ref, new_ref):
                if page is None:
                    return
                annots = page.get("/Annots")
                if not annots:
                    return
                arr = annots.get_object()
                for index, item in enumerate(list(arr)):
                    if getattr(item, "idnum", None) == getattr(
                            old_ref, "idnum", None):
                        arr[index] = new_ref

            for name, selected in radio_values.items():
                refs = [
                    ref for ref in list(fields_arr)
                    if str(ref.get_object().get("/T")) == name
                    and str(ref.get_object().get("/FT")) == "/Btn"
                ]
                if not refs:
                    continue
                parent_ref = refs[0]
                parent = parent_ref.get_object()
                kids = ArrayObject()
                for ref in refs:
                    field = ref.get_object()
                    raw_kids = field.get("/Kids")
                    child_refs = (list(raw_kids.get_object()) if raw_kids
                                  else [ref])
                    for child_ref in child_refs:
                        widget = child_ref.get_object()
                        widget[NameObject("/Parent")] = parent_ref
                        kids.append(child_ref)
                        replace_annot(
                            page_of(widget, ref), ref, child_ref
                        )
                    if getattr(ref, "idnum", None) != getattr(
                            parent_ref, "idnum", None):
                        try:
                            fields_arr.remove(ref)
                        except ValueError:
                            pass
                parent[NameObject("/Kids")] = kids
                state = NameObject("/" + selected)
                parent[NameObject("/V")] = state
                options = (radio_options or {}).get(name)
                if options:
                    parent[NameObject("/Opt")] = ArrayObject(
                        TextStringObject(str(option)) for option in options
                    )
                for child_ref in kids:
                    widget = child_ref.get_object()
                    appearance = widget.get("/AP")
                    normal = (appearance.get_object().get("/N")
                              if appearance else None)
                    normal = normal.get_object() if normal else {}
                    widget[NameObject("/AS")] = (
                        state if state in normal else NameObject("/Off")
                    )

        # /DA 引用了 /Mincho，/AcroForm /DR 必须提供同名资源，
        # 否则 pypdf 等库填写时会报 “Font dictionary for /Mincho not found”。
        def find_mincho() -> object | None:
            for page in writer.pages:
                annots = page.get("/Annots")
                if not annots:
                    continue
                for ref in annots.get_object():
                    widget = ref.get_object()
                    appearance = widget.get("/AP")
                    normal = (appearance.get_object().get("/N")
                              if appearance else None)
                    normal = normal.get_object() if normal else None
                    resources = (normal.get("/Resources")
                                 if normal is not None else None)
                    resources = (resources.get_object() if resources else None)
                    fonts = (resources.get("/Font")
                             if resources is not None else None)
                    fonts = fonts.get_object() if fonts else None
                    if fonts and "/Mincho" in fonts:
                        return fonts["/Mincho"]
            return None

        mincho = find_mincho()
        if mincho is not None:
            dr = acro.get("/DR")
            dr = dr.get_object() if dr else DictionaryObject()
            fonts = dr.get("/Font")
            fonts = fonts.get_object() if fonts else DictionaryObject()
            fonts[NameObject("/Mincho")] = mincho
            dr[NameObject("/Font")] = fonts
            acro[NameObject("/DR")] = dr

        with open(output, "wb") as fh:
            writer.write(fh)

    def _create_pdf_form(self, job: Job, src: Path, output: Path,
                         raw_spec: object) -> Result:
        """在 PDF 页面上新建 AcroForm 字段；不创建数字签名。"""
        try:
            import pymupdf as fitz
        except ImportError:
            try:
                import fitz  # type: ignore
            except ImportError:
                return Result.failure(
                    "新建 PDF 表单需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
                )

        try:
            spec = self._form_spec(raw_spec, Path.cwd())
        except ValueError as exc:
            return Result.failure(str(exc))

        try:
            doc = fitz.open(str(src))
        except Exception as exc:
            return Result.failure(f"打开 PDF 失败：{exc}")
        tmp: Path | None = None
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再新建表单。")
            if doc.page_count < 1:
                return Result.failure("PDF 没有页面，无法新建表单。")

            default_page = spec.get("page", 1)
            existing = {
                str(widget.field_name)
                for page in doc
                for widget in (page.widgets() or [])
                if widget.field_name
            }
            names: set[str] = set()
            normalized: list[dict] = []
            aliases = {
                "text": "text", "tx": "text",
                "checkbox": "checkbox", "check": "checkbox",
                "radio": "radio", "radiogroup": "radio",
                "dropdown": "dropdown", "combo": "dropdown",
                "combobox": "dropdown", "choice": "dropdown",
                "listbox": "listbox", "list": "listbox",
            }
            for index, item in enumerate(spec["fields"], 1):
                if not isinstance(item, dict):
                    raise ValueError(f"第 {index} 个字段必须是 JSON 对象。")
                name = str(item.get("name") or "").strip()
                if not name:
                    raise ValueError(f"第 {index} 个字段缺少 name。")
                if len(name) > 200 or "\x00" in name:
                    raise ValueError(f"字段名过长或含非法字符：{name[:40]}")
                if name in names:
                    raise ValueError(f"字段名重复：{name}")
                if name in existing:
                    raise ValueError(f"PDF 里已有同名字段：{name}")
                names.add(name)

                page_no = item.get("page", default_page)
                if isinstance(page_no, bool):
                    raise ValueError(f"字段「{name}」的 page 必须是整数。")
                try:
                    page_no = int(page_no)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"字段「{name}」的 page 必须是整数。") from exc
                if page_no < 1 or page_no > doc.page_count:
                    raise ValueError(
                        f"字段「{name}」的页码 {page_no} 超出范围 1-{doc.page_count}。"
                    )

                rect_raw = item.get("rect")
                if not isinstance(rect_raw, (list, tuple)) or len(rect_raw) != 4:
                    raise ValueError(
                        f"字段「{name}」的 rect 必须是 [左, 上, 宽, 高]。"
                    )
                x, y, width, height = (
                    self._form_number(rect_raw[0], f"字段「{name}」的 rect[0]"),
                    self._form_number(rect_raw[1], f"字段「{name}」的 rect[1]"),
                    self._form_number(rect_raw[2], f"字段「{name}」的 rect[2]"),
                    self._form_number(rect_raw[3], f"字段「{name}」的 rect[3]"),
                )
                if width < 4 or height < 4:
                    raise ValueError(f"字段「{name}」的宽高至少为 4 pt。")
                page = doc[page_no - 1]
                if (x < -0.1 or y < -0.1
                        or x + width > page.rect.width + 0.1
                        or y + height > page.rect.height + 0.1):
                    raise ValueError(
                        f"字段「{name}」超出第 {page_no} 页范围 "
                        f"({page.rect.width:.0f}×{page.rect.height:.0f} pt)。"
                    )

                kind = aliases.get(str(item.get("type") or "text").lower())
                if kind is None:
                    raise ValueError(
                        f"字段「{name}」的 type 不支持：{item.get('type')}；"
                        "可用 text / checkbox / radio / dropdown / listbox。"
                    )
                font_size = self._form_number(
                    item.get("font_size", 11), f"字段「{name}」的 font_size"
                )
                if font_size < 5 or font_size > 72:
                    raise ValueError(f"字段「{name}」的 font_size 需在 5-72 之间。")
                label = str(item.get("label") or "")[:200]

                options: list[str] = []
                if kind in ("radio", "dropdown", "listbox"):
                    raw_options = item.get("options")
                    if not isinstance(raw_options, (list, tuple)) or not raw_options:
                        raise ValueError(f"字段「{name}」需要非空的 options 数组。")
                    for option in raw_options:
                        text = str(option)
                        if not text or text in options:
                            raise ValueError(
                                f"字段「{name}」的选项为空或重复：{text!r}"
                            )
                        options.append(text)
                    if len(options) > 100:
                        raise ValueError(f"字段「{name}」的选项最多 100 个。")
                    if kind == "radio" and len(options) < 2:
                        raise ValueError(f"单选组「{name}」至少需要两个选项。")
                    if kind == "radio" and width / len(options) < 24:
                        need = 24 * len(options)
                        raise ValueError(
                            f"单选组「{name}」的 rect 太窄：宽度 {width:g} pt "
                            f"分给 {len(options)} 个选项后每项不足 24 pt，"
                            f"圆点和文字会重叠；请把宽度设为至少 {need} pt"
                            "（rect 指整组区域，不是单个圆点）。"
                        )

                value = item.get("value", "")
                if kind == "checkbox":
                    checked = self._form_bool(
                        item.get("checked", value), default=False
                    )
                    value = checked
                elif kind in ("radio", "dropdown", "listbox"):
                    value = str(value or "")
                    if value and value not in options:
                        raise ValueError(
                            f"字段「{name}」的值 {value!r} 不在 options 里。"
                        )
                    if kind == "radio" and not value:
                        value = options[0]
                else:
                    value = str(value or "")

                normalized.append({
                    "name": name, "kind": kind, "page_no": page_no,
                    "rect": (x, y, width, height), "label": label,
                    "font_size": font_size, "value": value,
                    "options": options,
                    "multiline": self._form_bool(item.get("multiline")),
                    "required": self._form_bool(item.get("required")),
                    "readonly": self._form_bool(item.get("readonly")),
                })

            job.progress = 0.25
            radio_values: dict[str, str] = {}
            radio_options: dict[str, list[str]] = {}
            for field in normalized:
                if field["kind"] != "radio":
                    continue
                options = field["options"]
                selected = (
                    str(options.index(field["value"]))
                    if field["value"] in options else "0"
                )
                radio_values[field["name"]] = selected
                radio_options[field["name"]] = list(options)
            for field in normalized:
                page = doc[field["page_no"] - 1]
                x, y, width, height = field["rect"]
                rect = fitz.Rect(x, y, x + width, y + height)
                kind = field["kind"]
                value = field["value"]
                font_name, font_file = self._form_font(
                    "".join([
                        str(value), field["label"],
                        "".join(field["options"]),
                    ])
                )

                def base_widget(widget, field_name: str = field["name"],
                                field_rect=rect):
                    widget.field_name = field_name
                    widget.rect = field_rect
                    return widget

                if kind == "text":
                    widget = base_widget(fitz.Widget())
                    widget.field_type = fitz.PDF_WIDGET_TYPE_TEXT
                    widget.field_value = value
                    widget.text_font = font_file or font_name
                    widget.text_fontsize = field["font_size"]
                    flags = 0
                    if field["multiline"]:
                        flags |= 1 << 12
                    if field["readonly"]:
                        flags |= 1
                    if field["required"]:
                        flags |= 2
                    widget.field_flags = flags
                    page.add_widget(widget)
                    page.draw_rect(
                        rect, color=(0.72, 0.78, 0.84), width=0.7
                    )
                    label_y = y - 3 if y >= 13 else y + field["font_size"] + 2
                    self._draw_form_label(page, field["label"], (x, label_y),
                                          field["font_size"])
                elif kind == "checkbox":
                    widget = base_widget(fitz.Widget())
                    widget.field_type = fitz.PDF_WIDGET_TYPE_CHECKBOX
                    widget.field_value = bool(value)
                    flags = (1 if field["readonly"] else 0) | (
                        2 if field["required"] else 0
                    )
                    if flags:
                        widget.field_flags = flags
                    page.add_widget(widget)
                    page.draw_rect(
                        rect, color=(0.45, 0.52, 0.58), width=0.8
                    )
                    self._draw_form_label(
                        page, field["label"], (x + width + 4, y + height - 3),
                        min(field["font_size"], 11),
                    )
                elif kind == "radio":
                    cell = width / len(field["options"])
                    size = max(6.0, min(height - 2, cell * 0.35, 16.0))
                    for option in field["options"]:
                        option_index = field["options"].index(option)
                        bx = x + cell * option_index + 2
                        by = y + (height - size) / 2
                        button = fitz.Rect(bx, by, bx + size, by + size)
                        widget = fitz.Widget()
                        widget.field_name = field["name"]
                        widget.field_type = fitz.PDF_WIDGET_TYPE_RADIOBUTTON
                        widget.rect = button
                        # 单选状态用 ASCII 序号，中文标签只画在页面上；
                        # 这样 pypdf 才能把用户填的「男/女」映射到状态名。
                        widget.field_value = str(option_index)
                        page.add_widget(widget)
                        page.draw_circle(
                            (button.x0 + size / 2, button.y0 + size / 2),
                            size / 2,
                            color=(0.45, 0.52, 0.58), width=0.8,
                        )
                        self._draw_form_label(
                            page, option, (button.x1 + 3, button.y1 - 2),
                            min(field["font_size"], 11),
                        )
                    self._draw_form_label(
                        page, field["label"], (x, y - 3 if y >= 13 else y + 12),
                        min(field["font_size"], 11),
                    )
                elif kind in ("dropdown", "listbox"):
                    widget = base_widget(fitz.Widget())
                    widget.field_type = (
                        fitz.PDF_WIDGET_TYPE_COMBOBOX
                        if kind == "dropdown" else fitz.PDF_WIDGET_TYPE_LISTBOX
                    )
                    widget.choice_values = tuple(field["options"])
                    widget.field_value = value
                    widget.text_font = font_file or font_name
                    widget.text_fontsize = field["font_size"]
                    flags = (1 if field["readonly"] else 0) | (
                        2 if field["required"] else 0
                    )
                    if flags:
                        widget.field_flags = flags
                    page.add_widget(widget)
                    page.draw_rect(
                        rect, color=(0.72, 0.78, 0.84), width=0.7
                    )
                    label_y = y - 3 if y >= 13 else y + field["font_size"] + 2
                    self._draw_form_label(page, field["label"], (x, label_y),
                                          min(field["font_size"], 11))

            job.progress = 0.80
            self._fix_pdf_form_cjk_appearance(doc, normalized)
            job.progress = 0.85
            tmp = output.with_name(
                f".{output.stem}.{uuid.uuid4().hex}.form.pdf"
            )
            doc.save(str(tmp), garbage=4, deflate=True)
            doc.close()
            job.progress = 0.92
            self._repair_pdf_form_names(
                tmp, output, radio_values, radio_options
            )
            job.progress = 0.98
            return Result.success(output)
        except ValueError as exc:
            return Result.failure(str(exc))
        except Exception as exc:
            return Result.failure(f"新建 PDF 表单失败：{exc}")
        finally:
            try:
                if not doc.is_closed:
                    doc.close()
            except Exception:
                pass
            if tmp is not None:
                tmp.unlink(missing_ok=True)

    def _extract_pdf_images(self, job: Job, src: Path, output: Path,
                            per_page=None, min_size=None) -> Result:
        """提取页面内嵌图片：同一 xref 只导出一次，文件名带首次出现页号。"""
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "提取 PDF 图片需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        use_page_dir = bool(per_page) and str(per_page).strip().lower() not in (
            "", "0", "false", "none")
        try:
            min_side = int(str(min_size if min_size not in (None, "") else "16"))
        except ValueError:
            return Result.failure(f"最小边长必须是整数，当前：{min_size}")
        if min_side < 1 or min_side > 2000:
            return Result.failure("最小边长需在 1-2000 像素之间。")

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再提取图片。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可提取图片的页面。")

            output.mkdir(parents=True, exist_ok=True)
            seen: set[int] = set()
            count = 0
            for page_no in range(total):
                page = doc.load_page(page_no)
                for index, info in enumerate(page.get_images(full=True), start=1):
                    xref = info[0]
                    if xref in seen:
                        continue
                    # 纯遮罩 XObject 没有颜色空间，导出来只是黑白蒙版
                    if info[5] in (None, "None"):
                        continue
                    seen.add(xref)
                    try:
                        data = doc.extract_image(xref)
                    except Exception:
                        continue
                    if not data or not data.get("image"):
                        continue
                    # 略过极小图标/装饰碎片，阈值可调
                    if (data.get("width", 0) < min_side
                            or data.get("height", 0) < min_side):
                        continue
                    ext = (data.get("ext") or "bin").lower()
                    name = f"p{page_no + 1:02d}-img{index:02d}.{ext}"
                    target_dir = output
                    if use_page_dir:
                        target_dir = output / f"p{page_no + 1:02d}"
                        target_dir.mkdir(parents=True, exist_ok=True)
                    (target_dir / name).write_bytes(data["image"])
                    count += 1
                job.progress = (page_no + 1) / total

            if count == 0:
                return Result.failure(
                    "这个 PDF 没有可提取的内嵌图片（纯文字 PDF，或页面是矢量内容）。"
                )
        finally:
            doc.close()

        return Result.success(output)

    def _extract_text(self, job: Job, src: Path, output: Path) -> Result:
        """PDF / docx 提取纯文本：用于检索、喂给大模型或做翻译底稿。"""
        suffix = src.suffix.lower().lstrip(".")
        if suffix == "pdf":
            return self._pdf_text(job, src, output)
        if suffix == "docx":
            return self._docx_text(src, output)
        if suffix == "epub":
            return self._epub_text(job, src, output)
        return Result.failure(f"暂不支持从 {suffix or '未知格式'} 提取文本")

    @staticmethod
    def _pdf_page_text(page) -> str:
        """取一页纯文本：多栏页按人眼阅读顺序拼，其余沿用 PyMuPDF 原顺序。

        双栏 PDF 的内容流顺序常是「左栏第 1 段 → 右栏第 1 段 → 左栏第 2 段」，
        直接 `get_text("text")` 得到的是乱序段落。版面分析判断出多栏时按
        「通栏块切带、带内先左后右、栏内自上而下」重排；判断不出就原样返回，
        单栏文档的行为一字不变。
        """
        try:
            raw = page.get_text("text")
        except Exception:
            return ""
        try:
            from . import layout

            dumped = page.get_text("dict")
            blocks = [
                block for block in (dumped.get("blocks") or [])
                if block.get("type") == 0 and layout.block_text(block).strip()
            ]
            ordered_text = layout.page_text(blocks, float(page.rect.width))
        except Exception:
            return raw
        if ordered_text is None:
            return raw
        return ordered_text

    def _pdf_text(self, job: Job, src: Path, output: Path) -> Result:
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "PDF 提取文本需要 PyMuPDF，请先运行 安装依赖.bat / install.sh 安装依赖。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再提取文本。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可提取的页面。")
            chunks = []
            for i in range(total):
                text = self._pdf_page_text(doc.load_page(i))
                if text.strip():
                    chunks.append(text.rstrip())
                job.progress = (i + 1) / total
        finally:
            doc.close()

        body = "\n\n".join(chunks).strip()
        if not body:
            return Result.failure(
                "PDF 没有可提取的文本层（可能是扫描件或纯图片），需要 OCR 才能识别。"
            )
        output.write_text(body + "\n", encoding="utf-8")
        return Result.success(output)

    @staticmethod
    def _docx_text(src: Path, output: Path) -> Result:
        try:
            from docx import Document
        except ImportError:
            return Result.failure(
                "docx 提取文本需要 python-docx，请先运行 安装依赖.bat / install.sh 安装依赖。"
            )
        try:
            doc = Document(str(src))
        except Exception as exc:
            return Result.failure(
                f"源文件不是有效的 docx 文档（无法读取正文结构）：{exc}"
            )

        lines = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    lines.append("\t".join(cells))
        body = "\n".join(lines).strip()
        if not body:
            return Result.failure("docx 中没有可提取的文字内容。")
        output.write_text(body + "\n", encoding="utf-8")
        return Result.success(output)

    @staticmethod
    def _docx_markdown(src: Path, output: Path) -> Result:
        """docx → Markdown：按正文顺序保留标题、列表、表格与粗斜体。"""
        try:
            from docx import Document
            from docx.table import Table
            from docx.text.paragraph import Paragraph
        except ImportError:
            return Result.failure(
                "docx 转 Markdown 需要 python-docx，请先运行 安装依赖.bat / install.sh。"
            )
        try:
            doc = Document(str(src))
        except Exception as exc:
            return Result.failure(
                f"源文件不是有效的 docx 文档（无法读取正文结构）：{exc}"
            )

        blocks: list[str] = []
        list_lines: list[str] = []
        list_kind = ""

        def flush_list() -> None:
            nonlocal list_kind
            if list_lines:
                blocks.append("\n".join(list_lines))
                list_lines.clear()
            list_kind = ""

        for child in doc.element.body.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                para = Paragraph(child, doc)
                text = _Markdown.inline(para)
                if not text:
                    continue
                style = (para.style.name if para.style else "") or ""
                heading = _Markdown.heading_level(style)
                if heading:
                    flush_list()
                    blocks.append("#" * heading + " " + text)
                elif _Markdown.list_marker(style):
                    marker = _Markdown.list_marker(style)
                    # 项目符号与编号是两种列表，混在一起会被 Markdown 当成同一段
                    if list_kind and list_kind != marker:
                        flush_list()
                    list_kind = marker
                    list_lines.append(marker + text)
                else:
                    flush_list()
                    blocks.append(text)
            elif tag == "tbl":
                flush_list()
                table = Table(child, doc)
                rendered = _Markdown.table(table)
                if rendered:
                    blocks.append(rendered)

        flush_list()
        body = "\n\n".join(blocks).strip()
        if not body:
            return Result.failure("docx 中没有可转换的正文内容。")
        output.write_text(body + "\n", encoding="utf-8")
        return Result.success(output)

    def _docx_html(self, job: Job, src: Path, output: Path) -> Result:
        """docx → 单文件 HTML：LibreOffice 负责样式与结构，图片/CSS 内联进同一份文件。"""
        if not _is_real_docx(src):
            return Result.failure("源文件不是有效的 docx（缺少 word/document.xml）。")
        exe = _find_soffice()
        if exe is None:
            return Result.failure(
                "docx 转 HTML 需要 LibreOffice：请安装 LibreOffice，"
                "或将便携版放到工程 tools/libreoffice/，或设置 SOFFICE_PATH 环境变量。"
            )
        try:
            from bs4 import BeautifulSoup
        except ImportError:
            return Result.failure(
                "docx 转 HTML 需要 beautifulsoup4，请先运行 安装依赖.bat / install.sh。"
            )

        from paths import BASE_ROOT

        root = BASE_ROOT
        tmp_root = root / ".runtime" / "temp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="omniform_html_", dir=str(tmp_root)))
        profile = root / ".runtime" / "lo_profile"
        profile.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(workdir)
        cmd = [
            str(exe),
            "--headless", "--norestore", "--nolockcheck", "--nodefault",
            "--nofirststartwizard",
            f"-env:UserInstallation={profile.as_uri()}",
            "--convert-to", "html",
            "--outdir", str(workdir),
            str(src),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        def data_uri(path: Path) -> str | None:
            try:
                raw = path.read_bytes()
            except OSError:
                return None
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

        def resolve_asset(raw: str, base: Path | None = None) -> Path | None:
            """只允许读取导出目录内的相对资源，避免 HTML 里的路径穿越。"""
            if not raw or raw.startswith(("data:", "http:", "https:", "//", "#")):
                return None
            cleaned = unquote(raw.split("#", 1)[0].split("?", 1)[0])
            if not cleaned or cleaned.startswith(("/", "\\")):
                return None
            candidate = ((base or workdir) / cleaned.replace("\\", "/")).resolve()
            try:
                candidate.relative_to(workdir.resolve())
            except ValueError:
                return None
            return candidate if candidate.is_file() else None

        def inline_css(css: str, base: Path) -> str:
            def replace_url(match: re.Match) -> str:
                target = match.group(2).strip().strip("'\"")
                asset = resolve_asset(target, base)
                uri = data_uri(asset) if asset else None
                return f"url('{uri}')" if uri else match.group(0)

            return re.sub(r"url\(\s*(['\"]?)([^)'\"]+)\1\s*\)", replace_url, css)

        try:
            job.progress = 0.15
            with _soffice_run_lock(root):
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=180, env=env,
                    creationflags=creationflags,
                )
            job.progress = 0.6

            produced = next(
                (p for p in workdir.glob("*.html") if p.is_file()), None
            )
            if produced is None or produced.stat().st_size == 0:
                detail = _clean_detail(
                    proc.stderr or proc.stdout, default="未生成 HTML 文件"
                )
                return Result.failure(
                    f"docx 转 HTML 失败：{detail}",
                    code="document.docx_to_html_failed",
                    params={"detail": detail})

            soup = BeautifulSoup(
                produced.read_text(encoding="utf-8", errors="replace"),
                "html.parser",
            )
            # 外链样式表合并成内联 <style>，图片转 data URI，确保产物只有一个文件。
            for link in list(soup.find_all("link")):
                rel = link.get("rel") or []
                if "stylesheet" not in [str(v).lower() for v in rel]:
                    continue
                css_path = resolve_asset(link.get("href") or "")
                if css_path is None:
                    continue
                style = soup.new_tag("style")
                style.string = inline_css(
                    css_path.read_text(encoding="utf-8", errors="replace"),
                    css_path.parent,
                )
                link.replace_with(style)

            for img in soup.find_all("img"):
                asset = resolve_asset(img.get("src") or "")
                uri = data_uri(asset) if asset else None
                if uri:
                    img["src"] = uri
            job.progress = 0.9

            output.parent.mkdir(parents=True, exist_ok=True)
            body = str(soup)
            if not body.lstrip().lower().startswith("<!doctype"):
                body = "<!DOCTYPE html>\n" + body
            output.write_text(body, encoding="utf-8")
            return Result.success(output)
        except TimeoutError:
            return Result.failure("LibreOffice 正被其他任务占用，等待超时，请稍后重试。")
        except subprocess.TimeoutExpired:
            return Result.failure(
                "LibreOffice 转换超时（docx → HTML 超过 180 秒），请检查文档是否过大或损坏。"
            )
        except OSError as exc:
            return Result.failure(
                f"无法启动 LibreOffice：{exc}",
                code="io.engine_start_failed",
                params={"engine": "LibreOffice",
                        "error": _clean_detail(str(exc))})
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _pdf_html(self, job: Job, src: Path, output: Path) -> Result:
        """PDF → 单文件 HTML：先还原为 docx，再复用 docx → HTML 的内联管线。

        直接在 PyMuPDF 的绝对定位 HTML 上做单文件化会得到大量逐字定位的
        `<p>`，可读性差；走 PDF → docx → HTML 能保留段落、表格和标题，
        图片也由同一套逻辑内联成 data URI。
        """
        from paths import BASE_ROOT

        tmp_root = BASE_ROOT / ".runtime" / "temp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="omniform_pdfhtml_", dir=str(tmp_root)))
        try:
            docx = workdir / f"{src.stem or 'document'}.docx"
            converted = self._pdf_to_docx(src, docx)
            if not converted.ok:
                return converted
            job.progress = 0.7
            return self._docx_html(job, docx, output)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _pdf_pptx(self, job: Job, src: Path, output: Path) -> Result:
        """PDF → PPTX：每页渲染成图片，按页面比例铺满一页幻灯片。

        这是“版面保真优先”的转换，不是可编辑文本框还原；文字层仍留在
        原 PDF 中，PPTX 只负责把页面原样带到演示场景。
        """
        try:
            import pymupdf as fitz
            from pptx import Presentation
        except ImportError:
            return Result.failure(
                "PDF 转 PPTX 需要 PyMuPDF 与 python-pptx，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再转 PPTX。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可转成幻灯片的页面。")

            first = doc.load_page(0)
            slide_w = max(1, int(first.rect.width * 12700))
            slide_h = max(1, int(first.rect.height * 12700))
            prs = Presentation()
            prs.slide_width = slide_w
            prs.slide_height = slide_h
            blank = prs.slide_layouts[6]

            for i in range(total):
                page = doc.load_page(i)
                pix = page.get_pixmap(
                    matrix=fitz.Matrix(150 / 72, 150 / 72), alpha=False
                )
                slide = prs.slides.add_slide(blank)
                # 页面比例与首页不同时按比例缩放并居中，避免拉伸变形
                page_ratio = page.rect.width / max(page.rect.height, 1)
                slide_ratio = slide_w / max(slide_h, 1)
                if page_ratio >= slide_ratio:
                    width = slide_w
                    height = max(1, int(width / page_ratio))
                else:
                    height = slide_h
                    width = max(1, int(height * page_ratio))
                left = (slide_w - width) // 2
                top = (slide_h - height) // 2
                slide.shapes.add_picture(
                    io.BytesIO(pix.tobytes("png")),
                    left, top, width=width, height=height,
                )
                job.progress = (i + 1) / total

            output.parent.mkdir(parents=True, exist_ok=True)
            prs.save(str(output))
        finally:
            doc.close()
        return Result.success(output)

    @staticmethod
    def _pdf_table_ruled(page, bbox) -> bool:
        """表格区域里是否真有可见网格线。

        PyMuPDF 的表格识别在纯文字页上也会「找到」表格：双栏排版的栏缝、
        列表式的对齐空白都能凑出单元格。这时把整页文字塞进一个表格单元
        格，是最糟的还原结果。只有区域里真存在横竖线段时才认这是表格。
        """
        try:
            drawings = page.get_drawings()
        except Exception:
            return False
        height = max(float(bbox.height), 1.0)
        width = max(float(bbox.width), 1.0)
        # 识别出的 bbox 常比真实表格窄一圈：某一列整列没字时，PyMuPDF 会把
        # 该列连同它的外框线一起裁掉，框线于是落在 bbox 之外 3–10pt。容差取
        # 边长的 6%（至少 3pt），既能认回自己的外框，又不会把隔壁栏的线算进来。
        tolerance = max(3.0, 0.06 * max(width, height))
        vertical = horizontal = 0
        for drawing in drawings or []:
            for item in drawing.get("items") or []:
                if not item:
                    continue
                kind = item[0]
                segments: list[tuple] = []
                if kind == "l" and len(item) >= 3:
                    segments.append((item[1], item[2]))
                elif kind == "re" and len(item) >= 2:
                    rect = item[1]
                    segments.extend([
                        (rect.tl, rect.tr), (rect.bl, rect.br),
                        (rect.tl, rect.bl), (rect.tr, rect.br),
                    ])
                for p1, p2 in segments:
                    x0, x1 = float(p1.x), float(p2.x)
                    y0, y1 = float(p1.y), float(p2.y)
                    if abs(x0 - x1) <= 1.0 and abs(y1 - y0) >= 0.5 * height:
                        if bbox.x0 - tolerance <= x0 <= bbox.x1 + tolerance:
                            vertical += 1
                    if abs(y0 - y1) <= 1.0 and abs(x1 - x0) >= 0.5 * width:
                        if bbox.y0 - tolerance <= y0 <= bbox.y1 + tolerance:
                            horizontal += 1
        return vertical >= 2 and horizontal >= 2

    @staticmethod
    def _pdf_table_geometry(page, fitz) -> list[tuple]:
        """识别一页里的表格，返回 [(bbox, rows, col_edges, row_edges)]。

        行列边界尽量取识别到的真实单元格边界（这样列宽与 PDF 里一致）；
        裁掉全空行列后边界对不上时退回 None，由调用方按 bbox 均分。
        只保留有内容的表，纯文字页返回空列表（绝不硬凑成表格）。
        """
        try:
            # lines_strict 只认真正的矢量线：默认策略会把「双栏文字 + 栏缝」
            # 当成一张无框列表格，进而把整页文字都吞进单元格里。
            finder = page.find_tables(strategy="lines_strict")
        except TypeError:
            try:
                finder = page.find_tables()
            except Exception:
                return []
        except Exception:
            return []
        found: list[tuple] = []
        for table in getattr(finder, "tables", None) or []:
            try:
                raw = table.extract()
            except Exception:
                continue
            rows = [
                ["" if cell is None else str(cell).strip() for cell in row]
                for row in (raw or [])
            ]
            rows = [row for row in rows if any(row)]
            if not rows:
                continue
            width = max(len(row) for row in rows)
            rows = [row + [""] * (width - len(row)) for row in rows]
            keep = [c for c in range(width) if any(row[c] for row in rows)]
            trimmed = [[row[c] for c in keep] for row in rows]
            if not trimmed or not any(any(row) for row in trimmed):
                continue
            try:
                bbox = fitz.Rect(table.bbox)
            except Exception:
                continue
            if bbox.is_empty or bbox.width <= 1 or bbox.height <= 1:
                continue
            if not DocumentEngine._pdf_table_ruled(page, bbox):
                continue  # 没有网格线：是文字对齐，不是表格

            col_edges = row_edges = None
            try:
                n_rows = int(table.row_count)
                n_cols = int(table.col_count)
                cells = list(table.cells)
                if (
                    len(cells) == n_rows * n_cols
                    and n_rows == len(trimmed)
                    and n_cols == len(trimmed[0])
                ):
                    first_row = cells[:n_cols]
                    first_col = [cells[r * n_cols] for r in range(n_rows)]
                    if all(c for c in first_row) and all(c for c in first_col):
                        col_edges = [float(first_row[0][0])] + [
                            float(c[2]) for c in first_row
                        ]
                        row_edges = [float(c[1]) for c in first_col] + [
                            float(first_col[-1][3])
                        ]
                        if (
                            len(col_edges) != len(trimmed[0]) + 1
                            or len(row_edges) != len(trimmed) + 1
                        ):
                            col_edges = row_edges = None
            except Exception:
                col_edges = row_edges = None
            found.append((bbox, trimmed, col_edges, row_edges))
        return found

    @staticmethod
    def _pdf_box_overlap(rect: tuple, box) -> float:
        """文字块落在表格区域里的面积占比（用来决定这个块是否还要单独建文本框）。"""
        x0, y0, x1, y1 = (float(v) for v in rect)
        area = max((x1 - x0) * (y1 - y0), 1e-6)
        ix0 = max(x0, float(box.x0))
        iy0 = max(y0, float(box.y0))
        ix1 = min(x1, float(box.x1))
        iy1 = min(y1, float(box.y1))
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        return (ix1 - ix0) * (iy1 - iy0) / area

    @staticmethod
    def _pdf_image_shapes(doc, page, fitz) -> list[tuple]:
        """抽一页里的位图，返回 [(Rect, 原始字节, 扩展名)]，按 PDF 里的落位顺序。

        以前这条路只搬文字，图片整层丢掉，导出的幻灯片是白底加几个文本框——
        版式全变。这里按 `get_image_info` 拿每张图在页面上的显示区域与 xref，
        再用 `extract_image` 取原始字节（JPEG 原样搬、不重编码，体积最小）。
        带 SMask 的图直接 extract 会丢透明通道，改用 Pixmap 合成 alpha 后转 PNG。
        """
        shapes: list[tuple] = []
        try:
            infos = page.get_image_info(xrefs=True)
        except Exception:
            return shapes
        for info in infos or []:
            try:
                xref = int(info.get("xref") or 0)
                raw_box = info.get("bbox") or ()
            except Exception:
                continue
            if xref <= 0 or len(raw_box) != 4:
                continue
            try:
                rect = fitz.Rect(*(float(v) for v in raw_box))
            except Exception:
                continue
            if rect.is_empty or rect.width < 1 or rect.height < 1:
                continue
            try:
                base = doc.extract_image(xref)
            except Exception:
                continue
            data = base.get("image") or b""
            if not data:
                continue
            ext = str(base.get("ext") or "png").lower()
            try:
                smask = int(base.get("smask") or 0)
            except Exception:
                smask = 0
            if smask:
                try:
                    pix = fitz.Pixmap(doc, xref)
                    mask = fitz.Pixmap(doc, smask)
                    combined = fitz.Pixmap(pix, mask)
                    data = combined.tobytes("png")
                    ext = "png"
                except Exception:
                    pass  # 合不出透明就用原图，至少别把图丢了
            shapes.append((rect, data, ext))
        return shapes

    @staticmethod
    def _pdf_vector_shapes(page, fitz, skip_boxes, grid=(6, 8),
                           pad: float = 1.0) -> list[dict]:
        """把一页的矢量图分成两类还原：纯矩形给形状，其余给裁剪区域。

        为什么不逐条搬：PowerPoint 的形状模型没有路径/贝塞尔，一张插画的
        几百条路径逐条 add_shape 既慢又难看。所以只把「单条闭合矩形」还原成
        真正可改色改线宽的 RECTANGLE，其余按网格聚类成若干块，交给调用方
        裁剪渲染成透明 PNG——矢量语义进不了 PPT，但视觉不能丢。
        表格区域（skip_boxes）里的线要跳过：那里已经用真表格画过了，
        再贴一层图会把表格线画粗一遍。
        """
        try:
            drawings = page.get_drawings()
        except Exception:
            return []
        if not drawings:
            return []
        page_rect = page.rect
        if page_rect.is_empty:
            return []

        def overlap(rect):
            return any(
                DocumentEngine._pdf_box_overlap(
                    (rect.x0, rect.y0, rect.x1, rect.y1), box) > 0.5
                for box in skip_boxes
            )

        def to_rgb(value):
            if not value or len(value) < 3:
                return None
            try:
                return tuple(
                    max(0, min(255, int(round(float(c) * 255)))) for c in value[:3]
                )
            except Exception:
                return None

        out: list[dict] = []
        rest: list = []
        for item in drawings:
            raw = item.get("rect")
            if raw is None:
                continue
            try:
                rect = fitz.Rect(raw)
            except Exception:
                continue
            if rect.is_empty or rect.width < 0.3 or rect.height < 0.3:
                continue
            if overlap(rect):
                continue
            items = item.get("items") or []
            single_rect = (
                len(items) == 1 and items[0] and items[0][0] == "re"
            )
            fill = to_rgb(item.get("fill"))
            line = to_rgb(item.get("color"))
            if single_rect and (fill or line):
                try:
                    width = float(item.get("width") or 0.0)
                except Exception:
                    width = 0.0
                out.append({
                    "kind": "rect",
                    "rect": rect,
                    "fill": fill,
                    "line": line,
                    "width": width if width > 0 else 0.75,
                })
            else:
                rest.append(rect)

        if not rest:
            return out

        cols, rows = max(1, int(grid[0])), max(1, int(grid[1]))
        cell_w = max(page_rect.width / cols, 1.0)
        cell_h = max(page_rect.height / rows, 1.0)
        buckets: dict[tuple[int, int], fitz.Rect] = {}
        for rect in rest:
            cx = int(((rect.x0 + rect.x1) / 2) / cell_w)
            cy = int(((rect.y0 + rect.y1) / 2) / cell_h)
            cx = min(cols - 1, max(0, cx))
            cy = min(rows - 1, max(0, cy))
            key = (cx, cy)
            # 外扩一点再并，避免细线落在网格边界上被切掉半根
            grown = fitz.Rect(rect.x0 - pad, rect.y0 - pad,
                              rect.x1 + pad, rect.y1 + pad)
            buckets[key] = grown if key not in buckets else buckets[key] | grown

        # 相邻格（含对角）合并，否则一张插画会被网格切成九块、接缝处露白
        parent = {key: key for key in buckets}

        def find(key):
            while parent[key] != key:
                parent[key] = parent[parent[key]]
                key = parent[key]
            return key

        for cx, cy in buckets:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    other = (cx + dx, cy + dy)
                    if other not in buckets:
                        continue
                    a, b = find((cx, cy)), find(other)
                    if a != b:
                        parent[b] = a

        merged: dict[tuple[int, int], fitz.Rect] = {}
        for key, box in buckets.items():
            root = find(key)
            merged[root] = box if root not in merged else merged[root] | box

        for box in merged.values():
            clipped = box & page_rect
            if clipped.is_empty or clipped.width < 1 or clipped.height < 1:
                continue
            out.append({"kind": "clip", "rect": clipped})
        return out

    @staticmethod
    def _pdf_table_font(blocks: list, box) -> tuple[float, str]:
        """表格区域内的中位字号与最常见字体，给单元格文字当基准。"""
        sizes: list[float] = []
        names: list[str] = []
        for block in blocks:
            if block.get("type") != 0:
                continue
            bbox = block.get("bbox") or (0, 0, 0, 0)
            cx = (float(bbox[0]) + float(bbox[2])) / 2
            cy = (float(bbox[1]) + float(bbox[3])) / 2
            if not (box.x0 <= cx <= box.x1 and box.y0 <= cy <= box.y1):
                continue
            for line in block.get("lines") or []:
                for span in line.get("spans") or []:
                    size = float(span.get("size") or 0)
                    if size > 0:
                        sizes.append(size)
                    font = str(span.get("font") or "").strip()
                    if font:
                        names.append(font)
        size = 12.0
        if sizes:
            sizes.sort()
            size = sizes[len(sizes) // 2]
        font = names[0] if names else ""
        return size, font

    def _pdf_pptx_editable(self, job: Job, src: Path, output: Path) -> Result:
        """PDF → PPTX（可编辑版）：把文字层按块还原成真正的文本框。

        与 `pptx` 互补：那条路把每页渲染成图片铺满幻灯片，版面 100% 保真但
        一个字都改不了；这条路只搬文字——每个文字块一个文本框，字号、颜色、
        粗斜体按 PDF 里的实际值换算，行内混排拆成多个 run。
        图形/图片/表格线不还原；整份 PDF 没有文字层（扫描件）时直接失败并
        指向图片版，免得交出一堆空白幻灯片；单页没文字时放该页图片兜底。
        """
        try:
            import pymupdf as fitz
            from pptx import Presentation
            from pptx.dml.color import RGBColor
            from pptx.enum.shapes import MSO_SHAPE
            from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE
            from pptx.util import Emu, Pt
        except ImportError:
            return Result.failure(
                "PDF 转可编辑 PPTX 需要 PyMuPDF 与 python-pptx，"
                "请先运行 安装依赖.bat / install.sh。"
            )

        def emu(value: float) -> int:
            return int(Emu(max(0, int(round(value * 12700)))))

        def font_name(raw: str) -> str:
            # PyMuPDF 给的是子集名（"ABCDEF+SimSun"），PowerPoint 不认前缀
            name = raw.split("+", 1)[-1].strip()
            for tail in ("-BoldMT", "-ItalicMT", "-Regular", "BoldMT", "Bold",
                         "Italic", "Oblique", "Regular", "MT"):
                if name.endswith(tail) and len(name) > len(tail):
                    name = name[: -len(tail)]
                    break
            return name or "Arial"

        def style_run(run, span: dict) -> None:
            """把一个 PDF span 的字号/字体/粗斜体/颜色搬到 run 上。"""
            size = float(span.get("size") or 0)
            if size > 0:
                run.font.size = Pt(round(size * 2) / 2)
            run.font.name = font_name(str(span.get("font") or ""))
            flags = int(span.get("flags") or 0)
            run.font.bold = bool(flags & 16)   # bit 4
            run.font.italic = bool(flags & 2)  # bit 1
            colour = int(span.get("color") or 0)
            run.font.color.rgb = RGBColor(
                (colour >> 16) & 0xFF,
                (colour >> 8) & 0xFF,
                colour & 0xFF,
            )

        def write_box(slide, x0: float, y0: float, x1: float, y1: float,
                  span_list: list[tuple[str, dict]]) -> None:
            """按 PDF 坐标建一个无内边距的文本框，并把 span 逐个还原成 run。"""
            shape = slide.shapes.add_textbox(
                emu(x0), emu(y0),
                max(1, emu(x1 - x0) + emu(2)), max(1, emu(y1 - y0) + emu(6)),
            )
            frame = shape.text_frame
            frame.word_wrap = True
            frame.auto_size = MSO_AUTO_SIZE.NONE
            frame.margin_left = 0
            frame.margin_right = 0
            frame.margin_top = 0
            frame.margin_bottom = 0
            paragraph = frame.paragraphs[0]
            paragraph.line_spacing = 1.0
            paragraph.space_before = Pt(0)
            paragraph.space_after = Pt(0)
            for text, span in span_list:
                run = paragraph.add_run()
                run.text = text
                style_run(run, span)

        def write_lines(slide, x0: float, y0: float, x1: float, y1: float,
                    row_list: list[dict]) -> None:
            """把同一段落的若干行写进一个框：一行一个段落，行距按原 PDF 还原。

            多栏页如果严格「一行一框」，一句话会在 PowerPoint 里被切成
            好几个形状，改字时换行完全不受控。这里把阅读顺序里相邻、
            同属一个 block 的行收回同一个框，既保留正确顺序，也保住
            段落可编辑性。
            """
            shape = slide.shapes.add_textbox(
                emu(x0), emu(y0),
                max(1, emu(x1 - x0) + emu(2)), max(1, emu(y1 - y0) + emu(8)),
            )
            frame = shape.text_frame
            frame.word_wrap = True
            frame.auto_size = MSO_AUTO_SIZE.NONE
            frame.margin_left = 0
            frame.margin_right = 0
            frame.margin_top = 0
            frame.margin_bottom = 0
            tops: list[float] = []
            sizes: list[float] = []
            for line in row_list:
                raw_box = line.get("bbox") or ()
                if len(raw_box) == 4:
                    tops.append(float(raw_box[1]))
                for span in line.get("spans") or []:
                    size = float(span.get("size") or 0)
                    if size > 0:
                        sizes.append(size)
            pitch = 0.0
            if len(tops) >= 2:
                steps = sorted(b - a for a, b in zip(tops, tops[1:], strict=False))
                middle = steps[len(steps) // 2]
                base = sorted(sizes)[len(sizes) // 2] if sizes else 0.0
                # 行距落在 0.8–3 倍字号之间才信它，否则交给 PowerPoint 默认
                if middle > 0 and base > 0 and 0.8 * base <= middle <= 3.0 * base:
                    pitch = middle
            for index, line in enumerate(row_list):
                paragraph = (
                    frame.paragraphs[0] if index == 0 else frame.add_paragraph()
                )
                paragraph.line_spacing = Pt(pitch) if pitch else 1.0
                paragraph.space_before = Pt(0)
                paragraph.space_after = Pt(0)
                for span in line.get("spans") or []:
                    text = str(span.get("text") or "")
                    if not text.strip():
                        continue
                    run = paragraph.add_run()
                    run.text = text
                    style_run(run, span)

        textless_cache: dict[int, tuple] = {}

        def textless_page(page):
            """返回这一页「去掉文字、保留图形」的副本。

            裁剪渲染的是整页内容，文字若留在里面，贴图叠上去会和真文本框
            重影（同一句话出现两遍、还有锯齿边）。所以先用 redaction 把文字
            抹掉、只留图片与矢量线：`PDF_REDACT_IMAGE_NONE` 保住图片，
            `PDF_REDACT_LINE_ART_NONE` 保住线稿。抹不掉时退回原页——宁可
            重影也别把图形整块丢了。
            """
            number = getattr(page, "number", 0)
            if number in textless_cache:
                return textless_cache[number][1]
            keep = None
            try:
                tmp = fitz.open()
                tmp.insert_pdf(doc, from_page=number, to_page=number)
                one = tmp[0]
                for block in one.get_text("blocks") or []:
                    box = fitz.Rect(block[:4])
                    if not box.is_empty:
                        one.add_redact_annot(box)
                one.apply_redactions(
                    images=fitz.PDF_REDACT_IMAGE_NONE,
                    graphics=fitz.PDF_REDACT_LINE_ART_NONE,
                )
                keep = (tmp, one)
            except Exception:
                keep = (None, page)
            textless_cache[number] = keep
            return keep[1]

        def clip_png(page, rect, dpi: float = 200.0) -> bytes | None:
            """把页面的一块区域裁下来渲染成透明底 PNG（矢量图兜底用）。"""
            try:
                box = fitz.Rect(rect) & page.rect
            except Exception:
                return None
            if box.is_empty or box.width < 0.5 or box.height < 0.5:
                return None
            try:
                pix = textless_page(page).get_pixmap(
                    clip=box, alpha=True,
                    matrix=fitz.Matrix(dpi / 72.0, dpi / 72.0),
                )
            except Exception:
                return None
            if not pix.width or not pix.height:
                return None
            try:
                return pix.tobytes("png")
            except Exception:
                return None

        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再转可编辑 PPTX。")
            total = doc.page_count
            if total == 0:
                return Result.failure("PDF 没有可转成幻灯片的页面。")

            pages = [doc.load_page(i) for i in range(total)]
            page_blocks = [page.get_text("dict").get("blocks") or [] for page in pages]
            has_text = any(
                block.get("type") == 0 and block.get("lines")
                for blocks in page_blocks for block in blocks
            )
            if not has_text:
                return Result.failure(
                    "这份 PDF 没有文字层（多半是扫描件），转成可编辑文本框只会得到"
                    "空白幻灯片。请改选「PPTX（页面图片）」保留版面，"
                    "或先用「PDF OCR」加上文字层再转。"
                )

            first = pages[0]
            slide_w = max(1, int(first.rect.width * 12700))
            slide_h = max(1, int(first.rect.height * 12700))
            prs = Presentation()
            prs.slide_width = slide_w
            prs.slide_height = slide_h
            blank = prs.slide_layouts[6]

            for i, (page, blocks) in enumerate(zip(pages, page_blocks, strict=False)):
                slide = prs.slides.add_slide(blank)
                placed = 0
                # 底层先铺：PowerPoint 的叠放顺序就是创建顺序，图片与矢量图形
                # 先生成，后面的表格与文本框自然压在上面，不用再调 z-order。
                under = 0
                for rect, data, _ext in self._pdf_image_shapes(doc, page, fitz):
                    try:
                        slide.shapes.add_picture(
                            io.BytesIO(data), emu(rect.x0), emu(rect.y0),
                            width=max(1, emu(rect.width)),
                            height=max(1, emu(rect.height)),
                        )
                        under += 1
                    except Exception:
                        continue  # 坏图跳过，不能因为一张图废掉整页文字
                # 先画表格：识别到的表格用真正的 PowerPoint 表格还原（可改单元格、
                # 列能对齐），表格区域内的文字块之后要跳过，否则文字会重叠两层。
                tables = self._pdf_table_geometry(page, fitz)
                table_boxes = [item[0] for item in tables]
                # 矢量图形：单条闭合矩形还原成能改色改线宽的形状，其余聚块后
                # 裁剪成透明 PNG——路径语义搬不进 PPT，但视觉不能丢。
                for item in self._pdf_vector_shapes(page, fitz, table_boxes):
                    rect = item["rect"]
                    if item.get("kind") == "rect":
                        try:
                            shape = slide.shapes.add_shape(
                                MSO_SHAPE.RECTANGLE, emu(rect.x0), emu(rect.y0),
                                max(1, emu(rect.width)), max(1, emu(rect.height)),
                            )
                        except Exception:
                            continue
                        try:
                            if item.get("fill"):
                                shape.fill.solid()
                                shape.fill.fore_color.rgb = RGBColor(*item["fill"])
                            else:
                                shape.fill.background()
                            if item.get("line"):
                                shape.line.color.rgb = RGBColor(*item["line"])
                                shape.line.width = Pt(
                                    round(float(item.get("width") or 0.75), 2))
                            else:
                                shape.line.fill.background()
                            shape.shadow.inherit = False
                        except Exception:
                            pass
                        under += 1
                    else:
                        png = clip_png(page, rect)
                        if not png:
                            continue
                        try:
                            slide.shapes.add_picture(
                                io.BytesIO(png), emu(rect.x0), emu(rect.y0),
                                width=max(1, emu(rect.width)),
                                height=max(1, emu(rect.height)),
                            )
                            under += 1
                        except Exception:
                            continue
                # 多栏页按阅读顺序建框：位置不变，但 PowerPoint 的选择窗格/
                # 朗读顺序、导出到大纲的先后都会跟着变对。
                try:
                    from . import layout as layout_mod

                    ordered_lines = layout_mod.order_lines(
                        [b for b in blocks if b.get("type") == 0],
                        float(page.rect.width),
                    )
                except Exception:
                    ordered_lines = None
                for bbox, rows, col_edges, row_edges in tables:
                    row_count = len(rows)
                    col_count = len(rows[0]) if rows else 0
                    # 行×列过大的表不硬画（PowerPoint 表格会撑爆版面），退回文本框
                    if not row_count or not col_count:
                        continue
                    if row_count * col_count > 4000 or col_count > 40 or row_count > 200:
                        continue
                    shape = slide.shapes.add_table(
                        row_count, col_count, emu(bbox.x0), emu(bbox.y0),
                        max(1, emu(bbox.width)), max(1, emu(bbox.height)),
                    )
                    table = shape.table
                    if col_edges and len(col_edges) == col_count + 1:
                        for c in range(col_count):
                            span_w = col_edges[c + 1] - col_edges[c]
                            if span_w > 0:
                                table.columns[c].width = max(1, emu(span_w))
                    if row_edges and len(row_edges) == row_count + 1:
                        for r in range(row_count):
                            span_h = row_edges[r + 1] - row_edges[r]
                            if span_h > 0:
                                table.rows[r].height = max(1, emu(span_h))
                    base_size, base_font = self._pdf_table_font(blocks, bbox)
                    base_size = max(6.0, min(base_size, 40.0))
                    base_font = font_name(base_font) if base_font else ""
                    for r, row in enumerate(rows):
                        for c, text in enumerate(row):
                            cell = table.cell(r, c)
                            cell.margin_left = 0
                            cell.margin_right = 0
                            cell.margin_top = 0
                            cell.margin_bottom = 0
                            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                            frame = cell.text_frame
                            frame.word_wrap = True
                            paragraph = frame.paragraphs[0]
                            paragraph.line_spacing = 1.0
                            paragraph.space_before = Pt(0)
                            paragraph.space_after = Pt(0)
                            run = paragraph.add_run()
                            run.text = text
                            run.font.size = Pt(round(base_size * 2) / 2)
                            if base_font:
                                run.font.name = base_font
                            if r == 0 and row_count > 1:
                                run.font.bold = True  # 首行按表头处理
                    placed += 1
                if ordered_lines is not None:
                    # 多栏页：块级建框会把两栏文字塞进同一个框，只能按行定位；
                    # 但相邻、同属一个 block 的行仍收回同一个框，避免一句话被
                    # 拆成一堆零散形状。
                    groups: list[list[dict]] = []
                    prev_box: tuple[float, float, float, float] | None = None
                    prev_size = 0.0
                    prev_gap: float | None = None
                    for _block, line in ordered_lines:
                        raw_box = line.get("bbox") or ()
                        if len(raw_box) != 4:
                            continue
                        lx0, ly0, lx1, ly1 = (float(v) for v in raw_box)
                        if any(
                            self._pdf_box_overlap((lx0, ly0, lx1, ly1), box) > 0.5
                            for box in table_boxes
                        ):
                            continue  # 这一行已经进了表格单元格
                        spans = [
                            span for span in (line.get("spans") or [])
                            if str(span.get("text") or "").strip()
                        ]
                        if not spans:
                            continue
                        sizes = sorted(
                            float(span.get("size") or 0) for span in spans
                            if float(span.get("size") or 0) > 0
                        )
                        size = sizes[len(sizes) // 2] if sizes else 0.0
                        same_para = False
                        gap = 0.0
                        if groups and prev_box is not None and prev_size > 0:
                            # 同一栏内紧挨着的下一行：左边界齐、行间空白在同段合理
                            # 范围内。左右两栏同基线时 PyMuPDF 会把两栏的行塞进
                            # 同一个 block，所以这里只认几何，不认 block 归属。
                            gap = ly0 - prev_box[3]
                            same_para = (
                                abs(lx0 - prev_box[0]) <= 2.0
                                and -0.6 * prev_size <= gap <= 0.8 * prev_size
                            )
                            if (
                                same_para
                                and prev_gap is not None
                                and abs(gap - prev_gap) > max(1.0, 0.3 * prev_size)
                            ):
                                # 行距突然变了，说明是另一段：一个框只能表达一种
                                # 行距，硬并会把段间距压掉
                                same_para = False
                        if same_para:
                            groups[-1].append(line)
                            prev_gap = gap
                        else:
                            groups.append([line])
                            prev_gap = None
                        prev_box = (lx0, ly0, lx1, ly1)
                        prev_size = size
                    for row_list in groups:
                        boxes = [
                            (float(line["bbox"][0]), float(line["bbox"][1]),
                             float(line["bbox"][2]), float(line["bbox"][3]))
                            for line in row_list
                        ]
                        write_lines(
                            slide,
                            min(b[0] for b in boxes), min(b[1] for b in boxes),
                            max(b[2] for b in boxes), max(b[3] for b in boxes),
                            row_list,
                        )
                        placed += 1
                else:
                    for block in blocks:
                        if block.get("type") != 0:
                            continue
                        x0, y0, x1, y1 = block["bbox"]
                        if any(
                            self._pdf_box_overlap((x0, y0, x1, y1), box) > 0.5
                            for box in table_boxes
                        ):
                            continue  # 这块文字已经进了表格单元格
                        spans: list[tuple[str, dict]] = []
                        for line in block.get("lines") or []:
                            for span in line.get("spans") or []:
                                text = span.get("text") or ""
                                if text.strip():
                                    spans.append((text, span))
                        if not spans:
                            continue
                        write_box(slide, x0, y0, x1, y1, spans)
                        placed += 1
                if placed == 0 and under == 0:
                    # 这一页既没文字也没图（真空白页）：铺该页图片，别留白页
                    pix = page.get_pixmap(
                        matrix=fitz.Matrix(150 / 72, 150 / 72), alpha=False
                    )
                    ratio = page.rect.width / max(page.rect.height, 1)
                    if ratio >= slide_w / max(slide_h, 1):
                        width, height = slide_w, max(1, int(slide_w / ratio))
                    else:
                        height, width = slide_h, max(1, int(slide_h * ratio))
                    slide.shapes.add_picture(
                        io.BytesIO(pix.tobytes("png")),
                        (slide_w - width) // 2, (slide_h - height) // 2,
                        width=width, height=height,
                    )
                job.progress = (i + 1) / total

            output.parent.mkdir(parents=True, exist_ok=True)
            prs.save(str(output))
        finally:
            doc.close()
        return Result.success(output)

    def _pdf_xlsx(self, job: Job, src: Path, output: Path) -> Result:
        """PDF → XLSX：用 PyMuPDF 的表格识别，每个表格写成一个工作表。

        只导出有边线/可识别的表格；纯文字页不会硬凑成单元格，扫描件
        需要先做 OCR，否则会明确提示没有识别到表格。
        """
        try:
            import pymupdf as fitz
            from openpyxl import Workbook
            from openpyxl.styles import Alignment, Font, PatternFill
            from openpyxl.utils import get_column_letter
        except ImportError:
            return Result.failure(
                "PDF 转 XLSX 需要 PyMuPDF 与 openpyxl，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(src))
        tables: list[tuple[int, list[list[object]]]] = []
        try:
            if doc.needs_pass:
                return Result.failure("PDF 已加密，请先解除密码后再转 XLSX。")
            for page_index in range(doc.page_count):
                page = doc.load_page(page_index)
                try:
                    finder = page.find_tables()
                except Exception:
                    continue
                for table in finder.tables:
                    try:
                        raw_rows = table.extract()
                    except Exception:
                        continue
                    rows = [
                        ["" if cell is None else str(cell).strip() for cell in row]
                        for row in (raw_rows or [])
                    ]
                    # PyMuPDF 在宽单元格里可能把文字间隙识别成空列/空行，
                    # 这里先裁掉全空行列，避免导出成一张带空列的怪表。
                    rows = [row for row in rows if any(row)]
                    if not rows:
                        continue
                    width = max(len(row) for row in rows)
                    rows = [row + [""] * (width - len(row)) for row in rows]
                    keep = [
                        c for c in range(width)
                        if any(row[c] for row in rows)
                    ]
                    rows = [[row[c] for c in keep] for row in rows]
                    if rows and any(any(row) for row in rows):
                        tables.append((page_index + 1, rows))
                job.progress = (page_index + 1) / max(doc.page_count, 1) * 0.8
            if not tables:
                return Result.failure(
                    "PDF 中没有识别到可导出的表格；如果是扫描件，请先做 OCR 再转换。"
                )

            wb = Workbook()
            wb.remove(wb.active)
            header_font = Font(bold=True, color="FFFFFF")
            header_fill = PatternFill("solid", fgColor="0F6E56")
            page_counts: dict[int, int] = {}
            for page_no, rows in tables:
                page_counts[page_no] = page_counts.get(page_no, 0) + 1
                title = f"第{page_no}页-表{page_counts[page_no]}"[:31]
                ws = wb.create_sheet(title)
                widths: list[int] = []
                for r, row in enumerate(rows, 1):
                    for c, value in enumerate(row, 1):
                        cell = ws.cell(row=r, column=c, value=value or None)
                        if r == 1:
                            cell.font = header_font
                            cell.fill = header_fill
                            cell.alignment = Alignment(vertical="center")
                        if c > len(widths):
                            widths.append(0)
                        widths[c - 1] = max(
                            widths[c - 1],
                            sum(2 if ord(ch) > 127 else 1 for ch in value) + 2,
                        )
                ws.freeze_panes = "A2"
                for c, width in enumerate(widths, 1):
                    ws.column_dimensions[get_column_letter(c)].width = min(
                        max(width, 8), 48
                    )
            job.progress = 0.95
            output.parent.mkdir(parents=True, exist_ok=True)
            wb.save(str(output))
        finally:
            doc.close()
        return Result.success(output)

    def _pdf_epub(self, job: Job, src: Path, output: Path) -> Result:
        """PDF → EPUB：先复用 PDF→HTML 还原段落/表格/图片，再封装为 EPUB 3。"""
        from paths import BASE_ROOT

        title_hint = ""
        try:
            import pymupdf as fitz
            pdf = fitz.open(str(src))
            try:
                title_hint = str((pdf.metadata or {}).get("title") or "").strip()
            finally:
                pdf.close()
        except Exception:
            title_hint = ""

        tmp_root = BASE_ROOT / ".runtime" / "temp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="omniform_epub_", dir=str(tmp_root)))
        try:
            html_path = workdir / "content.html"
            converted = self._pdf_html(job, src, html_path)
            if not converted.ok:
                return converted
            return self._html_to_epub(
                job, src, html_path, output, title_hint=title_hint
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    @staticmethod
    def _html_to_epub(job: Job, src: Path, html_path: Path,
                      output: Path, title_hint: str = "") -> Result:
        """把单文件 HTML（图片为 data URI）打包成最小可用的 EPUB 3。"""
        try:
            from bs4 import BeautifulSoup
            from lxml import etree
            from lxml import html as lxml_html
        except ImportError:
            return Result.failure(
                "PDF 转 EPUB 需要 beautifulsoup4 与 lxml，请先运行 安装依赖.bat / install.sh。"
            )

        try:
            soup = BeautifulSoup(
                html_path.read_text(encoding="utf-8", errors="replace"),
                "html.parser",
            )
        except Exception as exc:
            return Result.failure(f"读取 PDF 还原出的 HTML 失败：{exc}")

        for tag in soup(["script", "iframe", "object", "embed", "form", "input", "button"]):
            tag.decompose()
        for tag in soup.find_all(True):
            for attr in list(tag.attrs):
                value = tag.get(attr)
                if attr.lower().startswith("on"):
                    del tag.attrs[attr]
                elif isinstance(value, str) and value.strip().lower().startswith("javascript:"):
                    del tag.attrs[attr]

        images: list[tuple[str, bytes, str]] = []
        for index, img in enumerate(soup.find_all("img"), 1):
            source = str(img.get("src") or "")
            match = re.match(r"data:(image/[^;,]+);base64,(.*)", source, re.S)
            if not match:
                continue
            mime = match.group(1).lower()
            try:
                data = base64.b64decode(match.group(2))
            except Exception:
                continue
            ext = mimetypes.guess_extension(mime) or ".png"
            if ext == ".jpe":
                ext = ".jpg"
            name = f"img-{index:03d}{ext}"
            images.append((name, data, mime))
            img["src"] = f"../images/{name}"
            img.attrs.pop("srcset", None)

        styles = "\n".join(
            style.get_text() for style in soup.find_all("style")
        )
        body = soup.body or soup
        body_html = body.decode_contents()
        try:
            fragment = lxml_html.fragment_fromstring(
                body_html, create_parent="div"
            )
            body_xml = etree.tostring(
                fragment, encoding="unicode", method="xml"
            )
        except Exception:
            # 极端破损 HTML 退化为纯文本，保证 EPUB 仍能打开
            body_xml = f"<div><pre>{html_lib.escape(body.get_text())}</pre></div>"

        title = title_hint.strip() or src.stem or "OmniForm 文档"
        if not title_hint and soup.title and soup.title.get_text(strip=True):
            title = soup.title.get_text(strip=True)
        title = title[:200]
        book_id = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, str(src.resolve()))}"
        modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        escaped_title = html_lib.escape(title)
        css = styles.replace("]]>", "]]]]><![CDATA[>")

        chapter = f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN" lang="zh-CN">
<head><meta charset="utf-8"/><title>{escaped_title}</title>
<style type="text/css"><![CDATA[
{css}
body {{ margin: 0 5%; line-height: 1.65; }}
img {{ max-width: 100%; height: auto; }}
table {{ border-collapse: collapse; max-width: 100%; }}
td, th {{ border: 1px solid #999; padding: 3px 5px; }}
]]></style></head>
<body>{body_xml}</body></html>
"""
        nav = """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops"
      xml:lang="zh-CN" lang="zh-CN">
<head><meta charset="utf-8"/><title>目录</title></head>
<body><nav epub:type="toc" id="toc"><h1>目录</h1>
<ol><li><a href="text/chapter.xhtml">正文</a></li></ol>
</nav></body></html>
"""
        manifest_images = "\n".join(
            f'    <item id="img{index}" href="images/{name}" media-type="{mime}"/>'
            for index, (name, _data, mime) in enumerate(images, 1)
        )
        opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0"
         unique-identifier="bookid" xml:lang="zh-CN">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">{book_id}</dc:identifier>
    <dc:title>{escaped_title}</dc:title>
    <dc:language>zh-CN</dc:language>
    <meta property="dcterms:modified">{modified}</meta>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="chapter" href="text/chapter.xhtml" media-type="application/xhtml+xml"/>
{manifest_images}
  </manifest>
  <spine toc="ncx"><itemref idref="chapter"/></spine>
</package>
"""
        ncx = f"""<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
<head><meta name="dtb:uid" content="{book_id}"/></head>
<docTitle><text>{escaped_title}</text></docTitle>
<navMap><navPoint id="navpoint-1" playOrder="1">
<navLabel><text>正文</text></navLabel>
<content src="text/chapter.xhtml"/>
</navPoint></navMap></ncx>
"""
        container = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0"
 xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf"
      media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(output, "w") as zf:
                info = zipfile.ZipInfo("mimetype")
                info.compress_type = zipfile.ZIP_STORED
                zf.writestr(info, "application/epub+zip")
                zf.writestr("META-INF/container.xml", container,
                            zipfile.ZIP_DEFLATED)
                zf.writestr("OEBPS/content.opf", opf, zipfile.ZIP_DEFLATED)
                zf.writestr("OEBPS/nav.xhtml", nav, zipfile.ZIP_DEFLATED)
                zf.writestr("OEBPS/toc.ncx", ncx, zipfile.ZIP_DEFLATED)
                zf.writestr("OEBPS/text/chapter.xhtml", chapter,
                            zipfile.ZIP_DEFLATED)
                for name, data, _mime in images:
                    zf.writestr(f"OEBPS/images/{name}", data,
                                zipfile.ZIP_DEFLATED)
        except OSError as exc:
            return Result.failure(f"写入 EPUB 失败：{exc}")
        job.progress = 1.0
        return Result.success(output)

    @staticmethod
    def _epub_soup(src: Path):
        """读取 EPUB 的 OPF 与 spine，合并章节为一份 HTML soup。

        返回 ``(soup, title, error)``：成功时 error 为空；失败时 soup 为 None。
        这里只读取 ZIP 内的相对资源，拒绝绝对路径和 ``..`` 穿越。
        """
        import posixpath
        from xml.etree import ElementTree as ET

        try:
            from bs4 import BeautifulSoup
        except ImportError:
            return None, "", "EPUB 解析需要 beautifulsoup4，请先运行 安装依赖.bat / install.sh。"

        try:
            zf = zipfile.ZipFile(src)
        except (zipfile.BadZipFile, OSError):
            return None, "", "源文件不是有效的 EPUB（无法打开 ZIP 容器）。"
        with zf:
            names = set(zf.namelist())
            if "META-INF/container.xml" not in names:
                return None, "", "EPUB 缺少 META-INF/container.xml，不是有效的电子书。"
            try:
                container = ET.fromstring(zf.read("META-INF/container.xml"))
                rootfile = container.find(
                    ".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile"
                )
            except ET.ParseError:
                return None, "", "EPUB 的 container.xml 已损坏。"
            if rootfile is None or not rootfile.get("full-path"):
                return None, "", "EPUB 的 container.xml 没有指向 OPF 包文件。"
            opf_path = unquote(rootfile.get("full-path") or "")
            if opf_path not in names:
                return None, "", "EPUB 指向的 OPF 包文件不存在。"
            try:
                opf = ET.fromstring(zf.read(opf_path))
            except ET.ParseError:
                return None, "", "EPUB 的 OPF 包文件已损坏。"

            opf_ns = "http://www.idpf.org/2007/opf"
            dc_ns = "http://purl.org/dc/elements/1.1/"
            title = (opf.findtext(f".//{{{dc_ns}}}title") or "").strip()
            base = posixpath.dirname(opf_path)

            def member(rel: str, chapter_base: str = base) -> str | None:
                rel = unquote((rel or "").split("#", 1)[0].split("?", 1)[0])
                if not rel or rel.startswith(("/", "\\", "data:", "http:", "https:")):
                    return None
                full = posixpath.normpath(posixpath.join(chapter_base, rel))
                if full.startswith("../") or full not in names:
                    return None
                return full

            manifest: dict[str, tuple[str, str]] = {}
            for item in opf.findall(f".//{{{opf_ns}}}item"):
                item_id, href = item.get("id"), item.get("href")
                if not item_id or not href:
                    continue
                full = member(href)
                if full:
                    manifest[item_id] = (full, item.get("media-type") or "")
            spine = []
            for ref in opf.findall(f".//{{{opf_ns}}}spine/{{{opf_ns}}}itemref"):
                item = manifest.get(ref.get("idref") or "")
                if item and item[1] in ("application/xhtml+xml", "text/html"):
                    spine.append(item[0])
            if not spine:
                spine = [path for path, media in manifest.values()
                         if media in ("application/xhtml+xml", "text/html")]
            if not spine:
                return None, title, "EPUB 没有可读取的正文章节。"

            css_parts: list[str] = []
            chapters: list[tuple[str, object]] = []
            chapter_pos = {path: i for i, path in enumerate(spine)}
            for path in spine:
                try:
                    soup = BeautifulSoup(
                        zf.read(path).decode("utf-8", errors="replace"),
                        "html.parser",
                    )
                except (KeyError, OSError):
                    continue
                for tag in soup(["script", "iframe", "object", "embed", "form",
                                 "input", "button", "noscript"]):
                    tag.decompose()
                for style in soup.find_all("style"):
                    css_parts.append(style.get_text())
                    style.decompose()
                for link in list(soup.find_all("link")):
                    rel = [str(v).lower() for v in (link.get("rel") or [])]
                    if "stylesheet" not in rel:
                        continue
                    css_path = member(link.get("href") or "", posixpath.dirname(path))
                    if css_path:
                        css_parts.append(
                            zf.read(css_path).decode("utf-8", errors="replace")
                        )
                    link.decompose()
                for img in soup.find_all("img"):
                    source = str(img.get("src") or "").strip()
                    if not source.startswith("data:"):
                        asset = member(source, posixpath.dirname(path))
                        if asset:
                            mime = mimetypes.guess_type(asset)[0] or "application/octet-stream"
                            raw = zf.read(asset)
                            source = (
                                f"data:{mime};base64,"
                                f"{base64.b64encode(raw).decode('ascii')}"
                            )
                            img["src"] = source
                        else:
                            img.decompose()
                            continue
                    img.attrs.pop("srcset", None)
                    for attr in list(img.attrs):
                        if attr.lower().startswith("on"):
                            del img.attrs[attr]
                for anchor in soup.find_all("a"):
                    href = str(anchor.get("href") or "")
                    if not href or href.startswith("#"):
                        continue
                    target = member(href, posixpath.dirname(path))
                    if target is None:
                        continue
                    fragment = href.split("#", 1)[1] if "#" in href else ""
                    anchor["href"] = f"#epub-ch-{chapter_pos[target] + 1}"
                    if fragment:
                        anchor["href"] += f"#{fragment}"
                chapters.append((path, soup))
            if not chapters:
                return None, title, "EPUB 的章节都为空或无法读取。"

        combined = BeautifulSoup(
            "<!DOCTYPE html><html><head><meta charset=\"utf-8\"/></head>"
            "<body></body></html>",
            "html.parser",
        )
        if title:
            title_tag = combined.new_tag("title")
            title_tag.string = title
            combined.head.append(title_tag)
        style_tag = combined.new_tag("style")
        style_tag.string = "\n".join(css_parts) + """
body { margin: 0 6%; line-height: 1.7; color: #222; }
img { max-width: 100%; height: auto; }
table { border-collapse: collapse; max-width: 100%; }
td, th { border: 1px solid #999; padding: 3px 5px; }
section.epub-chapter + section.epub-chapter {
  border-top: 1px solid #ddd; margin-top: 2.2em; padding-top: 1.2em;
}
"""
        combined.head.append(style_tag)
        for _path, soup in chapters:
            index = chapter_pos[_path] + 1
            section = combined.new_tag("section")
            section["id"] = f"epub-ch-{index}"
            section["class"] = "epub-chapter"
            body = soup.body or soup
            for child in list(body.contents):
                section.append(child.extract())
            combined.body.append(section)
        return combined, title, ""

    def _epub_html(self, job: Job, src: Path, output: Path) -> Result:
        soup, _title, error = self._epub_soup(src)
        if soup is None:
            return Result.failure(error or "EPUB 解析失败。")
        job.progress = 0.8
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(str(soup), encoding="utf-8")
        return Result.success(output)

    def _epub_markdown(self, job: Job, src: Path, output: Path) -> Result:
        try:
            from bs4 import BeautifulSoup
            from markdownify import markdownify
        except ImportError:
            return Result.failure(
                "EPUB 转 Markdown 需要 beautifulsoup4 与 markdownify，"
                "请先运行 安装依赖.bat / install.sh。"
            )
        soup, _title, error = self._epub_soup(src)
        if soup is None:
            return Result.failure(error or "EPUB 解析失败。")
        body = BeautifulSoup(str(soup.body or soup), "html.parser")
        for img in body.find_all("img"):
            img.replace_with(img.get("alt") or "")
        text = markdownify(str(body), heading_style="ATX", bullets="-")
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if not text:
            return Result.failure("EPUB 中没有可导出的文字内容。")
        job.progress = 0.8
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
        return Result.success(output)

    def _epub_text(self, job: Job, src: Path, output: Path) -> Result:
        soup, _title, error = self._epub_soup(src)
        if soup is None:
            return Result.failure(error or "EPUB 解析失败。")
        body = soup.body or soup
        lines = [
            line.strip() for line in body.get_text("\n", strip=True).splitlines()
            if line.strip()
        ]
        text = "\n".join(lines).strip()
        if not text:
            return Result.failure("EPUB 中没有可导出的文字内容。")
        job.progress = 0.8
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text + "\n", encoding="utf-8")
        return Result.success(output)

    def _epub_to_office(self, job: Job, src: Path, output: Path,
                        target_ext: str) -> Result:
        """EPUB → PDF/docx：先合并成单文件 HTML，再交给 LibreOffice。"""
        from paths import BASE_ROOT

        tmp_root = BASE_ROOT / ".runtime" / "temp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="omniform_epub_in_", dir=str(tmp_root)))
        try:
            html_path = workdir / "book.html"
            converted = self._epub_html(job, src, html_path)
            if not converted.ok:
                return converted
            return self.convert_office_to(job, html_path, output, target_ext)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    @staticmethod
    def _pdf_iter_paragraphs(container):
        """遍历段落：正文 + 表格（含单元格里的嵌套表格）。"""
        yield from container.paragraphs
        for table in container.tables:
            for row in table.rows:
                for cell in row.cells:
                    yield from DocumentEngine._pdf_iter_paragraphs(cell)

    @staticmethod
    def _is_cjk_char(ch: str) -> bool:
        code = ord(ch)
        return (
            0x3400 <= code <= 0x9FFF          # 汉字
            or 0xF900 <= code <= 0xFAFF       # 兼容汉字
            or 0x2E80 <= code <= 0x2FDF       # 部首码位（PDF 写坏的汉字，待还原）
            or 0x3000 <= code <= 0x303F       # 中文标点（、。「」等）
            or 0xFF00 <= code <= 0xFFEF       # 全角字符
        )

    @staticmethod
    def _fix_pdf_text(text: str) -> str:
        """把 PDF 文本里的「部首码位」还原成正常汉字。

        PDF 生成器（尤其 macOS 系导出）写坏的 ToUnicode 表会把一部分汉字记成
        部首码位：``民`` → ``⺠``(U+2EA0)、``革`` → ``⾰``(U+2FB0)、``一`` →
        ``⼀``(U+2F00)。这些码位在正文字体里按「部首形」排版 —— 字面只有汉字
        的六七成、基线下沉，于是同一句里看着「有字大、有字小」，而 PDF 原稿
        的视觉大小是一致的（PDF 里走的是字形轮廓，跟码位无关）。

        康熙部首（U+2F00–U+2FDF）有 NFKC 兼容分解，直接归一；
        CJK 部首补充（U+2E80–U+2EFF）没有分解，只能查 :data:`_RADICAL_SUPP`，
        查不到的原样保留 —— 宁可不动，也不要把字改错。
        """
        if not text:
            return text
        if not any(0x2E80 <= ord(ch) <= 0x2FDF for ch in text):
            return text
        out: list[str] = []
        for ch in text:
            code = ord(ch)
            if 0x2F00 <= code <= 0x2FDF:
                folded = unicodedata.normalize("NFKC", ch)
                out.append(folded if len(folded) == 1 else ch)
            elif 0x2E80 <= code <= 0x2EFF:
                out.append(_RADICAL_SUPP.get(ch, ch))
            else:
                out.append(ch)
        return "".join(out)

    @staticmethod
    def _clean_font_name(raw: str) -> str:
        """把 PDF 里的字体名收成 Word 认识的字体名，认不出就返回空串。

        PDF 里的名字长这样：``ABCDEF+SimSun``、``SimHei,Bold``、
        ``FangSong_GB2312``、``FZShuSong-Z01``。前三个能映射到 Word 的中文字体，
        最后一个（方正、汉仪这类厂商名）本机多半没装，不硬填 —— 填了 Word 也会
        再回退一次，不如交给兜底字体。
        """
        name = re.sub(r"^[A-Z]{6}\+", "", (raw or "").strip())
        # roman 不在后缀表里：「Times New Roman」会被剥成「Times New」，
        # 写进 docx 就成了另一个字体（Word 会再回退一次，字形全变）。
        # Times 系列靠下面的别名表归组，不在这里剥。
        name = re.sub(
            r"(?i)[,\s\-_]+(bold|italic|oblique|regular|light|medium|"
            r"black|semibold|heavy|thin|book)\b.*$",
            "",
            name,
        ).strip()
        if not name:
            return ""
        key = re.sub(r"[\s\-_]", "", name).lower()
        # 用户选过的映射优先于内置别名表：他可能特意选了「用思源宋体」这类
        # 与默认不同的方案，内置表不该反过来盖掉他的选择。
        override = _FONT_OVERRIDES.get(key)
        if override:
            return override
        return _FONT_ALIASES.get(key, "")

    @staticmethod
    def _pdf_main_fonts(src: Path) -> tuple[str, str]:
        """按字符数统计 PDF 里中日韩字与西文字各自最常用的字体。

        返回 ``(中文字体, 西文字体)``；PDF 里读不到可识别字体时都退回「宋体」。
        数字常用的是同一个中文字体（宋体自带数字字形），这时两者相同，Word 里
        数字与汉字才是一个视觉高度。
        """
        fallback = ("宋体", "宋体")
        try:
            import pymupdf as fitz
        except ImportError:                      # pragma: no cover - 老环境
            try:
                import fitz  # type: ignore
            except ImportError:
                return fallback
        cjk: dict[str, int] = {}
        latin: dict[str, int] = {}
        try:
            document = fitz.open(str(src))
            try:
                for page in document:
                    blocks = page.get_text("dict").get("blocks", [])
                    for block in blocks:
                        for line in block.get("lines", []):
                            for span in line.get("spans", []):
                                name = DocumentEngine._clean_font_name(
                                    span.get("font") or ""
                                )
                                if not name:
                                    continue
                                text = span.get("text") or ""
                                han = sum(
                                    1 for ch in text
                                    if DocumentEngine._is_cjk_char(ch)
                                )
                                west = sum(
                                    1 for ch in text
                                    if ch.isalnum()
                                    and not DocumentEngine._is_cjk_char(ch)
                                )
                                if han:
                                    cjk[name] = cjk.get(name, 0) + han
                                if west:
                                    latin[name] = latin.get(name, 0) + west
            finally:
                document.close()
        except Exception:
            return fallback
        cjk_font = max(cjk.items(), key=lambda kv: kv[1])[0] if cjk else fallback[0]
        latin_font = max(latin.items(), key=lambda kv: kv[1])[0] \
            if latin else cjk_font
        return cjk_font, latin_font

    @staticmethod
    def _normalize_pdf_docx(
        docx_path: Path, pdf_path: Path | None = None
    ) -> dict[str, int]:
        """抹平 PDF→docx 里同一句话内部的字号抖动与补位制表符。

        PDF 里同一视觉行的正文常被拆成多个 span：字体子集不同、字重不同，或者
        生成器把字号写成 10.5 / 10.48 这类抖动值。pdf2docx 按 span 各自
        ``round(size*2)/2`` 量化再写 run，于是 Word 里同一句话会出现 10pt 与
        10.5pt 交替，肉眼就是「几个字忽然变大」；为了补回 span 之间的水平空隙，
        它还会在这些 run 之间插 ``\\t``，中文正文里就多出莫名其妙的宽空格。

        处理口径：
        - 字号：按字符数加权取段落主字号（0.5pt 一档），差 0.5pt 以内的 run 统一
          到主字号，并清掉 pdf2docx 为补偿取整写的字符缩放 ``w:w``，
          同步 ``w:szCs``；差异更大的（行内小标题、引用）保持原样，上下标跳过。
        - 制表符：只删「两侧都是中日韩字符」的纯 ``\\t`` run（中文排版不需要空格），
          拉丁文本里的 tab 一律保留。

        返回 ``{"sizes": 改写 run 数, "tabs": 删除 run 数, "fonts": 补字体数,
        "radicals": 还原部首数}``；
        失败时返回全 0，不影响已经转出来的正文。
        """
        counts = {"sizes": 0, "tabs": 0, "fonts": 0, "radicals": 0}
        if pdf_path is not None:
            cjk_font, latin_font = DocumentEngine._pdf_main_fonts(pdf_path)
        else:
            cjk_font, latin_font = "宋体", "宋体"
        try:
            from docx import Document
            from docx.oxml import OxmlElement
            from docx.oxml.ns import qn
            from docx.shared import Pt
        except ImportError:
            return counts
        try:
            document = Document(str(docx_path))
        except Exception:
            return counts

        def run_pt(run) -> float | None:
            size = run.font.size
            if size is None:
                return None
            return round(float(size.pt) * 2) / 2.0

        changed = False
        for para in DocumentEngine._pdf_iter_paragraphs(document):
            runs = list(para.runs)

            # —— 0. 部首码位还原（最先做）——
            # PDF 的 ToUnicode 把「民」「革」「一」这类字写成部首码位，
            # Word 按部首字形排版 —— 字面更矮、基线上移，同一段里就成了
            # 「有字大、有字小」。先把码位换回正常汉字，后面按中日韩字符
            # 判断的制表符清理也才认得这些字。只改 w:t 文本，
            # 不动 tab / br / 图片等其它子元素。
            for run in runs:
                for node in run._element.findall(qn("w:t")):
                    text = node.text or ""
                    fixed = DocumentEngine._fix_pdf_text(text)
                    if fixed != text:
                        node.text = fixed
                        counts["radicals"] += 1
                        changed = True

            # —— 1. 段内字号归一 ——
            weights: dict[float, int] = {}
            for run in runs:
                if run.font.superscript or run.font.subscript:
                    continue
                pt = run_pt(run)
                if pt is None or not run.text.strip():
                    continue
                weights[pt] = weights.get(pt, 0) + len(run.text)
            # 字号全段一致时也要走一遍：个别 run 可能带着 pdf2docx 的字符缩放
            # 补偿（字高相同、字宽不同），同样是「看着不齐」的来源。
            if weights:
                main = max(weights.items(), key=lambda kv: (kv[1], -kv[0]))[0]
                for run in runs:
                    if run.font.superscript or run.font.subscript:
                        continue
                    pt = run_pt(run)
                    if pt is None or abs(pt - main) > 0.5:
                        continue
                    rpr = run._element.rPr
                    if pt != main:
                        run.font.size = Pt(main)
                        counts["sizes"] += 1
                        changed = True
                    if rpr is None:
                        continue
                    # 取整补偿用的字符缩放会让字宽继续抖动，统一清掉
                    scale = rpr.find(qn("w:w"))
                    if scale is not None:
                        rpr.remove(scale)
                        counts["sizes"] += 1
                        changed = True
                    szcs = rpr.find(qn("w:szCs"))
                    if szcs is not None:
                        szcs.set(qn("w:val"), str(int(round(main * 2))))

            # —— 2. 中文之间的补位制表符 ——
            for index, run in enumerate(runs):
                text = run.text
                if "\t" not in text or set(text) - {"\t", " ", "\u3000"}:
                    continue
                prev = next(
                    (r for r in reversed(runs[:index]) if r.text), None
                )
                nxt = next((r for r in runs[index + 1:] if r.text), None)
                if prev is None or nxt is None:
                    continue
                if DocumentEngine._is_cjk_char(prev.text[-1]) and \
                        DocumentEngine._is_cjk_char(nxt.text[0]):
                    run._element.getparent().remove(run._element)
                    counts["tabs"] += 1
                    changed = True

            # —— 2b. 同一个 run 内部的补位制表符 ——
            # 「、\t赓续」这种情况制表符和汉字在同一个 run 里，删整个 run 会把
            # 内容一起删掉，只能按字符剥：左右邻都是中日韩字/中文标点时去掉。
            for index, run in enumerate(runs):
                if run._element.getparent() is None:   # 上一步已被删掉
                    continue
                text = run.text
                if "\t" not in text:
                    continue
                kids = [c for c in run._element if c.tag != qn("w:rPr")]
                # 只动纯文本 + 制表符的 run；带图片、换行、域代码的一律不碰
                if not kids or any(
                    c.tag not in (qn("w:t"), qn("w:tab")) for c in kids
                ):
                    continue
                prev_char = ""
                for r in reversed(runs[:index]):
                    if r.text:
                        prev_char = r.text[-1]
                        break
                nxt_char = ""
                for r in runs[index + 1:]:
                    if r.text:
                        nxt_char = r.text[0]
                        break
                kept: list[str] = []
                for pos, ch in enumerate(text):
                    if ch == "\t":
                        left = text[pos - 1] if pos else prev_char
                        right = text[pos + 1] if pos + 1 < len(text) else nxt_char
                        if left and right and DocumentEngine._is_cjk_char(left) \
                                and DocumentEngine._is_cjk_char(right):
                            continue
                    kept.append(ch)
                cleaned = "".join(kept)
                if cleaned != text:
                    run.text = cleaned
                    counts["tabs"] += 1
                    changed = True

            # —— 3. 列表编号（1. / （1） / ① / 一、 等）——
            # 中文列表的编号在 PDF 里常比正文小半档到一档，pdf2docx 又不会替它
            # 回正，于是「1.」看着比后面的汉字小一圈；编号后面还留着补位制表符，
            # 表现为编号与正文之间一个大空隙。编号不一定在段首——pdf2docx 常把
            # 连续几条并进同一个段落——所以段内每个 run 都要看。只对中日韩段落
            # 动手，英文列表不碰。
            if weights and runs:
                cjk = sum(1 for ch in para.text
                          if DocumentEngine._is_cjk_char(ch))
                visible = sum(1 for ch in para.text if not ch.isspace())
                if visible and cjk / visible >= 0.5:
                    main = max(weights.items(), key=lambda kv: (kv[1], -kv[0]))[0]
                    fonts: dict[str, int] = {}
                    for run in runs:
                        rpr = run._element.rPr
                        rf = rpr.find(qn("w:rFonts")) if rpr is not None else None
                        name = rf.get(qn("w:eastAsia")) if rf is not None else None
                        if name and run.text.strip():
                            fonts[name] = fonts.get(name, 0) + len(run.text)
                    main_font = max(fonts.items(), key=lambda kv: kv[1])[0] \
                        if fonts else None
                    for index, run in enumerate(runs):
                        if run._element.getparent() is None:
                            continue
                        if not run.text.strip() or not _LIST_NUMBER.match(run.text):
                            continue
                        # 编号后面要跟中文，才当列表编号处理（排除「2023.」之类）；
                        # 中间可能还夹着纯空白 run，跳过它们再判断
                        after = next(
                            (r for r in runs[index + 1:]
                             if r.text and r.text.strip()), None
                        )
                        if after is None or not \
                                DocumentEngine._is_cjk_char(after.text[0]):
                            continue
                        head_pt = run_pt(run)
                        if head_pt is not None and head_pt < main \
                                and main - head_pt <= 3.0:
                            run.font.size = Pt(main)
                            counts["sizes"] += 1
                            changed = True
                        # 编号用西文字体渲染时，数字的字面高度本就比汉字矮，
                        # 统一成段内主字体后视觉才齐
                        if main_font:
                            rpr = run._element.get_or_add_rPr()
                            rf = rpr.find(qn("w:rFonts"))
                            if rf is None:
                                rf = OxmlElement("w:rFonts")
                                rpr.append(rf)
                            for attr in ("w:ascii", "w:hAnsi"):
                                if rf.get(qn(attr)) != main_font:
                                    rf.set(qn(attr), main_font)
                                    changed = True
                        # 编号与正文之间的补位空白
                        gap = runs[index + 1] if index + 1 < len(runs) else None
                        if gap is not None and gap.text \
                                and not gap.text.strip("\t \u3000"):
                            tail = next((r for r in runs[index + 2:] if r.text), None)
                            if tail is not None and \
                                    DocumentEngine._is_cjk_char(tail.text[0]):
                                gap._element.getparent().remove(gap._element)
                                counts["tabs"] += 1
                                changed = True

            # —— 4. 空字体名补齐 ——
            # pdf2docx 碰到子集字体（ABCDEF+SimSun）解析不出名字时，会写成
            # <w:rFonts w:ascii="" w:hAnsi="" w:eastAsia=""/>。空串会覆盖
            # docDefaults 里的主题字体，Word 只能回退到内置默认，于是数字走西文
            # 字体、汉字走宋体，同一个字号也不是同一个视觉高度 —— 这是「字体
            # 大小不一致」最隐蔽的一种。空值按 PDF 里的真实字体补回来。
            for run in runs:
                if run._element.getparent() is None:
                    continue
                rpr = run._element.get_or_add_rPr()
                rf = rpr.find(qn("w:rFonts"))
                if rf is None:
                    rf = OxmlElement("w:rFonts")
                    style = rpr.find(qn("w:rStyle"))
                    if style is None:
                        rpr.insert(0, rf)
                    else:
                        style.addnext(rf)
                for attr, value in (
                    ("w:ascii", latin_font),
                    ("w:hAnsi", latin_font),
                    ("w:eastAsia", cjk_font),
                ):
                    if not (rf.get(qn(attr)) or "").strip():
                        rf.set(qn(attr), value)
                        counts["fonts"] += 1
                        changed = True

        if changed:
            try:
                document.save(str(docx_path))
            except Exception:
                return {"sizes": 0, "tabs": 0, "fonts": 0, "radicals": 0}
        return counts

    def _pdf_to_docx(self, src: Path, output: Path) -> Result:
        try:
            Pdf2Docx = _load_pdf2docx().Converter
        except ImportError:
            return Result.failure(
                "缺少 PDF→Word 支持库 pdf2docx，请先运行 安装依赖.bat / install.sh 安装依赖。"
            )
        try:
            cv = Pdf2Docx(str(src))
        except Exception as exc:          # noqa: BLE001 - 坏 PDF / 加密 PDF / 非 PDF
            return Result.failure(
                f"无法读取这个 PDF（文件可能损坏、加密或不是 PDF）：{exc}"
            )
        try:
            cv.convert(str(output))
        except Exception as exc:          # noqa: BLE001 - 解析中途失败也要给出原因
            return Result.failure(f"PDF 转 Word 失败：{exc}")
        finally:
            cv.close()
        # 抹平 span 拆分带来的字号抖动与中文之间的补位制表符（见函数注释）
        self._normalize_pdf_docx(output, src)
        # pdf2docx 只还原段落/表格，不认 Word 标题样式；PDF 自带大纲时补回
        # Heading 1..6。失败不影响正文转换，标题只是增强信息。
        self._restore_headings(src, output)
        return Result.success(output)

    @staticmethod
    def _restore_headings(pdf_path: Path, docx_path: Path) -> int:
        """按 PDF 大纲给 docx 段落回填 Heading 样式，返回命中的标题数。

        PDF 没有 Word 的样式名，但 Word/LibreOffice 导出时通常带书签大纲，
        这是比字号启发式更可靠的层级来源；没有大纲就保持原样。
        """
        try:
            try:
                import pymupdf as fitz
            except ImportError:
                import fitz  # type: ignore
            from docx import Document
        except ImportError:
            return 0

        try:
            pdf = fitz.open(str(pdf_path))
            try:
                toc = pdf.get_toc(simple=True) or []
            finally:
                pdf.close()
        except Exception:
            return 0
        if not toc:
            return 0

        import re

        def norm(text: str) -> str:
            return re.sub(r"\s+", "", text or "")

        try:
            doc = Document(str(docx_path))
        except Exception:
            return 0

        paragraphs = list(doc.paragraphs)
        used: set[int] = set()
        restored = 0
        for level, title, _page in toc:
            target = norm(str(title))
            if not target:
                continue
            match = None
            for index, para in enumerate(paragraphs):
                if index in used:
                    continue
                if norm(para.text) == target:
                    match = (index, para)
                    break
            if match is None:
                continue
            index, para = match
            used.add(index)
            style_name = f"Heading {max(1, min(6, int(level)))}"
            try:
                para.style = doc.styles[style_name]
            except (KeyError, ValueError):
                continue
            # pdf2docx 会把标题文字拆成多个加粗 run；标题样式本身已加粗，
            # 保留 run 级 bold 只会让 docx→Markdown 多出一堆 ** 包裹。
            for run in para.runs:
                run.bold = None
                run.italic = None
            restored += 1

        if restored:
            try:
                doc.save(str(docx_path))
            except Exception:
                return 0
        return restored

    def _docx_to_pdf(self, job: Job, src: Path, output: Path,
                     preset: dict | None = None) -> Result:
        # 先确认确实是 Word 文档：损坏文件/任意文本即使被 LibreOffice 当纯文本“成功”导出，
        # 也不是用户要的 docx → pdf，这里提前拦下
        if not _is_real_docx(src):
            return Result.failure(
                "源文件不是有效的 docx 文档（缺少 Word 正文结构），无法转换为 PDF。"
            )
        # 有目录域的话自己重建（见 docx_toc 模块说明）：LibreOffice 无头导出
        # 不会刷新目录索引，原样导出会得到一块空白或一串过期页码。
        toc_mode = str((preset or {}).get("toc") or "auto").lower()
        if toc_mode != "keep":
            rebuilt = self._docx_toc_pdf(job, src, output)
            if rebuilt is not None:
                return rebuilt
        return self._libreoffice_pdf(job, src, output, label="docx → pdf")

    def _docx_toc_pdf(self, job: Job, src: Path, output: Path) -> Result | None:
        """重建目录并导出 PDF；文档里没有目录域时返回 None，交给普通路径。"""
        from . import docx_toc

        try:
            planned = docx_toc.plan(src)
        except Exception:            # noqa: BLE001 - 扫描失败就退回普通导出
            return None
        if not planned.spec.found:
            return None
        headings = planned.headings

        from paths import BASE_ROOT

        tmp_root = BASE_ROOT / ".runtime" / "temp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="omniform_toc_", dir=str(tmp_root)))
        try:
            if not headings:
                # 目录域存在但没有任何标题可入目录：把域清掉，避免留一块空白，
                # 并在结果里说明，别让用户以为目录“没生成”。
                stripped = workdir / f"{src.stem}_notoc.docx"
                docx_toc.write_with_entries(src, stripped, planned.spec, [], [])
                done = self._libreoffice_pdf(job, stripped, output, label="docx → pdf")
                return done

            pages = [1] * len(headings)
            last_pdf: Path | None = None
            for round_no in range(3):
                staged = workdir / f"{src.stem}_toc{round_no}.docx"
                staging_pdf = workdir / f"{src.stem}_toc{round_no}.pdf"
                docx_toc.write_with_entries(src, staged, planned.spec, headings, pages)
                converted = self._libreoffice_pdf(
                    job, staged, staging_pdf, label="docx → pdf")
                if not converted.ok:
                    return converted
                last_pdf = staging_pdf
                fresh = docx_toc.locate_pages(staging_pdf, headings)
                if round_no > 0 and fresh == pages:
                    break
                pages = fresh
                job.progress = 0.6 + 0.1 * (round_no + 1)
            if last_pdf is None or not last_pdf.is_file():
                return Result.failure("目录重建没有产出 PDF。")
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(last_pdf), str(output))
            return Result.success(output)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def convert_office_to_pdf(self, job: Job, src: Path, output: Path) -> Result:
        """Office/ODF/RTF/TXT/HTML → PDF，统一走 LibreOffice。

        与 docx 的差别只在入口校验：这些格式没有 OOXML 正文结构可查，
        真实格式已由探测器确认，直接把文件交给 LibreOffice。
        """
        return self.convert_office_to(job, src, output, "pdf")

    def convert_office_to(self, job: Job, src: Path, output: Path,
                          target_ext: str, timeout: float = 180.0) -> Result:
        """Office/ODF/RTF/TXT/HTML → PDF/docx，统一走 LibreOffice。

        timeout 可放宽：打印要先排版再送打印机，链条更长，值得比普通转换多等一会。
        """
        ext = src.suffix.lower().lstrip(".") or "office"
        return self._libreoffice_export(
            job, src, output, target_ext, label=f"{ext} → {target_ext}",
            timeout=timeout,
        )

    def convert_office_to_images(self, job: Job, src: Path, output: Path,
                                 image_ext: str) -> Result:
        """演示文稿逐页转图：LibreOffice → 临时 PDF → PyMuPDF 按页导出。

        直接让 LibreOffice 导出 png 通常只得到第一页；先转 PDF 再逐页渲染，
        页数、清晰度和 JPG/PNG 质量都可控，也复用已有的 PDF 光栅化能力。
        """
        image_ext = image_ext.lower()
        if image_ext not in ("png", "jpg"):
            return Result.failure(f"不支持逐页导出为 {image_ext}")

        from paths import BASE_ROOT

        tmp_root = BASE_ROOT / ".runtime" / "temp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="omniform_slides_", dir=str(tmp_root)))
        pdf = workdir / f"{src.stem}.pdf"
        try:
            converted = self.convert_office_to(job, src, pdf, "pdf")
            if not converted.ok:
                return converted
            if not pdf.is_file() or pdf.stat().st_size == 0:
                return Result.failure("演示文稿转 PDF 后没有产物，无法逐页转图。")
            job.progress = 0.8
            return self._render_pdf_images(job, pdf, output, image_ext, 0.8)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

    def _render_pdf_images(self, job: Job, pdf: Path, output: Path,
                           image_ext: str, start_progress: float) -> Result:
        """把 PDF 每一页渲染成 PNG/JPG，输出目录内按 -p01 编号。"""
        try:
            try:
                import pymupdf as fitz  # PyMuPDF 1.24+ 推荐入口
            except ImportError:
                import fitz  # 旧版兼容
        except ImportError:
            return Result.failure(
                "演示文稿逐页转图需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。"
            )

        doc = fitz.open(str(pdf))
        try:
            if doc.needs_pass:
                return Result.failure("演示文稿导出的 PDF 已加密，无法逐页转图。")
            total = doc.page_count
            if total == 0:
                return Result.failure("演示文稿没有可导出的页面。")

            output.mkdir(parents=True, exist_ok=True)
            stem = pdf.stem
            for i in range(total):
                page = doc.load_page(i)
                pix = page.get_pixmap(matrix=fitz.Matrix(150 / 72, 150 / 72), alpha=False)
                target = output / f"{stem}-p{i + 1:02d}.{image_ext}"
                if image_ext == "jpg":
                    pix.save(str(target), jpg_quality=90)
                else:
                    pix.save(str(target))
                job.progress = start_progress + (1 - start_progress) * (i + 1) / total
        finally:
            doc.close()
        return Result.success(output)

    def convert_svg_to_png(self, job: Job, src: Path, output: Path) -> Result:
        """SVG → PNG：优先 LibreOffice Draw，缺失或失败时用 PyMuPDF 内置渲染。

        MuPDF 自带 SVG 解释器，所以没装 LibreOffice 的机器也能出图；
        两条路都不用引入 Cairo，跨平台依赖不变。
        """
        return self._svg_export(job, src, output, "png")

    def _svg_export(self, job: Job, src: Path, output: Path,
                    target_ext: str) -> Result:
        """SVG 渲染两条路：LibreOffice 优先，内置渲染兜底。"""
        label = f"svg → {target_ext}"
        lo_error = ""
        if _find_soffice() is not None:
            result = self._libreoffice_export(job, src, output, target_ext,
                                              label=label)
            if result.ok:
                return result
            lo_error = result.error or ""

        builtin = self._svg_render_builtin(job, src, output, target_ext)
        if builtin.ok:
            return builtin
        if lo_error:
            return Result.failure(
                f"{label} 转换失败：LibreOffice 报「{lo_error}」，"
                f"内置渲染报「{builtin.error}」。",
                code="engine.svg_render_failed",
                params={"label": label, "libreoffice": lo_error,
                        "builtin": builtin.error or ""})
        return builtin

    def _svg_render_builtin(self, job: Job, src: Path, output: Path,
                            target_ext: str) -> Result:
        """用 PyMuPDF 的 SVG 解释器渲染，不依赖任何外部程序。"""
        try:
            try:
                import pymupdf as fitz  # type: ignore
            except ImportError:
                import fitz  # type: ignore
        except ImportError:
            return Result.failure(
                "SVG 渲染需要 PyMuPDF，请先运行 安装依赖.bat / install.sh。",
                code="engine.pymupdf_missing")

        try:
            doc = fitz.open(str(src))
        except Exception as exc:
            return Result.failure(
                f"内置渲染无法解析这个 SVG：{exc}",
                code="engine.svg_render_failed",
                params={"label": f"svg → {target_ext}", "detail": exc})

        try:
            if doc.page_count < 1:
                return Result.failure(
                    "这个 SVG 里没有可渲染的页面。",
                    code="engine.svg_render_failed")
            job.progress = 0.3
            output.parent.mkdir(parents=True, exist_ok=True)
            if target_ext == "pdf":
                output.write_bytes(doc.convert_to_pdf())
            else:
                raw_dpi = (job.preset or {}).get("dpi") or "150"
                try:
                    dpi = int(str(raw_dpi))
                except ValueError:
                    return Result.failure(f"渲染精度必须是整数，当前：{raw_dpi}")
                if dpi < 36 or dpi > 1200:
                    return Result.failure("渲染精度需在 36-1200 DPI 之间。")
                pix = doc.load_page(0).get_pixmap(dpi=dpi, alpha=False)
                pix.save(str(output))
            job.progress = 0.95
        finally:
            doc.close()

        if not output.exists() or output.stat().st_size == 0:
            return Result.failure("内置渲染没有产出内容。",
                                  code="engine.svg_render_failed")
        return Result.success(output)

    def convert_svg_to_pdf(self, job: Job, src: Path, output: Path) -> Result:
        return self._svg_export(job, src, output, "pdf")

    def _libreoffice_pdf(self, job: Job, src: Path, output: Path,
                         label: str) -> Result:
        return self._libreoffice_export(job, src, output, "pdf", label=label)

    def _libreoffice_export(self, job: Job, src: Path, output: Path,
                            target_ext: str, label: str,
                            timeout: float = 180.0) -> Result:
        exe = _find_soffice()
        if exe is None:
            return Result.failure(
                f"未找到 LibreOffice（{label} 需要它）：请安装 LibreOffice，"
                "或将便携版放到工程 tools/libreoffice/，或设置 SOFFICE_PATH 环境变量。",
                code="engine.libreoffice_missing",
                params={"label": label},
            )

        from paths import BASE_ROOT

        root = BASE_ROOT
        tmp_root = root / ".runtime" / "temp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="omniform_lo_", dir=str(tmp_root)))
        profile = root / ".runtime" / "lo_profile"
        profile.mkdir(parents=True, exist_ok=True)

        # 子进程的临时目录也指向工程内；用户配置隔离到工程 .runtime，不写系统用户目录
        env = os.environ.copy()
        env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(workdir)
        # HTML/TXT 由 Writer/Web 载入，直接写 docx 需要显式指定导出过滤器；
        # 只写 "docx" 会报 "no export filter"。xlsx 同理（Calc 的过滤器名单独给）。
        convert_to = {
            "docx": "docx:MS Word 2007 XML",
            "xlsx": "xlsx:Calc MS Excel 2007 XML",
        }.get(target_ext, target_ext)
        cmd = [
            str(exe),
            "--headless", "--norestore", "--nolockcheck", "--nodefault",
            "--nofirststartwizard",
            f"-env:UserInstallation={profile.as_uri()}",
            "--convert-to", convert_to,
            "--outdir", str(workdir),
            str(src),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            job.progress = 0.15
            with _soffice_run_lock(root):
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=timeout, env=env,
                    creationflags=creationflags,
                )
            job.progress = 0.85

            produced = next(
                (p for p in workdir.glob(f"*.{target_ext}") if p.is_file()), None
            )
            if produced is None or produced.stat().st_size == 0:
                detail = _clean_detail(proc.stderr or proc.stdout)
                return Result.failure(
                    f"{label} 转换失败：{detail}",
                    code="engine.soffice_convert_failed",
                    params={"label": label, "detail": detail})

            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(produced), str(output))
            return Result.success(output)
        except TimeoutError:
            return Result.failure(
                "LibreOffice 正被其他任务占用，等待超时，请稍后重试。",
                code="engine.soffice_busy")
        except subprocess.TimeoutExpired:
            return Result.failure(
                f"LibreOffice 转换超时（{label} 超过 {int(timeout)} 秒），请检查文档是否过大或损坏。",
                code="document.libreoffice_timeout",
                params={"source": label, "seconds": int(timeout)})
        except OSError as exc:
            return Result.failure(
                f"无法启动 LibreOffice：{exc}",
                code="io.engine_start_failed",
                params={"engine": "LibreOffice",
                        "error": _clean_detail(str(exc))})
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
