"""从代码导出能力矩阵：python scripts/gen_capabilities.py

产物：docs/能力矩阵.md（全 CRLF）。改格式、加目标后重新运行本脚本，
再用 --check 确认仓库里的文档与代码一致，避免文档写一套、代码做一套。

    python scripts/gen_capabilities.py            # 重新生成
    python scripts/gen_capabilities.py --check    # 只校验，不一致时退出码 1

数据来源都是代码本身：
  · 源格式  ← infrastructure.detector.HeaderDetector.EXT_MAP
  · 目标    ← application.facade.ConversionService.targets_for_format（界面显示的那份）
  · 伪目标  ← 同表里带连字符的操作名，中文名取 application.routing._PSEUDO_LABELS
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from application.routing import _PSEUDO_LABELS  # noqa: E402
from bootstrap import build_service  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402
from version import __version__  # noqa: E402

OUT = ROOT / "docs" / "能力矩阵.md"
GENERATED_MARK = "生成于"

# 归档容器与单文件压缩对任何输入都成立（把文件装进 zip / 压成 zst），
# 逐行重复只会把主表撑爆，因此单列一节说明。
ARCHIVE_EXTS = {"zip", "7z", "tar", "tar.gz", "tar.bz2", "tar.xz", "tar.zst",
                "gz", "bz2", "xz", "zst", "br", "lz4", "tar.br"}

# 分卷压缩对任何输入也成立，和上面的封装同属"归档域"，单列说明不逐行重复。
SPLIT_OPS = {"zip-split", "7z-split"}

CATEGORY_TITLES = {
    "image": "图片",
    "document": "文档与 PDF",
    "data": "数据与表格",
    "media": "音视频",
    "subtitle": "字幕",
    "archive": "压缩归档",
    "config": "配置文件",
}

# 引擎与可选依赖是人工维护的事实：代码里看不出"这个目标需要 LibreOffice"，
# 它写在各个 engine 的 available() 里，改引擎时要同步这张表。
ENGINES = [
    ("Pillow（内置依赖）", "图片全格式读写、ICO、宫格拼图、目标体积压缩", "随包"),
    ("pillow-heif", "HEIC / AVIF 读写", "随包"),
    ("pillow-jxl-plugin", "JPEG XL 读写", "可选，未装则该目标自动隐藏"),
    ("OpenEXR", "EXR 高动态范围读写", "随包"),
    ("psd-tools", "PSD 合并图读取与分层导出", "随包"),
    ("FFmpeg", "音视频转码、抽帧、字幕烧录、响度标准化、截取", "Windows 随包；macOS/Linux 自备"),
    ("LibreOffice", "Office/ODF/RTF→PDF、PPT 逐页转图、docx→HTML、SVG 渲染", "设置页按需下载"),
    ("UnRAR", "RAR 解压", "Windows 随包；macOS/Linux 自备"),
    ("PyArrow", "Parquet / ORC 读写", "设置页按需下载"),
    ("OCR 包（Tesseract/PaddleOCR 路线）", "扫描 PDF 加文字层、识别文本、图片识别文字", "设置页按需下载"),
    ("extract-msg", "Outlook .msg 读取", "GPL-3.0，默认不装"),
]


def target_labels() -> dict[str, str]:
    """伪操作中文名：界面文案（语言包 ui.target.*）优先，代码裸标签兜底。"""
    labels = dict(_PSEUDO_LABELS)
    path = ROOT / "locales" / "zh-CN" / "ui.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return labels
    for key, value in data.items():
        if key.startswith("ui.target.") and isinstance(value, str) and value:
            labels[key[len("ui.target."):]] = value
    return labels


def collect():
    svc = build_service(max_jobs=1)
    labels = target_labels()
    sources: dict[str, object] = {}
    for _key, fmt in HeaderDetector.EXT_MAP.items():
        if "-" in fmt.ext:
            continue                      # 伪操作不作为输入
        sources.setdefault(fmt.ext, fmt)

    rows = []
    pseudo: dict[str, list[str]] = {}
    wrappers: set[str] = set()
    total_pairs = 0
    for ext in sorted(sources):
        src = sources[ext]
        # 普通目标取"可达"（含 ≤3 跳），与界面下拉一致；
        # 工具操作只算"直连"，否则 docx 这种会被多跳推导出六十多个 PDF 操作。
        direct = svc.registry.targets_for(src)
        ops = {f.ext for f in direct
               if "-" in f.ext and f.ext not in SPLIT_OPS}
        targets = svc.targets_for_format(src)
        plain = []
        for f in targets:
            if "-" in f.ext:
                continue
            if f.ext in ARCHIVE_EXTS:
                wrappers.add(f.ext)       # 归档封装对所有输入都成立，单列
                continue
            plain.append(f.ext + (f"+{f.codec}" if f.codec else ""))
        plain = sorted(dict.fromkeys(plain))
        for op in sorted(ops):
            pseudo.setdefault(op, []).append(ext)
        total_pairs += len(plain)
        rows.append({"ext": ext, "cat": src.category, "targets": plain,
                     "ops": sorted(ops)})
    pseudo = {name: {"label": labels.get(name, ""), "inputs": inputs}
              for name, inputs in pseudo.items()}
    return svc, rows, pseudo, sorted(wrappers), total_pairs


def build_markdown(svc, rows, pseudo: dict[str, str], wrappers: list[str],
                   total_pairs: int) -> str:
    out: list[str] = []
    add = out.append
    converters = len(svc.registry.converters())
    all_targets = {t for r in rows for t in r["targets"]}
    add("# 万象 OmniForm 能力矩阵")
    add("")
    add("> 本文件由 `scripts/gen_capabilities.py` 从代码自动导出，**不要手改**。"
        "改格式后重新运行脚本，再用 `--check` 校验。")
    add(f"> 版本 {__version__}；生成时间见文末。")
    add("")
    add("## 一、概览")
    add("")
    add("| 指标 | 数值 |")
    add("| --- | --- |")
    add(f"| 可识别的源格式 | {len(rows)} |")
    add(f"| 去重后的普通目标格式 | {len(all_targets)} |")
    add(f"| 源 → 目标 组合（含多跳） | {total_pairs} |")
    add(f"| 转换器（插件） | {converters} |")
    add(f"| 带参数的伪操作 | {len(pseudo)} |")
    add("")
    add("普通目标 = 能当中间格式继续转的；伪操作 = 产物是目录、或必须附带参数的操作，"
        "不能作为中转站。表里给的是**实际可达**的目标（含 ≤3 跳绕路），"
        "与界面下拉里显示的一致。")
    add("")
    if wrappers:
        add("任何输入都可以额外封装或压缩成："
            + "、".join(f"`{w}`" for w in wrappers)
            + "；打包时还能按体积分卷（`zip-split`、`7z-split`）。"
            "这一组对所有格式成立，不逐行重复。")
        add("")

    by_cat: dict[str, list[dict]] = {}
    for r in rows:
        by_cat.setdefault(r["cat"], []).append(r)

    add("## 二、按类别看源与目标")
    add("")
    for cat in ("image", "document", "data", "media", "subtitle", "archive",
                "config"):
        group = by_cat.get(cat)
        if not group:
            continue
        add(f"### {CATEGORY_TITLES.get(cat, cat)}（{len(group)} 种输入）")
        add("")
        add("| 输入 | 可转目标 | 该输入上的工具操作 |")
        add("| --- | --- | --- |")
        for r in group:
            tg = "、".join(f"`{t}`" for t in r["targets"]) or "—"
            ops = "、".join(f"`{o}`" for o in r["ops"]) or "—"
            add(f"| `{r['ext']}` | {tg} | {ops} |")
        add("")

    add("## 三、工具操作（伪目标）")
    add("")
    add("这些目标是「对文件做一件事」而不是「换一种格式」，产物可能是目录、"
        "JSON 报告或带参数的多文件结果，所以不能作为中间格式继续转。"
        "「可用输入」只算直连，不含绕路。")
    add("")
    add("| 目标名 | 说明 | 可用输入 |")
    add("| --- | --- | --- |")
    for name in sorted(pseudo):
        label = pseudo[name]["label"] or "—"
        ins = "、".join(f"`{s}`" for s in pseudo[name]["inputs"])
        add(f"| `{name}` | {label} | {ins} |")
    add("")

    add("## 四、引擎与可选依赖")
    add("")
    add("| 组件 | 负责 | 分发方式 |")
    add("| --- | --- | --- |")
    for name, job, dist in ENGINES:
        add(f"| {name} | {job} | {dist} |")
    add("")
    add("缺引擎时的行为：目标自动隐藏或转换前提示缺失原因，错误码带本地化文案；"
        "`--check-engines --json` 可一次列出全部引擎状态。")
    add("")
    return "\r\n".join(out) + "\r\n"


def strip_mark(text: str) -> str:
    """去掉生成时间，只比内容。"""
    return "\n".join(line for line in text.replace("\r\n", "\n").split("\n")
                     if GENERATED_MARK not in line)


def main() -> int:
    check = "--check" in sys.argv
    svc, rows, pseudo, wrappers, total_pairs = collect()
    body = build_markdown(svc, rows, pseudo, wrappers, total_pairs)
    import time
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime())
    text = body + f"{GENERATED_MARK} {stamp}（本机源码运行）\r\n"
    text = text.replace("\r\n", "\n").replace("\n", "\r\n")

    if check:
        if not OUT.exists():
            print("能力矩阵.md 不存在，先运行一次生成")
            return 1
        old = OUT.read_bytes().decode("utf-8")
        if strip_mark(old) != strip_mark(text):
            print("能力矩阵与代码不一致：请运行 scripts/gen_capabilities.py 重新生成")
            return 1
        print(f"一致：{len(rows)} 种输入、{len(pseudo)} 个伪操作")
        return 0

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(text.encode("utf-8"))
    print(f"已写入 {OUT}（{len(rows)} 种输入、{total_pairs} 个组合、"
          f"{len(pseudo)} 个伪操作）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
