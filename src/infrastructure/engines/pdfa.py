"""PDF/A 归档：Ghostscript 转换 + 交付前自检。

为什么必须靠 Ghostscript：PDF/A 要求 XMP 里声明 pdfaid 分部、带 OutputIntent 的
ICC 输出意图、字体全部嵌入。PyMuPDF 能写 XMP，但做不了字体重嵌入与色彩空间
转换，直接改元数据就自称 PDF/A 是骗人的——那些文件在 veraPDF 下仍是不合规。
所以这里只做两件事：调 Ghostscript 真转，转完把自检结果如实报出来。

自检不代替合规认证（那要靠 veraPDF），但它能回答用户真正关心的问题：
这份产物到底有没有 OutputIntent、字体有没有漏嵌、XMP 里写没写 pdfaid。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Windows 上不要弹控制台窗口
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_GS_NAMES_WIN = ("gswin64c.exe", "gswin32c.exe", "gswin64c", "gs.exe")
_WS_NAMES_POSIX = ("gs", "gswin64c")

# Ghostscript 各版本把 ICC 放在不同层，按命中率排序
_ICC_CANDIDATES = (
    ("ICCProfiles", "default_rgb.icc"),
    ("ICCProfiles", "srgb.icc"),
    ("iccprofiles", "default_rgb.icc"),
    ("iccprofiles", "srgb.icc"),
    ("lib", "iccprofiles", "default_rgb.icc"),
    ("share", "ghostscript", "iccprofiles", "default_rgb.icc"),
    # Debian/Ubuntu 把 ICC 单独放在 color 目录，不在 ghostscript 目录下；
    # 少了这三行就只能靠全盘 rglob，真机上抓到的是 pip 包里的 profile。
    ("share", "color", "icc", "ghostscript", "default_rgb.icc"),
    ("share", "color", "icc", "ghostscript", "srgb.icc"),
    ("share", "color", "icc", "ghostscript", "esrgb.icc"),
)

# 全盘 rglob 兜底要跳过的目录：第三方 Python 包也自带 sRGB2014.icc，拿它当
# 输出意图虽然能用，但结果随环境漂移，不如如实报「找不到 ICC」。
_ICC_SKIP_PARTS = ("dist-packages", "site-packages", "node_modules", ".git")

# Ghostscript 官方 PDFA_def.ps 的精简骨架：把 sRGB 作为 GTS_PDFA1 输出意图挂到
# 目录上。没有它，`-dPDFA` 只在 XMP 写 pdfaid，产物缺 OutputIntent。
_PDFA_DEF = """%!
/ICCProfile ({icc}) def
[ /Title (OmniForm PDF/A) /DOCINFO pdfmark
[/_objdef {{icc_PDFA}} /type /stream /OBJ pdfmark
[{{icc_PDFA}} <</N 3>> /PUT pdfmark
[{{icc_PDFA}} ICCProfile (r) file /PUT pdfmark
[/_objdef {{OutputIntent_PDFA}} /type /dict /OBJ pdfmark
[{{OutputIntent_PDFA}} << /S /GTS_PDFA1 /Type /OutputIntent
   /DestOutputProfile {{icc_PDFA}} /OutputConditionIdentifier (sRGB) >> /PUT pdfmark
[{{Catalog}} <</OutputIntents [ {{OutputIntent_PDFA}} ]>> /PUT pdfmark
"""


def find_ghostscript(root: Path | None = None) -> Path | None:
    """按优先级定位 Ghostscript：GS_PATH → 可写根/包内 tools/ghostscript/ → PATH。"""
    from paths import tool_roots

    bases = [Path(root)] if root is not None else tool_roots()
    names = _GS_NAMES_WIN if os.name == "nt" else _WS_NAMES_POSIX
    candidates: list[Path] = []

    env_path = os.environ.get("GS_PATH")
    if env_path:
        p = Path(env_path)
        if p.is_dir():
            candidates.extend(p / n for n in names)
            candidates.append(p / "bin" / names[0])
        else:
            candidates.append(p)

    for base in bases:
        gs_dir = base / "tools" / "ghostscript"
        for name in names:
            candidates.append(gs_dir / name)
            candidates.append(gs_dir / "bin" / name)
            candidates.append(gs_dir / "bin" / "gswin64c.exe")

    for name in names:
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    return next((c for c in candidates if c.is_file()), None)


def find_icc(gs: Path) -> Path | None:
    """在 Ghostscript 安装目录（及其同级的 share / lib）里找 sRGB 类 ICC。"""
    roots = [gs.parent, gs.parent.parent, gs.parent.parent.parent]
    for base in roots:
        for parts in _ICC_CANDIDATES:
            candidate = base.joinpath(*parts)
            if candidate.is_file():
                return candidate
    # 版本化目录：/usr/share/ghostscript/9.55.0/iccprofiles/*.icc
    for base in roots:
        try:
            for candidate in sorted(base.glob("share/ghostscript/*/iccprofiles/*.icc")):
                if candidate.is_file():
                    return candidate
        except OSError:
            continue
    # 兜底只在 share / lib 下浅找，并跳过第三方包（见 _ICC_SKIP_PARTS）
    for base in roots:
        for sub in ("share", "lib"):
            scan = base / sub
            if not scan.is_dir():
                continue
            try:
                for candidate in scan.rglob("*.icc"):
                    if any(part in _ICC_SKIP_PARTS for part in candidate.parts):
                        continue
                    lowered = candidate.name.lower()
                    if "srgb" in lowered or "default_rgb" in lowered:
                        return candidate
            except OSError:
                continue
    return None

def convert(src: Path, output: Path, *, part: str = "2",
            timeout: int = 600) -> tuple[bool, str]:
    """把 src 转成 PDF/A-`part`。返回 (是否成功, 失败原因或空串)。

    Ghostscript 的坑：PDFA 模式下它即便内部出错（例如 SAFER 拒绝读 ICC）也可能
    照样写出一个普通 PDF，并返回非零退出码。所以这里既看退出码、也看产物是否
    非空，两个条件都满足才算转换成功；产物到底合不合规交给 inspect() 判。
    """
    gs = find_ghostscript()
    if gs is None:
        return False, "missing"

    output.parent.mkdir(parents=True, exist_ok=True)
    icc = find_icc(gs)
    with tempfile.TemporaryDirectory(prefix="omniform-pdfa-") as tmp:
        common = [
            "-dPDFA=" + part,
            "-dPDFACompatibilityPolicy=1",
            "-dBATCH", "-dNOPAUSE", "-dNOOUTERSAVE", "-dSAFER",
            "-sDEVICE=pdfwrite",
            "-sColorConversionStrategy=RGB",
            "-dProcessColorModel=/DeviceRGB",
            "-sOutputFile=" + str(output),
        ]
        inputs: list[str] = []
        permit: list[str] = []
        if icc is not None:
            def_ps = Path(tmp) / "PDFA_def.ps"
            icc_posix = icc.as_posix()
            def_ps.write_text(
                _PDFA_DEF.format(icc=icc_posix),
                encoding="ascii", errors="replace")
            inputs.append(str(def_ps))
            # SAFER 下 PostScript 里的 `(icc) (r) file` 会被拒（invalidfileaccess），
            # PDFA_def.ps 一失败，gs 就退化成一个普通 PDF：XMP 里写了 pdfaid，但
            # 缺 OutputIntent。必须把 ICC 显式加进可读白名单。
            permit = ["--permit-file-read=" + icc_posix]
        inputs.append(str(src))

        attempts = [permit] if permit else []
        attempts.append([])          # 旧版 gs 不认 --permit-file-read 时回退
        last = "ghostscript-failed"
        for extra in attempts:
            cmd = [str(gs), *extra, *common, *inputs]
            try:
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=timeout,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except subprocess.TimeoutExpired:
                return False, f"timeout:{timeout}"
            except OSError as exc:
                return False, f"spawn:{exc}"

            if proc.returncode == 0 and output.is_file() and output.stat().st_size:
                return True, ""
            detail = (proc.stderr or proc.stdout or "").strip()
            last = "ghostscript:" + (
                detail.replace("\n", " ")[:300] or f"exit {proc.returncode}")
            lowered = detail.lower()
            if extra and ("unrecognized" in lowered or "unknown" in lowered
                          or "invalid option" in lowered):
                continue             # 参数不被支持，去掉 --permit-file-read 再试
            break
        return False, last
def _xmp_value(xmp: str, name: str) -> str | None:
    """从 XMP 里取 pdfaid 声明。

    两种写法都得认：属性形式（Ghostscript 写单引号 `pdfaid:part='2'`，别的工具
    常用双引号）和元素文本形式 `<pdfaid:part>2</pdfaid:part>`。只认双引号属性
    会把真合规的产物判成「没有 pdfaid」。
    """
    match = re.search(name + r"""\s*=\s*(['"])([^'"]*)\1""", xmp)
    if match:
        return match.group(2).strip() or None
    match = re.search("<" + name + r"[^>]*>([^<]*)</" + name + ">", xmp)
    if match:
        return match.group(1).strip() or None
    return None


def inspect(path: Path) -> dict:
    """交付前自检：XMP 声明、OutputIntent、字体嵌入（启发式）。

    返回结构：{"part", "conformance", "output_intent", "fonts_embedded",
              "font_total", "checks": [{"key","ok","note"}]}
    """
    try:
        import pymupdf as fitz
    except ImportError:                     # pragma: no cover - 老环境
        import fitz  # type: ignore

    result: dict = {
        "part": None, "conformance": None, "output_intent": False,
        "fonts_embedded": True, "font_total": 0, "checks": [],
    }
    doc = fitz.open(str(path))
    try:
        xmp = doc.get_xml_metadata() or ""
        result["part"] = _xmp_value(xmp, "pdfaid:part")
        result["conformance"] = _xmp_value(xmp, "pdfaid:conformance")

        # OutputIntent 挂在目录的 /OutputIntents 上
        try:
            cat = doc.pdf_catalog()
            result["output_intent"] = "/OutputIntents" in str(
                doc.xref_object(cat, compressed=False))
        except Exception:
            result["output_intent"] = False

        missing = 0
        total = 0
        for page in doc:
            for font in page.get_fonts(full=True):
                total += 1
                # 启发式：xref 为 0 的字体没有对象，通常是未嵌入的系统字体
                if not font or font[0] == 0:
                    missing += 1
        result["font_total"] = total
        result["fonts_embedded"] = missing == 0
        result["checks"] = [
            {"key": "pdfa.xmp_part", "ok": bool(result["part"]),
             "note": f"pdfaid:part={result['part']}" if result["part"] else ""},
            {"key": "pdfa.output_intent", "ok": bool(result["output_intent"]),
             "note": ""},
            {"key": "pdfa.fonts_embedded", "ok": bool(result["fonts_embedded"]),
             "note": f"{total - missing}/{total}" if total else ""},
        ]
    finally:
        doc.close()
    return result


def supports_pdfa() -> bool:
    """给引擎状态页用：Ghostscript 在位才算能归档。"""
    return find_ghostscript() is not None


def gs_version(gs: Path) -> str:
    try:
        proc = subprocess.run(
            [str(gs), "--version"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20,
            creationflags=_CREATE_NO_WINDOW)
        return (proc.stdout or "").strip().split("\n")[0][:32]
    except (OSError, subprocess.SubprocessError):
        return ""


def platform_hint() -> str:
    if sys.platform == "darwin":
        return "brew install ghostscript"
    if os.name == "nt":
        return "winget install ArtifexSoftware.GhostScript"
    return "apt install ghostscript"
