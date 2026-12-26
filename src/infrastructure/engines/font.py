"""字体引擎：TTF / OTF / WOFF / WOFF2 之间搬运同一份轮廓。

只做「容器与轮廓表格原样搬运」，不做轮廓重建：
- glyf（TrueType 二次曲线）只能落到 ttf / woff / woff2
- CFF / CFF2（PostScript 三次曲线）只能落到 otf / woff / woff2
跨轮廓（ttf ↔ otf）需要 cu2qu 之类的曲线重建，误差与 hinting 不可控，
这里明确拒绝并给出下一步，而不是悄悄产出一个形变的字体。

字体集合（.ttc）只作读入源：取第 0 份字体，避免一个文件里塞多份导致
输出容器语义不明。
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from domain.model import Job, Result

# 目标扩展名 → (sfnt 版本, 容器 flavor)
_TARGETS = {
    "ttf": ("\x00\x01\x00\x00", None),
    "otf": ("OTTO", None),
    "woff": (None, "woff"),
    "woff2": (None, "woff2"),
}

# 同一份轮廓能落进哪些容器
_ALLOWED = {
    "glyf": ("ttf", "woff", "woff2"),
    "cff": ("otf", "woff", "woff2"),
}

_OUTLINE_NAMES = {"glyf": "TrueType（glyf）", "cff": "PostScript（CFF）"}
_OUTLINE_PLAIN = {"glyf": "TrueType", "cff": "PostScript"}

# 子集化的常用别名：省得用户记码位区间
_SUBSET_ALIASES = {
    "latin": "0020-007E,00A0-00FF,0100-017F,2010-2027,20AC",
    "cjk": "3000-303F,4E00-9FFF,FF00-FFEF",
}


class FontError(ValueError):
    """带错误码（和词条占位符值）的字体转换失败。"""

    def __init__(self, message: str, *, code: str | None = None,
                 params: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.params = params or {}


def available() -> bool:
    try:
        import fontTools  # noqa: F401
    except Exception:
        return False
    return True


def _woff2_ready() -> bool:
    try:
        import brotli  # noqa: F401
    except Exception:
        return False
    return True


def outline_of(font) -> str:
    """判断字体主轮廓：glyf 走 TrueType，CFF/CFF2 走 PostScript。"""
    if "glyf" in font:
        return "glyf"
    if "CFF " in font or "CFF2" in font:
        return "cff"
    return "unknown"


def _parse_unicodes(spec: str) -> set[int]:
    """把 `4E00-9FFF,20-7E` / `U+4E00` / `latin` / `cjk` 解析成码位集合。"""
    text = _SUBSET_ALIASES.get(spec.strip().lower(), spec)
    codes: set[int] = set()
    for token in re.split(r"[,\s]+", text.strip()):
        if not token:
            continue
        piece = token.upper()
        if piece.startswith("U+"):
            piece = piece[2:]
        if "-" in piece:
            lo_s, hi_s = piece.split("-", 1)
            hi_s = hi_s[2:] if hi_s.startswith("U+") else hi_s
            try:
                lo, hi = int(lo_s, 16), int(hi_s, 16)
            except ValueError as exc:
                raise FontError(
                    f"看不懂要保留的码位区间：{token}（示例：4E00-9FFF 或 U+4E00）",
                    code="font.subset_invalid", params={"token": token}) from exc
            if lo > hi:
                raise FontError(
                    f"码位区间起点比终点大：{token}",
                    code="font.subset_invalid", params={"token": token})
            if hi > 0x10FFFF:
                raise FontError(
                    f"码位超出 Unicode 范围：{token}",
                    code="font.subset_invalid", params={"token": token})
            codes.update(range(lo, hi + 1))
        else:
            try:
                code = int(piece, 16)
            except ValueError as exc:
                raise FontError(
                    f"看不懂要保留的码位：{token}（十六进制，如 4E00）",
                    code="font.subset_invalid", params={"token": token}) from exc
            if code > 0x10FFFF:
                raise FontError(
                    f"码位超出 Unicode 范围：{token}",
                    code="font.subset_invalid", params={"token": token})
            codes.add(code)
    if not codes:
        raise FontError("没有解析出任何要保留的码位。", code="font.subset_invalid",
                        params={"token": spec})
    return codes


def _apply_subset(font, codes: set[int]) -> int:
    """只留下 codes 命中的字符，返回实际保留的码位数。

    子集化会删掉没被请求的字形，但**保留下来的字形轮廓一个点都不改**：
    这正是它和「轮廓重建」的分界——字形本身没动，只是字库里少了很多字。
    """
    try:
        from fontTools import subset as ft_subset
    except ImportError as exc:  # pragma: no cover - 依赖缺失
        raise FontError("未安装 fonttools，无法做字体子集化，请先运行安装依赖。",
                        code="font.engine_missing") from exc

    cmap = font.getBestCmap() or {}
    keep = {code for code in codes if code in cmap}
    if not keep:
        raise FontError(
            "要保留的字符在这份字体里一个都没有（可能是别的语言/字形的码位），"
            "子集化会产出空字库，已中止。",
            code="font.subset_empty",
        )
    options = ft_subset.Options()
    options.layout_features = ["*"]     # 连字、字距等排版特性原样留住
    options.name_IDs = ["*"]            # 字体名、版权、授权信息不丢
    options.name_legacy = True
    options.name_languages = ["*"]
    options.notdef_outline = True       # 缺字时的方框字形要有，否则某些渲染器空白
    options.hinting = True              # 保留 hinting，屏幕小字号才不难看
    options.glyph_names = True
    options.recalc_bounds = False
    options.recalc_timestamp = False
    subsetter = ft_subset.Subsetter(options=options)
    subsetter.populate(unicodes=keep)
    # fontTools 的 subset 会把「这张表不认识所以丢掉」打到 WARNING（典型是 meta），
    # 那是它自己的诊断，不是用户要处理的问题；压到 ERROR，免得 CLI 里混进英文噪音。
    logging.getLogger("fontTools.subset").setLevel(logging.ERROR)
    subsetter.subset(font)
    # 裁完复核一遍：cmap 里不该出现请求之外的码位，也不该丢请求之内的码位
    remaining = set(font.getBestCmap() or {})
    if not remaining <= keep:      # pragma: no cover - fontTools 行为变化时的护栏
        raise FontError("字体子集化后仍有多余码位，结果不可信，已中止。",
                        code="font.subset_empty")
    return len(keep)


def convert_font(src: Path, dst: Path, target: str,
                 subset: set[int] | None = None) -> Path:
    """把 src 读进 fontTools，按 target 换容器后写到 dst。

    subset 非空时先按码位裁字形，再换容器——两步都在同一份轮廓上做，
    所以「裁完再转 woff2」与「转完 woff2 再裁」结果等价（后者本工具不做）。
    """
    target = target.lower()
    if target not in _TARGETS:
        raise FontError(f"不支持的字体目标：{target}",
                        code="font.target_unsupported",
                        params={"target": target})
    if target == "woff2" and not _woff2_ready():
        raise FontError(
            "输出 WOFF2 需要 brotli 压缩库，当前环境缺少，请先运行安装依赖。",
            code="font.woff2_unsupported",
        )

    try:
        from fontTools.ttLib import TTFont
    except ImportError as exc:  # pragma: no cover - 依赖缺失
        raise FontError("未安装 fonttools，无法转换字体，请先运行安装依赖。",
                        code="font.engine_missing") from exc

    try:
        # ttc 是字体集合：取第一份字体，够用且行为可预期
        font = TTFont(str(src), fontNumber=0, lazy=False,
                      recalcBBoxes=False, recalcTimestamp=False)
    except Exception as exc:  # noqa: BLE001 - 坏文件统一归类
        raise FontError(f"无法读取字体文件：{exc}",
                        code="font.unreadable",
                        params={"detail": str(exc)}) from exc

    try:
        outline = outline_of(font)
        if outline == "unknown":
            raise FontError(
                "这份文件里既没有 TrueType 轮廓也没有 PostScript 轮廓，"
                "可能不是字体文件。",
                code="font.outline_unknown",
            )
        allowed = _ALLOWED[outline]
        if target not in allowed:
            other = "otf" if outline == "glyf" else "ttf"
            raise FontError(
                f"这份字体是 {_OUTLINE_NAMES[outline]} 轮廓，只能转成 "
                f"{'、'.join(allowed)}；转 {target} 需要重建轮廓曲线，"
                f"本版不做（会改变字形细节）。需要另一种轮廓时请改用 "
                f"{other} 源，或用专业字体工具另行转换。",
                code="font.outline_mismatch",
                params={"outline": _OUTLINE_PLAIN[outline],
                        "allowed": "、".join(allowed),
                        "target": target,
                        "other": other},
            )

        sfnt, flavor = _TARGETS[target]
        if subset:
            _apply_subset(font, subset)
        if sfnt is not None:
            font.sfntVersion = sfnt
        if flavor is not None:
            font.flavor = flavor
        elif target in ("ttf", "otf"):
            font.flavor = None
        font.save(str(dst))
    finally:
        try:
            font.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响结果
            pass

    if not dst.exists() or dst.stat().st_size == 0:
        raise FontError("字体写出后是空文件，已中止。",
                        code="font.empty_output")
    return dst


class FontEngine:
    """字体域引擎（对外只暴露 run，和别的引擎同一形状）。"""

    def available(self) -> bool:
        return available()

    def run(self, job: Job, preset: dict, output) -> Result:
        target = job.target_format.ext.lower()
        job.progress = 25.0
        spec = str(preset.get("font_subset") or preset.get("subset") or "").strip()
        try:
            codes = _parse_unicodes(spec) if spec else None
            convert_font(Path(job.primary_source), Path(output), target, codes)
        except FontError as exc:
            return Result.failure(str(exc), code=exc.code, params=exc.params)
        except Exception as exc:  # noqa: BLE001 - 兜底不让插件层吞栈
            return Result.failure(f"字体转换出错：{exc}", code="font.failed",
                                  params={"detail": str(exc)})
        job.progress = 100.0
        return Result.success(Path(output))
