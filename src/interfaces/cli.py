"""CLI 入口：argparse。

用法：
  python cli.py convert <文件/文件夹...> <目标格式> [-q 质量]
  python cli.py targets <文件/文件夹>
  python cli.py watch <目录...> --rule png=webp [--output 输出目录] [--once]

目标格式示例：webp / png / docx / zip / 7z / tar.gz / tar.xz / unzip
  - 压缩：convert 文件夹或文件... zip
  - 解压：convert 压缩包.zip unzip
  - 自动：watch 目录 --target jpg，新增文件按规则自动转换
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from threading import Event, Lock, Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bootstrap  # noqa: E402
from application import auto_dispatch  # noqa: E402
from application.events import Events  # noqa: E402
from application.watcher import FolderWatcher  # noqa: E402
from bootstrap import build_service  # noqa: E402
from domain.builtin_presets import builtin_names, resolve_builtin  # noqa: E402
from domain.model import (  # noqa: E402
    ARCHIVE,
    Format,
    Formats,
    elapsed_seconds,
)
from infrastructure.config import ConfigStore  # noqa: E402
from infrastructure.job_history import sequence_of  # noqa: E402
from infrastructure.locale_packs import (  # noqa: E402
    build_pack,
    install_pack,
    read_pack,
    uninstall_pack,
    verify_pack,
)
from infrastructure.locale_release import (  # noqa: E402
    load_private_key,
    release_locales,
)
from infrastructure.locale_store import (  # noqa: E402
    LocaleStoreError,
    apply_updates,
    generate_keypair,
    install_entry,
    load_catalog,
    load_trusted_keys,
    parse_catalog,
    public_key_record,
    sign_data,
    update_entries,
    verify_signature,
)
from infrastructure.locales import LocaleService  # noqa: E402
from infrastructure.pseudo_locale import write_pseudo_locale  # noqa: E402
from infrastructure.updater import (  # noqa: E402
    UpdateError,
    check_update,
    default_manifest_url,
    download_asset,
    download_update,
    find_asset,
    is_installed_build,
    platform_key,
    sha256_file,
    spawn_update_helper,
)
from paths import BASE_ROOT, EXTERNAL_LOCALES_DIR, LOCALES_DIR, default_output_root  # noqa: E402
from version import __version__  # noqa: E402

_PSEUDO_CATEGORY = {
    "print": "document",        # 真实类别由 resolve_target 按源裁定
    "image-grid": "image",
    "image-ocr": "image",
    "pdf-ocr": "document",
    "pdf-ocr-text": "document",
    "pdf-merge": "document",
    "pdf-insert": "document",
    "pdf-pages": "document",
    "pdf-rotate": "document",
    "pdf-compress": "document",
    "pdf-delete": "document",
    "pdf-reorder": "document",
    "pdf-decrypt": "document",
    "pdf-crop": "document",
    "pdf-watermark": "document",
    "pdf-images": "document",
    "pdf-fields": "document",
    "pdf-form-create": "document",
    "pdf-forms": "document",
    "pdf-info": "document",
    "pdf-metadata": "document",
    "pdf-stamp": "document",
    "pdf-pagenum": "document",
    "pdf-toc": "document",
    "pdf-encrypt": "document",
    "pdf-nup": "document",
    "pdf-booklet": "document",
    "pdf-split-toc": "document",
    "pdf-flatten": "document",
    "pdf-shrink": "document",
    "pdf-a": "document",
    "pdf-split-parts": "document",
    "pdf-resize": "document",
    "pdf-autocrop": "document",
    "pdf-attachments": "document",
    "pdf-cropbox-reset": "document",
    "pdf-page-labels": "document",
    "pdf-link-report": "document",
    "pdf-outline-shift": "document",
    "pdf-check": "document",
    "pdf-redact": "document",
    "pdf-forms-export": "document",
    "pdf-clean-blank": "document",
    "pdf-metadata-strip": "document",
    "pdf-outline-generate": "document",
    "pdf-watermark-tile": "document",
    "pdf-annots-export": "document",
    "pdf-annot-summary": "document",
    "pdf-outline-number": "document",
    "pdf-text-find": "document",
    "pdf-compare": "document",
    "pdf-forms-import": "document",
    "pdf-font-report": "document",
    "pdf-attach-add": "document",
    "pdf-bates-number": "document",
    "pdf-outline-export": "document",
    "pdf-outline-import": "document",
    "pdf-bookmark-copy": "document",
    "pdf-rasterize": "document",
    "pdf-longimage": "document",
    "pdf-margin": "document",
    "pdf-to-tiff": "document",
    "pdf-thumbnails": "document",
    "pdf-crop-marks": "document",
    "pdf-signature": "document",
    "pdf-bleed-add": "document",
    "pdf-fold-marks": "document",
    "pdf-registration-marks": "document",
    "pdf-print-check": "document",
    "pdf-color-report": "document",
    "pdf-tile-poster": "document",
    "pdf-tile-guide": "document",
    "pdf-bleed-mirror": "document",
    "pdf-binding-marks": "document",
    "pdf-gutter-add": "document",
    "pdf-spine": "document",
    "pptx-editable": "document",
    "unzip": "archive",
    "zip-split": "archive",
    "7z-split": "archive",
    "frame": "media",
    "frames": "media",
    "storyboard": "media",
    "alac": "media",
}


_CLI_LOCALES = LocaleService()


def _cli_text(locale: str | None, key: str, fallback: str, **params) -> str:
    """CLI 提示语按 --language 取词条；缺词时退回中文原句（占位符照样替换）。"""
    text = _CLI_LOCALES.translate(locale, key, params, fallback=fallback)
    if params and text:
        try:
            return text.format(**params)
        except (KeyError, IndexError, ValueError):
            return text
    return text


def _failure_text(locale: str | None, job, error: str) -> str:
    """失败原因优先按错误码取词条；没码或没词条时退回引擎给的原文。

    默认语言一律用引擎原文：通用词条会把「源共 3 页」这类细节抹掉。
    """
    code = getattr(job, "error_code", None)
    params = getattr(job, "error_params", None) or {}
    target = _CLI_LOCALES.normalize(locale) if locale else None
    if isinstance(code, str) and code and target and target != _CLI_LOCALES.default:
        text = _CLI_LOCALES.translate(target, code, params)
        if text and text != code:
            return text
    return error


def _resolve_language(raw: str | None) -> str | None:
    """把 --language 的别名归一化；不支持的语言直接拒绝，避免静默退回中文。"""
    if not raw:
        return None
    code = _CLI_LOCALES.normalize(raw)
    if code is None:
        available = ", ".join(info.code for info in _CLI_LOCALES.languages)
        raise SystemExit(_cli_text(
            None, "cli.unsupported_language",
            f"不支持的语言：{raw}；可用：{available}",
            language=raw, available=available,
        ))
    return code


def resolve_target(svc, ext: str, sources: list[Path]) -> Format:
    """把目标扩展名解析成带域分类的 Format（CLI 与 watch 共用）。"""
    ext = ext.lower().lstrip(".")
    if ext == "unzip":
        return Formats.UNZIP
    if ext == "zip-split":
        return Formats.ZIP_SPLIT
    if ext == "7z-split":
        return Formats.SEVEN_Z_SPLIT
    if ext == "gif" and all(
        svc.detector.detect(s).category == "media" for s in sources
    ):
        # 视频转 GIF：gif 默认是图片格式，源为音视频时按 MEDIA 目标处理
        return Format("gif", "media")
    if ext == "webp" and all(
        svc.detector.detect(s).category == "media" for s in sources
    ):
        # 视频转动图 WebP：同上，避免被图片插件接手
        return Format("webp", "media")
    if ext == "txt" and all(
        svc.detector.detect(s).category == "document" for s in sources
    ):
        # PDF / docx 提取文本
        return Format("txt", "document")
    if ext == "md" and all(
        svc.detector.detect(s).category == "document" for s in sources
    ):
        # docx 转 Markdown
        return Format("md", "document")
    if ext == "md" and all(
        svc.detector.detect(s).category == "data" for s in sources
    ):
        # 表格导出 Markdown
        return Format("md", "data")
    if ext == "html" and all(
        svc.detector.detect(s).category == "data" for s in sources
    ):
        # 表格直出单文件 HTML
        return Format("html", "data")
    if ext == "pdf" and all(
        svc.detector.detect(s).category == "data" for s in sources
    ):
        # 表格直出 PDF：走数据引擎的 PyMuPDF 排版，不绕 xlsx + LibreOffice
        return Format("pdf", "data")
    if ext == "print":
        # 打印的类别跟着源走：图片的「打印」算图片组，PDF/Word 的算文档组。
        # planner 按类别找插件，类别给错会报「不支持这种转换」。
        cats = {svc.detector.detect(s).category for s in sources}
        return Format(ext, cats.pop() if len(cats) == 1 else "document")
    if ext in _PSEUDO_CATEGORY:
        return Format(ext, _PSEUDO_CATEGORY[ext])
    known = svc.detector.EXT_MAP.get(ext)
    return Format(ext, known.category) if known else Format(ext, "image")


def _source_ext(path: Path) -> str:
    """规则匹配用扩展名；复合压缩包按 tar.gz 这种整体匹配。"""
    lower = path.name.lower()
    for suffix in (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst", ".tgz", ".txz"):
        if lower.endswith(suffix):
            return suffix.lstrip(".")
    return path.suffix.lower().lstrip(".")


# 目录输入的噪音过滤见 `_is_noise_file`：网页拖文件夹本来就递归展开，
# 命令行这条以前把目录当文件转，直接给一句「不支持 dir → webp」。


# 目录展开时不算「要转的文件」的临时/半截文件后缀（下载器、编辑器、系统都留这些）
_NOISE_SUFFIXES = {
    ".part", ".crdownload", ".download", ".tmp", ".temp",
    ".bak", ".swp", ".swo", ".lock", ".partial",
}


def _is_noise_file(path: Path, root: Path) -> bool:
    """目录里该跳过的条目：隐藏项、编辑器/下载器留下的半截文件。

    隐藏不只判文件名：`.git/`、`.thumbnails/` 这种隐藏目录要整枝跳过，
    否则带版本库的目录会被扫出成千上万个内部文件。
    """
    parts = path.relative_to(root).parts
    if any(part.startswith(".") for part in parts):
        return True
    name = path.name
    if name.startswith("~$"):                 # Office 临时锁文件
        return True
    return path.suffix.lower() in _NOISE_SUFFIXES


def expand_directory(root: Path, *, recursive: bool) -> tuple[list[Path], int]:
    """把目录展开成待转文件列表：返回 (文件, 跳过的噪音条数)。

    递归时按相对路径排序，同一目录两次给的清单一致（计划可复现，
    `--dry-run` 与真跑看到的顺序也一致）。
    """
    walker = root.rglob("*") if recursive else root.glob("*")
    files: list[Path] = []
    noise = 0
    for path in walker:
        try:
            if not path.is_file():
                continue
        except OSError:                        # 断链、无权限的条目直接跳过
            continue
        if _is_noise_file(path, root):
            noise += 1
            continue
        files.append(path)
    files.sort(key=lambda p: str(p.relative_to(root)).lower())
    return files, noise


def _is_bundle_target(svc, ext: str) -> bool:
    """目标是「把整个目录打成一个包」的压缩类？这类不能把目录拆成文件。"""
    if ext in ("unzip", "zip-split", "7z-split"):
        return True                           # 解压与分卷都按整个路径处理
    known = svc.detector.EXT_MAP.get(ext)
    return bool(known is not None and known.category == ARCHIVE)


def _print_skipped_unknown(language: str | None,
                           items: list[tuple[Path, str]]) -> None:
    """目录里认不出格式的文件：逐条「[跳过] 名字：XYZ 这种格式不认识」。

    只在人读模式下调用；`--json` 把这些行放进 `skipped` 数组。
    """
    for path, ex in items:
        title = (ex or "").upper() or "?"
        detail = _cli_text(language, "cli.unknown_type",
                           f"{title} 这种格式不认识，换个目标或先确认文件本身",
                           ext=title)
        print(_cli_text(language, "cli.file_skipped",
                        f"[跳过] {Path(path).name}：{detail}",
                        name=Path(path).name, detail=detail))


def _option_value(raw: str) -> object:
    """--option 的值按字面量还原：true/false → 布尔，纯数字 → 数字，其余字符串。"""
    text = raw.strip()
    lowered = text.lower()
    if lowered in ("true", "yes", "on"):
        return True
    if lowered in ("false", "no", "off"):
        return False
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _parse_rules(items: list[str] | None) -> dict[str, str]:
    rules: dict[str, str] = {}
    for raw in items or []:
        if "=" not in raw:
            raise SystemExit(f"规则格式应为 源扩展名=目标格式：{raw}")
        src, target = raw.split("=", 1)
        src = src.strip().lower().lstrip(".")
        target = target.strip().lower().lstrip(".")
        if not src or not target:
            raise SystemExit(f"规则格式应为 源扩展名=目标格式：{raw}")
        rules[src] = target
    return rules


def _load_watch_file(path: Path) -> tuple[list[dict], float | None, float | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"读取监听配置失败：{exc}") from exc
    if isinstance(data, list):
        items = data
        interval = settle = None
    else:
        items = data.get("watch") or data.get("roots") or []
        interval = data.get("interval")
        settle = data.get("settle")
    if not isinstance(items, list):
        raise SystemExit("监听配置的 watch 必须是数组")
    return items, interval, settle


def _watch_specs(args) -> tuple[list[dict], float, float]:
    specs: list[dict] = []
    config_interval = config_settle = None
    cli_preset = str(getattr(args, "preset", "") or "").strip()
    if getattr(args, "config", None):
        cfg_path = Path(args.config).expanduser()
        items, config_interval, config_settle = _load_watch_file(cfg_path)
        base = cfg_path.parent
        for item in items:
            if not isinstance(item, dict) or not item.get("dir"):
                raise SystemExit("监听配置项缺少 dir")
            root = Path(str(item["dir"])).expanduser()
            if not root.is_absolute():
                root = (base / root).resolve()
            else:
                root = root.resolve()
            output = item.get("output")
            if output:
                output = Path(str(output)).expanduser()
                if not output.is_absolute():
                    output = (base / output).resolve()
                else:
                    output = output.resolve()
            rules = item.get("rules") or {}
            if not isinstance(rules, dict):
                raise SystemExit("监听配置的 rules 必须是对象")
            specs.append({
                "root": root,
                "output": output,
                "rules": {str(k).lower().lstrip("."): str(v).lower().lstrip(".")
                          for k, v in rules.items()},
                "target": (str(item["target"]).lower().lstrip(".") if item.get("target") else None),
                "recursive": bool(item.get("recursive", True)),
                "flatten": bool(item.get("flatten", False)),
                # 配置文件里一项一项可以各套各的预设；命令行 --preset 兜底
                "preset": str(item.get("preset") or "").strip() or cli_preset,
            })

    cli_rules = _parse_rules(args.rule)
    for raw in args.dirs:
        specs.append({
            "root": Path(raw).expanduser().resolve(),
            "output": Path(args.output).expanduser().resolve() if args.output else None,
            "rules": dict(cli_rules),
            "target": (args.target.lower().lstrip(".") if args.target else None),
            "recursive": not args.no_recursive,
            "flatten": args.flatten,
            "preset": cli_preset,
        })
    if not specs:
        raise SystemExit("请给出监听目录，或用 --config 指定监听配置")

    interval = args.interval if args.interval is not None else (config_interval or 2.0)
    settle = args.settle if args.settle is not None else (config_settle or 2.0)
    for spec in specs:
        if not spec["rules"] and not spec["target"]:
            raise SystemExit(f"监听目录缺少规则或 --target：{spec['root']}")
        if not spec["root"].is_dir():
            raise SystemExit(f"监听目录不存在：{spec['root']}")
    return specs, float(interval), float(settle)


def _watch_preset_params(language: str, name: str) -> dict:
    """命令行/配置里的 preset 名字 → 转换参数。

    先认内置档（`builtin:small` 这类，不读配置），再找界面里存过的预设。
    名字写了却找不到就直接退出：监听是长期跑的东西，让用户以为套上了、
    实际按默认参数转了几个月，比当场报错难查得多。
    """
    text = str(name or "").strip()
    if not text:
        return {}
    builtin = resolve_builtin(text)
    if builtin is not None:
        return builtin
    entry = find_preset(text)
    if entry is None:
        names = "、".join([*builtin_names(),
                          *[str(p.get("name")) for p in cli_presets()[:8]]])
        print(_cli_text(
            language, "cli.watch_preset_missing",
            f"找不到预设「{text}」。可用：{names}",
            name=text, names=names))
        raise SystemExit(2)
    try:
        return preset_payload(entry)
    except ValueError as exc:
        print(_cli_text(language, "cli.preset_broken",
                        f"预设「{text}」的高级参数有问题：{exc}",
                        name=text, detail=str(exc)))
        raise SystemExit(2) from exc


def _relative_dest(root: Path, source: Path, output: Path | None,
                   flatten: bool) -> Path:
    if output is None:
        return source.parent
    if flatten:
        return output
    try:
        rel = source.relative_to(root).parent
    except ValueError:
        rel = Path(".")
    return output / rel


def _mark_output(watcher: FolderWatcher, output: Path | None) -> None:
    if output is None:
        return
    try:
        if output.is_dir():
            for child in output.rglob("*"):
                if child.is_file():
                    watcher.mark_processed(child)
        elif output.is_file():
            watcher.mark_processed(output)
    except OSError:
        pass


_CONFLICT_MODES = ("rename", "overwrite", "skip")


def _conflict_override(args, language: str | None = None) -> str | None:
    """`--on-conflict` 的本次取值。

    只对这一条命令生效，**不写回配置**：设置页那项是「长期默认」，而同名处理
    恰恰是每次都可能不一样（做增量就 skip，老板要覆盖就 overwrite）。以前只能
    去设置页改一项、转完再改回来，脚本里根本没法用。
    """
    raw = getattr(args, "on_conflict", None)
    if raw is None:
        return None
    mode = str(raw).strip().lower()
    if mode in _CONFLICT_MODES:
        return mode
    language = language or _resolve_language(getattr(args, "language", None))
    print(_cli_text(
        language, "cli.conflict_bad",
        f"--on-conflict 不认识「{raw}」；可选：rename（自动改名）/ "
        f"overwrite（覆盖）/ skip（已有同名产物就跳过）",
        value=raw, options="rename / overwrite / skip"))
    sys.exit(2)


def _print_conflict_note(language: str, mode: str, quiet: bool = False) -> None:
    """说清「这只对本次生效」，覆盖模式还要点明会替换掉已有产物。"""
    if quiet:
        return
    if mode == "overwrite":
        print(_cli_text(
            language, "cli.conflict_overwrite_warn",
            "[注意] 本次同名处理：overwrite——已有的同名产物会被替换，"
            "且只对这一次生效（设置页不变）",
            mode=mode))
        return
    print(_cli_text(
        language, "cli.conflict_this_run",
        f"[本次] 同名处理：{mode}（只对这一次生效，设置页不变）",
        mode=mode))


def _service_from_args(args):
    """CLI 统一组装入口：允许临时覆盖重试次数、路由跳数、产物抽检与同名处理。"""
    svc = build_service(
        job_retries=getattr(args, "job_retries", None),
        max_hops=getattr(args, "max_hops", None),
        verify=False if getattr(args, "no_verify", False) else None,
    )
    mode = _conflict_override(args)
    if mode and getattr(svc, "storage", None) is not None:
        svc.storage.set_rules(conflict=mode)
    return svc


def cmd_watch(args) -> None:
    language = _resolve_language(getattr(args, "language", None))
    specs, interval, settle = _watch_specs(args)
    svc = _service_from_args(args)
    watch_conflict = _conflict_override(args, language)
    if watch_conflict:
        _print_conflict_note(language, watch_conflict)
    state_path = None if args.dry_run else (
        Path(args.state).expanduser() if args.state else BASE_ROOT / "data" / "watch-state.json"
    )
    watchers: list[tuple[FolderWatcher, dict]] = []
    for spec in specs:
        # 参数一次解析好：每个文件都去查配置既慢，也会让中途改预设的语义变模糊
        spec["preset_params"] = _watch_preset_params(language, spec.get("preset", ""))
        ignore: tuple[Path, ...] = ()
        output = spec["output"]
        if output is not None and output != spec["root"]:
            try:
                output.relative_to(spec["root"])
                ignore = (output,)
            except ValueError:
                pass
        watcher = FolderWatcher(
            spec["root"], recursive=spec["recursive"], settle=settle,
            include_existing=args.include_existing, state_path=state_path,
            ignore_dirs=ignore,
        )
        watchers.append((watcher, spec))
        if output:
            print(_cli_text(
                language, "cli.watch_to", f"监听：{spec['root']} → {output}",
                path=str(spec["root"]), output=str(output)))
        else:
            print(_cli_text(
                language, "cli.watch_source",
                f"监听：{spec['root']}（输出到源目录）",
                path=str(spec["root"])))
        if spec.get("preset"):
            print("  " + _cli_text(
                language, "cli.watch_preset", f"参数：套「{spec['preset']}」",
                name=spec["preset"]))

    svc.subscribe(Events.DONE, lambda job_id, job, result: _print_line(
        "  " + _cli_text(language, "cli.done", f"[完成] {result.output}",
                         path=str(result.output))
        + _elapsed_text(language, job)))
    svc.subscribe(Events.FAILED, lambda job_id, job, error: _print_line(
        "  " + _cli_text(
            language, "cli.failed", f"[失败] {error}",
            error=_failure_text(language, job, error))
        + _elapsed_text(language, job)))
    rules_text = "; ".join(
        f"{w['root']}: " + (", ".join(f"{k}→{v}" for k, v in w["rules"].items())
                            or f"*→{w['target']}")
        for _, w in watchers
    )
    print(_cli_text(language, "cli.rules", f"规则：{rules_text}",
                    rules=rules_text))
    print(_cli_text(language, "cli.watch_hint", "按 Ctrl+C 停止。"))

    previewed: set[Path] = set()

    def handle_ready(watcher: FolderWatcher, spec: dict) -> None:
        for source in watcher.poll():
            ext = _source_ext(source)
            target_ext = spec["rules"].get(ext) or spec["target"]
            if target_ext == auto_dispatch.AUTO_TARGET:
                # 与网页同一份规则：按类型各挑默认目标；没有默认动作的如实说一句
                target_ext = auto_dispatch.auto_target(ext)
                if not target_ext:
                    note = _auto_no_target_text(language, source, ext)
                    watcher.mark_processed(source)   # 别每轮都重复报同一个文件
                    print(_cli_text(language, "cli.file_skipped",
                                    f"[跳过] {source.name}：{note}",
                                    name=source.name, detail=note))
                    continue
            if not target_ext:
                continue
            if args.dry_run:
                if source in previewed:
                    continue
                previewed.add(source)
            dest_dir = _relative_dest(spec["root"], source, spec["output"],
                                      spec["flatten"])
            if args.dry_run:
                print(_cli_text(
                    language, "cli.plan",
                    f"[计划] {source} → {target_ext} → {dest_dir}",
                    src=str(source), target=target_ext, dest=str(dest_dir)))
                continue
            try:
                target = resolve_target(svc, target_ext, [source])
                svc.storage.set_default_dir(dest_dir)
                jid = svc.convert_one(source, target,
                                      preset=dict(spec.get("preset_params") or {}),
                                      language=language)
                svc.wait_all()
                job = svc.status(jid)
                output = getattr(job, "output", None) if job else None
                if job is not None and job.status == "done":
                    _mark_output(watcher, output)
                    watcher.mark_processed(source)
                else:
                    delay = watcher.mark_failed(
                        source,
                        max_retries=args.retries,
                        base_delay=args.retry_delay,
                        max_delay=args.retry_max_delay,
                    )
                    if delay < 0:
                        print("  " + _cli_text(
                            language, "cli.giveup",
                            f"[放弃] {source.name}：已达重试上限，不再尝试",
                            name=source.name))
                    else:
                        print("  " + _cli_text(
                            language, "cli.retry",
                            f"[重试] {source.name}：{delay:g} 秒后重试",
                            name=source.name, delay=f"{delay:g}"))
            except Exception as exc:  # 单个文件失败不能中断监听
                delay = watcher.mark_failed(
                    source,
                    max_retries=args.retries,
                    base_delay=args.retry_delay,
                    max_delay=args.retry_max_delay,
                )
                print("  " + _cli_text(
                    language, "cli.file_failed",
                    f"[失败] {source.name}：{exc}",
                    name=source.name, error=str(exc)))
                if delay < 0:
                    print("  " + _cli_text(
                        language, "cli.giveup",
                        f"[放弃] {source.name}：已达重试上限，不再尝试",
                        name=source.name))
                elif delay > 0:
                    print("  " + _cli_text(
                        language, "cli.retry",
                        f"[重试] {source.name}：{delay:g} 秒后重试",
                        name=source.name, delay=f"{delay:g}"))

    if args.once:
        # 两轮扫描 + settle：第一轮登记指纹，等待写入稳定，第二轮才处理。
        for watcher, _ in watchers:
            watcher.poll()
        time.sleep(settle)
        for watcher, spec in watchers:
            handle_ready(watcher, spec)
        return

    try:
        while True:
            for watcher, spec in watchers:
                handle_ready(watcher, spec)
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\n" + _cli_text(language, "cli.watch_stopped", "已停止监听。"))


def _elapsed_text(language: str | None, job) -> str:
    """「 · 用时 1.8 秒」后缀；拿不到耗时就不加，绝不显示「0 秒」。"""
    seconds = elapsed_seconds(
        getattr(job, "started_at", None), getattr(job, "finished_at", None))
    if seconds is None:
        return ""
    # elapsed_seconds 会四舍五入到两位，几毫秒的任务因此可能拿到 0.0。
    # 「用时 0 秒」等于告诉用户「没花时间」，所以这里保留一个小于号，
    # 文案保持语言中立（三个语言包的模板都是「{seconds} 秒」这一句）。
    shown = "<0.01" if seconds < 0.01 else f"{seconds:g}"
    return " · " + _cli_text(
        language, "cli.elapsed", f"用时 {shown} 秒", seconds=shown)


def _result_row(job_id: str, job) -> dict:
    """一只任务的机器可读结果：脚本要判断的就是这几个字段。"""
    output = getattr(job, "output", None)
    target = getattr(job, "target_format", None)
    return {
        "job_id": job_id,
        "status": getattr(job, "status", "unknown"),
        "source": str(job.primary_source) if job is not None else None,
        "target": getattr(target, "ext", None),
        "output": str(output) if output else None,
        "duration": elapsed_seconds(
            getattr(job, "started_at", None), getattr(job, "finished_at", None)),
        "error": getattr(job, "error", None),
        "error_code": getattr(job, "error_code", None),
        # 同名「跳过」档下状态仍是 done（产物确实在那儿），但脚本要能分清
        # 「这次真转了一遍」和「一个字节没写」，所以单独给一个布尔
        "skipped": getattr(job, "note_code", None) == "job.skipped",
    }


def _history_state(language: str, status: str) -> str:
    labels = {
        "done": ("cli.state_done", "成功"),
        "failed": ("cli.state_failed", "失败"),
        "canceled": ("cli.state_canceled", "已取消"),
        "running": ("cli.state_running", "进行中"),
        "pending": ("cli.state_running", "进行中"),
    }
    key, fallback = labels.get(status, ("cli.state_running", status))
    return _cli_text(language, key, fallback)


def _history_day(job) -> str:
    """这条记录算哪一天：优先结束时间，跑挂了没结束时间就用创建时间。"""
    stamp = float(getattr(job, "finished_at", None)
                  or getattr(job, "created_at", 0) or 0)
    return time.strftime("%Y-%m-%d", time.localtime(stamp))


def _history_when(job) -> str:
    stamp = (getattr(job, "finished_at", None) or getattr(job, "created_at", None))
    if not stamp:
        return "--"
    try:
        return time.strftime("%m-%d %H:%M:%S", time.localtime(float(stamp)))
    except (TypeError, ValueError, OSError):
        return "--"


def write_plan_report(path: Path, plan: list[tuple[Path, str]],
                      skipped: list[tuple[Path, str, str]],
                      language: str) -> Path:
    """把 `--dry-run` 的计划写成文件（.md / .csv / .json，按扩展名选）。

    两百个文件的目录，计划在终端里要滚好几屏，事后想对照「这一批到底包括
    哪些、上次跳过的是哪几个」就得有份文件。格式和真正转完那份报告对齐：
    多出来的只是「状态=计划」，因为一个任务都还没跑。
    """
    from infrastructure.report import format_for

    path = Path(path).expanduser()
    fmt = format_for(path)
    plan_state = _cli_text(language, "cli.plan_state_plan", "计划")
    skip_state = _cli_text(language, "cli.plan_state_skipped", "跳过")
    rows = [{"source": str(src), "target": tgt, "status": plan_state, "detail": ""}
            for src, tgt in plan]
    for src, ex, code in skipped:
        if code == "skip_existing":
            detail = _skip_existing_text(language, ex)
        elif code == "auto_no_target":
            detail = _auto_no_target_text(language, src, ex)
        else:
            detail = _cli_text(language, "cli.unknown_type",
                               f"{(ex or '').upper() or '?'} 这种格式不认识",
                               ext=(ex or "").upper() or "?")
        rows.append({"source": str(src), "target": "", "status": skip_state,
                     "detail": detail})
    keys = ("source", "target", "status", "detail")
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "json":
        text = json.dumps({"plan": rows}, ensure_ascii=False, indent=2)
    elif fmt == "csv":
        head = ",".join(keys) + "\n"
        body = "\n".join(
            ",".join(_csv_cell(row[key]) for key in keys) for row in rows)
        text = "\ufeff" + head + body + "\n"
    else:
        head = "| 源 | 目标 | 状态 | 备注 |\n| --- | --- | --- | --- |\n"
        body = "\n".join(
            "| " + " | ".join(str(row[key]).replace("|", "\\|") for key in keys) + " |"
            for row in rows)
        text = head + body + "\n"
    path.write_text(text, encoding="utf-8")
    return path


def _csv_cell(value) -> str:
    text = str(value)
    if any(ch in text for ch in ',"\n'):
        return '"' + text.replace('"', '""') + '"'
    return text


def _parse_sequences(raw) -> list[int]:
    """把 `--delete 3,5` / 重复 `--delete 7` 收成一串正整数序号。

    容错到「不用记语法」的程度：逗号、空格、中文顿号都当分隔符；`job-12` 这种
    整串粘贴进来的也认（用户是从列表里复制的）；非数字直接忽略而不是报错退出——
    删历史这种动作不该因为多打一个逗号就整个失败。
    """
    if not raw:
        return []
    items: list[str] = []
    for entry in raw if isinstance(raw, (list, tuple)) else [raw]:
        for chunk in re.split(r"[,;，、\s]+", str(entry or "")):
            if chunk.strip():
                items.append(chunk.strip())
    picked: list[int] = []
    for item in items:
        value = item[4:] if item.lower().startswith("job-") else item
        try:
            seq = int(value)
        except ValueError:
            continue
        if seq > 0 and seq not in picked:
            picked.append(seq)
    return picked


def cmd_history(args) -> None:
    """转过什么、存哪了：网页有「历史」页，命令行以前完全查不到。

    批量转完第二天想找某个产物落在哪、或者想确认昨天那批失败的原因，
    都得去开浏览器。历史本来就落在 data/history.jsonl，读它就行。
    """
    language = _resolve_language(getattr(args, "language", None))
    svc = _service_from_args(args)
    if getattr(args, "clear", False):
        store = getattr(svc, "history_store", None)
        cleared = 0
        if store is not None:
            try:
                cleared = store.clear()
            except Exception:
                cleared = 0
        if getattr(args, "json", False):
            print(json.dumps({"cleared": cleared}, ensure_ascii=False))
        else:
            print(_cli_text(language, "cli.history_cleared",
                            f"已清空 {cleared} 条历史记录", count=cleared))
        return
    victims = _parse_sequences(getattr(args, "delete", None))
    # 按条件批量删：序号会随新记录整体挪位，几百条历史一个个抄不现实
    want_failed = bool(getattr(args, "delete_failed", False))
    want_today = bool(getattr(args, "delete_today", False))
    want_last = max(0, int(getattr(args, "delete_last", 0) or 0))
    if want_failed or want_today or want_last:
        rows_all = list(svc.history(5000))
        picked = set(victims)
        if want_failed:
            picked.update(sequence_of(jid) for jid, job in rows_all
                          if getattr(job, "status", "") == "failed")
        if want_today:
            day = time.strftime("%Y-%m-%d")
            picked.update(sequence_of(jid) for jid, job in rows_all
                          if _history_day(job) == day)
        if want_last:
            picked.update(sequence_of(jid) for jid, _job in rows_all[:want_last])
        victims = sorted(picked)
        if not victims:
            if getattr(args, "json", False):
                print(json.dumps({"deleted": 0, "sequences": [], "missing": []},
                                 ensure_ascii=False))
            else:
                print(_cli_text(language, "cli.history_delete_none",
                                "没有符合条件的记录，什么都没删"))
            sys.exit(2)
    if victims:
        store = getattr(svc, "history_store", None)
        removed: list[int] = []
        missing: list[int] = list(victims)
        if store is not None:
            try:
                removed, missing = store.remove(victims)
            except OSError:
                removed, missing = [], list(victims)
        if getattr(args, "json", False):
            print(json.dumps({"deleted": len(removed), "sequences": removed,
                              "missing": missing}, ensure_ascii=False))
        else:
            if removed:
                seqs_text = "、".join(str(i) for i in removed)
                print(_cli_text(
                    language, "cli.history_deleted",
                    f"已删除 {len(removed)} 条历史：序号 {seqs_text}",
                    count=len(removed), seqs=seqs_text))
            if missing:
                miss_text = "、".join(str(i) for i in missing)
                print(_cli_text(
                    language, "cli.history_delete_missing",
                    f"没有这些序号：{miss_text}（序号就是列表最左边那一列）",
                    seqs=miss_text))
        sys.exit(0 if removed else 2)
    limit = max(1, int(getattr(args, "limit", 20) or 20))
    want_failed = bool(getattr(args, "failed", False))
    today_only = bool(getattr(args, "today", False))
    rows = list(svc.history(limit if not (want_failed or today_only) else 5000))
    if want_failed:
        rows = [(jid, job) for jid, job in rows
                if getattr(job, "status", "") == "failed"]
    if today_only:
        day = time.strftime("%Y-%m-%d")
        rows = [(jid, job) for jid, job in rows if _history_day(job) == day]
    rows = rows[:limit]

    if getattr(args, "json", False):
        print(json.dumps({"results": [dict(_result_row(jid, job),
                                           sequence=sequence_of(jid))
                                      for jid, job in rows]},
                         ensure_ascii=False, indent=2))
        return
    if not rows:
        print(_cli_text(language, "cli.history_empty",
                        "没有历史记录：转一次文件就会留一行"))
        return
    print(_cli_text(language, "cli.history_head",
                    f"最近 {len(rows)} 条（按时间倒序）：", count=len(rows)))
    for _jid, job in rows:
        sources = list(getattr(job, "sources", None) or [])
        name = Path(sources[0]).name if sources else "?"
        if len(sources) > 1:
            name += f" 等 {len(sources)} 个"
        target = getattr(getattr(job, "target_format", None), "ext", None) or "?"
        output = getattr(job, "output", None)
        detail = str(output) if output else (getattr(job, "error", None) or "")
        # 序号放在最左边一列：`--delete` 收的就是这个数，光说「最左边那一列」
        # 而列表里没有这一列，等于让人猜
        print(f"{sequence_of(_jid):>4}" + _cli_text(
            language, "cli.history_row",
            f"  {_history_when(job)}  {_history_state(language, getattr(job, 'status', ''))}"
            f"  {name} → {target}  {detail}",
            when=_history_when(job),
            state=_history_state(language, getattr(job, "status", "")),
            source=name, target=target, detail=detail))


_SETTING_KEYS = ("output_dir", "conflict", "output_subdirs", "history_limit",
                 "files_workers", "verify_output", "language")

# 只放「网页设置页也能改、且对命令行有实际意义」的项：托盘通知、关窗到托盘
# 是桌面壳专属，签名/语言包自动更新属于安全项，不在命令行给捷径。
_SETTING_CHOICES = {
    "conflict": ("rename", "overwrite", "skip"),
    "output_subdirs": ("none", "date", "source", "type"),
}


def cmd_settings(args) -> None:
    """看/改设置：网页「设置」页能改的那几项，命令行以前只能换个网页去点。

    命令行常驻的场景（计划任务、批处理）最需要的是「设一次默认输出目录」，
    而不是每次转换都带一个 -o。写的是和界面同一份 data/config.json。
    """
    language = _resolve_language(getattr(args, "language", None))
    svc = _service_from_args(args)
    cfg = _preset_config()
    action = getattr(args, "action", None) or "list"
    as_json = bool(getattr(args, "json", False))

    if action == "list":
        if as_json:
            print(json.dumps({
                key: {"value": _setting_value(cfg, svc, key),
                      "choices": list(_SETTING_CHOICES.get(key, ()))}
                for key in _SETTING_KEYS}, ensure_ascii=False, indent=2))
            return
        print(_cli_text(language, "cli.settings_head",
                        "设置（data/config.json，界面与命令行共用）："))
        width = max(len(key) for key in _SETTING_KEYS)
        for key in _SETTING_KEYS:
            value = _setting_value(cfg, svc, key)
            print(f"  {key:<{width}}  {value:<18}  "
                  + _setting_hint(language, key))
        return

    key = str(getattr(args, "key", "") or "").strip()
    if key not in _SETTING_KEYS:
        available = ", ".join(_SETTING_KEYS)
        print(_cli_text(
            language, "cli.settings_unknown_key",
            f"不认识的设置项：{key}；可用：{available}",
            name=key, keys=available))
        sys.exit(2)

    if action == "get":
        value = _setting_value(cfg, svc, key)
        if as_json:
            print(json.dumps({"key": key, "value": value}, ensure_ascii=False))
        else:
            print(value)
        return

    raw = str(getattr(args, "value", "") or "").strip()
    ok, result = _apply_setting(cfg, svc, key, raw)
    if not ok:
        choices = " / ".join(_SETTING_CHOICES.get(key, ())) or "20–5000"
        if key == "files_workers":
            choices = "1–16"
        elif key == "verify_output":
            choices = "true / false"
        elif key == "language":
            choices = ", ".join(info.code for info in _CLI_LOCALES.languages) + ", auto"
        print(_cli_text(
            language, "cli.settings_bad_value",
            f"设置项 {key} 不接受这个值：{result}；可选：{choices}",
            name=key, value=result, choices=choices))
        sys.exit(2)
    if as_json:
        print(json.dumps({"key": key, "value": result}, ensure_ascii=False))
    else:
        print(_cli_text(language, "cli.settings_saved",
                        f"已保存 {key} = {result}", name=key, value=result))


_SETTING_HINTS = {
    "output_dir": "cli.settings_hint_output_dir",
    "conflict": "cli.settings_hint_conflict",
    "output_subdirs": "cli.settings_hint_output_subdirs",
    "history_limit": "cli.settings_hint_history_limit",
    "files_workers": "cli.settings_hint_files_workers",
    "verify_output": "cli.settings_hint_verify_output",
    "language": "cli.settings_hint_language",
}

# 词条键写成字面量而不是 f"cli.settings_hint_{key}"：错误码审计靠扫源码认词条，
# 拼出来的键它看不见，七条说明会被判成孤儿词条。
_SETTING_HINT_FALLBACK = {
    "output_dir": "产物默认目录（必须可写）",
    "conflict": "同名处理：rename 自动加 -1 / overwrite 覆盖 / skip 跳过",
    "output_subdirs": "按类型分目录：none / date / source / type",
    "history_limit": "历史保留条数：20–5000",
    "files_workers": "文件类并发上限：1–16",
    "verify_output": "完成后抽检产物：true / false",
    "language": "提示语言：zh-CN / en / ar / auto",
}


def _setting_hint(language: str | None, key: str) -> str:
    return _cli_text(language, _SETTING_HINTS[key], _SETTING_HINT_FALLBACK[key])


def _setting_value(cfg, svc, key: str) -> str:
    """当前生效值（不是「配置文件里写了什么」：空着的项给真实默认）。"""
    if key == "output_dir":
        configured = str(cfg.get("output_dir") or "").strip()
        if configured:
            return configured
        storage = getattr(svc, "storage", None)
        return str(getattr(storage, "default_dir", "")) + "（默认）"
    if key == "language":
        return str(cfg.get("language") or "auto")
    if key == "history_limit":
        return str(cfg.get("history_limit", 500))
    if key == "files_workers":
        configured = cfg.get("files_workers")
        if configured is None:
            queue = getattr(svc, "queue", None)
            getter = getattr(queue, "files_workers", None)
            return str(getter() if callable(getter) else 4)
        return str(configured)
    if key == "verify_output":
        return "true" if cfg.get("verify_output", True) is not False else "false"
    if key == "conflict":
        return str(cfg.get("conflict") or "rename")
    return str(cfg.get("output_subdirs") or "none")


def _apply_setting(cfg, svc, key: str, raw: str) -> tuple[bool, str]:
    """校验并落盘；返回 (是否成功, 落定值或原样回显的输入)。"""
    if key == "output_dir":
        # 存绝对路径：相对路径会跟着启动时的工作目录漂，界面/服务换个 cwd
        # 启动就指到别处去了。空值等于「恢复默认」。
        target = Path(raw).expanduser().resolve() if raw else default_output_root()
        try:
            applied = svc.storage.set_default_dir(target) if svc.storage else target
        except OSError as exc:
            return False, f"{target}（{exc}）"
        cfg.set("output_dir", str(applied))
        return True, str(applied)
    if key in ("conflict", "output_subdirs"):
        if raw.lower() not in _SETTING_CHOICES[key]:
            return False, raw
        cfg.set(key, raw.lower())
        if key == "conflict" and svc.storage is not None:
            svc.storage.set_rules(conflict=raw.lower())
        elif key == "output_subdirs" and svc.storage is not None:
            svc.storage.set_rules(subdirs=raw.lower())
        return True, raw.lower()
    if key == "history_limit":
        try:
            limit = int(raw)
        except (TypeError, ValueError):
            return False, raw
        if not 20 <= limit <= 5000:
            return False, raw
        cfg.set("history_limit", limit)
        store = getattr(svc, "history_store", None)
        if store is not None:
            store.limit = limit
        return True, str(limit)
    if key == "files_workers":
        try:
            workers = svc.queue.set_files_workers(raw) if svc.queue else int(raw)
        except (TypeError, ValueError):
            return False, raw
        if not 1 <= int(workers) <= 16:
            return False, raw
        cfg.set("files_workers", int(workers))
        return True, str(workers)
    if key == "verify_output":
        text = raw.lower()
        if text in ("true", "1", "on", "yes", "是"):
            cfg.set("verify_output", True)
            return True, "true"
        if text in ("false", "0", "off", "no", "否"):
            cfg.set("verify_output", False)
            return True, "false"
        return False, raw
    if key == "language":
        if raw.lower() == "auto":
            cfg.set("language", "auto")
            return True, "auto"
        code = _CLI_LOCALES.normalize(raw)
        if code is None:
            return False, raw
        cfg.set("language", code)
        return True, code
    return False, raw


def cmd_targets(args) -> None:
    svc = _service_from_args(args)
    src = Path(args.file)
    if not src.exists():
        print(f"文件不存在：{src}")
        return
    targets = svc.targets_for(src)
    # 压缩对所有普通文件都成立，单文件的 zip/7z 与 gz/xz/bz2 也应可见
    print(f"{src.name} 可转换为：")
    for f in targets:
        print(f"  - {f.ext}")


def cmd_printers(args) -> None:
    """列出本机打印机，标出系统默认——`print` 目标的 `--printer` 填哪个名字看这里。

    打印机名字没法靠猜（「发送至 OneNote 2010」这种中文名尤其），写错只会在
    真打印时才得到一句「找不到打印机」。所以给一个纯查询命令，和 targets 并列。
    """
    from infrastructure import printing

    rows = printing.list_printers(refresh=bool(getattr(args, "refresh", False)))
    if not rows:
        print("没找到打印机：确认系统里的打印机在线（Windows 设置 → 蓝牙和其他设备 → 打印机和扫描仪）")
        return
    print("本机打印机：")
    for row in rows:
        mark = "（系统默认）" if row.get("default") else ""
        print(f"  - {row['name']}{mark}")
    print("用法：convert 文件.pdf print --printer \"打印机名\"")


def cmd_engines(args) -> None:
    """看外部引擎在不在，需要的话当场装上：网页「设置 → 引擎状态」那张表的命令行版。

    以前这块只有界面能看到，无头机器（NAS、跳板机、CI）上要回答「PDF/A 为什么
    转不了、缺哪个」，只能靠一次失败的转换去猜；看懂了也还得回界面点一次安装。
    探测与安装都不另写一份实现，直接用页面同一套 `engine_status_cached()` /
    `engine_manager().start_install()`，结论与进度必然一致。
    """
    import json as json_module

    from interfaces import web_api

    action = (getattr(args, "action", None) or "list").strip().lower()
    if action == "install":
        _cli_engine_install(args, web_api, json_module)
        return
    if action == "uninstall":
        _cli_engine_uninstall(args, web_api, json_module)
        return
    if action == "path":
        _cli_engine_path(web_api, json_module, bool(getattr(args, "json", False)),
                         bool(getattr(args, "size", False)))
        return

    rows = web_api.engine_status_cached(fresh=bool(getattr(args, "refresh", False)))
    language = getattr(args, "language", None) or "zh-CN"
    if getattr(args, "json", False):
        print(json_module.dumps(
            [{key: row.get(key) for key in
              ("id", "name", "ready", "path", "source", "version", "message", "probe_failed")}
             for row in rows],
            ensure_ascii=False, indent=2))
    else:
        for row in rows:
            name = row.get("name") or row.get("id") or "?"
            if row.get("probe_failed"):
                # 「探不出来」和「没装」是两回事，别让人照着装一遍还是红的
                state = _cli_text(language, "settings.engineProbeFailed",
                                  "引擎探测失败")
                detail = str(row.get("message") or "")
            elif row.get("ready"):
                state = _cli_text(language, "engine.ready", "引擎就绪")
                detail = str(row.get("path") or "")
            else:
                state = _cli_text(language, "settings.missing", "缺失")
                detail = ""
            print(f"{name}	{state}	{detail}".rstrip())
    missing = [row for row in rows if not row.get("ready")]
    if missing:
        # 给脚本/巡检用：缺引擎就不是 0，别让 CI 把半残环境当成功
        sys.exit(1)


# 能自动装的只有这几个：用管理器下载/校验/解包的那批。FFmpeg、UnRAR、
# Ghostscript 走的是「自己放 tools/ 或装系统包」，界面里也没有安装按钮。
_CLI_INSTALLABLE = {"libreoffice": "libreoffice", "soffice": "libreoffice",
                    "pyarrow": "pyarrow", "jxl": "jxl", "ocr": "ocr", "rapidocr": "ocr"}


def _cli_engine_install(args, web_api, json_module) -> None:
    """`engines install <id>`：装完自己会变绿，所以这里跟着进度等到有结论。"""
    wanted = (getattr(args, "target", None) or "").strip().lower()
    language = getattr(args, "language", None) or "zh-CN"
    if not wanted:
        print(_cli_text(language, "cli.engines.install_needs_id",
                        "要装哪个？例如：engines install libreoffice"))
        sys.exit(2)
    engine_id = _CLI_INSTALLABLE.get(wanted)
    if not engine_id:
        print(_cli_text(language, "cli.engines.not_installable",
                        "{id} 不能自动装：把便携版放进 tools/ 对应目录，或用系统包管理器装。",
                        id=wanted))
        sys.exit(2)

    manager = web_api.engine_manager(engine_id)
    snapshot = manager.start_install()
    if snapshot.get("ready"):
        print(str(snapshot.get("message") or "已就位"))
        if getattr(args, "json", False):
            print(json_module.dumps(snapshot, ensure_ascii=False, indent=2))
        return

    # 进度：同一行覆盖着走（重定向到文件时每 10% 落一行，不会只剩一个百分号）
    last_shown = -10
    # `--timeout 0` 是「踢一脚就走」，不能被 `0 or 1800` 悄悄改成半小时
    raw_timeout = getattr(args, "timeout", None)
    timeout_sec = 1800 if raw_timeout is None else max(0, int(raw_timeout))
    deadline = time.time() + timeout_sec
    snapshot = manager.status()
    while True:
        state = str(snapshot.get("state") or "")
        progress = int(snapshot.get("progress") or 0)
        message = str(snapshot.get("message") or "")
        if progress - last_shown >= 10 or state in ("done", "failed"):
            last_shown = progress
            print(f"[{progress:3d}%] {message}", flush=True)
        if state in ("done", "failed") or snapshot.get("ready"):
            break
        if time.time() > deadline:
            print(_cli_text(language, "cli.engines.install_timeout",
                            "等了 {sec} 秒还没装完，安装可能还在后台跑；"
                            "过一会儿用 engines 看结果。", sec=timeout_sec))
            break
        time.sleep(1.0)
        snapshot = manager.status()

    final = manager.status()
    if getattr(args, "json", False):
        print(json_module.dumps(final, ensure_ascii=False, indent=2))
    if final.get("ready"):
        return
    sys.exit(1)


# `engines path` / `engines uninstall` 认这四个：它们的目录是我们自己下载解出来的
_CLI_MANAGED = ("libreoffice", "pyarrow", "jxl", "ocr")


def _cli_engine_path(web_api, json_module, want_json: bool = False,
                     with_size: bool = False) -> None:
    """自动装的引擎都在哪个目录、占多大，卸之前先看清楚。

    `--size` 是显式开关：LibreOffice 一棵树 1.9 万个文件，扫一遍 30 秒，不能默认扫。
    """
    from infrastructure.engines.manager import tree_size

    rows = {row.get("id"): row for row in web_api.engine_status_cached()}
    payload = []
    for engine_id in _CLI_MANAGED:
        manager = web_api.engine_manager(engine_id)
        target = Path(manager.install_dir())
        exists = target.is_dir()
        payload.append({
            "id": engine_id,
            "name": (rows.get(engine_id) or {}).get("name") or engine_id,
            "ready": bool((rows.get(engine_id) or {}).get("ready")),
            "dir": str(target),
            "exists": exists,
            "mb": round(tree_size(target) / 1_000_000, 1) if (exists and with_size) else None,
        })
    if want_json:
        print(json_module.dumps(payload, ensure_ascii=False, indent=2))
        return
    for item in payload:
        state = "就位" if item["ready"] else "未装"
        if item["mb"] is not None:
            size = f"{item['mb']} MB"
        elif item["exists"]:
            size = "—"            # 存在但没让扫（加 --size 才数）
        elif item["ready"]:
            size = "pip/系统装的"  # 就位但不是我们这条目录
        else:
            size = "-"
        print(f"{item['name']}	{state}	{size}	{item['dir']}")


def _cli_engine_uninstall(args, web_api, json_module) -> None:
    """卸掉自动装的那份引擎：删之前先告诉人删什么，并要求 `--yes`。"""
    wanted = (getattr(args, "target", None) or "").strip().lower()
    language = getattr(args, "language", None) or "zh-CN"
    if not wanted:
        print(_cli_text(language, "cli.engines.uninstall_needs_id",
                        "要卸哪个？例如：engines uninstall libreoffice --yes"))
        sys.exit(2)
    engine_id = _CLI_INSTALLABLE.get(wanted)
    if not engine_id:
        print(_cli_text(language, "cli.engines.uninstall_not_managed",
                        "{id} 不是自动装的，没有可卸的目录：自己放的直接删文件，"
                        "系统包装的用系统卸载。", id=wanted))
        sys.exit(2)

    manager = web_api.engine_manager(engine_id)
    target = Path(manager.install_dir())
    if not getattr(args, "yes", False):
        # 删几百 MB 之前先报清楚路径并要求 --yes，误敲一下不会就没了。
        # 这里不数大小：LibreOffice 那棵树数一遍 30 秒，确认阶段不该让人干等。
        print(_cli_text(language, "cli.engines.uninstall_confirm",
                        "将删除 {path}（目录不存在就什么也不做）。确认要卸就加 --yes；"
                        "先想看占多少，跑 engines path --size。", path=str(target)))
        sys.exit(2)

    result = manager.uninstall()
    # 卸完把引擎缓存作废：不然下一次 `engines` 还会照旧念「就位」
    web_api.invalidate_engine_cache()
    if getattr(args, "json", False):
        print(json_module.dumps(result, ensure_ascii=False, indent=2))
    reason = str(result.get("reason") or "")
    if reason == "removed":
        print(_cli_text(language, "cli.engines.uninstalled",
                        "已卸载，腾出约 {mb} MB：{path}",
                        mb=result.get("freed_mb"), path=result.get("path")))
        return
    if reason == "absent":
        print(_cli_text(language, "cli.engines.uninstall_absent",
                        "{path} 不存在，没有可卸的。", path=result.get("path")))
        sys.exit(1)
    print(_cli_text(language, "cli.engines.uninstall_refused",
                    "没有删除：{detail}", detail=result.get("detail") or reason))
    sys.exit(1)



def cmd_serve(args) -> None:
    """起网页版服务：`omniform serve`，加 `--lan` 手机就能连。

    以前只有 `python src/interfaces/web_api.py` 这一条路：装好的包里没有 src 目录，
    桌面壳又是双击即用、不给参数，用户想换个端口或者让手机连一次，只能去翻文档、
    改源码里的默认值。这里不另写一份启动逻辑，直接用 `启动-网页版.bat` 那份启动器
    （挑空闲端口、绑上之后才开浏览器），两个入口的行为不会各长一个样。
    """
    from interfaces import serve_launcher

    argv = ["--port", str(int(getattr(args, "port", 8766) or 0))]
    if getattr(args, "host", None):
        argv += ["--host", str(args.host)]
    if getattr(args, "lan", False):
        argv.append("--lan")
    if getattr(args, "no_browser", False):
        argv.append("--no-browser")
    if getattr(args, "status", False):
        argv.append("--status")
    raise SystemExit(serve_launcher.main(argv))


def _preset_config() -> ConfigStore:
    """命令行读写的那份配置，必须和界面是同一个文件。

    以前这里硬编 BASE_ROOT/data/config.json，而服务端走 bootstrap.build_config()、
    认 OMNIFORM_CONFIG。设了那个环境变量（端到端脚本隔离用），命令行存的预设就写到
    A、界面从 B 读，两边互相看不见——所以统一按 bootstrap 的口径来。
    """
    try:
        return bootstrap.build_config()
    except Exception:
        return ConfigStore(BASE_ROOT / "data" / "config.json")


def cli_presets() -> list[dict]:
    """界面「预设」页存下来的那批：名字、目标、质量、档位、字体子集、高级参数。

    命令行以前完全看不见它们——网页里存好的一套「PDF 加水印 + 两页合一」，
    到了终端还得把十几个参数再手打一遍，这就等于换入口就没法用。
    """
    try:
        raw = _preset_config().get("presets", [])
    except OSError:
        return []
    if not isinstance(raw, list):
        return []
    return [p for p in raw if isinstance(p, dict) and str(p.get("name") or "").strip()]


def find_preset(name: str) -> dict | None:
    """按名字找预设：先精确，再忽略大小写与首尾空白（终端里手打容易差一点）。"""
    wanted = (name or "").strip()
    if not wanted:
        return None
    entries = cli_presets()
    for entry in entries:
        if str(entry.get("name") or "").strip() == wanted:
            return entry
    lowered = wanted.lower()
    for entry in entries:
        if str(entry.get("name") or "").strip().lower() == lowered:
            return entry
    return None


# 这几个键由服务端自己塞（上传目录、取消事件、产物命名），预设里带着它们
# 要么无效、要么能把产物指到奇怪的地方——和网页端存预设时的校验同一份名单。
_PRESET_INTERNAL_KEYS = frozenset({
    "cancel_event", "upload_dir", "relative_paths", "output_name", "src_ext",
    "target_ext",
})


def preset_payload(entry: dict) -> dict:
    """把一条预设翻成转换参数；高级参数坏了就抛 ValueError。

    只翻译「转换怎么做」，不含目标格式——目标由命令行或预设的 target 决定，
    调用方拿到这里的结果后，再用命令行显式参数逐项覆盖。
    """
    payload: dict = {}
    try:
        quality = int(entry.get("quality", 85))
    except (TypeError, ValueError):
        quality = 85
    payload["quality"] = max(1, min(100, quality))
    profile = str(entry.get("profile") or "compat")
    payload["profile"] = (profile if profile in
                          ("compat", "compact", "web", "fastcopy") else "compat")
    font_subset = str(entry.get("font_subset") or "").strip()
    if font_subset:
        payload["font_subset"] = font_subset
    raw = str(entry.get("options") or "").strip()
    if not raw:
        return payload
    try:
        extra = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"高级参数不是合法 JSON：{exc}") from exc
    if not isinstance(extra, dict):
        raise ValueError(f"高级参数应该是对象，实际是 {type(extra).__name__}")
    banned = _PRESET_INTERNAL_KEYS & {str(key) for key in extra}
    if banned:
        raise ValueError("高级参数里有内部键，预设不该带：" + ", ".join(sorted(banned)))
    payload.update({str(key): value for key, value in extra.items()
                    if isinstance(value, (str, int, float, bool)) or value is None})
    return payload


def cmd_presets(args) -> None:
    language = _resolve_language(getattr(args, "language", None))
    action = str(getattr(args, "action", "") or "list")
    if action == "set":
        _preset_save(language, args)
        return
    if action == "delete":
        _preset_delete(language, args)
        return
    entries = cli_presets()
    if getattr(args, "json", False):
        print(json.dumps({
            "presets": entries,
            "builtin": [{"name": name, "preset": resolve_builtin(name)}
                        for name in builtin_names()],
        }, ensure_ascii=False, indent=2))
        return
    # 内置档先亮出来：新机器一套预设都没有时，也得让人知道
    # `watch --preset builtin:small` 这种写法是可用的
    print(_cli_text(language, "cli.presets_builtin_head",
                    "内置档（不占预设名额，删预设不会带走）："))
    for name in builtin_names():
        preset = resolve_builtin(name) or {}
        print(f"   {name} · 质量 {preset.get('quality', 85)}"
              f" · {preset.get('profile', 'compat')}")
    if not entries:
        print(_cli_text(
            language, "cli.presets_empty",
            "还没有存过预设：在网页/桌面版的「预设」页存一套参数，"
            "之后就能用 convert --preset 名字 直接套用"))
        return
    pinned = [p for p in entries if p.get("pinned")]
    print(_cli_text(language, "cli.presets_head",
                    f"共 {len(entries)} 套预设（{len(pinned)} 套置顶）：",
                    count=len(entries), pinned=len(pinned)))
    for entry in entries:
        name = str(entry.get("name") or "").strip()
        target = str(entry.get("target") or "").strip() or "auto"
        try:
            quality = int(entry.get("quality", 85))
        except (TypeError, ValueError):
            quality = 85
        profile = str(entry.get("profile") or "compat")
        tail = ""
        notes: list[str] = []
        if entry.get("font_subset"):
            notes.append("字体子集")
        if str(entry.get("options") or "").strip():
            notes.append("高级参数")
        if notes:
            tail = " · " + "、".join(notes)
        mark = "★" if entry.get("pinned") else " "
        print(f" {mark} {name} → {target} · 质量 {quality} · {profile}{tail}")


def _preset_options_json(items: list[str]) -> str:
    """把 `--option k=v` 拼成预设里那个 JSON 字符串（和界面存的是同一种格式）。

    值按 `_option_value` 转换，跟 `convert --option` 完全一致——否则同一个
    参数在「套用预设」和「命令行直给」两条路上会得到不同类型。
    """
    merged: dict = {}
    for item in items or []:
        if "=" not in item:
            raise SystemExit(f"--option 需要 KEY=VALUE 形式，当前：{item}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise SystemExit(f"--option 的键不能为空，当前：{item}")
        if key in _PRESET_INTERNAL_KEYS:
            raise SystemExit(f"--option {key} 是内部键，存不进预设")
        merged[key] = _option_value(value)
    return json.dumps(merged, ensure_ascii=False) if merged else ""


def _preset_save(language: str, args) -> None:
    """`presets set 名字 --target webp -q 72 …`：和界面「保存预设」写同一份数据。

    界面是唯一的原始入口，但它藏在网页里：想加一套参数就得开浏览器、点进
    预设页、填完再回来。命令行能存之后，写脚本批量建几套预设就顺手了。
    """
    name = str(getattr(args, "name", "") or "").strip()
    if not name:
        print(_cli_text(language, "cli.preset_name_required",
                        "要给预设起个名字：presets set 名字 --target webp …"))
        sys.exit(2)
    existing = find_preset(name)
    target = str(getattr(args, "target", None) or
                 (existing or {}).get("target") or "").strip()
    if not target:
        print(_cli_text(language, "cli.preset_target_required",
                        "预设必须有目标格式：--target webp（或 pdf / auto …）"))
        sys.exit(2)
    quality = getattr(args, "quality", None)
    if quality is None:
        quality = (existing or {}).get("quality", 85)
    try:
        quality = max(1, min(100, int(quality)))
    except (TypeError, ValueError):
        quality = 85
    profile = str(getattr(args, "profile", None) or
                  (existing or {}).get("profile") or "compat")
    if profile not in ("compat", "compact", "web", "fastcopy"):
        print(_cli_text(language, "cli.preset_profile_bad",
                        f"档位只能是 compat / compact / web / fastcopy，当前：{profile}",
                        value=profile))
        sys.exit(2)
    entry: dict = {"name": name, "target": target,
                   "quality": quality, "profile": profile}
    subset = getattr(args, "font_subset", None)
    if subset is None:
        subset = (existing or {}).get("font_subset") or ""
    subset = str(subset).strip()[:200]
    if subset:
        entry["font_subset"] = subset
    options = getattr(args, "option", None) or []
    if options:
        raw = _preset_options_json(options)
        if raw:
            entry["options"] = raw
    elif (existing or {}).get("options"):
        entry["options"] = existing["options"]      # 没给就沿用原来的
    want_pin = getattr(args, "pin", None)
    if want_pin is None:
        entry["pinned"] = bool((existing or {}).get("pinned"))
    else:
        entry["pinned"] = bool(want_pin)
    _preset_write(name, entry)
    state = "置顶" if entry["pinned"] else "未置顶"
    print(_cli_text(language, "cli.preset_saved",
                    f"已保存预设「{name}」→ {target} · 质量 {quality} · {profile}（{state}）",
                    name=name, target=target, quality=quality, profile=profile,
                    state=state))


def _preset_delete(language: str, args) -> None:
    name = str(getattr(args, "name", "") or "").strip()
    if not name:
        print(_cli_text(language, "cli.preset_name_required",
                        "要说清楚删哪一套：presets delete 名字"))
        sys.exit(2)
    if find_preset(name) is None:
        names = "、".join(str(p.get("name")) for p in cli_presets()[:8])
        if names:
            print(_cli_text(language, "cli.preset_missing_list",
                            f"找不到预设「{name}」；现有：{names}",
                            name=name, names=names))
        else:
            print(_cli_text(language, "cli.preset_missing",
                            f"找不到预设「{name}」", name=name))
        sys.exit(2)
    _preset_write(name, None)
    print(_cli_text(language, "cli.preset_deleted", f"已删除预设「{name}」",
                    name=name))


def _preset_write(name: str, entry: dict | None) -> None:
    """写回 config：同名替换（新存的上首页，和界面一致），entry 为 None 则删除。

    置顶是预设的同名属性，界面重存参数时也保留它，这里同样不做顺带清理。
    """
    cfg = _preset_config()
    raw = cfg.get("presets", [])
    entries = [p for p in raw if isinstance(p, dict)] if isinstance(raw, list) else []
    lowered = name.strip().lower()
    kept = [p for p in entries
            if str(p.get("name") or "").strip().lower() != lowered]
    if entry is not None:
        kept.insert(0, entry)
    cfg.set("presets", kept[:50])


def _resolve_output_name(raw: str, target_ext: str | None) -> str | None:
    """把 `--name` 归一成「不含扩展名的产物主名」；和目标格式对不上时返回 None。

    - `--name 报告` → `报告`（扩展名由目标格式补）
    - `--name 报告.pdf` 且目标就是 pdf → 剥掉后缀，照样能用（很多人顺手会带）
    - `--name 报告.docx` 而目标是 pdf → None，让调用方报清楚而不是写出
      「报告.docx.pdf」这种看不懂的文件名
    - 目标写 auto（每个文件各挑格式）时拿不到确定的扩展名，只剥后缀不比格式
    """
    text = str(raw or "").strip().strip('"').strip("'").strip()
    if not text:
        return None
    text = Path(text).name          # 只改名，不改目录：带斜杠的路径挡回去
    ext = (target_ext or "").lower()
    if ext and text.lower().endswith("." + ext) and len(text) > len(ext) + 1:
        return text[: -(len(ext) + 1)]
    suffix = Path(text).suffix.lower().lstrip(".")
    if not suffix:
        return text
    if ext and suffix != ext:
        return None
    return Path(text).stem if Path(text).suffix else text


def _looks_like_target(raw: str) -> bool:
    """末尾那个位置参数是「目标格式」还是「又一个源文件」。

    target 现在允许省略（`--preset` 里可能存着目标），位置参数就成了
    `files+ [target?]` 这种边界——argparse 的 `nargs='+'` 永远会把最后一个
    也吞进 files。所以这里按「不像路径、像格式名」往回剥一个：带分隔符、
    带空格、超长的一律当文件，剩下的（webp / tar.gz / pdf / auto）当目标。
    """
    text = raw.strip()
    if not text or text in (".", ".."):
        return False
    if any(ch in text for ch in ("/", "\\", " ", "\t")):
        return False
    return len(text) <= 20


def cmd_convert(args) -> None:
    language = _resolve_language(getattr(args, "language", None))
    svc = _service_from_args(args)

    files = list(args.files)
    if not getattr(args, "target", None) and len(files) > 1:
        tail = str(files[-1])
        if _looks_like_target(tail) and not Path(tail).exists():
            args.target = tail
            files = files[:-1]
    args.files = files

    # 预设先落地：目标可以来自预设，质量/档位/字体子集/高级参数也从它起步。
    # 命令行的显式参数在后面逐项覆盖，所以「用 preset 再改一处」不用重写整串。
    chosen = None
    wanted = str(getattr(args, "preset", "") or "").strip()
    if wanted:
        chosen = find_preset(wanted)
        if chosen is None:
            names = "、".join(str(p.get("name")) for p in cli_presets()[:8])
            if names:
                print(_cli_text(language, "cli.preset_missing_list",
                                f"找不到预设「{wanted}」；现有：{names}",
                                name=wanted, names=names))
            else:
                print(_cli_text(language, "cli.preset_missing",
                                f"找不到预设「{wanted}」（还没存过预设）",
                                name=wanted))
            sys.exit(2)
    if not getattr(args, "target", None):
        fallback = str((chosen or {}).get("target") or "").strip()
        if fallback:
            args.target = fallback
        else:
            print(_cli_text(
                language, "cli.target_required",
                "缺目标格式：写在源文件之后（如 png → webp），或者用 --preset 名字"))
            sys.exit(2)
    base: dict = {}
    if chosen is not None:
        try:
            base = preset_payload(chosen)
        except ValueError as exc:
            print(_cli_text(language, "cli.preset_broken",
                            f"预设「{wanted}」的高级参数有问题：{exc}",
                            name=wanted, detail=str(exc)))
            sys.exit(2)
    sources = [Path(p) for p in args.files]

    missing = [str(p) for p in sources if not p.exists()]
    if missing:
        joined = ", ".join(missing)
        print(_cli_text(language, "cli.missing", f"文件不存在：{joined}",
                        paths=joined))
        sys.exit(1)
    if getattr(args, "output", None):
        try:
            svc.storage.set_default_dir(Path(args.output).expanduser())
        except OSError as exc:
            print(f"输出目录不可用：{exc}")
            sys.exit(1)

    ext = args.target.lower().lstrip(".")
    # target 写 auto 就是「每个文件按自己的类型各挑一个默认目标」，
    # 和网页格式墙那颗「✦ 按类型自动」共用 application/auto_dispatch.py 的规则
    auto = ext == "auto"
    as_json = bool(getattr(args, "json", False))
    dry_run = bool(getattr(args, "dry_run", False))
    convert_conflict = _conflict_override(args, language)
    if convert_conflict:
        _print_conflict_note(language, convert_conflict, quiet=as_json)

    # 目录输入：压缩类目标是「把整个目录打成一个包」，语义就是目录本身，不展开；
    # 其余目标把目录展开成里面的文件——网页拖文件夹一直是这样，命令行以前做不到。
    dir_skipped: list[tuple[Path, str]] = []
    if any(p.is_dir() for p in sources) and not _is_bundle_target(svc, ext):
        expanded: list[Path] = []
        for src in sources:
            if not src.is_dir():
                expanded.append(src)
                continue
            found, noise = expand_directory(
                src, recursive=bool(getattr(args, "recursive", True)))
            if not as_json:
                print(_cli_text(
                    language, "cli.dir_expanded",
                    f"[展开] {src}：{len(found)} 个文件"
                    f"（跳过 {noise} 个隐藏/临时文件）",
                    name=str(src), count=len(found), noise=noise))
            if not found:
                print(_cli_text(language, "cli.dir_empty",
                                f"[失败] {src}：目录里没有可转换的文件",
                                name=str(src)))
                sys.exit(1)
            expanded.extend(found)
        # 认不出类型的文件（无扩展名、陌生后缀）在目录里通常是说明文件、锁文件，
        # 不建任务、逐条说清；这一点必须有，否则一次目录批量里混一个 README
        # 就多一张失败卡，用户还得回头猜是哪个。打印统一放到后面：
        # dry-run 与真跑各打印一次，展开阶段只收集，避免同一行说两遍。
        keep: list[Path] = []
        for path in expanded:
            detected = svc.detector.detect(path)
            if detected.category == "unknown":
                dir_skipped.append((path, detected.ext))
                continue
            keep.append(path)
        sources = keep
        if not sources:
            print(_cli_text(
                language, "cli.dir_all_skipped",
                f"[失败] 没有可转换的文件（{len(dir_skipped)} 个类型的格式不认识）",
                skipped=len(dir_skipped)))
            sys.exit(1)

    target = None if auto else resolve_target(svc, ext, sources)

    # 另存为：只有「一个源文件、一个产物」时才说得清是哪一个
    wanted_name: str | None = None
    if getattr(args, "name", None):
        wanted_name = _resolve_output_name(args.name, ext if not auto else None)
        if wanted_name is None:
            print(_cli_text(
                language, "cli.name_ext_mismatch",
                f"--name 不用带扩展名：它会按目标格式自动加 .{ext}。"
                f"要换成别的格式，把目标写成那个格式",
                name=str(args.name), ext=ext))
            sys.exit(2)
        if len(sources) != 1:
            print(_cli_text(
                language, "cli.name_needs_single",
                f"--name 只能用于单个源文件，这次有 {len(sources)} 个；"
                f"批量要统一改名请用 -o 换个输出目录",
                count=len(sources)))
            sys.exit(2)

    # --dry-run：只把「这一批会建几个任务、每个转成什么、输出到哪、哪些跳过」摊开，
    # 一个任务都不建。批量转换前先看一眼计划，比事后翻报告便宜。
    if dry_run:
        plan: list[tuple[Path, str]] = []
        planned_skipped: list[tuple[Path, str, str]] = [
            (path, ex, "unknown_type") for path, ex in dir_skipped
        ]
        for src in sources:
            if auto:
                picked = auto_dispatch.auto_target_for(src)
                if not picked:
                    planned_skipped.append(
                        (src, auto_dispatch.ext_of(src), "auto_no_target"))
                    continue
                plan.append((src, picked))
            else:
                plan.append((src, target.ext))
        # 同名「跳过」档要连计划一起兑现：光说「1 个任务」看不出它其实不会动手，
        # 而这条档位的全部用处就是「跑一遍只补新的」。判定口径与队列一致：
        # 单源文件才有跳过，多源合并（多图合 PDF）照旧转。
        if getattr(svc.storage, "conflict", "") == "skip" and len(sources) == 1:
            kept: list[tuple[Path, str]] = []
            for src, tgt in plan:
                hit = svc.storage.skip_target(src, tgt, name=wanted_name)
                if hit is not None:
                    planned_skipped.append((src, str(hit), "skip_existing"))
                else:
                    kept.append((src, tgt))
            plan = kept
        if as_json:
            print(json.dumps({
                "version": __version__,
                "dry_run": True,
                "output_dir": str(svc.storage.default_dir),
                "plan": [
                    {"source": str(src), "target": tgt} for src, tgt in plan
                ],
                "skipped": [
                    {"source": str(src), "code": code, "detail": ex}
                    for src, ex, code in planned_skipped
                ],
            }, ensure_ascii=False, indent=2))
        else:
            print(_cli_text(
                language, "cli.dry_run_head",
                f"[计划] {len(plan)} 个任务 → 输出到 {svc.storage.default_dir}",
                count=len(plan), output=str(svc.storage.default_dir)))
            for src, tgt in plan:
                if wanted_name:
                    print(_cli_text(
                        language, "cli.dry_run_named",
                        f"  {src.name} → {tgt}（另存为 {wanted_name}.{tgt}）",
                        name=str(src), target=tgt,
                        output=f"{wanted_name}.{tgt}"))
                    continue
                print(_cli_text(language, "cli.dry_run_row",
                                f"  {src.name} → {tgt}",
                                name=str(src), target=tgt))
            for src, ex, code in planned_skipped:
                if code == "skip_existing":
                    note = _skip_existing_text(language, ex)
                    print(_cli_text(language, "cli.file_skipped",
                                    f"[跳过] {Path(src).name}：{note}",
                                    name=Path(src).name, detail=note))
                    continue
                if code != "auto_no_target":
                    continue
                note = _auto_no_target_text(language, src, ex)
                print(_cli_text(language, "cli.file_skipped",
                                f"[跳过] {Path(src).name}：{note}",
                                name=Path(src).name, detail=note))
            _print_skipped_unknown(
                language, [(s, e) for s, e, code in planned_skipped
                           if code not in ("auto_no_target", "skip_existing")])
            if not plan and planned_skipped and all(
                    code == "skip_existing" for _, _, code in planned_skipped):
                # 增量转换的正常结局：一个都不需要跑。别让脚本把「没有新东西」
                # 当成失败——下面退出码也据此给 0。
                print(_cli_text(language, "cli.plan_all_skipped",
                                "这批都已经有同名产物，没有新东西要转"))
        plan_report = getattr(args, "report", None)
        if plan_report:
            saved = write_plan_report(Path(plan_report), plan, planned_skipped,
                                      language)
            print(_cli_text(language, "cli.report_saved",
                            f"报告已写入 {saved}", path=str(saved)))
        # 空计划有两种性质完全不同的原因：认不出类型/没有默认动作是「这活干不了」（1），
        # 而同名「跳过」下没任务只是「已经没有新东西了」（0），不能混成同一个退出码。
        if plan:
            sys.exit(0)
        blocked = any(code != "skip_existing" for _, _, code in planned_skipped)
        sys.exit(1 if blocked or not planned_skipped else 0)

    if dir_skipped and not as_json:
        _print_skipped_unknown(language, dir_skipped)

    # 订阅进度事件；--json 模式不打印人读行，交由末尾一次性输出。
    # 批量时在行首加 `[3/12]`：转一整个目录得看得出进度到哪了
    progress = _BatchProgress() if len(sources) > 1 and not as_json else None
    heartbeat = None if as_json else _Heartbeat(
        language, status_of=lambda jid: getattr(svc.status(jid), "status", "running"))

    def _on_done(job_id, job, result):
        # 编号和打印必须在同一把锁里：否则两个任务同时结束，可能出现
        # `[2/2]` 排在 `[1/2]` 前面（编号没有乱，只是打印顺序反了），
        # 用户看到的就是「序号乱了」。
        if heartbeat is not None:
            heartbeat.finished(job_id)
        with _EMIT_LOCK:
            if getattr(job, "note_code", None) == "job.skipped":
                # 同名「跳过」档：这次一个字节都没写，却在终端上打一行和真转
                # 完一模一样的「[完成] 路径」，等于骗人。得当场说清是跳过的。
                _print_line(_batch_prefix(progress, job_id)
                            + _cli_text(language, "cli.skipped_line",
                                        f"[跳过] {result.output}（同名产物已存在，没重转）",
                                        path=str(result.output)))
                return
            if result.output is None and getattr(job, "note_code", None):
                # 打印这类任务不进产出目录，没有产物路径；照原先打「[完成] None」
                # 等于什么都没说。改打一句「送去了哪台机、几页几份」。
                note = _cli_text(language, job.note_code,
                                 "{printer} · {pages} 页 × {copies} 份",
                                 **{key: value for key, value
                                    in (getattr(job, "note_params", None) or {}).items()})
                _print_line(_batch_prefix(progress, job_id)
                            + _cli_text(language, "cli.done", f"[完成] {note}", path=note)
                            + _elapsed_text(language, job))
                return
            _print_line(_batch_prefix(progress, job_id)
                        + _cli_text(language, "cli.done", f"[完成] {result.output}",
                                    path=str(result.output))
                        + _elapsed_text(language, job))

    def _on_failed(job_id, job, error):
        if heartbeat is not None:
            heartbeat.finished(job_id)
        with _EMIT_LOCK:
            _print_line(_batch_prefix(progress, job_id)
                        + _cli_text(
                            language, "cli.failed", f"[失败] {error}",
                            error=_failure_text(language, job, error))
                        + _elapsed_text(language, job))

    if not as_json:
        svc.subscribe(Events.DONE, _on_done)
        svc.subscribe(Events.FAILED, _on_failed)

    preset = dict(base)
    if wanted_name:
        # 显式参数，优先级高于预设；预设里本来也不许存名字（那是任务级参数）
        preset["output_name"] = wanted_name
    if getattr(args, "quality", None) is not None:
        preset["quality"] = args.quality
    if getattr(args, "profile", None):
        preset["profile"] = args.profile
    preset.setdefault("quality", 85)
    preset.setdefault("profile", "compat")
    if getattr(args, "normalize", False):
        preset["loudnorm"] = True
    if getattr(args, "fade", None) is not None:
        preset["fade"] = args.fade
    if getattr(args, "gain", None) is not None:
        preset["gain"] = args.gain
    if getattr(args, "limit", None) is not None:
        preset["limit"] = args.limit
    if getattr(args, "start", None) is not None:
        preset["trim_start"] = args.start
    if getattr(args, "end", None) is not None:
        preset["trim_end"] = args.end
    if getattr(args, "max_edge", None) is not None:
        preset["max_edge"] = args.max_edge
    if getattr(args, "pages", None):
        preset["pages"] = args.pages
    if getattr(args, "rotate", None) is not None:
        preset["rotate"] = args.rotate
    if getattr(args, "crop", None):
        preset["crop"] = args.crop
    if getattr(args, "watermark", None):
        preset["watermark"] = args.watermark
    if getattr(args, "at", None) is not None:
        preset["at"] = args.at
    if getattr(args, "frame_at", None) is not None:
        preset["frame_at"] = args.frame_at
    if getattr(args, "frame_count", None) is not None:
        preset["frame_count"] = args.frame_count
    if getattr(args, "frame_columns", None) is not None:
        preset["frame_columns"] = args.frame_columns
    if getattr(args, "subtitle", None):
        preset["subtitle"] = args.subtitle
    if getattr(args, "form", None):
        preset["form"] = args.form
    if getattr(args, "form_spec", None):
        preset["form_spec"] = args.form_spec
    if getattr(args, "meta", None):
        preset["meta"] = args.meta
    if getattr(args, "stamp_image", None):
        preset["stamp_image"] = args.stamp_image
    if getattr(args, "stamp_text", None):
        preset["stamp_text"] = args.stamp_text
    if getattr(args, "stamp_at", None):
        preset["stamp_at"] = args.stamp_at
    if getattr(args, "stamp_width", None) is not None:
        preset["stamp_width"] = args.stamp_width
    if getattr(args, "stamp_opacity", None) is not None:
        preset["stamp_opacity"] = args.stamp_opacity
    if getattr(args, "pagenum_at", None):
        preset["pagenum_at"] = args.pagenum_at
    if getattr(args, "pagenum_format", None):
        preset["pagenum_format"] = args.pagenum_format
    if getattr(args, "pagenum_size", None) is not None:
        preset["pagenum_size"] = args.pagenum_size
    if getattr(args, "pagenum_start", None) is not None:
        preset["pagenum_start"] = args.pagenum_start
    if getattr(args, "toc", None):
        preset["toc"] = args.toc
    if getattr(args, "pdf_user_password", None):
        preset["pdf_user_password"] = args.pdf_user_password
    if getattr(args, "pdf_owner_password", None):
        preset["pdf_owner_password"] = args.pdf_owner_password
    if getattr(args, "pdf_permissions", None):
        preset["pdf_permissions"] = args.pdf_permissions
    if getattr(args, "nup", None) is not None:
        preset["nup"] = args.nup
    if getattr(args, "nup_paper", None):
        preset["nup_paper"] = args.nup_paper
    if getattr(args, "nup_gap", None) is not None:
        preset["nup_gap"] = args.nup_gap
    if getattr(args, "nup_order", None):
        preset["nup_order"] = args.nup_order
    if getattr(args, "booklet_paper", None):
        preset["booklet_paper"] = args.booklet_paper
    if getattr(args, "booklet_gap", None) is not None:
        preset["booklet_gap"] = args.booklet_gap
    if getattr(args, "split_level", None) is not None:
        preset["split_level"] = args.split_level
    if getattr(args, "flatten_scope", None):
        preset["flatten_scope"] = args.flatten_scope
    if getattr(args, "shrink_dpi", None) is not None:
        preset["shrink_dpi"] = args.shrink_dpi
    if getattr(args, "shrink_quality", None) is not None:
        preset["shrink_quality"] = args.shrink_quality
    if getattr(args, "split_parts", None) is not None:
        preset["split_parts"] = args.split_parts
    if getattr(args, "split_every", None) is not None:
        preset["split_every"] = args.split_every
    if getattr(args, "resize_paper", None):
        preset["resize_paper"] = args.resize_paper
    if getattr(args, "resize_mode", None):
        preset["resize_mode"] = args.resize_mode
    if getattr(args, "autocrop_margin", None) is not None:
        preset["autocrop_margin"] = args.autocrop_margin
    if getattr(args, "autocrop_threshold", None) is not None:
        preset["autocrop_threshold"] = args.autocrop_threshold
    if getattr(args, "label_starts_at", None) is not None:
        preset["label_starts_at"] = args.label_starts_at
    if getattr(args, "label_start", None) is not None:
        preset["label_start"] = args.label_start
    if getattr(args, "label_style", None):
        preset["label_style"] = args.label_style
    if getattr(args, "label_prefix", None) is not None:
        preset["label_prefix"] = args.label_prefix
    if getattr(args, "label_front", None):
        preset["label_front"] = args.label_front
    if getattr(args, "image_per_page", False):
        preset["image_per_page"] = True
    if getattr(args, "image_min_size", None) is not None:
        preset["image_min_size"] = args.image_min_size
    if getattr(args, "toc_shift", None) is not None:
        preset["toc_shift"] = args.toc_shift
    if getattr(args, "toc_shift_drop", False):
        preset["toc_shift_drop"] = True
    if getattr(args, "check_dpi", None) is not None:
        preset["check_dpi"] = args.check_dpi
    if getattr(args, "redact_text", None):
        preset["redact_text"] = args.redact_text
    if getattr(args, "redact_pages", None):
        preset["redact_pages"] = args.redact_pages
    if getattr(args, "redact_fill", None):
        preset["redact_fill"] = args.redact_fill
    if getattr(args, "blank_threshold", None) is not None:
        preset["blank_threshold"] = args.blank_threshold
    if getattr(args, "outline_ratio", None) is not None:
        preset["outline_ratio"] = args.outline_ratio
    if getattr(args, "outline_max_level", None) is not None:
        preset["outline_max_level"] = args.outline_max_level
    if getattr(args, "outline_overwrite", False):
        preset["outline_overwrite"] = True
    if getattr(args, "tile_text", None):
        preset["tile_text"] = args.tile_text
    if getattr(args, "tile_angle", None) is not None:
        preset["tile_angle"] = args.tile_angle
    if getattr(args, "tile_size", None) is not None:
        preset["tile_size"] = args.tile_size
    if getattr(args, "tile_gap", None) is not None:
        preset["tile_gap"] = args.tile_gap
    if getattr(args, "tile_opacity", None) is not None:
        preset["tile_opacity"] = args.tile_opacity
    if getattr(args, "annots_format", None):
        preset["annots_format"] = args.annots_format
    if getattr(args, "outline_number_sep", None):
        preset["outline_number_sep"] = args.outline_number_sep
    if getattr(args, "outline_number_suffix", None) is not None:
        preset["outline_number_suffix"] = args.outline_number_suffix
    if getattr(args, "outline_number_force", False):
        preset["outline_number_force"] = True
    if getattr(args, "find_text", None):
        preset["find_text"] = args.find_text
    if getattr(args, "find_context", None) is not None:
        preset["find_context"] = args.find_context
    if getattr(args, "find_format", None):
        preset["find_format"] = args.find_format
    if getattr(args, "compare_threshold", None) is not None:
        preset["compare_threshold"] = args.compare_threshold
    for key in ("media_size", "bind_side", "bind_line", "gutter_side",
                "spine_text", "spine_marks", "font_format", "attach_files",
                "attach_desc", "bates_prefix",
                "bates_suffix", "bates_at", "outline_format",
                "raster_color", "tiff_color", "tiff_compress",
                "signature_pad", "fold_style", "reg_bars",
                "color_format", "tile_paper", "tile_marks",
                "guide_paper"):
        value = getattr(args, key, None)
        if value:
            preset[key] = value
    for key in ("media_fps", "media_bitrate", "media_abrate", "media_arate",
                "media_channels", "bind_margin", "bind_holes", "bind_hole_gap",
                "bind_hole_size", "gutter_size", "spine_pages", "spine_paper",
                "spine_thickness", "spine_bleed",
                "bates_start", "bates_digits", "bates_size",
                "raster_dpi", "long_dpi", "long_gap", "long_max_height",
                "margin_size", "margin_gutter", "tiff_dpi", "thumb_cols",
                "thumb_width", "thumb_gap", "marks_bleed", "marks_length",
                "marks_offset", "signature_size", "bleed_size", "fold_cols",
                "fold_rows", "fold_length", "reg_offset", "reg_length",
                "pc_dpi", "pc_bleed", "tile_overlap", "guide_overlap",
                "guide_width", "mirror_size", "mirror_dpi", "target_kb",
                "grid_cols", "grid_cell", "grid_gap",
                "ocr_dpi", "ocr_min_chars"):
        value = getattr(args, key, None)
        if value is not None:
            preset[key] = value
    if getattr(args, "media_volume", None) is not None:
        preset["media_volume"] = args.media_volume
    if getattr(args, "media_no_audio", False):
        preset["media_no_audio"] = True
    if getattr(args, "flatten", False):
        preset["flatten"] = True
    if getattr(args, "grid_label", False):
        preset["grid_label"] = True
    if getattr(args, "grid_bg", None):
        preset["grid_bg"] = args.grid_bg
    if getattr(args, "grid_fit", None):
        preset["grid_fit"] = args.grid_fit
    if getattr(args, "ocr_lang", None):
        preset["ocr_lang"] = args.ocr_lang
    if getattr(args, "ocr_pages", None):
        preset["ocr_pages"] = args.ocr_pages
    if getattr(args, "sheet", None):
        preset["sheet"] = args.sheet
    if getattr(args, "password", None):
        preset["password"] = args.password
    if getattr(args, "volume_size", None):
        preset["volume_size"] = args.volume_size
    if getattr(args, "printer", None):
        preset["printer"] = args.printer
    if getattr(args, "copies", None) is not None:
        preset["copies"] = args.copies
    if getattr(args, "duplex", None):
        preset["duplex"] = args.duplex
    if getattr(args, "print_dpi", None) is not None:
        preset["print_dpi"] = args.print_dpi
    if getattr(args, "print_to_file", None):
        preset["print_to_file"] = args.print_to_file
    for item in getattr(args, "option", None) or []:
        if "=" not in item:
            raise SystemExit(f"--option 需要 KEY=VALUE 形式，当前：{item}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise SystemExit(f"--option 的键不能为空，当前：{item}")
        preset[key] = _option_value(value)
    # 无默认动作的文件（压缩包、字体这类）：不建任务，攒起来最后如实报一遍
    unresolved: list[tuple[Path, str]] = []
    if auto:
        # 按类型分派：每个文件各挑目标、各建一个任务，互不影响。
        # 合并/拼接类目标（pdf-merge、image-grid…）本质上要求全批同一个目标，
        # 与「各转各的」冲突，所以 auto 一律单文件单任务。
        job_ids = []
        for src in sources:
            picked = auto_dispatch.auto_target_for(src)
            if not picked:
                unresolved.append((src, auto_dispatch.ext_of(src)))
                continue
            job_ids.append(svc.convert(
                [src], resolve_target(svc, picked, [src]), preset=preset,
                language=language,
            ))
    elif target.category == ARCHIVE:
        # 压缩：多源合成一个包；解压：取第一个压缩包
        job_ids = [svc.convert(
            sources if ext != "unzip" else [sources[0]], target, preset=preset,
            language=language,
        )]
    elif ext in ("pdf-merge", "pdf-insert", "pdf-compare", "pdf-forms-import",
                 "pdf-attach-add", "pdf-outline-import", "pdf-bookmark-copy"):
        # 多源目标：合并 / 插入 / 对比 / 回填 / 加附件 / 书签回填与移植
        job_ids = [svc.convert(sources, target, preset=preset,
                                language=language)]
    elif ext == "image-grid":
        # 多图拼一张联系表：所有源文件进同一个任务
        job_ids = [svc.convert(sources, target, preset=preset,
                                language=language)]
    elif ext == "pdf" and len(sources) > 1 and all(
        svc.detector.detect(s).category == "image" for s in sources
    ):
        # 多张图片合成一个 PDF
        job_ids = [svc.convert(sources, target, preset=preset,
                                language=language)]
    else:
        # 普通转换：每个源文件一个任务（批量）
        job_ids = [svc.convert([src], target, preset=preset,
                                language=language) for src in sources]
    # 任务全部提交完才知道真实个数（多源合并目标只产生一个任务），此时才定总数
    if progress is not None:
        progress.total = len(job_ids)
    if heartbeat is not None:
        for jid in job_ids:
            job = svc.status(jid)
            inputs = list(getattr(job, "sources", None) or [])
            if not inputs:
                continue
            name = Path(inputs[0]).name
            if len(inputs) > 1:
                name += f" 等 {len(inputs)} 个"
            heartbeat.note(jid, name)
        heartbeat.start()
    # Ctrl+C 不能直接让进程死掉：后台还在转的文档任务若被硬杀，磁盘上会留
    # 半截 PDF/半个 PNG，用户既不知道哪些是完整产物，也不知道哪些根本没开始。
    interrupted = False
    try:
        svc.wait_all()
    except KeyboardInterrupt:
        interrupted = True
        requested = cancel_pending(svc, job_ids)
        if not as_json:
            print("")
            print(_cli_text(
                language, "cli.interrupt_stopping",
                f"[中断] 已停止：{requested} 个没转完的已请求取消", count=requested))
            print(_cli_text(
                language, "cli.interrupt_wait",
                "等正在跑的那个收尾再退出（再按一次 Ctrl+C 直接退出）"))
        try:
            svc.wait_all()
        except KeyboardInterrupt:
            # 第二次 Ctrl+C 就是真要立刻走：这时不再拦
            if heartbeat is not None:
                heartbeat.stop()
            raise
    if heartbeat is not None:
        # 先停心跳再打汇总：否则「共 N 个…」后面还会冒出一行「还在转」
        heartbeat.stop()

    jobs = [(jid, svc.status(jid)) for jid in job_ids]
    failed = any(job is not None and job.status == "failed" for _, job in jobs)
    # 没有默认动作的文件：不静默丢，逐条说清是哪个、缺什么，
    # 并且算作这批没做完（退出码 1），不然脚本会把「漏转」当成功
    if unresolved:
        failed = True
        for src, ex in unresolved:
            note = _auto_no_target_text(language, src, ex)
            if as_json:
                continue
            print(_cli_text(language, "cli.file_skipped",
                            f"[跳过] {Path(src).name}：{note}",
                            name=Path(src).name, detail=note))
    if as_json:
        # 以任务状态为准，不从事件里攒：取消/未触发事件的任务也能有一行
        rows = [_result_row(jid, job) for jid, job in jobs]
        for src, ex in unresolved:
            rows.append({
                "job_id": None, "status": "failed", "source": str(src),
                "target": None, "output": None, "duration": None,
                "error": _auto_no_target_text(language, src, ex),
                "error_code": "auto_no_target",
            })
        # 目录里认不出格式的文件也占一行：脚本消费 JSON 时同样要能对上
        # 「一共给进来 N 个文件，怎么只出现 M 条结果」
        for src, ex in dir_skipped:
            rows.append({
                "job_id": None, "status": "skipped", "source": str(src),
                "target": None, "output": None, "duration": None,
                "error": _cli_text(language, "cli.unknown_type",
                                   f"{(ex or '').upper() or '?'} 这种格式不认识，"
                                   f"换个目标或先确认文件本身",
                                   ext=(ex or "").upper() or "?"),
                "error_code": "unknown_type",
            })
        payload = {"version": __version__, "results": rows}
        print(json.dumps(payload, ensure_ascii=False, indent=2))

    # 批量报告：一个文件时逐条完成行已经够看，只有多个源（或明确要报告文件）
    # 才值得再出一次汇总——否则每次单文件转换都多两行噪音。
    report_path = getattr(args, "report", None)
    if len(jobs) > 1 or report_path:
        batch = build_report(jobs, language, unresolved, dir_skipped)
        if not as_json:
            _print_batch_summary(batch, language)
            _print_retry_hint(language, args, batch, str(getattr(args, "target", "") or ""),
                              wanted)
        if report_path:
            saved = batch.save(Path(report_path), report_labels(language))
            print(_cli_text(language, "cli.report_saved",
                            f"报告已写入 {saved}", path=str(saved)))
    if interrupted:
        # 130 = Ctrl+C 中断的惯例退出码，脚本据此能区分「转失败」和「人喊停」
        sys.exit(130)
    if failed:
        sys.exit(1)


class _BatchProgress:
    """批量转换的序号前缀 `[3/12]`，接在已有的 `[完成]/[失败]` 行前面。

    转换早就逐条打完成行了，缺的是「一共多少个、现在到第几个」——转一整个目录时
    看不出还剩多少。这里只做计数：事件在 worker 线程里发，计数加锁；同一任务重试
    会再发一次 FAILED，按 job_id 去重；总数要等任务提交完才确定（多源合并目标只
    产生一个任务），所以 total 允许中途赋值，没定之前不打印前缀。
    """

    def __init__(self) -> None:
        self.total: int | None = None
        self.done = 0
        self._seen: set[str] = set()
        self._lock = Lock()

    def prefix(self, job_id: str) -> str:
        with self._lock:
            if job_id in self._seen:
                return ""
            self._seen.add(job_id)
            self.done += 1
            index = self.done
            total = self.total
        if total is None or index > total:
            return ""
        return f"[{index}/{total}] "


def _batch_prefix(progress: _BatchProgress | None, job_id: str) -> str:
    return progress.prefix(job_id) if progress is not None else ""


# 完成行是在 worker 线程里打的：不加锁时两个任务同时结束会把两行粘在一起
# （实测出现过 `…0.04s[3/4] …` 这种半行）。
_OUTPUT_LOCK = Lock()


def _print_line(text: str) -> None:
    with _OUTPUT_LOCK:
        print(text, flush=True)


# 批次序号与它那一行必须原子地一起发：编号在 _BatchProgress 的锁里，
# 打印在 _OUTPUT_LOCK 里，两把锁之间可以插进另一个线程，于是
# `[2/2]` 可能先于 `[1/2]` 出现。这里再包一层，顺序就定了。
_EMIT_LOCK = Lock()


_REPLAY_SKIP = frozenset({
    "files", "target", "report", "json", "dry_run", "preset", "language",
    "func", "convert_parser",
})


def _shell_quote(value: str) -> str:
    """Windows 终端能直接粘贴的写法：有空格或特殊字符就加双引号。"""
    text = str(value)
    if not text:
        return '""'
    if any(ch in text for ch in ' \t&|<>^%()'):
        return '"' + text.replace('"', '\\"') + '"'
    return text


def replay_flags(ns) -> list[str]:
    """把这次命令行里「显式给过」的参数还原成一段可粘贴的写法。

    批量里失败三个，不用整批重转，也不用自己回忆刚才打了哪些参数——
    重跑命令照着这次的显式值重建（源文件、目标、报告另算）。
    """
    parser = getattr(ns, "convert_parser", None)
    if parser is None:
        return []
    out: list[str] = []
    for action in parser._actions:
        if action.dest in _REPLAY_SKIP or not action.option_strings:
            continue
        value = getattr(ns, action.dest, None)
        if isinstance(action, argparse._AppendAction):
            for item in value or []:
                out.extend([action.option_strings[0], _shell_quote(str(item))])
            continue
        if action.nargs == 0:
            if value is not None and value != action.default:
                out.append(action.option_strings[0])
            continue
        if value is None or value == action.default:
            continue
        out.extend([action.option_strings[0], _shell_quote(str(value))])
    return out


def retry_command(ns, sources: list[str], target_text: str,
                  preset_name: str, report_name: str = "重跑.md") -> str:
    """一条能直接粘回去的命令：只跑失败的这几项，参数与刚才那次一致。"""
    parts = ["cli.py", "convert"]
    parts.extend(_shell_quote(src) for src in sources)
    if target_text:
        parts.append(_shell_quote(target_text))
    if preset_name:
        parts.extend(["--preset", _shell_quote(preset_name)])
    parts.extend(replay_flags(ns))
    parts.extend(["--report", _shell_quote(report_name)])
    return " ".join(parts)


def _print_retry_hint(language: str, ns, batch, target_text: str,
                      preset_name: str) -> None:
    """批量里失败了几项时，给一条只重跑失败项的现成命令。"""
    failed_sources = [str(row.source) for row in batch.rows
                      if row.kind == "failed" and row.source]
    if not failed_sources:
        return
    command = retry_command(ns, failed_sources, target_text, preset_name)
    print(_cli_text(
        language, "cli.retry_hint",
        f"[重跑] 只重跑这 {len(failed_sources)} 项，参数照这次：",
        count=len(failed_sources)))
    # 命令单独一行：词条里塞换行会让导出成 CSV 的语言包多出一行
    print(command)


class _Heartbeat:
    """长转换的心跳：一个 500MB 视频转六分钟，终端里一行都不出。

    用户看不到任何信号就会当成卡死——短任务很多，所以先静默 20 秒；
    之后间隔逐步放大到 120 秒，避免一批长任务把屏幕刷满。任务结束即停。
    """

    FIRST_AFTER = 20.0
    FIRST_GAP = 15.0
    MAX_GAP = 120.0
    POLL = 2.0

    def __init__(self, language: str, status_of=None) -> None:
        self.language = language
        # 排队中的任务不配「还在转」：24 个文件一起提交、线程池只跑几个时，
        # 排队那些也各打一行，屏幕立刻被日志淹掉。拿到状态就只报 running 的。
        self.status_of = status_of
        # job_id -> [名字, 开始真正执行的时刻]；时刻为 None 表示还在排队，
        # 等 tick 看到它变成 running 时才起算——否则「已 26 秒」里含了排队时间，
        # 24 个文件一起提交时，最后几个一上来就报 26 秒，纯属误导。
        self._started: dict[str, list] = {}
        self._last: dict[str, float] = {}
        self._gap: dict[str, float] = {}
        self._lock = Lock()
        self._stop = Event()
        self._thread: Thread | None = None

    def note(self, job_id: str, name: str, now: float | None = None) -> None:
        with self._lock:
            if job_id in self._started:
                return
            started = None if self.status_of is not None else (
                time.monotonic() if now is None else now)
            self._started[job_id] = [name, started]

    def finished(self, job_id: str) -> None:
        with self._lock:
            self._started.pop(job_id, None)
            self._last.pop(job_id, None)
            self._gap.pop(job_id, None)

    def start(self) -> None:
        self._thread = Thread(target=self._loop, daemon=True,
                              name="omniform-heartbeat")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop.wait(self.POLL):
            try:
                self.tick()
            except Exception:       # 心跳不能把转换本身弄崩
                continue

    def tick(self, now: float | None = None) -> None:
        moment = time.monotonic() if now is None else now
        lines: list[str] = []
        with self._lock:
            for job_id, entry in self._started.items():
                name, started = entry
                if self.status_of is not None:
                    try:
                        state = self.status_of(job_id)
                    except Exception:
                        state = "running"
                    if state != "running":
                        continue
                    if started is None:
                        entry[1] = moment
                        started = moment
                if started is None:
                    continue
                elapsed = moment - started
                if elapsed < self.FIRST_AFTER:
                    continue
                last = self._last.get(job_id)
                if last is not None and moment < last + self._gap.get(
                        job_id, self.FIRST_GAP):
                    continue
                self._last[job_id] = moment
                # 间隔翻倍：20 秒说一次，之后 15→30→60→120 秒，长转不刷屏
                self._gap[job_id] = (self.FIRST_GAP if last is None else
                                     min(self.MAX_GAP,
                                         self._gap.get(job_id, self.FIRST_GAP) * 2))
                waited = _human_wait(elapsed, self.language)
                lines.append(_cli_text(
                    self.language, "cli.heartbeat",
                    f"[等待] {name} 已 {waited}（还在转）",
                    name=name, elapsed=waited))
        for line in lines:
            with _EMIT_LOCK:
                _print_line(line)


def _human_wait(seconds: float, language: str = "zh-CN") -> str:
    total = int(seconds)
    if total < 60:
        return _cli_text(language, "cli.wait_secs", f"{total} 秒", secs=total)
    if total < 3600:
        return _cli_text(language, "cli.wait_minsec",
                         f"{total // 60} 分 {total % 60} 秒",
                         mins=total // 60, secs=total % 60)
    return _cli_text(language, "cli.wait_hourmin",
                     f"{total // 3600} 小时 {total % 3600 // 60} 分",
                     hours=total // 3600, mins=total % 3600 // 60)


def cancel_pending(svc, job_ids) -> int:
    """Ctrl+C 之后，把还没到终态的任务逐个请求取消；返回置位了几个。

    排队中的任务一进 `_run` 就读这个事件，直接终态，不会再一个个往下开跑
    （否则按了 Ctrl+C 还看着它继续转）；正在跑的媒体任务由引擎终止子进程并
    清理半成品。文档/图片任务没有中断点，只能等它跑完——但等它跑完，落在
    磁盘上的是完整产物，不是半截文件。
    """
    count = 0
    for jid in job_ids:
        job = svc.status(jid)
        if job is None:
            continue
        if str(getattr(job, "status", "")) in ("done", "failed", "canceled"):
            continue
        preset = getattr(job, "preset", None)
        event = preset.get("cancel_event") if isinstance(preset, dict) else None
        if event is None:
            continue
        event.set()
        count += 1
    return count


def _print_batch_summary(batch, language: str) -> None:
    """汇总一行 + 失败/取消逐条：成功/跳过的逐条行前面已经打过了。"""
    s = batch.summary()
    print(_cli_text(
        language, "cli.batch_summary",
        f"共 {s['total']} 个：成功 {s['done']}、跳过 {s['skipped']}、"
        f"失败 {s['failed']}、取消 {s['canceled']}；总用时 {s['duration']} 秒",
        total=s["total"], done=s["done"], skipped=s["skipped"],
        failed=s["failed"], canceled=s["canceled"], duration=s["duration"]))
    for row in batch.rows:
        if row.kind == "failed":
            print("  " + _cli_text(
                language, "cli.batch_failed",
                f"失败：{row.source} → {row.detail}",
                source=row.source, reason=row.detail))
        elif row.kind == "canceled":
            # 中途按 Ctrl+C 停下时，没跑完的那几个单列出来，不混进「失败」：
            # 是人喊停，不是转换出错，重跑命令也不该把它们当故障项催
            print("  " + _cli_text(
                language, "cli.batch_canceled", f"取消：{row.source}",
                source=row.source))
        elif row.kind == "canceled":
            print("  " + _cli_text(
                language, "cli.batch_canceled", f"取消：{row.source}",
                source=row.source))


def build_report(jobs, language: str,
                 unresolved: list[tuple[Path, str]] | None = None,
                 skipped: list[tuple[Path, str]] | None = None):
    """把 (job_id, job) 列表拍成报告；失败原因按界面语言渲染成一句话。

    unresolved 是 `target=auto` 时没有默认动作、压根没建任务的文件（压缩包、字体）。
    skipped 是目录展开后认出格式但压根不认识的（说明文件、锁文件）。
    这两类都必须进报告：否则「这批 10 个文件」的报告里只有 8 行，用户会以为剩下
    两个已经转好了。
    """
    from infrastructure.report import Report, ReportRow, row_from_job

    rows = []
    for jid, job in jobs:
        if job is None:
            rows.append(row_from_job(jid, None,
                                     _cli_text(language, "cli.batch_missing",
                                               "任务不存在或已被清理")))
            continue
        detail = ""
        if job.status == "failed":
            detail = _failure_text(language, job, job.error or "")
        elif getattr(job, "note_code", None) == "job.skipped":
            detail = _cli_text(
                language, "job.skipped",
                f"同名文件已存在，已跳过转换：{Path(job.output).name if job.output else ''}",
                name=Path(job.output).name if job.output else "")
        rows.append(row_from_job(jid, job, detail))
    for src, ex in unresolved or []:
        rows.append(ReportRow(
            source=str(src), target="", kind="failed", output="",
            duration=None,
            detail=_auto_no_target_text(language, src, ex),
        ))
    for src, ex in skipped or []:
        rows.append(ReportRow(
            source=str(src), target="", kind="skipped", output="",
            duration=None,
            detail=_cli_text(language, "cli.unknown_type",
                             f"{(ex or '').upper() or '?'} 这种格式不认识，"
                             f"换个目标或先确认文件本身",
                             ext=(ex or "").upper() or "?"),
        ))
    return Report(rows=rows)


def _auto_no_target_text(language: str | None, src: Path, ext: str) -> str:
    """「这个类型没有默认动作」的一句话：CLI 里说「直接写目标格式」，不说「格式墙」。"""
    return _cli_text(
        language, "cli.auto_no_target",
        f"{ext or '该类型'} 还没有默认动作，请直接写一个目标格式",
        ext=(ext or "").upper(), name=Path(src).name)


def _skip_existing_text(language: str | None, name: str) -> str:
    """同名「跳过」档的一句话：说清是哪个现成产物顶上了，这次不会再写一份。"""
    shown = Path(str(name)).name if name else ""
    return _cli_text(
        language, "cli.plan_skip_existing",
        f"同名产物已存在：{shown}，不会重转",
        name=shown)


def report_labels(language: str) -> dict:
    """报告里的表头与统计句：与界面同语言，缺词条时退回中文。"""
    keys = {
        "title": "report.title", "generated": "report.generated",
        "summary": "report.summary", "empty": "report.empty",
        "col_source": "report.col_source", "col_target": "report.col_target",
        "col_status": "report.col_status", "col_output": "report.col_output",
        "col_duration": "report.col_duration", "col_detail": "report.col_detail",
        "status_done": "report.status_done",
        "status_skipped": "report.status_skipped",
        "status_failed": "report.status_failed",
        "status_canceled": "report.status_canceled",
    }
    fallback = {
        "title": "批量转换报告", "generated": "生成时间：{time}",
        "summary": "共 {total} 个任务：成功 {done}、跳过 {skipped}、"
                   "失败 {failed}、取消 {canceled}；总用时 {duration} 秒",
        "empty": "这一批没有任务。",
        "col_source": "源文件", "col_target": "目标", "col_status": "状态",
        "col_output": "产物", "col_duration": "用时", "col_detail": "说明",
        "status_done": "成功", "status_skipped": "跳过",
        "status_failed": "失败", "status_canceled": "未完成",
    }
    return {name: _cli_text(language, key, fallback[name])
            for name, key in keys.items()}


def cmd_locales_check(args) -> None:
    service = LocaleService()
    failed = 0
    for info in service.languages:
        audit = service.audit(info.code)
        coverage = audit["coverage"]
        print(f"{info.code}: {coverage['overall']:.1%} "
              f"(ui {audit['ui']['present']}/{audit['ui']['total']}, "
              f"messages {audit['messages']['present']}/{audit['messages']['total']})")
        for name in ("ui", "messages"):
            for mismatch in audit[name]["placeholder_mismatches"]:
                failed += 1
                print(f"  占位符不一致 {name}.{mismatch['key']}: "
                      f"{mismatch['source']} != {mismatch['target']}")
            if args.strict and audit[name]["missing"]:
                failed += 1
    if failed:
        raise SystemExit(1)


def cmd_locales_pseudo(args) -> None:
    root = Path(args.out) if args.out else EXTERNAL_LOCALES_DIR
    try:
        result = write_pseudo_locale(
            root, LocaleService(), source=args.source, code=args.code)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"生成伪语言失败：{exc}") from exc
    print(f"已生成伪语言 {result['code']} 到 {result['path']}；"
          f"UI {result['ui']} 条、消息 {result['messages']} 条。"
          "重启应用后可在语言菜单选择，用于检查截断与溢出。")


def cmd_locales_release(args) -> None:
    external_root = (Path(args.root) if args.root else EXTERNAL_LOCALES_DIR)
    service = LocaleService(external_root=external_root)
    codes = list(args.code or [])
    if not codes:
        codes = [
            info.code for info in service.languages
            if not (LOCALES_DIR / info.code).is_dir()
        ]
    if not codes:
        raise SystemExit("没有可发布的外部语言；先用 pseudo/import 安装一个，"
                         "或用 --code 指定")
    try:
        result = release_locales(
            Path(args.out), service, codes,
            version=args.version,
            key_id=args.key_id,
            private_key=load_private_key(Path(args.key)),
            base_url=args.base_url,
            author=args.author,
            name=args.name,
            require_signature=not args.no_require_signature,
        )
    except (OSError, ValueError) as exc:
        raise SystemExit(f"发布失败：{exc}") from exc
    for entry in result["entries"]:
        print(f"{entry['code']} {entry['version']} "
              f"{entry['size']} 字节 {entry['sha256'][:12]}…")
    print(f"目录：{result['catalog']}")
    print(f"可信公钥：{result['trusted_keys']}（keyId={result['key_id']}）")
    if not args.base_url:
        print("提示：未给 --base-url，目录里是相对文件名；"
              "本地安装需用回环 HTTP 服务或填真实 HTTPS 地址。")


def cmd_locales_pack(args) -> None:
    service = LocaleService()
    code = service.normalize(args.code)
    info = service.get(code) if code else None
    if code is None or info is None:
        raise SystemExit(f"未注册语言：{args.code}")
    data = build_pack(code, service.ui(code), service.messages(code),
                      info.as_dict(), version=args.version,
                      author=args.author)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    print(f"已打包 {code} 到 {out}（{len(data)} 字节）")


def cmd_locales_install(args) -> None:
    root = Path(args.root) if args.root else EXTERNAL_LOCALES_DIR
    try:
        result = install_pack(Path(args.zip).read_bytes(), root,
                              force=args.force)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"安装失败：{exc}") from exc
    print(f"已安装 {result['code']} 到 {result['path']}；重启应用后生效")


def cmd_locales_verify(args) -> None:
    try:
        data = Path(args.zip).read_bytes()
        pack = verify_pack(data)
        if args.signature:
            trusted = _trusted_keys(args.keys)
            signature = json.loads(Path(args.signature).read_text(encoding="utf-8"))
            verify_signature(data, signature, trusted, required=True)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"校验失败：{exc}") from exc
    manifest = pack["manifest"]
    print(f"{manifest['code']} {manifest.get('version', '')}："
          f"UI {len(pack['ui'])} 条，消息 {len(pack['messages'])} 条，校验通过")


def cmd_locales_uninstall(args) -> None:
    try:
        result = uninstall_pack(args.code, Path(args.root) if args.root
                                else EXTERNAL_LOCALES_DIR)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"卸载失败：{exc}") from exc
    print(f"已卸载 {result['code']}（{result['path']}）")


def cmd_locales_keygen(args) -> None:
    try:
        private, public = generate_keypair()
    except LocaleStoreError as exc:
        raise SystemExit(f"生成密钥失败：{exc}") from exc
    Path(args.private).parent.mkdir(parents=True, exist_ok=True)
    Path(args.private).write_text(private + "\n", encoding="ascii")
    Path(args.public).write_text(json.dumps({
        "schema": 1,
        "keys": [public_key_record(args.id, public)],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已生成密钥 {args.id}：私钥 {args.private}，公钥 {args.public}")


def cmd_locales_sign(args) -> None:
    try:
        signature = sign_data(Path(args.zip).read_bytes(),
                              Path(args.key).read_text(encoding="ascii").strip())
    except (OSError, ValueError) as exc:
        raise SystemExit(f"签名失败：{exc}") from exc
    payload = {"keyId": args.key_id, **signature}
    if args.out:
        Path(args.out).write_text(json.dumps(payload, indent=2) + "\n",
                                  encoding="utf-8")
        print(f"已写入签名 {args.out}")
    else:
        print(json.dumps(payload, indent=2))


def cmd_locales_catalog(args) -> None:
    packs: dict[str, Path] = {}
    urls: dict[str, str] = {}
    signatures: dict[str, Path] = {}
    for raw in args.pack or []:
        code, _, path = raw.partition("=")
        packs[code.strip()] = Path(path.strip())
    for raw in args.url or []:
        code, _, url = raw.partition("=")
        urls[code.strip()] = url.strip()
    for raw in args.signature or []:
        code, _, path = raw.partition("=")
        signatures[code.strip()] = Path(path.strip())
    if not packs:
        raise SystemExit("至少需要一个 --pack CODE=路径")
    entries = []
    for code, path in packs.items():
        try:
            data = path.read_bytes()
            pack = read_pack(data)
        except (OSError, ValueError) as exc:
            raise SystemExit(f"{code} 读取失败：{exc}") from exc
        if pack["manifest"]["code"] != code:
            raise SystemExit(f"{code} 与包内语言代码不一致")
        entry = {
            "code": code,
            "version": pack["manifest"]["version"],
            "url": urls.get(code, path.name),
            "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data),
            "nativeName": pack["manifest"]["nativeName"],
            "englishName": pack["manifest"]["englishName"],
        }
        if code in signatures:
            entry["signature"] = json.loads(
                signatures[code].read_text(encoding="utf-8"))
        entries.append(entry)
    catalog = {
        "schema": 1,
        "name": args.name,
        "updated": args.updated,
        "requireSignature": args.require_signature,
        "locales": entries,
    }
    parse_catalog(json.dumps(catalog, ensure_ascii=False).encode("utf-8"))
    Path(args.out).write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    print(f"已写入目录 {args.out}（{len(entries)} 个语言包）")


def cmd_locales_remote_install(args) -> None:
    trusted = _trusted_keys(args.keys)
    try:
        catalog = load_catalog(args.catalog)
        entry = next((item for item in catalog["locales"]
                      if item["code"] == args.code), None)
        if entry is None:
            raise SystemExit(f"目录中没有 {args.code}")
        result = install_entry(
            entry, Path(args.root) if args.root else EXTERNAL_LOCALES_DIR,
            trusted=trusted,
            require_signature=args.require_signature
            or catalog.get("requireSignature"),
            force=args.force,
            builtin_root=None if args.root else LOCALES_DIR)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"安装失败：{exc}") from exc
    print(f"已安装 {result['code']} {result.get('version')} 到 {result['path']}")


def cmd_locales_update(args) -> None:
    service = LocaleService()
    trusted = _trusted_keys(args.keys)
    try:
        catalog = load_catalog(args.catalog)
        root = Path(args.root) if args.root else EXTERNAL_LOCALES_DIR
        if args.dry_run:
            updates = update_entries(catalog, service, root)
            for entry in updates:
                print(f"可更新 {entry['code']} -> {entry['version']}")
            print(f"共 {len(updates)} 个可更新语言包")
            return
        result = apply_updates(
            catalog, service, root, trusted=trusted,
            require_signature=args.require_signature
            or catalog.get("requireSignature"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"更新失败：{exc}") from exc
    for item in result["results"]:
        state = "ok" if item["ok"] else f"失败：{item.get('error')}"
        print(f"{item['code']} {state}")
    print(f"更新 {result['updated']} 个，失败 {result['failed']} 个")


def _update_size_text(value: int) -> str:
    """体积按 MB 显示，不足 1 MB 用 KB，避免「0.0 MB」。"""
    value = int(value or 0)
    if value >= 1024 * 1024:
        return f"{value / 1048576:.1f} MB"
    if value >= 1024:
        return f"{value / 1024:.0f} KB"
    return f"{value} B"


def _update_manifest(args) -> str:
    explicit = str(getattr(args, "manifest", "") or "").strip()
    if explicit:
        return explicit
    cfg = _preset_config()
    return default_manifest_url(
        {"update_manifest_url": cfg.get("update_manifest_url")})


def _update_main_name(info) -> str:
    if info.assets:
        return info.assets[0].name
    tail = info.url.rsplit("/", 1)[-1]
    return tail.split("?")[0] or "安装包"


def _update_assets(info) -> list[dict]:
    if info.assets:
        return [{"name": a.name, "url": a.url, "sha256": a.sha256,
                 "size": a.size} for a in info.assets]
    return [{"name": _update_main_name(info), "url": info.url,
             "sha256": info.sha256, "size": info.size}]


def _update_info(args):
    url = _update_manifest(args)
    if not url:
        raise SystemExit(
            "未配置更新源：用 --manifest 指定清单地址，"
            "或在 data/config.json 设 update_manifest_url")
    try:
        return check_update(
            url,
            str(getattr(args, "current", "") or __version__),
            platform=(getattr(args, "platform", "") or None),
        )
    except UpdateError as exc:
        raise SystemExit(f"检查更新失败：{exc}") from exc


def cmd_update_check(args) -> None:
    info = _update_info(args)
    assets = _update_assets(info)
    if args.json:
        print(json.dumps({
            "current": info.current_version,
            "latest": info.latest_version,
            "available": info.available,
            "platform": info.platform,
            "local_platform": platform_key(),
            "foreign": info.platform != platform_key(),
            "signed": info.signed,
            "main": _update_main_name(info),
            "assets": assets,
        }, ensure_ascii=False, indent=2))
        return
    if not info.available:
        print(f"当前 {info.current_version} 已是最新版本（最新 {info.latest_version}）")
        return
    print(f"发现新版本 {info.latest_version}（当前 {info.current_version}）")
    print(f"平台 {info.platform}，主下载 {_update_main_name(info)}"
          f"（{_update_size_text(info.size)}）")
    local = platform_key()
    if info.platform != local:
        print(f"注意：这是 {info.platform} 的安装包，本机是 {local}，"
              f"这些包无法在本机安装")
    others = assets[1:]
    if others:
        print("同平台其它安装包：")
        for item in others:
            print(f"  {item['name']}（{_update_size_text(item['size'])}）")
        print("需要时用 --asset 指定其中一个下载")


def cmd_update_download(args) -> None:
    if getattr(args, "install", False):
        # 先判互斥再联网/下载：不要让用户白等一个 190MB 的包才被拒绝。
        if args.all:
            raise SystemExit("--install 只能配合单个安装包，不要同时用 --all")
        if args.json:
            raise SystemExit("--install 不能与 --json 同时使用")
    info = _update_info(args)
    if not info.available:
        print(f"当前 {info.current_version} 已是最新版本，无需下载")
        if getattr(args, "install", False):
            print("如需重装，请用 update install --file <安装包> --sha256 <哈希>")
        return
    dest = (Path(args.to).expanduser() if args.to
            else BASE_ROOT / "data" / "updates")
    if args.asset and args.all:
        raise SystemExit("--asset 与 --all 只能选一个")
    if args.all:
        targets = list(info.assets) or [None]
    elif args.asset:
        targets = [find_asset(info, args.asset)]
    else:
        targets = [info.assets[0] if info.assets else None]

    quiet = bool(args.json)
    if not quiet and info.platform != platform_key():
        print(f"注意：将下载 {info.platform} 的安装包（本机 {platform_key()}），"
              f"这些包无法在本机安装")

    def _progress(done: int, total: int) -> None:
        if quiet:
            return
        pct = 100.0 if not total else min(100.0, done * 100.0 / total)
        sys.stdout.write(f"\r  {pct:5.1f}%  {_update_size_text(done)}"
                         f" / {_update_size_text(total)}")
        sys.stdout.flush()

    files = []
    for index, asset in enumerate(targets):
        try:
            if asset is None:
                path = download_update(info, dest, timeout=args.timeout,
                                       progress=_progress)
                digest = sha256_file(path)
            else:
                path = download_asset(asset, dest, timeout=args.timeout,
                                      progress=_progress)
                digest = asset.sha256
        except UpdateError as exc:
            raise SystemExit(f"下载失败：{exc}") from exc
        size = path.stat().st_size
        files.append({"name": path.name, "size": size, "sha256": digest,
                      "path": str(path)})
        if not quiet:
            if index == 0 and targets[0] is not None:
                sys.stdout.write("\r" + " " * 60 + "\r")
            print(f"[完成] {path.name} → {path}（{_update_size_text(size)}）")

    if quiet:
        print(json.dumps({"version": info.latest_version, "files": files},
                         ensure_ascii=False, indent=2))

    if getattr(args, "install", False):
        _install_package(args, info, Path(files[0]["path"]), files[0]["sha256"])


def _install_target(args) -> Path:
    """要重启的主程序：默认 OmniForm.exe，其次当前解释器同名的可执行文件。"""
    chosen = str(getattr(args, "app", "") or "").strip()
    if chosen:
        return Path(chosen).expanduser()
    exe = Path(sys.executable)
    main = exe.parent / ("OmniForm.exe" if os.name == "nt" else exe.name)
    return main if main.is_file() else exe


def _install_package(args, info, path: Path, digest: str) -> None:
    """校验安装包并启动脱离进程的安装助手（Win 安装版 / macOS .app / Linux AppImage）。

    退出码：4 环境不允许（不支持的平台 / 非安装版 / 找不到主程序），
    5 安装包问题（不存在 / 无法确认哈希 / 哈希不符），6 助手启动失败。
    """
    if os.name != "nt" and sys.platform != "darwin" \
            and not sys.platform.startswith("linux"):
        print("自动安装支持 Windows 安装版、macOS 应用包与 Linux AppImage。",
              file=sys.stderr)
        raise SystemExit(4)
    if not is_installed_build():
        print("当前不是安装版（便携版或源码运行），替换自身没有意义；"
              "请直接运行下载到的安装包。", file=sys.stderr)
        raise SystemExit(4)
    if not path.is_file():
        print(f"找不到安装包：{path}\n先运行 update download，或用 --file 指定。",
              file=sys.stderr)
        raise SystemExit(5)
    expected = str(getattr(args, "sha256", "") or "").strip().lower() or digest
    if not expected:
        print("无法确认这个安装包的 SHA-256：清单里没有同名包，"
              "请用 --sha256 显式给出。", file=sys.stderr)
        raise SystemExit(5)
    actual = sha256_file(path)
    if actual != expected:
        print(f"安装包校验失败，已中止：\n  期望 {expected}\n  实际 {actual}",
              file=sys.stderr)
        raise SystemExit(5)
    app_exe = _install_target(args)
    if not app_exe.is_file():
        print(f"找不到要重启的主程序：{app_exe}", file=sys.stderr)
        raise SystemExit(4)
    if getattr(args, "dry_run", False):
        print("[dry-run] 将要启动安装助手：")
        print(f"  安装包 {path}（{_update_size_text(path.stat().st_size)}）")
        print(f"  主程序 {app_exe}")
        print(f"  版本   {info.latest_version}，哈希 {expected}")
        print("  真实执行时会等本进程退出，再静默安装并重新打开 OmniForm。")
        return
    try:
        helper = spawn_update_helper(path, app_exe, [], os.getpid(),
                                     version=info.latest_version,
                                     expected_sha256=expected)
    except UpdateError as exc:
        print(f"启动安装助手失败：{exc}", file=sys.stderr)
        raise SystemExit(6) from exc
    print(f"[就绪] 安装助手已启动：{helper}")
    print("本进程退出后开始静默安装，完成后会自动打开新版本。")
    print("进度：data/logs/update.log    结果：data/updates/status.json")


def cmd_update_install(args) -> None:
    info = _update_info(args)
    path = (Path(args.file).expanduser() if args.file
            else BASE_ROOT / "data" / "updates" / _update_main_name(info))
    digest = next((str(asset["sha256"] or "").lower()
                   for asset in _update_assets(info)
                   if asset["name"] == path.name), "")
    _install_package(args, info, path, digest)


def _trusted_keys(path: str) -> dict[str, bytes]:
    keys = load_trusted_keys(LOCALES_DIR / "trusted_keys.json",
                             EXTERNAL_LOCALES_DIR / "trusted_keys.json")
    if path:
        keys.update(load_trusted_keys(Path(path)))
    return keys


class _CliParser(argparse.ArgumentParser):
    """命令行解析器：所有子命令关闭长选项前缀缩写。

    argparse 默认允许 `--to` 这类前缀缩写，于是 `convert a.txt --to md`
    会被判成 `--toc / --toc-shift / --toc-shift-drop` 的歧义缩写，报
    「ambiguous option: --to」，而用户真正想写的是位置参数 target。
    关掉缩写后错误直接落在「无法识别的参数 --to」，再配合 target 的
    帮助文案就能一眼看出正确写法是 `convert a.txt md`。
    """

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def main() -> None:
    parser = _CliParser(
        prog="万象 OmniForm", description="跨平台文件格式转换器"
    )
    sub = parser.add_subparsers(dest="command")

    p_targets = sub.add_parser("targets", help="查看文件可转换的目标格式")
    p_targets.add_argument("file", help="源文件路径")
    p_targets.add_argument("--max-hops", type=int, default=None,
                           help="路由最多几跳（默认读配置，缺省 3）")
    p_targets.set_defaults(func=cmd_targets)

    p_printers = sub.add_parser("printers", help="列出本机打印机（打印目标用）")
    p_printers.add_argument("--refresh", action="store_true",
                           help="跳过 60 秒缓存，重新扫一遍系统打印机")
    p_printers.set_defaults(func=cmd_printers)

    p_history = sub.add_parser(
        "history", help="看历史：转过哪些文件、产物在哪、哪些失败了")
    p_history.add_argument("--limit", type=int, default=20,
                           help="最多显示几条，默认 20")
    p_history.add_argument("--failed", action="store_true",
                           help="只看失败的（批量转完复盘用）")
    p_history.add_argument("--today", action="store_true",
                           help="只看今天的")
    p_history.add_argument("--language", default=None, help="输出语言，如 zh-CN / en")
    p_history.add_argument("--json", action="store_true", help="以 JSON 输出，便于脚本")
    p_history.add_argument("--clear", action="store_true",
                           help="清空历史记录（网页「历史」页那个清空按钮的等价物）")
    p_history.add_argument("--delete", action="append", default=[], metavar="SEQ",
                           help="按序号删掉某几条历史（序号就是列表最左边那一列）："
                                "--delete 3 或 --delete 3,5；可重复。只删点名的，"
                                "别的记录照留")
    p_history.add_argument("--delete-failed", action="store_true",
                           help="删掉所有失败的历史（不用一个个抄序号）")
    p_history.add_argument("--delete-today", action="store_true",
                           help="删掉今天的历史")
    p_history.add_argument("--delete-last", type=int, default=0, metavar="N",
                           help="删掉最近的 N 条（按列表顺序，最新的在前）")
    p_history.set_defaults(func=cmd_history)

    p_engines = sub.add_parser(
        "engines", help="看外部引擎装没装，需要时当场装（网页「设置 → 引擎状态」的命令行版）")
    p_engines.add_argument("action", nargs="?", default="list",
                           choices=["list", "install", "uninstall", "path"],
                           help="list 看状态（默认）/ install 装一个 / uninstall 卸掉"
                                "自动装的那份 / path 看各引擎目录与占用")
    p_engines.add_argument("target", nargs="?", default=None,
                           help="install / uninstall 时指定引擎："
                                "libreoffice / pyarrow / jxl / ocr")
    p_engines.add_argument("--json", action="store_true",
                           help="以 JSON 输出，便于脚本消费")
    p_engines.add_argument("--refresh", action="store_true",
                           help="跳过缓存，当场重探一遍（刚装完引擎时用）")
    p_engines.add_argument("--timeout", type=int, default=1800,
                           help="install 最多等几秒，默认 1800")
    p_engines.add_argument("--yes", action="store_true",
                           help="uninstall 时确认真的删（不带只报路径）")
    p_engines.add_argument("--size", action="store_true",
                           help="path / uninstall 时把目录扫一遍算占用"
                                "（几万文件，可能要几十秒）")
    p_engines.add_argument("--language", default=None, help="输出语言，如 zh-CN / en")
    p_engines.set_defaults(func=cmd_engines)

    p_serve = sub.add_parser(
        "serve", help="起网页版服务（本机 http://127.0.0.1:8766），加 --lan 让手机连")
    p_serve.add_argument("--host", default=None,
                         help="监听地址，默认仅本机 127.0.0.1；--lan 时会自动变 0.0.0.0")
    p_serve.add_argument("--port", type=int, default=8766, help="端口，默认 8766")
    p_serve.add_argument("--lan", action="store_true",
                         help="允许同一局域网内的手机访问（随机口令 + 二维码）")
    p_serve.add_argument("--no-browser", action="store_true",
                         help="只起服务，不自动打开浏览器")
    p_serve.add_argument("--status", action="store_true",
                         help="只看这个端口上有没有在跑（连着几台机器时省得开浏览器）")
    p_serve.set_defaults(func=cmd_serve)

    p_settings = sub.add_parser(
        "settings", help="看/改设置：默认输出目录、同名处理、并发、语言等")
    p_settings.add_argument("action", nargs="?", default="list",
                            choices=["list", "get", "set"],
                            help="list 列出（默认）/ get 读一项 / set 改一项")
    p_settings.add_argument("key", nargs="?", default=None, help="设置项名")
    p_settings.add_argument("value", nargs="?", default=None, help="要设置的值")
    p_settings.add_argument("--json", action="store_true", help="以 JSON 输出，便于脚本")
    p_settings.add_argument("--language", default=None, help="输出语言，如 zh-CN / en")
    p_settings.set_defaults(func=cmd_settings)

    p_presets = sub.add_parser(
        "presets", help="列出/新增/删除界面里存的预设（我的快捷），供 convert --preset 套用")
    p_presets.add_argument(
        "action", nargs="?", default="list", choices=["list", "set", "delete"],
        help="list 列出（默认）/ set 存一套 / delete 删一套")
    p_presets.add_argument("name", nargs="?", default=None,
                           help="预设名字（set / delete 必填）")
    p_presets.add_argument("--target", default=None, metavar="EXT",
                           help="这套预设的目标格式，如 webp / pdf / auto")
    p_presets.add_argument("-q", "--quality", type=int, default=None,
                           help="质量 1-100（默认沿用旧值或 85）")
    p_presets.add_argument("--profile", default=None, metavar="NAME",
                           help="编码档位 compat / compact / web / fastcopy")
    p_presets.add_argument("--font-subset", dest="font_subset", default=None,
                           metavar="RANGES", help="字体子集码位，如 U+4E00-9FFF")
    p_presets.add_argument(
        "--option", action="append", default=[], metavar="KEY=VALUE",
        help="高级参数，可重复；存进预设后随 --preset 一起生效")
    p_presets.add_argument("--pin", dest="pin", action="store_const", const=True,
                           default=None, help="固定到首页（最多 6 个）")
    p_presets.add_argument("--unpin", dest="pin", action="store_const", const=False,
                           help="取消固定")
    p_presets.add_argument("--language", default=None, help="输出语言，如 zh-CN / en")
    p_presets.add_argument("--json", action="store_true", help="以 JSON 输出预设列表")
    p_presets.set_defaults(func=cmd_presets)

    p_conv = sub.add_parser("convert", help="转换文件")
    p_conv.add_argument("files", nargs="+",
                        help="源文件或目录（可多个）；给目录时展开成里面的文件"
                             "（压缩目标除外，那时整目录打成一个包）")
    p_conv.add_argument("--recursive", dest="recursive", action="store_true",
                        default=True,
                        help="目录输入连子目录一起转（默认开）")
    p_conv.add_argument("--no-recursive", dest="recursive",
                        action="store_false",
                        help="目录输入只转第一层，不进子目录")
    p_conv.add_argument("--dry-run", action="store_true",
                        help="只打印这批会建哪些任务（目标、输出目录、跳过项），"
                             "一个任务都不建")
    p_conv.add_argument("target", nargs="?", default=None,
                        help="目标格式（位置参数，写在源文件之后），如 webp；"
                             "写 auto 则每个文件按自己的类型各挑一个默认目标；"
                             "用 --preset 时可以省略，取预设里存的目标")
    p_conv.add_argument("--preset", default=None, metavar="NAME",
                        help="套用界面「预设」页里存的那套参数（名字见 "
                             "`cli.py presets`）：目标、质量、编码档位、"
                             "字体子集、高级参数一次带上；命令行的显式参数仍然优先")
    p_conv.add_argument("--max-hops", type=int, default=None,
                        help="路由最多几跳（默认读配置，缺省 3）")
    p_conv.add_argument("--job-retries", type=int, default=None,
                        help="瞬时失败自动重试次数（默认读配置，缺省 1）")
    p_conv.add_argument("--no-verify", action="store_true",
                        help="本次不抽检产物结构（默认按设置页的「转完自动校验」开关）")
    p_conv.add_argument("--on-conflict", dest="on_conflict", default=None,
                        metavar="MODE",
                        help="本次同名处理，临时盖掉设置页那一项、且不写回配置："
                             "rename 自动改名（默认）/ overwrite 覆盖 / "
                             "skip 已有同名产物就跳过（配合 --recursive 可做增量转换）")
    p_conv.add_argument("--language", default=None,
                        help="产物命名与完成/失败提示语言，如 zh-CN / en / ar")
    p_conv.add_argument("--json", action="store_true",
                        help="以 JSON 输出结果（含用时与错误码），便于脚本消费")
    p_conv.add_argument("--report", default=None, metavar="PATH",
                        help="把这一批的汇总报告写成文件（.md / .csv / .json，"
                             "按扩展名选格式）；多文件转换时也会在终端打一行汇总")
    p_conv.add_argument(
        "--option", action="append", default=[], metavar="KEY=VALUE",
        help="透传引擎参数，可重复；如 --option xml_array_marker=true "
             "--option pdf_landscape=true（同名参数以本项为准）")
    p_conv.add_argument("-o", "--output", default=None,
                        help="输出目录；默认非系统盘的 OmniForm/output"
                             "（只有系统盘时用文档目录）")
    p_conv.add_argument("-n", "--name", default=None, metavar="NAME",
                        help="另存为指定文件名（不含扩展名；只对单个源文件有效）")
    p_conv.add_argument("-q", "--quality", type=int, default=None,
                        help="质量 1-100（默认 85，或 --preset 里存的值）")
    p_conv.add_argument(
        "--profile", default=None,
        choices=["compat", "compact", "web", "fastcopy"],
        help="音视频编码预设：compat 兼容 / compact 省空间 / web 网页 / fastcopy 换容器",
    )
    p_conv.add_argument(
        "--start", type=float, default=None,
        help="截取起点（秒），音视频目标有效",
    )
    p_conv.add_argument(
        "--end", type=float, default=None,
        help="截取终点（秒），省略则到片尾",
    )
    p_conv.add_argument(
        "--max-edge", type=int, default=None,
        help="图片目标：长边缩放到指定像素（等比、不放大），如 1920",
    )
    p_conv.add_argument(
        "--pages", default=None,
        help="pdf-range 目标：要提取的页码，如 1-3,5；pdf-delete：要删除的页码；pdf-reorder：新页序，如 3,1,2（从 1 开始）",
    )
    p_conv.add_argument(
        "--rotate", type=int, default=None,
        help="pdf-rotate 目标：顺时针旋转角度（90 / 180 / 270）",
    )
    p_conv.add_argument(
        "--crop", default=None,
        help="pdf-crop 目标：裁剪边距（毫米），如 10 或 10,5,10,5（上右下左）",
    )
    p_conv.add_argument(
        "--watermark", default=None,
        help="pdf-watermark 目标：水印文字，叠加在每页中央",
    )
    p_conv.add_argument(
        "--at", type=int, default=None,
        help="pdf-insert 目标：插入位置，0 表示最前，N 表示第 N 页之后，省略则追加到末尾",
    )
    p_conv.add_argument(
        "--frame-at", default=None,
        help="frame 目标：抽帧时间点，秒数或 HH:MM:SS，默认第 0 秒",
    )
    p_conv.add_argument(
        "--frame-count", type=int, default=None,
        help="frames / storyboard 目标：均匀抽取的帧数，默认 12",
    )
    p_conv.add_argument(
        "--frame-columns", type=int, default=None,
        help="storyboard 目标：每行缩略图数量，默认 4",
    )
    p_conv.add_argument(
        "--subtitle", default=None,
        help="视频目标：把 SRT / VTT / ASS / SSA 字幕烧录进画面（会重新编码）",
    )
    p_conv.add_argument(
        "--form", action="append", default=None,
        help="pdf-forms 目标：填写字段，可重复，如 --form 姓名=张三 --form 日期=2026-12-19",
    )
    p_conv.add_argument(
        "--form-spec", default=None,
        help="pdf-form-create 目标：表单规格 JSON 文件路径（也可直接传 JSON 文本）",
    )
    p_conv.add_argument(
        "--flatten", action="store_true",
        help="pdf-forms 目标：填写后压平表单，字段值变成普通页面内容",
    )
    p_conv.add_argument(
        "--meta", action="append", default=None,
        help="pdf-metadata 目标：写入元数据，可重复，如 --meta title=报告 "
             "--meta author=张三；可用键 title/author/subject/keywords/creator/producer",
    )
    p_conv.add_argument(
        "--stamp-image", default=None,
        help="pdf-stamp 目标：签名或印章图片（PNG/JPG/WebP/BMP）",
    )
    p_conv.add_argument(
        "--stamp-text", default=None,
        help="pdf-stamp 目标：盖章文字，如「已审阅」「财务专用章」",
    )
    p_conv.add_argument(
        "--stamp-at", default=None,
        help="pdf-stamp 目标：盖章位置「左,上」（毫米，从页面左上角），默认右下角",
    )
    p_conv.add_argument(
        "--stamp-width", type=float, default=None,
        help="pdf-stamp 目标：盖章宽度（毫米），默认 40",
    )
    p_conv.add_argument(
        "--stamp-opacity", type=float, default=None,
        help="pdf-stamp 目标：不透明度 1-100，默认 100",
    )
    p_conv.add_argument(
        "--pagenum-at", default=None,
        help="pdf-pagenum 目标：位置 bottom-center / bottom-left / bottom-right / "
             "top-center / top-left / top-right，默认 bottom-center",
    )
    p_conv.add_argument(
        "--pagenum-format", default=None,
        help="pdf-pagenum 目标：页码格式，支持 {n} 与 {total}，"
             "默认「{n} / {total}」",
    )
    p_conv.add_argument(
        "--pagenum-size", type=float, default=None,
        help="pdf-pagenum 目标：字号 pt，6-36，默认 10",
    )
    p_conv.add_argument(
        "--pagenum-start", type=int, default=None,
        help="pdf-pagenum 目标：起始页码，默认 1",
    )
    p_conv.add_argument(
        "--toc", default=None,
        help="pdf-toc 目标：书签清单 JSON 文件路径或 JSON 文本，"
             "如 [[1,\"第一章\",1],[2,\"1.1 背景\",3]]",
    )
    p_conv.add_argument(
        "--pdf-user-password", default=None,
        help="pdf-encrypt 目标：打开文件所需的用户密码",
    )
    p_conv.add_argument(
        "--pdf-owner-password", default=None,
        help="pdf-encrypt 目标：所有者密码（用于改权限）；留空则与用户密码相同",
    )
    p_conv.add_argument(
        "--pdf-permissions", default=None,
        help="pdf-encrypt 目标：允许的权限，逗号分隔 print/modify/copy/"
             "annotate/form/accessibility/assemble/print-hq；默认 all",
    )
    p_conv.add_argument(
        "--nup", type=int, default=None,
        help="pdf-nup 目标：每版页数 2 / 4 / 6 / 9，默认 2",
    )
    p_conv.add_argument(
        "--nup-paper", default=None,
        help="pdf-nup 目标：纸张 a4 / a3 / letter，默认 a4",
    )
    p_conv.add_argument(
        "--nup-gap", type=float, default=None,
        help="pdf-nup 目标：页间距毫米，0-30，默认 5",
    )
    p_conv.add_argument(
        "--nup-order", default=None,
        help="pdf-nup 目标：排布顺序 row（先行后列）/ col（先列后行），默认 row",
    )
    p_conv.add_argument(
        "--booklet-paper", default=None,
        help="pdf-booklet 目标：纸张 a4 / a3 / letter，默认 a4",
    )
    p_conv.add_argument(
        "--booklet-gap", type=float, default=None,
        help="pdf-booklet 目标：页间距毫米，0-30，默认 5",
    )
    p_conv.add_argument(
        "--split-level", type=int, default=None,
        help="pdf-split-toc 目标：按第几级书签拆分，1-6，默认 1",
    )
    p_conv.add_argument(
        "--flatten-scope", default=None,
        help="pdf-flatten 目标：压平范围 all / annots / forms，默认 all",
    )
    p_conv.add_argument(
        "--shrink-dpi", type=int, default=None,
        help="pdf-shrink 目标：目标图片 DPI，72-600，默认 150",
    )
    p_conv.add_argument(
        "--shrink-quality", type=int, default=None,
        help="pdf-shrink 目标：JPEG 质量 1-100，默认 75",
    )
    p_conv.add_argument(
        "--split-parts", type=int, default=None,
        help="pdf-split-parts 目标：分卷份数 2-100，默认 2（与 --split-every 互斥）",
    )
    p_conv.add_argument(
        "--split-every", type=int, default=None,
        help="pdf-split-parts 目标：每份页数 1-500，填了则忽略份数",
    )
    p_conv.add_argument(
        "--resize-paper", default=None,
        help="pdf-resize 目标：目标纸张 a3 / a4 / a5 / letter，默认 a4",
    )
    p_conv.add_argument(
        "--resize-mode", default=None,
        help="pdf-resize 目标：fit（等比居中）或 stretch（拉伸填满），默认 fit",
    )
    p_conv.add_argument(
        "--autocrop-margin", type=float, default=None,
        help="pdf-autocrop 目标：保留白边毫米数 0-30，默认 3",
    )
    p_conv.add_argument(
        "--autocrop-threshold", type=int, default=None,
        help="pdf-autocrop 目标：白度阈值 1-255，默认 245（越高裁得越狠）",
    )
    p_conv.add_argument(
        "--label-starts-at", type=int, default=None,
        help="pdf-page-labels 目标：从第几页开始编号（物理页号），默认 1",
    )
    p_conv.add_argument(
        "--label-start", type=int, default=None,
        help="pdf-page-labels 目标：起始页码数字，默认 1",
    )
    p_conv.add_argument(
        "--label-style", default=None,
        help="pdf-page-labels 目标：decimal / roman / roman-upper / letter / "
             "letter-upper，默认 decimal",
    )
    p_conv.add_argument(
        "--label-prefix", default=None,
        help="pdf-page-labels 目标：页码前缀，如 A-，最长 32 字符",
    )
    p_conv.add_argument(
        "--label-front", default=None,
        help="pdf-page-labels 目标：起始页之前的页面编号 roman（小写罗马）"
             "或 none，默认 roman",
    )
    p_conv.add_argument(
        "--image-per-page", action="store_true",
        help="pdf-images 目标：按页建子目录 p01/ p02/ 存放图片",
    )
    p_conv.add_argument(
        "--image-min-size", type=int, default=None,
        help="pdf-images 目标：最小边长像素 1-2000，默认 16",
    )
    p_conv.add_argument(
        "--toc-shift", type=int, default=None,
        help="pdf-outline-shift 目标：书签页码整体平移量，如 -2 或 3",
    )
    p_conv.add_argument(
        "--toc-shift-drop", action="store_true",
        help="pdf-outline-shift 目标：平移后越界的书签直接丢弃（默认钳到首末页）",
    )
    p_conv.add_argument(
        "--check-dpi", type=int, default=None,
        help="pdf-check 目标：图片有效 DPI 告警阈值 30-600，默认 96",
    )
    p_conv.add_argument(
        "--redact-text", default=None,
        help="pdf-redact 目标：要涂黑的关键词，多个用逗号或换行分隔",
    )
    p_conv.add_argument(
        "--redact-pages", default=None,
        help="pdf-redact 目标：只处理这些页，如 1-3,5；留空为全部页面",
    )
    p_conv.add_argument(
        "--redact-fill", default=None,
        help="pdf-redact 目标：涂黑底色 black / white / gray，默认 black",
    )
    p_conv.add_argument(
        "--blank-threshold", type=int, default=None,
        help="pdf-clean-blank 目标：白度阈值 1-255，默认 250（越高删得越多）",
    )
    p_conv.add_argument(
        "--outline-ratio", type=float, default=None,
        help="pdf-outline-generate 目标：标题字号 ≥ 正文 × 该倍率，"
             "1.05-3.0，默认 1.2",
    )
    p_conv.add_argument(
        "--outline-max-level", type=int, default=None,
        help="pdf-outline-generate 目标：书签最多几级，1-4，默认 3",
    )
    p_conv.add_argument(
        "--outline-overwrite", action="store_true",
        help="pdf-outline-generate 目标：已有书签时覆盖（默认拒绝，避免误删）",
    )
    p_conv.add_argument(
        "--tile-text", default=None,
        help="pdf-watermark-tile 目标：平铺水印文字，如「内部资料」",
    )
    p_conv.add_argument(
        "--tile-angle", type=float, default=None,
        help="pdf-watermark-tile 目标：倾斜角度 -90~90，默认 30",
    )
    p_conv.add_argument(
        "--tile-size", type=float, default=None,
        help="pdf-watermark-tile 目标：字号 pt，8-72，默认 28",
    )
    p_conv.add_argument(
        "--tile-gap", type=float, default=None,
        help="pdf-watermark-tile 目标：水印间距 pt，20-300，默认 90",
    )
    p_conv.add_argument(
        "--tile-opacity", type=float, default=None,
        help="pdf-watermark-tile 目标：不透明度 1-60（百分比），默认 12",
    )
    p_conv.add_argument(
        "--annots-format", default=None,
        help="pdf-annots-export 目标：导出格式 csv / json，默认 csv",
    )
    p_conv.add_argument(
        "--outline-number-sep", default=None,
        help="pdf-outline-number 目标：编号分隔符，1-3 个字符，默认 .",
    )
    p_conv.add_argument(
        "--outline-number-suffix", default=None,
        help="pdf-outline-number 目标：编号与标题之间的后缀，默认一个空格",
    )
    p_conv.add_argument(
        "--outline-number-force", action="store_true",
        help="pdf-outline-number 目标：已有编号的书签也重新编号（默认跳过）",
    )
    p_conv.add_argument(
        "--find-text", default=None,
        help="pdf-text-find 目标：要检索的关键词，多个用逗号分隔",
    )
    p_conv.add_argument(
        "--find-context", type=int, default=None,
        help="pdf-text-find 目标：命中处前后各保留多少字，0-100，默认 30",
    )
    p_conv.add_argument(
        "--find-format", default=None,
        help="pdf-text-find 目标：导出格式 csv / json，默认 csv",
    )
    p_conv.add_argument(
        "--outline-format", default=None,
        help="pdf-outline-export 目标：书签清单格式 csv / json，默认 csv",
    )
    p_conv.add_argument(
        "--raster-dpi", type=int, default=None,
        help="pdf-rasterize 目标：渲染精度 72-600，默认 150；"
             "纯图 PDF 靠图片交付，DPI 决定清晰度与体积",
    )
    p_conv.add_argument(
        "--raster-color", default=None,
        help="pdf-rasterize 目标：色彩模式 rgb / gray，默认 rgb",
    )
    p_conv.add_argument(
        "--long-dpi", type=int, default=None,
        help="pdf-longimage 目标：渲染精度 72-300，默认 120",
    )
    p_conv.add_argument(
        "--long-gap", type=int, default=None,
        help="pdf-longimage 目标：页与页之间的留白像素 0-40，默认 12",
    )
    p_conv.add_argument(
        "--long-max-height", type=int, default=None,
        help="pdf-longimage 目标：单张长图最大高度 2000-40000 像素，"
             "超出自动切片成多张，默认 20000",
    )
    p_conv.add_argument(
        "--margin-size", type=float, default=None,
        help="pdf-margin 目标：四周边距毫米 0-50，默认 10",
    )
    p_conv.add_argument(
        "--margin-gutter", type=float, default=None,
        help="pdf-margin 目标：左侧额外装订边毫米 0-50，默认 0",
    )
    p_conv.add_argument(
        "--tiff-dpi", type=int, default=None,
        help="pdf-to-tiff 目标：渲染精度 150-600，默认 300",
    )
    p_conv.add_argument(
        "--tiff-color", default=None,
        help="pdf-to-tiff 目标：色彩模式 rgb / gray / bw，默认 rgb",
    )
    p_conv.add_argument(
        "--tiff-compress", default=None,
        help="pdf-to-tiff 目标：压缩 lzw / group4 / none；"
             "bw 默认 group4，其余默认 lzw",
    )
    p_conv.add_argument(
        "--thumb-cols", type=int, default=None,
        help="pdf-thumbnails 目标：每行列数 1-8，默认 4",
    )
    p_conv.add_argument(
        "--thumb-width", type=int, default=None,
        help="pdf-thumbnails 目标：单页缩略图宽度 80-600 像素，默认 220",
    )
    p_conv.add_argument(
        "--thumb-gap", type=int, default=None,
        help="pdf-thumbnails 目标：缩略图间距 4-40 像素，默认 12",
    )
    p_conv.add_argument(
        "--marks-bleed", type=float, default=None,
        help="pdf-crop-marks 目标：出血毫米 0-20，默认 3",
    )
    p_conv.add_argument(
        "--marks-length", type=float, default=None,
        help="pdf-crop-marks 目标：标记长度毫米 0-20，默认 5",
    )
    p_conv.add_argument(
        "--marks-offset", type=float, default=None,
        help="pdf-crop-marks 目标：标记与成品线的距离毫米 0-20，默认 3",
    )
    p_conv.add_argument(
        "--signature-size", type=int, default=None,
        help="pdf-signature 目标：每个印张的页数 4-64 且为 4 的倍数，默认 16",
    )
    p_conv.add_argument(
        "--signature-pad", default=None,
        help="pdf-signature 目标：末帖补齐 none / blank，默认 none",
    )
    p_conv.add_argument(
        "--bleed-size", type=float, default=None,
        help="pdf-bleed-add 目标：四边出血毫米 0.1-20，默认 3",
    )
    p_conv.add_argument(
        "--fold-cols", type=int, default=None,
        help="pdf-fold-marks 目标：纵向折数 0-8，默认 2",
    )
    p_conv.add_argument(
        "--fold-rows", type=int, default=None,
        help="pdf-fold-marks 目标：横向折数 0-8，默认 1",
    )
    p_conv.add_argument(
        "--fold-length", type=float, default=None,
        help="pdf-fold-marks 目标：标记长度毫米 2-20，默认 5",
    )
    p_conv.add_argument(
        "--fold-style", default=None,
        help="pdf-fold-marks 目标：标记样式 ticks / lines，默认 ticks",
    )
    p_conv.add_argument(
        "--reg-offset", type=float, default=None,
        help="pdf-registration-marks 目标：成品线到标记的距离毫米 0.1-30，默认 5",
    )
    p_conv.add_argument(
        "--reg-length", type=float, default=None,
        help="pdf-registration-marks 目标：十字与圆标长度毫米 0.1-30，默认 6",
    )
    p_conv.add_argument(
        "--reg-bars", default=None,
        help="pdf-registration-marks 目标：色标条 cmyk / none，默认 cmyk",
    )
    p_conv.add_argument(
        "--pc-dpi", type=int, default=None,
        help="pdf-print-check 目标：图像有效精度下限 72-1200，默认 300",
    )
    p_conv.add_argument(
        "--pc-bleed", type=float, default=None,
        help="pdf-print-check 目标：最小出血要求毫米 0-20，默认 3",
    )
    p_conv.add_argument(
        "--printer", default=None,
        help="print 目标：打印机名称，默认用系统默认打印机；`printers` 子命令可列",
    )
    p_conv.add_argument(
        "--copies", type=int, default=None,
        help="print 目标：份数 1-99，默认 1",
    )
    p_conv.add_argument(
        "--duplex", default=None,
        help="print 目标：双面 default / simplex / long（长边翻转）/ short（短边翻转）",
    )
    p_conv.add_argument(
        "--print-dpi", type=int, default=None,
        help="print 目标：送打印机的渲染精度 72-600，默认 200（300 更细但更慢更占队列）",
    )
    p_conv.add_argument(
        "--print-to-file", default=None,
        help="print 目标：把输出写进这个文件（配 Microsoft Print to PDF 这类虚拟打印机）",
    )
    p_conv.add_argument(
        "--tile-paper", default=None,
        help="pdf-tile-poster / pdf-tile-guide 目标：每块纸张 a3 / a4 / a5 / letter，默认 a4",
    )
    p_conv.add_argument(
        "--tile-overlap", type=float, default=None,
        help="pdf-tile-poster 目标：相邻块重叠毫米 0-20，默认 5",
    )
    p_conv.add_argument(
        "--tile-marks", default=None,
        help="pdf-tile-poster 目标：对位标记 cross（默认）/ number / none",
    )
    p_conv.add_argument(
        "--guide-paper", default=None,
        help="pdf-tile-guide 目标：每块纸张 a3 / a4 / a5 / letter，默认 a4",
    )
    p_conv.add_argument(
        "--guide-overlap", type=float, default=None,
        help="pdf-tile-guide 目标：相邻块重叠毫米 0-20，默认 5",
    )
    p_conv.add_argument(
        "--guide-width", type=int, default=None,
        help="pdf-tile-guide 目标：每块宽度像素 80-600，默认 220",
    )
    p_conv.add_argument(
        "--mirror-size", type=float, default=None,
        help="pdf-bleed-mirror 目标：镜像出血毫米 0.1-20，默认 3",
    )
    p_conv.add_argument(
        "--mirror-dpi", type=int, default=None,
        help="pdf-bleed-mirror 目标：边缘条带精度 150-600，默认 300",
    )
    p_conv.add_argument(
        "--target-kb", type=int, default=None,
        help="目标体积（KB）：图片 6-204800（jpg / webp / png / avif / heic / jxl），PDF 瘦身 10-512000",
    )
    p_conv.add_argument(
        "--ocr-dpi", type=int, default=None,
        help="OCR 渲染 DPI（100-400，默认 200；扫描件模糊可调 300）",
    )
    p_conv.add_argument(
        "--ocr-lang", default=None,
        help="OCR 语言：auto / ch / en（RapidOCR 内置中英，Tesseract 走 chi_sim/eng）",
    )
    p_conv.add_argument(
        "--ocr-min-chars", type=int, default=None,
        help="已有文字达到该字符数就跳过该页（0-10000，默认 30；0 表示全部重做）",
    )
    p_conv.add_argument(
        "--ocr-pages", default=None,
        help="只识别指定页，例如 1-5,8（留空为全部页）",
    )
    p_conv.add_argument(
        "--grid-cols", type=int, default=None,
        help="宫格拼图每行几张（1-10，默认 3）",
    )
    p_conv.add_argument(
        "--grid-cell", type=int, default=None,
        help="宫格拼图单格边长（64-4096 像素，默认 512）",
    )
    p_conv.add_argument(
        "--grid-gap", type=int, default=None,
        help="宫格拼图格间距（0-200 像素，默认 8）",
    )
    p_conv.add_argument(
        "--grid-bg", default=None,
        help="宫格拼图底色：white / black / transparent",
    )
    p_conv.add_argument(
        "--grid-fit", default=None,
        help="宫格填充：contain 完整显示（默认）/ cover 居中裁切",
    )
    p_conv.add_argument(
        "--grid-label", action="store_true",
        help="宫格每格下方标注文件名",
    )
    p_conv.add_argument(
        "--bind-side", default=None,
        help="pdf-binding-marks 目标：装订边 left / right / top，默认 left",
    )
    p_conv.add_argument(
        "--bind-margin", type=float, default=None,
        help="pdf-binding-marks 目标：订口线距纸边毫米 2-50，默认 10",
    )
    p_conv.add_argument(
        "--bind-holes", type=int, default=None,
        help="pdf-binding-marks 目标：钻孔数量 0-10，0 表示只画订口线",
    )
    p_conv.add_argument(
        "--bind-hole-gap", type=float, default=None,
        help="pdf-binding-marks 目标：孔距毫米 10-200，默认 60",
    )
    p_conv.add_argument(
        "--bind-hole-size", type=float, default=None,
        help="pdf-binding-marks 目标：孔径毫米 2-12，默认 6",
    )
    p_conv.add_argument(
        "--bind-line", default=None,
        help="pdf-binding-marks 目标：是否画订口线 on / off，默认 on",
    )
    p_conv.add_argument(
        "--gutter-side", default=None,
        help="pdf-gutter-add 目标：加订口的方向 left / right / top / bottom",
    )
    p_conv.add_argument(
        "--gutter-size", type=float, default=None,
        help="pdf-gutter-add 目标：订口宽度毫米 0.1-50，默认 3",
    )
    p_conv.add_argument(
        "--spine-pages", type=int, default=None,
        help="pdf-spine 目标：总页数（留空取源文件页数）",
    )
    p_conv.add_argument(
        "--spine-paper", type=float, default=None,
        help="pdf-spine 目标：纸张克重 g/m²，50-250，默认 80",
    )
    p_conv.add_argument(
        "--spine-thickness", type=float, default=None,
        help="pdf-spine 目标：直接指定书脊厚度毫米 1-60，给了就不按克重推算",
    )
    p_conv.add_argument(
        "--spine-text", default=None,
        help="pdf-spine 目标：书脊文字（书名 / 作者），最多 80 字",
    )
    p_conv.add_argument(
        "--spine-bleed", type=float, default=None,
        help="pdf-spine 目标：书脊出血毫米 0-10，默认 3",
    )
    p_conv.add_argument(
        "--spine-marks", default=None,
        help="pdf-spine 目标：裁切标记 on / off，默认 on",
    )
    p_conv.add_argument(
        "--color-format", default=None,
        help="pdf-color-report 目标：csv / json，默认 csv",
    )
    p_conv.add_argument(
        "--font-format", default=None,
        help="pdf-font-report 目标：字体清单格式 csv / json，默认 csv",
    )
    p_conv.add_argument(
        "--attach-files", default=None,
        help="pdf-attach-add 目标：要嵌入的文件，多个用逗号分隔；"
             "改显示名写「名称=路径」",
    )
    p_conv.add_argument(
        "--attach-desc", default=None,
        help="pdf-attach-add 目标：附件描述（对本次全部附件生效）",
    )
    p_conv.add_argument(
        "--bates-prefix", default=None,
        help="pdf-bates-number 目标：编号前缀，如 ABC-（≤20 字）",
    )
    p_conv.add_argument(
        "--bates-start", type=int, default=None,
        help="pdf-bates-number 目标：起始编号，默认 1",
    )
    p_conv.add_argument(
        "--bates-digits", type=int, default=None,
        help="pdf-bates-number 目标：编号位数 3-9，默认 6（000123）",
    )
    p_conv.add_argument(
        "--bates-suffix", default=None,
        help="pdf-bates-number 目标：编号后缀（≤20 字）",
    )
    p_conv.add_argument(
        "--bates-at", default=None,
        help="pdf-bates-number 目标：位置 bottom-right（默认）/ bottom-center"
             " / bottom-left / top-*",
    )
    p_conv.add_argument(
        "--bates-size", type=float, default=None,
        help="pdf-bates-number 目标：字号 6-36，默认 10",
    )
    p_conv.add_argument(
        "--compare-threshold", type=float, default=None,
        help="pdf-compare 目标：判定页面有改动的像素差异阈值（百分比），"
             "0.01-20，默认 0.5",
    )
    p_conv.add_argument(
        "--normalize", action="store_true",
        help="音频目标：两遍响度标准化到 -16 LUFS（播客/短视频通用）",
    )
    p_conv.add_argument(
        "--fade", type=float, default=None,
        help="音频目标：首尾各淡入淡出指定秒数，如 1.5",
    )
    p_conv.add_argument(
        "--gain", type=float, default=None,
        help="音频目标：整体音量增益，单位 dB，如 3 或 -6",
    )
    p_conv.add_argument(
        "--media-size", default=None,
        help="视频目标：分辨率，如 1280x720 或 720p（留空保持原尺寸）",
    )
    p_conv.add_argument(
        "--media-fps", type=int, default=None,
        help="视频目标：帧率 1-120，如 25 / 30 / 60",
    )
    p_conv.add_argument(
        "--media-bitrate", type=int, default=None,
        help="视频目标：视频码率 kbps，100-100000，如 2500",
    )
    p_conv.add_argument(
        "--media-abitrate", type=int, default=None,
        help="音视频目标：音频码率 kbps，16-512，如 128",
    )
    p_conv.add_argument(
        "--media-arate", type=int, default=None,
        help="音视频目标：采样率 Hz，8000-192000，如 44100",
    )
    p_conv.add_argument(
        "--media-channels", type=int, choices=(1, 2), default=None,
        help="音视频目标：声道，1 单声道 / 2 立体声",
    )
    p_conv.add_argument(
        "--media-volume", type=float, default=None,
        help="音视频目标：音量，dB，-30-30；与 --gain 的区别是不做峰值限制",
    )
    p_conv.add_argument(
        "--media-no-audio", action="store_true",
        help="视频目标：去掉音轨（与 --media-volume / --media-abitrate 互斥）",
    )
    p_conv.add_argument(
        "--limit", type=float, default=None,
        help="音频目标：峰值限制上限，单位 dB，如 -1（防止削波）",
    )
    p_conv.add_argument(
        "--sheet", default=None,
        help="xlsx / xls / ods / sqlite 源文件要读取的工作表或数据表名"
             "（表格默认活动表，SQLite 默认第一张表）",
    )
    p_conv.add_argument(
        "--password", default=None,
        help="密码：解压加密包，或创建加密 ZIP/7Z（ZIP 为 AES-256）",
    )
    p_conv.add_argument(
        "--volume-size", type=int, default=None,
        help="zip-split / 7z-split 目标：每卷大小（MB），默认 100",
    )
    p_conv.set_defaults(func=cmd_convert, convert_parser=p_conv)

    p_watch = sub.add_parser(
        "watch", help="监听文件夹，新增文件按规则自动转换",
        description="轮询监听目录；文件写完（连续两次指纹一致）后自动转换。",
    )
    p_watch.add_argument("dirs", nargs="*", help="要监听的目录（可多个）")
    p_watch.add_argument("--config", default=None,
                         help="监听配置 JSON（含 watch 数组，可替代命令行规则）")
    p_watch.add_argument("--rule", action="append", default=None,
                         help="扩展名规则，如 png=jpg；可重复")
    p_watch.add_argument("--target", default=None,
                         help="未命中规则时的默认目标格式；写 auto 则每个文件"
                              "按自己的类型各挑默认目标")
    p_watch.add_argument("--preset", default=None, metavar="NAME",
                         help="转换参数：界面存过的预设名，或内置档 "
                              "builtin:small / balanced / high / lossless / web"
                              "（内置档不读配置，删预设不会带走）")
    p_watch.add_argument("--output", default=None,
                         help="输出根目录；默认输出到源文件所在目录")
    p_watch.add_argument("--no-recursive", action="store_true",
                         help="不递归子目录")
    p_watch.add_argument("--flatten", action="store_true",
                         help="输出不保留源目录层级，全部落到输出根目录")
    p_watch.add_argument("--include-existing", action="store_true",
                         help="启动时把已存在文件也处理一遍（默认只处理新增/改动）")
    p_watch.add_argument("--once", action="store_true",
                         help="扫描一轮后退出，适合计划任务")
    p_watch.add_argument("--dry-run", action="store_true",
                         help="只打印计划，不实际转换")
    p_watch.add_argument("--interval", type=float, default=None,
                         help="轮询间隔秒数，默认 2")
    p_watch.add_argument("--settle", type=float, default=None,
                         help="文件稳定等待秒数，默认 2")
    p_watch.add_argument("--state", default=None,
                         help="监听状态文件，默认 data/watch-state.json")
    p_watch.add_argument("--max-hops", type=int, default=None,
                         help="路由最多几跳（默认读配置，缺省 3）")
    p_watch.add_argument("--job-retries", type=int, default=None,
                         help="单个任务瞬时失败自动重试次数（默认读配置，缺省 1）")
    p_watch.add_argument("--no-verify", action="store_true",
                         help="本次不抽检产物结构（默认按设置页的「转完自动校验」开关）")
    p_watch.add_argument("--on-conflict", dest="on_conflict", default=None,
                         metavar="MODE",
                         help="本次同名处理：rename 自动改名（默认）/ overwrite 覆盖 / "
                              "skip 已有同名产物就跳过（监听目录增量转换的常用组合）")
    p_watch.add_argument("--language", default=None,
                         help="产物命名与完成/失败提示语言，如 zh-CN / en / ar")
    p_watch.add_argument("--retries", type=int, default=3,
                         help="单个文件失败后的最大重试次数，默认 3")
    p_watch.add_argument("--retry-delay", type=float, default=5.0,
                         help="首次重试等待秒数，默认 5（之后指数退避）")
    p_watch.add_argument("--retry-max-delay", type=float, default=300.0,
                         help="重试最大等待秒数，默认 300")
    p_watch.set_defaults(func=cmd_watch)

    p_locales = sub.add_parser("locales", help="语言包：检查、打包、校验、安装")
    locales_sub = p_locales.add_subparsers(dest="locales_command",
                                           required=True)
    p_loc_check = locales_sub.add_parser("check", help="检查现有语言包")
    p_loc_check.add_argument("--strict", action="store_true",
                             help="缺词也按失败处理")
    p_loc_check.set_defaults(func=cmd_locales_check)
    p_loc_pseudo = locales_sub.add_parser("pseudo", help="生成伪语言包用于布局回归")
    p_loc_pseudo.add_argument("--source", default="en", help="源语言代码，默认 en")
    p_loc_pseudo.add_argument("--code", default="qps", help="伪语言代码，默认 qps")
    p_loc_pseudo.add_argument("--out", default="",
                              help="外部语言包目录，默认 data/locales")
    p_loc_pseudo.set_defaults(func=cmd_locales_pseudo)

    p_loc_release = locales_sub.add_parser(
        "release", help="打包并签名语言包，生成目录与可信公钥")
    p_loc_release.add_argument("--out", required=True, help="发布输出目录")
    p_loc_release.add_argument("--code", action="append", default=[],
                               help="外部语言代码，可重复；默认全部外部语言")
    p_loc_release.add_argument("--version", default="1.0.0")
    p_loc_release.add_argument("--key", required=True,
                               help="base64 Ed25519 私钥文件")
    p_loc_release.add_argument("--key-id", required=True)
    p_loc_release.add_argument("--base-url", default="")
    p_loc_release.add_argument("--root", default="",
                               help="外部语言包目录，默认 data/locales")
    p_loc_release.add_argument("--author", default="")
    p_loc_release.add_argument("--name", default="OmniForm 官方语言包目录")
    p_loc_release.add_argument("--no-require-signature",
                               action="store_true")
    p_loc_release.set_defaults(func=cmd_locales_release)

    p_loc_pack = locales_sub.add_parser("pack", help="打包语言包 zip")
    p_loc_pack.add_argument("--code", required=True, help="语言代码")
    p_loc_pack.add_argument("--out", required=True, help="输出 zip 路径")
    p_loc_pack.add_argument("--version", default="1.0.0")
    p_loc_pack.add_argument("--author", default="")
    p_loc_pack.set_defaults(func=cmd_locales_pack)
    p_loc_verify = locales_sub.add_parser("verify", help="校验语言包 zip")
    p_loc_verify.add_argument("--zip", required=True)
    p_loc_verify.add_argument("--signature", default="",
                              help="可选：分离签名 JSON")
    p_loc_verify.add_argument("--keys", default="",
                              help="可选：可信公钥 JSON")
    p_loc_verify.set_defaults(func=cmd_locales_verify)
    p_loc_install = locales_sub.add_parser("install", help="安装语言包 zip")
    p_loc_install.add_argument("--zip", required=True)
    p_loc_install.add_argument("--root", default="",
                               help="外部语言包目录，默认 data/locales")
    p_loc_install.add_argument("--force", action="store_true")
    p_loc_install.set_defaults(func=cmd_locales_install)
    p_loc_uninstall = locales_sub.add_parser("uninstall", help="卸载外部语言包")
    p_loc_uninstall.add_argument("--code", required=True)
    p_loc_uninstall.add_argument("--root", default="",
                                 help="外部语言包目录，默认 data/locales")
    p_loc_uninstall.set_defaults(func=cmd_locales_uninstall)
    p_loc_keygen = locales_sub.add_parser("keygen", help="生成 Ed25519 签名密钥")
    p_loc_keygen.add_argument("--id", required=True, help="密钥标识")
    p_loc_keygen.add_argument("--private", required=True, help="私钥输出路径")
    p_loc_keygen.add_argument("--public", required=True, help="公钥 JSON 输出路径")
    p_loc_keygen.set_defaults(func=cmd_locales_keygen)
    p_loc_sign = locales_sub.add_parser("sign", help="给语言包生成分离签名")
    p_loc_sign.add_argument("--zip", required=True)
    p_loc_sign.add_argument("--key", required=True, help="base64 私钥文件")
    p_loc_sign.add_argument("--key-id", required=True)
    p_loc_sign.add_argument("--out", default="")
    p_loc_sign.set_defaults(func=cmd_locales_sign)
    p_loc_catalog = locales_sub.add_parser("catalog", help="生成语言包目录 JSON")
    p_loc_catalog.add_argument("--pack", action="append", required=True,
                               metavar="CODE=PATH")
    p_loc_catalog.add_argument("--url", action="append", default=[],
                               metavar="CODE=URL")
    p_loc_catalog.add_argument("--signature", action="append", default=[],
                               metavar="CODE=PATH")
    p_loc_catalog.add_argument("--name", default="OmniForm 语言包目录")
    p_loc_catalog.add_argument("--updated", default=time.strftime("%Y-%m-%d"))
    p_loc_catalog.add_argument("--require-signature", action="store_true")
    p_loc_catalog.add_argument("--out", required=True)
    p_loc_catalog.set_defaults(func=cmd_locales_catalog)
    p_loc_remote = locales_sub.add_parser("remote-install",
                                          help="从在线目录安装语言包")
    p_loc_remote.add_argument("--catalog", required=True,
                              help="目录 URL 或本地 JSON")
    p_loc_remote.add_argument("--code", required=True)
    p_loc_remote.add_argument("--root", default="",
                              help="外部语言包目录，默认 data/locales")
    p_loc_remote.add_argument("--keys", default="", help="额外可信公钥 JSON")
    p_loc_remote.add_argument("--require-signature", action="store_true")
    p_loc_remote.add_argument("--force", action="store_true")
    p_loc_remote.set_defaults(func=cmd_locales_remote_install)
    p_loc_update = locales_sub.add_parser("update",
                                          help="批量更新已安装外部语言包")
    p_loc_update.add_argument("--catalog", required=True,
                              help="目录 URL 或本地 JSON")
    p_loc_update.add_argument("--root", default="",
                              help="外部语言包目录，默认 data/locales")
    p_loc_update.add_argument("--keys", default="", help="额外可信公钥 JSON")
    p_loc_update.add_argument("--require-signature", action="store_true")
    p_loc_update.add_argument("--dry-run", action="store_true")
    p_loc_update.set_defaults(func=cmd_locales_update)

    p_update = sub.add_parser("update", help="检查更新与下载安装包")
    update_sub = p_update.add_subparsers(dest="update_command", required=True)
    p_up_check = update_sub.add_parser(
        "check", help="查看是否有新版本，并列出同平台的其它安装包")
    p_up_check.add_argument("--manifest", default="",
                            help="清单地址；默认读 data/config.json 或环境变量")
    p_up_check.add_argument("--current", default="",
                            help="当作当前版本比较（默认本程序版本）")
    p_up_check.add_argument("--platform", default="",
                            help="按指定平台查询，如 linux-x64；默认按本机判断")
    p_up_check.add_argument("--json", action="store_true",
                            help="以 JSON 输出，便于脚本消费")
    p_up_check.set_defaults(func=cmd_update_check)

    p_up_dl = update_sub.add_parser(
        "download", help="下载安装包（默认下主下载，可 --asset 指定其它包）")
    p_up_dl.add_argument("--manifest", default="",
                         help="清单地址；默认读 data/config.json 或环境变量")
    p_up_dl.add_argument("--current", default="",
                         help="当作当前版本比较（默认本程序版本）")
    p_up_dl.add_argument("--platform", default="",
                         help="按指定平台查询，如 linux-x64；默认按本机判断")
    p_up_dl.add_argument("--asset", default="",
                         help="要下载的包名，如 OmniForm-1.42.0-linux-amd64.deb")
    p_up_dl.add_argument("--all", action="store_true",
                         help="下载该平台全部安装包")
    p_up_dl.add_argument("--to", default="",
                         help="保存目录；默认 data/updates")
    p_up_dl.add_argument("--timeout", type=float, default=60.0,
                         help="单次网络超时秒数，默认 60")
    p_up_dl.add_argument("--json", action="store_true",
                         help="以 JSON 输出，便于脚本消费")
    p_up_dl.add_argument("--install", action="store_true",
                         help="下载完成后直接校验并静默安装（Windows / macOS / Linux AppImage）")
    p_up_dl.set_defaults(func=cmd_update_download)

    p_up_install = update_sub.add_parser(
        "install", help="校验并静默安装已下载的安装包（Windows / macOS / Linux AppImage）")
    p_up_install.add_argument("--manifest", default="",
                              help="清单地址；默认读 data/config.json 或环境变量")
    p_up_install.add_argument("--current", default="",
                              help="当作当前版本比较（默认本程序版本）")
    p_up_install.add_argument("--platform", default="",
                              help="按指定平台查询，如 linux-x64；默认按本机判断")
    p_up_install.add_argument("--file", default="",
                              help="安装包路径；默认 data/updates 下的主下载")
    p_up_install.add_argument("--sha256", default="",
                              help="显式期望哈希（清单里没有同名包时必填）")
    p_up_install.add_argument("--app", default="",
                              help="安装后要重启的主程序；默认同目录 OmniForm.exe")
    p_up_install.add_argument("--dry-run", action="store_true",
                              help="只打印将要执行的动作，不启动安装助手")
    p_up_install.set_defaults(func=cmd_update_install)

    args = parser.parse_args()
    if hasattr(args, "func"):
        args.func(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
