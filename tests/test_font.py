"""字体域：TTF / OTF / WOFF / WOFF2 换容器保真、跨轮廓拒绝、错误码三语。

字体现场造，不依赖系统装了什么字体（CI 里没有 Arial）：
- glyf 字体用 FontBuilder + TTGlyphPen
- CFF 字体用 FontBuilder + T2CharStringPen
- ttc 集合用 TTCollection 装两份 glyf 字体

跑法：python tests/test_font.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from domain.errors import classify_failure, failure_kind  # noqa: E402
from domain.model import FONT, Formats  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402
from infrastructure.engines import font as font_engine  # noqa: E402
from infrastructure.engines.font import (  # noqa: E402
    FontError,
    convert_font,
    outline_of,
)

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  通过  {name}")
    else:
        failed += 1
        print(f"  失败  {name}" + (f"（{detail}）" if detail else ""))


# ---------------------------------------------------------------- 造字体
def make_glyf_font(path: Path, family: str, chars: str = "AB") -> Path:
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    order = [".notdef"] + list(chars)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({ord(c): c for c in chars})
    glyphs = {}
    for index, name in enumerate(order):
        pen = TTGlyphPen(None)
        if name != ".notdef":
            # 一个方块字形 + 一条斜线，保证轮廓点数不为 0
            left = 50 + index * 10
            pen.moveTo((left, 0))
            pen.lineTo((left, 600))
            pen.lineTo((left + 400, 600))
            pen.lineTo((left + 400, 0))
            pen.closePath()
        glyphs[name] = pen.glyph()
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({n: (600, 0) for n in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family, "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.save(str(path))
    return path


def make_cff_font(path: Path, family: str, chars: str = "AB") -> Path:
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.t2CharStringPen import T2CharStringPen

    order = [".notdef"] + list(chars)
    fb = FontBuilder(1000, isTTF=False)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({ord(c): c for c in chars})
    charstrings = {}
    for index, name in enumerate(order):
        pen = T2CharStringPen(600, None)
        if name != ".notdef":
            left = 50 + index * 10
            pen.moveTo((left, 0))
            pen.lineTo((left, 600))
            pen.lineTo((left + 400, 600))
            pen.lineTo((left + 400, 0))
            pen.closePath()
        charstrings[name] = pen.getCharString()
    fb.setupCFF(family.replace(" ", "") + "-Regular",
                {"FullName": family}, charstrings, {})
    fb.setupHorizontalMetrics({n: (600, 0) for n in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family, "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.save(str(path))
    return path


def make_ttc(path: Path, first: Path, second: Path) -> Path:
    from fontTools.ttLib import TTCollection, TTFont

    collection = TTCollection()
    collection.fonts = [TTFont(str(first)), TTFont(str(second))]
    collection.save(str(path))
    return path


# ---------------------------------------------------------------- 读字体
def load(path: Path):
    from fontTools.ttLib import TTFont

    return TTFont(str(path), fontNumber=0, lazy=False, recalcBBoxes=False,
                  recalcTimestamp=False)


def glyph_points(font) -> dict[str, tuple]:
    glyf = font["glyf"]
    out: dict[str, tuple] = {}
    for name in font.getGlyphOrder():
        glyph = glyf[name]
        if glyph.numberOfContours == 0:
            out[name] = (0, (), (), ())
            continue
        glyph.expand(glyf)
        coords, end_pts, flags = glyph.getCoordinates(glyf)
        prog = getattr(glyph, "program", None)
        out[name] = (glyph.numberOfContours, tuple(coords), tuple(end_pts),
                     tuple(flags),
                     prog.getBytecode() if prog is not None else b"")
    return out


def cff_bytecode(font) -> dict[str, bytes]:
    top = font["CFF "].cff.topDictIndex[0]
    return {name: top.CharStrings[name].bytecode
            for name in top.CharStrings.keys()}


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="omniform-font-"))
    detector = HeaderDetector()
    glyf_src = make_glyf_font(tmp / "mini-glyf.ttf", "Mini Glyf")
    cff_src = make_cff_font(tmp / "mini-cff.otf", "Mini CFF")
    ttc_src = make_ttc(tmp / "mini.ttc", glyf_src,
                       make_glyf_font(tmp / "mini-2.ttf", "Mini Glyf Two"))

    print("[1] 识别与登记")
    check("ttf 魔数认出字体域", detector.detect(glyf_src).category == FONT)
    check("otf 魔数认出字体域", detector.detect(cff_src).category == FONT)
    woff_probe = convert_font(glyf_src, tmp / "probe.woff", "woff")
    check("woff 魔数认出字体域", detector.detect(woff_probe).category == FONT,
          detector.detect(woff_probe).ext)
    woff2_probe = convert_font(glyf_src, tmp / "probe.woff2", "woff2")
    check("woff2 魔数认出字体域", detector.detect(woff2_probe).category == FONT,
          detector.detect(woff2_probe).ext)
    check("ttc 魔数认出字体域（集合只作读入源）",
          detector.detect(ttc_src).category == FONT)
    for ext in ("ttf", "otf", "woff", "woff2", "ttc"):
        fmt = HeaderDetector.EXT_MAP.get(ext)
        check(f"EXT_MAP 登记 .{ext}", fmt is not None and fmt.category == FONT,
              str(fmt))
    check("Formats 常量齐四个容器",
          all(getattr(Formats, n).category == FONT
              for n in ("TTF", "OTF", "WOFF", "WOFF2")))

    print("[2] 轮廓判定")
    check("glyf 字体判为 glyf", outline_of(load(glyf_src)) == "glyf")
    check("CFF 字体判为 cff", outline_of(load(cff_src)) == "cff")

    print("[3] glyf → woff / woff2：逐字形保真")
    base = load(glyf_src)
    base_pts = glyph_points(base)
    base_cmap = dict(base.getBestCmap())
    base_hmtx = {n: base["hmtx"][n] for n in base.getGlyphOrder()}
    for target in ("woff", "woff2"):
        out = convert_font(glyf_src, tmp / f"glyf.{target}", target)
        got = load(out)
        same_pts = glyph_points(got) == base_pts
        same_cmap = dict(got.getBestCmap()) == base_cmap
        same_hmtx = {n: got["hmtx"][n] for n in got.getGlyphOrder()} == base_hmtx
        check(f"glyf→{target} 轮廓点集一致", same_pts)
        check(f"glyf→{target} 字符映射一致", same_cmap)
        check(f"glyf→{target} 步进宽度一致", same_hmtx)
        magic = {"woff": b"wOFF", "woff2": b"wOF2"}[target]
        check(f"glyf→{target} 文件头正确", out.read_bytes()[:4] == magic,
              repr(out.read_bytes()[:4]))
        check(f"glyf→{target} 字体名不变",
              got["name"].getDebugName(1) == base["name"].getDebugName(1))

    print("[4] CFF → woff / woff2 / otf：charstring 一字不差")
    cff_base = load(cff_src)
    base_sheets = cff_bytecode(cff_base)
    for target in ("woff", "woff2", "otf"):
        out = convert_font(cff_src, tmp / f"cff-{target}.{target}", target)
        got = load(out)
        check(f"CFF→{target} charstring 一致", cff_bytecode(got) == base_sheets)
        check(f"CFF→{target} 仍是 CFF 轮廓", outline_of(got) == "cff")
    check("CFF→otf 保留 sfnt 版本 OTTO",
          load(tmp / "cff-otf.otf").sfntVersion == "OTTO")

    print("[5] 跨轮廓拒绝：说清原因、不留半成品")
    for src, target, want in ((glyf_src, "otf", "font.outline_mismatch"),
                              (cff_src, "ttf", "font.outline_mismatch")):
        dst = tmp / f"reject-{target}.{target}"
        try:
            convert_font(src, dst, target)
            check(f"{src.name}→{target} 应失败", False, "居然成功了")
        except FontError as exc:
            check(f"{src.name}→{target} 抛 {want}", exc.code == want, str(exc.code))
            # 想转 otf 就建议用 otf 源：other 指向「另一种轮廓的容器」
            check(f"{src.name}→{target} 给出替代轮廓",
                  exc.params.get("other") == target, str(exc.params))
            check(f"{src.name}→{target} 列出可落容器",
                  exc.params.get("allowed", "").count("woff") == 2,
                  str(exc.params))
        check(f"{src.name}→{target} 没有留下空文件", not dst.exists())

    print("[6] ttc 集合取第一份")
    out = convert_font(ttc_src, tmp / "from-ttc.woff2", "woff2")
    got = load(out)
    check("ttc→woff2 成功且字形数与第 0 份一致",
          got["maxp"].numGlyphs == base["maxp"].numGlyphs,
          f"{got['maxp'].numGlyphs} vs {base['maxp'].numGlyphs}")
    check("ttc→woff2 字体名取第 0 份",
          got["name"].getDebugName(1) == "Mini Glyf",
          str(got["name"].getDebugName(1)))

    print("[7] 参数与坏输入")
    try:
        convert_font(glyf_src, tmp / "x.foo", "foo")
        check("未知目标应失败", False)
    except FontError as exc:
        check("未知目标报 target_unsupported",
              exc.code == "font.target_unsupported", str(exc.code))
        check("未知目标带 target 占位符", exc.params.get("target") == "foo")
    # 表数量为 0 的 sfnt 能被 fontTools 打开，但没有轮廓：归 outline_unknown
    hollow = tmp / "hollow.ttf"
    hollow.write_bytes(b"\x00\x01\x00\x00" + b"\x00" * 40)
    try:
        convert_font(hollow, tmp / "hollow.woff", "woff")
        check("空壳字体应失败", False)
    except FontError as exc:
        check("空壳字体报 outline_unknown",
              exc.code == "font.outline_unknown", str(exc.code))
    not_font = tmp / "not-font.ttf"
    not_font.write_bytes(b"nope" * 16)
    try:
        convert_font(not_font, tmp / "not-font.woff", "woff")
        check("非字体应失败", False)
    except FontError as exc:
        check("非字体也报 unreadable", exc.code == "font.unreadable", str(exc.code))
    empty = tmp / "empty.ttf"
    empty.write_bytes(b"")
    try:
        convert_font(empty, tmp / "empty.woff", "woff")
        check("空文件应失败", False)
    except FontError as exc:
        check("空文件报 unreadable", exc.code == "font.unreadable", str(exc.code))

    print("[8] brotli 缺失时明确报错（不静默掉到半截产物）")
    real_ready = font_engine._woff2_ready
    font_engine._woff2_ready = lambda: False
    try:
        convert_font(glyf_src, tmp / "no-brotli.woff2", "woff2")
        check("缺 brotli 应失败", False)
    except FontError as exc:
        check("缺 brotli 报 woff2_unsupported",
              exc.code == "font.woff2_unsupported", str(exc.code))
    finally:
        font_engine._woff2_ready = real_ready
    check("恢复后 woff2 又能用",
          convert_font(glyf_src, tmp / "again.woff2", "woff2").stat().st_size > 0)

    print("[9] 错误码归类与三语词条")
    cases = {
        "不支持的字体目标：xyz": ("font.target_unsupported", "format"),
        "输出 WOFF2 需要 brotli 压缩库，当前环境缺少，请先运行安装依赖。":
            ("font.woff2_unsupported", "engine"),
        "未安装 fonttools，无法转换字体，请先运行安装依赖。":
            ("font.engine_missing", "engine"),
        "无法读取字体文件：invalid sfntVersion": ("font.unreadable", "io"),
        "这份文件里既没有 TrueType 轮廓也没有 PostScript 轮廓，可能不是字体文件。":
            ("font.outline_unknown", "input"),
        "字体写出后是空文件，已中止。": ("font.empty_output", "io"),
        "字体转换出错：boom": ("font.failed", "unknown"),
    }
    for text, (want_code, want_kind) in cases.items():
        code, params = classify_failure(text)
        check(f"归类 {want_code}", code == want_code, str(code))
        check(f"类别 {want_kind}", failure_kind(code) == want_kind,
              str(failure_kind(code)))
        if want_code in ("font.target_unsupported", "font.unreadable",
                         "font.failed"):
            check(f"{want_code} 提取占位符", bool(params), str(params))
    real_mismatch = (
        "这份字体是 TrueType（glyf） 轮廓，只能转成 ttf、woff、woff2；"
        "转 otf 需要重建轮廓曲线，本版不做（会改变字形细节）。"
        "需要另一种轮廓时请改用 otf 源，或用专业字体工具另行转换。"
    )
    code, params = classify_failure(real_mismatch)
    check("跨轮廓文案归类 outline_mismatch", code == "font.outline_mismatch",
          str(code))
    check("跨轮廓四个占位符齐全",
          set(params) == {"outline", "allowed", "target", "other"}, str(params))

    print("[10] 四目标在有字体源时全部可见")
    from bootstrap import build_service  # noqa: PLC0415

    svc = build_service()
    targets = {f.ext for f in svc.targets_for_format(Formats.TTF)}
    check("ttf 源列出四个容器", {"ttf", "otf", "woff", "woff2"} <= targets,
          str(sorted(targets)))
    targets_otf = {f.ext for f in svc.targets_for_format(Formats.OTF)}
    check("otf 源列出四个容器", {"ttf", "otf", "woff", "woff2"} <= targets_otf,
          str(sorted(targets_otf)))
    targets_png = {f.ext for f in svc.targets_for_format(Formats.PNG)}
    check("图片源不会冒字体目标",
          not ({"woff", "woff2", "ttf"} & targets_png), str(sorted(targets_png)))

    print("\n词条检查（三语）")
    locales = {}
    for lang in ("zh-CN", "en", "ar"):
        locales[lang] = json.loads(
            (ROOT / "locales" / lang / "messages.json").read_text(encoding="utf-8"))
    codes = [c for c in locales["zh-CN"] if c.startswith("font.")]
    check("字体域词条 8 条", len(codes) == 8, str(sorted(codes)))
    for code in sorted(codes):
        texts = [locales[lang].get(code) for lang in ("zh-CN", "en", "ar")]
        check(f"{code} 三语齐全", all(texts), str(texts))
        import re

        groups = [set(re.findall(r"\{(\w+)\}", t or "")) for t in texts]
        check(f"{code} 占位符一致", len({frozenset(g) for g in groups}) == 1,
              str(groups))

    print(f"\n合计 {passed + failed} 项，失败 {failed} 项")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
