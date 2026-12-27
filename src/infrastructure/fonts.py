"""字体闸门：原稿用了什么字体、本机有没有、缺了推荐换谁、要不要下载安装。

单独成模块而不是塞进 ``document.py`` 的两个理由：
1. 探测本机字体是平台相关的事（Windows 注册表 / fontconfig），跟转换逻辑无关；
2. 预检必须在「转换之前」跑，接口层要能单独调用，不该为此拉起整个文档引擎。

一条硬规矩写在这里而不是散在业务代码里：**只有 :data:`DOWNLOADABLE` 里列出的
字体才允许程序联网下载**。苹方、微软雅黑、方正/汉仪这类商业字体一律不下载 ——
它们的分发权不在我们手上，自动抓取会直接把使用者拖进版权纠纷。它们只能：
报出名字 → 给等价替代 → 用户自己装好后「重新检测」。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# PDF 字体名 → 本机可用的等价替代。只写「免费或系统自带」的那一类，
# 商业字体名一律不出现在这张表里（它们只作为 *键* 出现，不会是值）。
# 顺序即优先级：第一个是本机基本都有的，第二个是需要下载的开源字体。
_SUBSTITUTES: dict[str, tuple[str, ...]] = {
    # 苹方（macOS 中文默认无衬线）→ 微软雅黑 / 思源黑体
    "pingfangsc": ("微软雅黑", "思源黑体 SC"),
    "pingfang": ("微软雅黑", "思源黑体 SC"),
    "pingfangtc": ("微软正黑体", "思源黑体 TC"),
    "pingfanghk": ("微软正黑体", "思源黑体 HK"),
    # 华文 / 冬青（macOS 上常见）
    "stheitisc": ("黑体", "思源黑体 SC"),
    "stheitimedium": ("黑体", "思源黑体 SC"),
    "stsong": ("宋体", "思源宋体 SC"),
    "stkaiti": ("楷体", "思源宋体 SC"),
    "stfangsong": ("仿宋", "思源宋体 SC"),
    # Windows 自带，缺了基本是精简系统
    "simsun": ("宋体", "思源宋体 SC"),
    "nsimsun": ("新宋体", "宋体"),
    "simhei": ("黑体", "思源黑体 SC"),
    "microsoftyahei": ("微软雅黑", "思源黑体 SC"),
    "dengxian": ("等线", "思源黑体 SC"),
    "fangsong": ("仿宋", "思源宋体 SC"),
    "kaiti": ("楷体", "思源宋体 SC"),
    # 开源字体本身：缺了就直接下对应的那一项
    "notosanssc": ("思源黑体 SC", "微软雅黑"),
    "sourcehansanssc": ("思源黑体 SC", "微软雅黑"),
    "notoserifsc": ("思源宋体 SC", "宋体"),
    "sourcehanserifsc": ("思源宋体 SC", "宋体"),
    "notosanscjksc": ("思源黑体 SC", "微软雅黑"),
    "notoserifcjk": ("思源宋体 SC", "宋体"),
}

# 允许联网下载的字体（见 engines/fontpack.py 的目录）。商业字体不在此列，也永不进入。
# 思源宋体（25MB，实测 40–50 KB/s）暂时不进候选：让用户等十分钟换一个「宋体类
# 原稿」的替代不值得，宋体本身各平台都自带。
DOWNLOADABLE = ("noto-sans-sc",)

# 同一字体的中英文名（PDF 里写英文族名、注册表里存中文名是常态）。
# 每组第一个是代表名，比对时全部折算到它身上，否则「本机装了微软雅黑、
# PDF 里写 MicrosoftYaHei」会被误判成缺失，然后弹窗让用户去下一个已经有的字体。
_FAMILY_GROUPS: tuple[tuple[str, ...], ...] = (
    ("微软雅黑", "microsoft yahei", "msyh", "microsoftyaheiui"),
    ("微软正黑体", "microsoft jhenghei", "msjh"),
    ("宋体", "simsun", "stsong", "songti sc", "songti"),
    ("新宋体", "nsimsun", "new songti"),
    ("黑体", "simhei", "stheiti", "heiti sc", "heiti", "stheiti light"),
    ("楷体", "kaiti", "simkai", "stkaiti", "kaiti sc", "kaitisc"),
    ("仿宋", "fangsong", "simfang", "stfangsong", "fangsong gb2312"),
    ("等线", "dengxian"),
    ("苹方-简", "pingfang sc", "pingfangsc", "pingfang"),
    ("苹方-繁", "pingfang tc", "pingfangtc"),
    ("苹方-港", "pingfang hk", "pingfanghk"),
    ("思源黑体 SC", "source han sans sc", "noto sans sc", "notosanssc",
     "sourcehansanssc", "noto sans cjk sc", "notosanscjksc"),
    ("思源宋体 SC", "source han serif sc", "noto serif sc", "notoserifsc",
     "sourcehanserifsc", "noto serif cjk sc", "notoserifcjksc"),
    ("思源黑体 TC", "source han sans tc", "noto sans tc", "notosanstc"),
    ("思源宋体 TC", "source han serif tc", "noto serif tc", "notoseriftc"),
    ("思源黑体 HK", "source han sans hk", "noto sans hk"),
    ("霞鹜文楷", "lxgw wenkai", "lxgwwenkai"),
    # 西文常见体：PDF 里多用 PostScript 名（ArialMT、TimesNewRomanPSMT），
    # 注册表里是「Arial」「Times New Roman」，不归到一组就会误报缺失。
    ("Arial", "arialmt", "arialnarrow", "helvetica", "helveticaneue"),
    ("Times New Roman", "timesnewroman", "timesnewromanpsmt", "timesroman",
     "times"),
    ("Calibri", "calibrilight"),
    ("Cambria", "cambriamath"),
    ("Courier New", "couriernew", "couriernewpsmt", "courier"),
    ("Segoe UI", "segoeui"),
    ("Tahoma",),
    ("Verdana",),
    ("Georgia",),
    ("Consolas",),
    ("Wingdings",),
    ("Symbol",),
)

# 字体名里的样式后缀与子集前缀。
# 注意 ``roman`` 不在后缀表里：「Times New Roman」会被空格分隔的规则剥成
# 「Times New」，写进 docx 就变成了另一个字体。Times 系列靠 _FAMILY_GROUPS
# 的别名（times / timesroman）归到同组，不需要在这里剥。
_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")
_STYLE_SUFFIX = re.compile(
    r"(?i)[,|\-_\s]+(bold|italic|oblique|light|medium|regular|black|"
    r"semibold|heavy|thin|book|condensed|extrabold|extralight)\b.*$"
)


def norm_key(text: str) -> str:
    """字体名归一成比较用的键：只留字母数字，全小写。

    ``\\w`` 在 Python 里对 Unicode 生效，所以中文名不会被清成空串 ——
    早先只留 ``[0-9a-z]`` 的写法会把「宋体」「微软雅黑」全折成 ``""``，
    集合里于是混着一个空键，任何中文字体名都能「匹配」上，造成「明明没装
    却报已装」的假阴性，比误报缺失更坑。
    """
    return re.sub(r"[\W_]+", "", (text or "").lower())


_CANONICAL: dict[str, str] = {}
for _group in _FAMILY_GROUPS:
    _canon = norm_key(_group[0])
    for _alias in _group:
        _CANONICAL[norm_key(_alias)] = _canon


def canonical_key(text: str) -> str:
    """任意写法的字体名 → 归一键 → 再折成「同一字体的代表名」。

    先剥 ``ABCDEF+`` 前缀和 ``,Bold`` 这类样式后缀再归一：PDF 里写的是
    ``PingFangSC-Regular``、``STSong-Light``，不剥就折不到同组，回头
    「装了微软雅黑却报缺苹方」的老毛病会以另一种形式复现。
    """
    key = norm_key(clean_font_name(text))
    return _CANONICAL.get(key, key)


def clean_font_name(raw: str) -> str:
    """PDF 字体名 → 家族名：剥掉 ``ABCDEF+`` 子集前缀与 ``,Bold`` 这类样式后缀。"""
    name = _SUBSET_PREFIX.sub("", (raw or "").strip())
    name = _STYLE_SUFFIX.sub("", name).strip()
    # pdf2docx / pdfminer 常带一堆下划线分隔：STSong_Light → STSong
    return name.replace("_", " ").strip() or (raw or "").strip()


def substitute_for(name: str) -> list[str]:
    """给一个字体名，返回推荐的替代字体（按优先级）。"""
    base = clean_font_name(name)
    for key in (canonical_key(base), norm_key(base)):
        exact = _SUBSTITUTES.get(key)
        if exact:
            return list(exact)
        # 再试前缀匹配：NotoSansSC-Regular 剥完可能是 notosansscregular
        for sub_key, subs in _SUBSTITUTES.items():
            if key.startswith(sub_key):
                return list(subs)
    return []


def is_downloadable_font(name: str) -> bool:
    """这个字体名有没有对应的开源替代可下载（不代表原字体本身可下载）。"""
    return bool(substitute_for(name))


# ---------------------------------------------------------------- 本机字体探测


def _windows_font_names() -> set[str]:
    """从注册表读已装字体族名。简体系统里同一个字体常有中英文两条值，都收下。"""
    import winreg

    names: set[str] = set()
    roots = (
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"),
        (winreg.HKEY_CURRENT_USER,
         r"Software\Microsoft\Windows NT\CurrentVersion\Fonts"),
    )
    for hive, path in roots:
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, path, 0,
                                    winreg.KEY_READ | view) as key:
                    index = 0
                    while True:
                        try:
                            value_name, _value, _type = winreg.EnumValue(
                                key, index)
                        except OSError:
                            break
                        index += 1
                        # 注册表里一个字体包常把多个族名并成一条：
                        # 「Microsoft YaHei & Microsoft YaHei UI (TrueType)」
                        # 「宋体 & 新宋体 (TrueType)」。不拆开就会得到一长串
                        # 粘在一起的键，任何单族名都匹配不上，进而把已装字体
                        # 误报成缺失 —— 这比不报更糟，用户会去下已有的字体。
                        cleaned = re.sub(
                            r"\s*\((TrueType|OpenType|Type 1|矢量|位图|"
                            r"Vectors?)\)\s*$", "", value_name,
                            flags=re.IGNORECASE)
                        for piece in re.split(r"\s*(?:&|,|，|、)\s*", cleaned):
                            if piece.strip():
                                names.add(piece.strip())
            except OSError:
                continue
    return names


def _fc_list_names() -> set[str]:
    """fontconfig 的族名列表（Linux 必有，macOS 装了 fontconfig 也有）。"""
    exe = shutil.which("fc-list")
    if not exe:
        return set()
    try:
        out = subprocess.run([exe, ":", "family"], capture_output=True,
                             text=True, timeout=20, errors="replace")
    except (OSError, subprocess.SubprocessError):
        return set()
    names: set[str] = set()
    for line in (out.stdout or "").splitlines():
        for part in line.split(","):
            item = part.strip()
            if item:
                names.add(item)
    return names


def _macos_font_names() -> set[str]:
    """macOS 兜底：字体目录里的文件名（拿不到族名的可靠来源，只能估）。"""
    names: set[str] = set()
    for folder in (
        Path("/System/Library/Fonts"),
        Path("/Library/Fonts"),
        Path.home() / "Library" / "Fonts",
    ):
        try:
            for item in folder.iterdir():
                if item.suffix.lower() in (".ttf", ".ttc", ".otf", ".dfont"):
                    names.add(item.stem)
        except OSError:
            continue
    return names


def installed_font_keys() -> tuple[set[str], bool]:
    """返回 ``(本机字体名归一集合, 探测是否可靠)``。

    探测不可靠时（比如 Linux 上没装 fontconfig），上层**不能**据此报告「缺失」，
    否则会把「查不到」说成「没装」，让用户白下一堆字体。这时只报原稿用了什么、
    建议换什么，不判定缺失。
    """
    if os.name == "nt":
        return {norm_key(n) for n in _windows_font_names()}, True
    names = _fc_list_names()
    if names:
        return {norm_key(n) for n in names}, True
    if sys.platform == "darwin":
        guessed = _macos_font_names()
        # 文件名能估个大概，但不够准：标成不可靠
        return {norm_key(n) for n in guessed}, False
    return set(), False


# ---------------------------------------------------------------- 原稿字体清单


def _fitz():
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:                     # pragma: no cover - 老环境
        try:
            import fitz  # type: ignore
        except ImportError:
            return None
    return fitz


def pdf_used_fonts(path: Path) -> dict[str, dict]:
    """PDF 里每个字体的用量统计：``{家族名: {chars, pages, embedded, raw}}``。

    字符数是按 span 累加的，比「出现了多少个字体对象」更贴近用户感受
    （一个字体写了 1000 个字和写了 2 个字，重要性不一样）。
    """
    fitz = _fitz()
    if fitz is None:
        return {}
    stats: dict[str, dict] = {}
    doc = fitz.open(str(path))
    try:
        if doc.needs_pass:
            return {}
        for pno in range(doc.page_count):
            page = doc.load_page(pno)
            embedded_by_name: dict[str, bool] = {}
            try:
                for entry in page.get_fonts(full=True) or []:
                    if len(entry) < 6:
                        continue
                    base = str(entry[3] or entry[4] or "").strip()
                    if not base:
                        continue
                    embedded = False
                    xref = entry[0]
                    if xref:
                        try:
                            info = doc.extract_font(xref)
                            embedded = bool(info and len(info) > 3 and info[3])
                        except Exception:
                            embedded = False
                    embedded_by_name[base] = embedded
            except Exception:
                pass
            try:
                blocks = page.get_text("dict").get("blocks", [])
            except Exception:
                blocks = []
            for block in blocks:
                for line in block.get("lines", []):
                    for span in line.get("spans", []):
                        raw = (span.get("font") or "").strip()
                        text = span.get("text") or ""
                        if not raw or not text.strip():
                            continue
                        family = clean_font_name(raw)
                        item = stats.setdefault(
                            family,
                            {"chars": 0, "pages": set(), "embedded": False,
                             "raw": raw, "key": norm_key(family)},
                        )
                        item["chars"] += len(text.strip())
                        item["pages"].add(pno + 1)
                        if embedded_by_name.get(raw):
                            item["embedded"] = True
    finally:
        doc.close()
    return stats


def docx_used_fonts(path: Path) -> dict[str, dict]:
    """docx 里 ``w:rFonts`` 声明的字体用量（段落文字数近似）。"""
    try:
        from docx import Document
        from docx.oxml.ns import qn
    except ImportError:                     # pragma: no cover
        return {}
    stats: dict[str, dict] = {}
    try:
        document = Document(str(path))
    except Exception:
        return {}
    for para in document.paragraphs:
        for run in para.runs:
            text = run.text or ""
            if not text.strip():
                continue
            rpr = run._element.rPr
            rf = rpr.find(qn("w:rFonts")) if rpr is not None else None
            if rf is None:
                continue
            raw = (rf.get(qn("w:eastAsia")) or rf.get(qn("w:ascii"))
                   or "").strip()
            if not raw:
                continue
            family = clean_font_name(raw)
            item = stats.setdefault(
                family, {"chars": 0, "pages": set(), "embedded": True,
                         "raw": raw, "key": norm_key(family)})
            item["chars"] += len(text.strip())
    return stats


def source_fonts(path: Path) -> dict[str, dict]:
    """按扩展名选解析器；不认识的格式返回空字典（不做无根据的猜测）。"""
    ext = path.suffix.lower()
    if ext == ".pdf":
        return pdf_used_fonts(path)
    if ext in (".docx", ".docm"):
        return docx_used_fonts(path)
    return {}


# ---------------------------------------------------------------- 预检报告


def preflight(path: Path, decisions: dict[str, str] | None = None,
              catalog=None) -> dict:
    """给一份原稿做字体体检。

    ``decisions`` 是用户记住的选择（``{"pingfangsc": "substitute:微软雅黑"}``），
    命中的条目会带上 ``decision`` 字段，前端据此不再重复询问。

    ``catalog`` 形如 ``{id: {"label": ..., "size": ..., "covers": [...]}}``，
    由调用方注入（避免本模块反向依赖引擎包）。
    """
    decisions = {norm_key(k): v for k, v in (decisions or {}).items()}
    catalog = catalog or {}
    used = source_fonts(Path(path))
    keys, reliable = installed_font_keys()
    installed_canon = {canonical_key(k) for k in keys}

    rows = []
    for family, info in sorted(used.items(),
                               key=lambda kv: kv[1]["chars"], reverse=True):
        key = info["key"] or norm_key(family)
        # 中英文族名折到同一代表名再比：注册表里存「微软雅黑」、
        # PDF 里写 MicrosoftYaHei，不折就会被判成缺失。
        installed = canonical_key(family) in installed_canon
        subs = substitute_for(family)
        # 替代字体本身在不在本机，也得报出来：只写「缺失，将用微软雅黑」时，
        # 用户会以为转换会自己搞定；如果微软雅黑也没有，产物依旧是回退字体，
        # 而他直到打开 docx 才发现。这里把「替代可用 / 替代也缺」分开列。
        subs_ready = [s for s in subs if canonical_key(s) in installed_canon]
        subs_missing = [s for s in subs if canonical_key(s) not in installed_canon]
        download = None
        for sub in subs:
            for cid, meta in catalog.items():
                if meta.get("covers") and sub in meta["covers"]:
                    download = {"id": cid, "label": meta.get("label", cid),
                                "size": meta.get("size", 0),
                                "license": meta.get("license", "")}
                    break
            if download:
                break
        rows.append({
            "name": family,
            "raw": info["raw"],
            "key": key,
            "chars": info["chars"],
            "pages": sorted(info["pages"]),
            "embedded": bool(info["embedded"]),
            "installed": bool(installed),
            "reliable": reliable,
            "substitutes": subs,
            "substitutes_ready": subs_ready,
            "substitutes_missing": subs_missing,
            "downloadable": download,
            "decision": decisions.get(key),
        })

    missing = [r for r in rows if not r["installed"] and r["reliable"]]
    return {
        "detected": bool(rows),
        "reliable": reliable,
        "fonts": rows,
        "missing": missing,
        "needs_decision": bool(missing),
    }


_DISPLAY_ALIASES = {
    # PDF 族名 → 给人看的中文名
    "pingfangsc": "苹方-简",
    "pingfang": "苹方-简",
    "microsoftyahei": "微软雅黑",
    "stheiti": "黑体",
    "stsong": "宋体",
}


def _display_family(family: str) -> str:
    """把英文字体名换成中文名显示；认不出来就原样返回。"""
    return _DISPLAY_ALIASES.get(norm_key(family), family)


# ---------------------------------------------------------------- 字体安装


def user_font_dir() -> Path:
    """免管理员的用户字体目录（Windows 10 1809+ 支持每用户字体）。"""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / "Microsoft" / "Windows" / "Fonts"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Fonts"
    return Path.home() / ".local" / "share" / "fonts"


def _register_windows_font(font_path: Path, value_name: str) -> None:
    """把字体登记到 HKCU，Word / LibreOffice 才认。"""
    import winreg

    key_path = r"Software\Microsoft\Windows NT\CurrentVersion\Fonts"
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key_path, 0,
                            winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, str(font_path))


def install_font_file(src: Path, family_hint: str = "") -> Path:
    """把字体文件装进当前用户（不写系统目录、不要管理员），返回落盘路径。

    失败一律抛异常由调用方转成错误码 —— 装字体失败却报成功，用户下次转换
    还是看不到这个字体，比直接报错更难查。
    """
    src = Path(src)
    if not src.is_file():
        raise FileNotFoundError(f"字体文件不存在：{src}")
    target_dir = user_font_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    dst = target_dir / src.name
    if dst.exists() and dst.stat().st_size == src.stat().st_size:
        # 已经装过同名字体：不重复写，但仍要走一遍登记（换机器后注册表可能丢）
        pass
    else:
        shutil.copy2(src, dst)
    if os.name == "nt":
        label = (family_hint or src.stem).strip() or src.stem
        _register_windows_font(dst, f"{label} (TrueType)")
    elif sys.platform == "linux":
        exe = shutil.which("fc-cache")
        if exe:
            try:
                subprocess.run([exe, "-f"], capture_output=True, timeout=60)
            except (OSError, subprocess.SubprocessError):
                pass
    return dst
