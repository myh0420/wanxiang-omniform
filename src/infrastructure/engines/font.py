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


def convert_font(src: Path, dst: Path, target: str) -> Path:
    """把 src 读进 fontTools，按 target 换容器后写到 dst。"""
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
        try:
            convert_font(Path(job.primary_source), Path(output), target)
        except FontError as exc:
            return Result.failure(str(exc), code=exc.code, params=exc.params)
        except Exception as exc:  # noqa: BLE001 - 兜底不让插件层吞栈
            return Result.failure(f"字体转换出错：{exc}", code="font.failed",
                                  params={"detail": str(exc)})
        job.progress = 100.0
        return Result.success(Path(output))
