"""语言包维护工具：检查覆盖率、导出/导入 CSV 翻译表。

用法：
    python scripts/locales_tool.py check
    python scripts/locales_tool.py check --strict
    python scripts/locales_tool.py export --code en --out en.csv
    python scripts/locales_tool.py import --code en --input en.csv --dry-run

导入默认只做校验，不写文件；确认后用 --write。CSV 列为
bundle,key,source,target，bundle 取 ui 或 messages，target 留空表示不修改。
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.locale_packs import (  # noqa: E402
    build_pack,
    install_pack,
    verify_pack,
)
from infrastructure.locale_release import (  # noqa: E402
    load_private_key,
    release_locales,
)
from infrastructure.locales import LocaleService  # noqa: E402
from infrastructure.pseudo_locale import write_pseudo_locale  # noqa: E402
from paths import EXTERNAL_LOCALES_DIR, LOCALES_DIR  # noqa: E402


def _bundle_map(service: LocaleService, code: str) -> dict[str, dict[str, str]]:
    return {"ui": service.ui(code), "messages": service.messages(code)}


def _write_json(path: Path, data: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def command_check(args: argparse.Namespace) -> int:
    service = LocaleService()
    failed = 0
    for info in service.languages:
        audit = service.audit(info.code)
        coverage = audit["coverage"]
        print(f"{info.code}: 总计 {coverage['overall']:.1%}，"
              f"UI {audit['ui']['present']}/{audit['ui']['total']}，"
              f"消息 {audit['messages']['present']}/{audit['messages']['total']}")
        for name in ("ui", "messages"):
            item = audit[name]
            if item["missing"]:
                print(f"  缺少 {name}: {', '.join(item['missing'])}")
                if args.strict:
                    failed += 1
            if item["extra"]:
                print(f"  多出 {name}: {', '.join(item['extra'])}")
            for mismatch in item["placeholder_mismatches"]:
                print(f"  占位符不一致 {name}.{mismatch['key']}: "
                      f"{mismatch['source']} != {mismatch['target']}")
                failed += 1
    return 1 if failed else 0


def command_export(args: argparse.Namespace) -> int:
    service = LocaleService()
    code = service.normalize(args.code)
    if code is None:
        print(f"未注册语言：{args.code}", file=sys.stderr)
        return 2
    base = _bundle_map(service, service.default)
    target = _bundle_map(service, code)
    rows = []
    for name in ("ui", "messages"):
        for key in sorted(base[name]):
            rows.append({
                "bundle": name,
                "key": key,
                "source": base[name][key],
                "target": target[name].get(key, ""),
            })
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["bundle", "key", "source", "target"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"已导出 {len(rows)} 条到 {out}")
    return 0


def command_import(args: argparse.Namespace) -> int:
    service = LocaleService()
    code = service.normalize(args.code)
    if code is None:
        print(f"未注册语言：{args.code}", file=sys.stderr)
        return 2
    base = _bundle_map(service, service.default)
    target = _bundle_map(service, code)
    updates: dict[str, dict[str, str]] = {"ui": {}, "messages": {}}
    errors: list[str] = []

    with Path(args.input).open("r", encoding="utf-8-sig", newline="") as handle:
        for line, row in enumerate(csv.DictReader(handle), start=2):
            bundle = (row.get("bundle") or "").strip()
            key = (row.get("key") or "").strip()
            value = (row.get("target") or "").strip()
            if bundle not in updates:
                errors.append(f"第 {line} 行 bundle 必须是 ui 或 messages")
                continue
            if not key or key not in base[bundle]:
                errors.append(f"第 {line} 行未知 key：{key or '(空)'}")
                continue
            if not value:
                continue
            expected = sorted(
                re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", base[bundle][key]))
            actual = sorted(
                re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", value))
            if expected != actual:
                errors.append(f"第 {line} 行 {bundle}.{key} 占位符不一致："
                              f"{expected} != {actual}")
                continue
            updates[bundle][key] = value

    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 2

    merged = {
        name: {**target[name], **updates[name]}
        for name in ("ui", "messages")
    }
    print(f"{code}: 待写入 UI {len(updates['ui'])} 条、"
          f"消息 {len(updates['messages'])} 条")
    if not args.write:
        print("仅校验，未写入；确认后加 --write")
        return 0

    for name, data in merged.items():
        path = service.external_root / code / f"{name}.json"
        _write_json(path, data)
        print(f"已写入 {path}")
    return 0


def command_pack(args: argparse.Namespace) -> int:
    service = LocaleService()
    code = service.normalize(args.code)
    info = service.get(code) if code else None
    if code is None or info is None:
        print(f"未注册语言：{args.code}", file=sys.stderr)
        return 2
    data = build_pack(
        code,
        service.ui(code),
        service.messages(code),
        info.as_dict(),
        version=args.version,
        author=args.author,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    print(f"已打包 {code} 到 {out}（{len(data)} 字节）")
    return 0


def command_verify(args: argparse.Namespace) -> int:
    try:
        pack = verify_pack(Path(args.zip).read_bytes())
    except (OSError, ValueError) as exc:
        print(f"校验失败：{exc}", file=sys.stderr)
        return 2
    manifest = pack["manifest"]
    print(f"{manifest['code']} {manifest.get('version', '')}："
          f"UI {len(pack['ui'])} 条，消息 {len(pack['messages'])} 条，校验通过")
    return 0


def command_pseudo(args: argparse.Namespace) -> int:
    service = LocaleService()
    try:
        result = write_pseudo_locale(
            Path(args.out), service, source=args.source, code=args.code)
    except (OSError, ValueError) as exc:
        print(f"生成伪语言失败：{exc}", file=sys.stderr)
        return 2
    print(f"已生成伪语言 {result['code']} 到 {result['path']}；"
          f"UI {result['ui']} 条、消息 {result['messages']} 条。"
          "重启应用后可在语言菜单选择，用于检查截断与溢出。")
    return 0


def command_release(args: argparse.Namespace) -> int:
    external_root = (Path(args.root) if args.root else EXTERNAL_LOCALES_DIR)
    service = LocaleService(external_root=external_root)
    codes = list(args.code or [])
    if not codes:
        codes = [
            info.code for info in service.languages
            if not (LOCALES_DIR / info.code).is_dir()
        ]
    if not codes:
        print("没有可发布的外部语言；先用 pseudo/import 安装一个，"
              "或用 --code 指定", file=sys.stderr)
        return 2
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
        print(f"发布失败：{exc}", file=sys.stderr)
        return 2
    for entry in result["entries"]:
        print(f"{entry['code']} {entry['version']} "
              f"{entry['size']} 字节 {entry['sha256'][:12]}…")
    print(f"目录：{result['catalog']}")
    print(f"可信公钥：{result['trusted_keys']}（keyId={result['key_id']}）")
    if not args.base_url:
        print("提示：未给 --base-url，目录里是相对文件名；"
              "本地安装需用回环 HTTP 服务或填真实 HTTPS 地址。")
    return 0


def command_install(args: argparse.Namespace) -> int:
    root = Path(args.root) if args.root else EXTERNAL_LOCALES_DIR
    try:
        result = install_pack(
            Path(args.zip).read_bytes(), root, force=args.force)
    except (OSError, ValueError) as exc:
        print(f"安装失败：{exc}", file=sys.stderr)
        return 2
    print(f"已安装 {result['code']} 到 {result['path']}；"
          "重启应用后可在语言菜单选择")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="万象 OmniForm 语言包工具")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="检查语言包覆盖率与占位符")
    check.add_argument("--strict", action="store_true",
                       help="缺词也按失败处理")
    check.set_defaults(func=command_check)

    export = sub.add_parser("export", help="导出 CSV 翻译表")
    export.add_argument("--code", required=True, help="目标语言代码")
    export.add_argument("--out", required=True, help="输出 CSV 路径")
    export.set_defaults(func=command_export)

    imp = sub.add_parser("import", help="导入 CSV 翻译表")
    imp.add_argument("--code", required=True, help="目标语言代码")
    imp.add_argument("--input", required=True, help="输入 CSV 路径")
    imp.add_argument("--write", action="store_true",
                     help="写入 data/locales/<code>/，不加时只校验")
    imp.set_defaults(func=command_import)

    pack = sub.add_parser("pack", help="打包 .omniform-locale.zip")
    pack.add_argument("--code", required=True, help="要打包的语言代码")
    pack.add_argument("--out", required=True, help="输出 zip 路径")
    pack.add_argument("--version", default="1.0.0", help="语言包版本")
    pack.add_argument("--author", default="", help="作者/维护者")
    pack.set_defaults(func=command_pack)

    verify = sub.add_parser("verify", help="校验语言包结构与占位符")
    verify.add_argument("--zip", required=True, help="语言包 zip 路径")
    verify.set_defaults(func=command_verify)

    pseudo = sub.add_parser("pseudo", help="生成伪语言包用于布局回归")
    pseudo.add_argument("--source", default="en", help="源语言代码，默认 en")
    pseudo.add_argument("--code", default="qps", help="伪语言代码，默认 qps")
    pseudo.add_argument("--out", default=str(EXTERNAL_LOCALES_DIR),
                        help="外部语言根目录，默认 data/locales")
    pseudo.set_defaults(func=command_pseudo)

    release = sub.add_parser("release", help="打包并签名语言包，生成 catalog")
    release.add_argument("--out", required=True, help="发布输出目录")
    release.add_argument("--code", action="append", default=[],
                         help="要发布的外部语言代码，可重复；默认全部外部语言")
    release.add_argument("--version", default="1.0.0", help="语言包 SemVer")
    release.add_argument("--key", required=True, help="base64 Ed25519 私钥文件")
    release.add_argument("--key-id", required=True, help="签名 keyId")
    release.add_argument("--base-url", default="",
                         help="下载根地址，如 https://example.com/locales/")
    release.add_argument("--root", default="",
                         help="外部语言包目录，默认 data/locales")
    release.add_argument("--author", default="", help="维护者")
    release.add_argument("--name", default="OmniForm 官方语言包目录")
    release.add_argument("--no-require-signature", action="store_true",
                         help="目录标记为不强制签名（仍会签名）")
    release.set_defaults(func=command_release)

    install = sub.add_parser("install", help="安装语言包到外部语言目录")
    install.add_argument("--zip", required=True, help="语言包 zip 路径")
    install.add_argument("--root", default="",
                         help="外部语言包根目录，默认 data/locales")
    install.add_argument("--force", action="store_true",
                         help="覆盖同 code 的已安装包")
    install.set_defaults(func=command_install)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
