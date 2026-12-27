"""开源字体的白名单下载与安装。

:data:`CATALOG` 就是白名单本身：**不在表里的字体没有任何下载路径**。代码里
没有「给个字体名就去搜」的通用入口 —— 那等于把版权判断交给字符串匹配。苹方、
微软雅黑、方正、汉仪这类商业字体只能走「用本机替代字体」或用户自己装。

体积与来源都实测过（2026-12，国内网络）：
- ``raw.githubusercontent.com`` 直连不通，``gh-proxy.com`` 代理可达；
- 单文件 17–23MB，慢速链路要几分钟，所以 ``install()`` 的 ``progress``
  必须把「已下多少 MB」透出去，不能只转圈。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from paths import BASE_ROOT

# 下载源：先官方直连（无第三方经手，环境允许时最好），再走公共代理。
_RAW = "https://raw.githubusercontent.com/google/fonts/main/ofl"
_PROXY = "https://gh-proxy.com/https://raw.githubusercontent.com/google/fonts/main/ofl"

CATALOG: dict[str, dict] = {
    "noto-sans-sc": {
        "label": "思源黑体 SC",
        # 安装后系统里出现的族名。写进 docx 的就是它，填错等于白装。
        "family": "Noto Sans SC",
        "license": "SIL Open Font License 1.1",
        "license_url": "https://openfontlicense.org/",
        "filename": "NotoSansSC-VF.ttf",
        "size": 17772300,
        "covers": ("思源黑体 SC", "思源黑体", "Noto Sans SC",
                   "PingFang SC", "苹方-简", "苹方"),
        "urls": (
            f"{_RAW}/notosanssc/NotoSansSC%5Bwght%5D.ttf",
            f"{_PROXY}/notosanssc/NotoSansSC%5Bwght%5D.ttf",
        ),
        "note": "与 Adobe 思源黑体同源，可自由使用与再分发",
    },
    "noto-serif-sc": {
        "label": "思源宋体 SC",
        "family": "Noto Serif SC",
        "license": "SIL Open Font License 1.1",
        "license_url": "https://openfontlicense.org/",
        "filename": "NotoSerifSC-VF.ttf",
        "size": 25125512,
        "covers": ("思源宋体 SC", "思源宋体", "Noto Serif SC"),
        "urls": (
            f"{_RAW}/notoserifsc/NotoSerifSC%5Bwght%5D.ttf",
            f"{_PROXY}/notoserifsc/NotoSerifSC%5Bwght%5D.ttf",
        ),
        "note": "与 Adobe 思源宋体同源，可自由使用与再分发",
        # 25MB、实测 40–50 KB/s（约 10 分钟）：默认不进下载候选。
        # 宋体类原稿一律先推「宋体」——Windows/macOS 都自带，零等待。
        "hidden": True,
    },
}

# 字体文件魔数：TrueType / OpenType-CFF / 字体集合
_MAGICS = (b"\x00\x01\x00\x00", b"OTTO", b"ttcf", b"true")

# cmap 抽查用字：GB2312 一级常用字里挑的，能覆盖就必须能覆盖
_SAMPLE = "的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出就分" \
          "对成会可主发年动同工也能下过子说产种面而方后多定行学法所民得经十三" \
          "之进着等部度家电力里如水化高自二理起小物现实加量都两体制机当使点从" \
          "业本去把性好应开它合还因由其些然前外天政四日那社义事平形相全表间样"


class FontPackError(RuntimeError):
    """字体包操作失败。``code`` 是给前端做本地化的错误码。"""

    def __init__(self, code: str, message: str = "", params: dict | None = None):
        super().__init__(message or code)
        self.code = code
        self.params = params or {}


def cache_dir() -> Path:
    return BASE_ROOT / "data" / "fonts" / "cache"


def catalog_view(include_hidden: bool = False) -> dict[str, dict]:
    """给前端用的目录视图（去掉 URL，别把镜像地址摊到界面上）。

    ``hidden=True`` 的条目默认不出现：那些体积与实测速度都不适合「点一下等
    几分钟」的交互，留着只会让用户点到一个必然失望的按钮。
    """
    return {
        cid: {
            "id": cid,
            "label": meta["label"],
            "family": meta["family"],
            "license": meta["license"],
            "license_url": meta["license_url"],
            "size": meta["size"],
            "covers": list(meta["covers"]),
            "note": meta["note"],
        }
        for cid, meta in CATALOG.items()
        if include_hidden or not meta.get("hidden")
    }


def validate_font_file(path: Path, expect_family: str = "") -> dict:
    """校验「它真的是个字体文件」。不合格直接抛错，绝不装进系统。

    三道关：文件头魔数 → fontTools 能解析 → ``cmap`` 覆盖常用汉字。
    最后一关是关键：下到一张 HTML 错误页、或者下到只有拉丁字形的字体，
    前两关都可能过，装完用户转换还是缺字，而界面已经说「已安装」了。
    """
    path = Path(path)
    if not path.is_file() or path.stat().st_size < 4096:
        raise FontPackError("font.download_invalid", "字体文件不存在或过小")

    with open(path, "rb") as fh:
        head = fh.read(4)
    if head not in _MAGICS:
        raise FontPackError("font.download_invalid",
                            f"不是字体文件（文件头 {head!r}）")

    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        # 没装 fontTools 时只能做到魔数这一关，明确告诉调用方校验降级了
        return {"family": expect_family, "glyphs": 0, "variable": False,
                "checked": "magic"}

    try:
        font = TTFont(str(path), lazy=True)
    except Exception as exc:
        raise FontPackError("font.download_invalid",
                            f"字体文件损坏：{exc}") from exc

    try:
        families = set()
        for rec in font["name"].names:
            if rec.nameID in (1, 16):
                try:
                    families.add(rec.toUnicode())
                except Exception:
                    continue
        if expect_family:
            from infrastructure.fonts import canonical_key
            want = canonical_key(expect_family)
            if families and not any(canonical_key(f) == want
                                    for f in families):
                raise FontPackError(
                    "font.download_invalid",
                    f"下载到的字体族名是 {sorted(families)}，不是 {expect_family}")

        cmap = font.getBestCmap() or {}
        missing = [ch for ch in _SAMPLE if ord(ch) not in cmap]
        if missing:
            raise FontPackError(
                "font.download_invalid",
                f"字体缺 {len(missing)} 个常用汉字（如「{missing[0]}」），不能用")

        result = {
            "family": expect_family or (sorted(families)[0] if families else ""),
            "families": sorted(families),
            "glyphs": font["maxp"].numGlyphs if "maxp" in font else 0,
            "variable": "fvar" in font,
            "checked": "full",
        }
    finally:
        font.close()
    return result


def install(font_id: str, *,
            progress: Callable[[int, str], None] | None = None) -> dict:
    """下载（或复用已下载的）并安装到当前用户，返回安装结果。

    不写系统字体目录、不要管理员权限：Windows 10 1809 起支持每用户字体，
    装到 ``%LOCALAPPDATA%\\Microsoft\\Windows\\Fonts`` 并登记 HKCU 即可生效。
    """
    meta = CATALOG.get(font_id)
    if meta is None:
        # 白名单外一律拒绝：这是版权边界，不是参数校验
        raise FontPackError("font.not_allowed",
                            f"字体 {font_id} 不在允许下载的清单里")

    from infrastructure.engines import downloader
    from infrastructure.fonts import install_font_file

    dest = cache_dir() / meta["filename"]
    if dest.is_file():
        try:
            validate_font_file(dest, meta["family"])
        except FontPackError:
            dest.unlink(missing_ok=True)

    if not dest.is_file():
        last_error: Exception | None = None
        for url in meta["urls"]:
            try:
                if progress:
                    progress(0, f"正在从下载站获取{meta['label']}")
                downloader.download(url, dest, timeout=30, report=progress)
                validate_font_file(dest, meta["family"])
                last_error = None
                break
            except FontPackError:
                raise
            except Exception as exc:            # 换下一个镜像继续
                last_error = exc
                dest.unlink(missing_ok=True)
        if last_error is not None:
            raise FontPackError("font.download_failed",
                               f"下载失败：{last_error}")

    info = validate_font_file(dest, meta["family"])
    if progress:
        progress(100, "正在安装到系统")
    try:
        installed_path = install_font_file(dest, meta["family"])
    except OSError as exc:
        raise FontPackError("font.install_failed", f"安装失败：{exc}") from exc

    return {
        "id": font_id,
        "label": meta["label"],
        "family": info.get("family") or meta["family"],
        "path": str(installed_path),
        "variable": info.get("variable", False),
        "license": meta["license"],
    }
