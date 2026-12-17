"""生成更新清单：把安装器、版本、下载前缀写成 dist/update.json。

用法：
    python scripts/make_update_manifest.py --base-url https://example.com/omniform/
    python scripts/make_update_manifest.py --installer dist/OmniForm-Setup-1.0.0.exe \
        --base-url https://example.com/omniform/ --notes "修复若干问题"

只生成清单，不上传、不执行安装器。base_url 必须是安装包最终可访问的目录。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.updater import UpdateError, make_manifest  # noqa: E402
from version import __version__  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 OmniForm 更新清单")
    parser.add_argument("--installer", type=Path,
                        default=ROOT / "dist" / f"OmniForm-Setup-{__version__}.exe")
    parser.add_argument("--base-url", required=True,
                        help="安装包所在目录的公开地址，例如 https://example.com/omniform/")
    parser.add_argument("--version", default=__version__)
    parser.add_argument("--notes", default="")
    parser.add_argument("--platform", default="windows-x64")
    parser.add_argument("--signer-thumbprint", default="",
                        help="可选：签名证书 SHA-1 指纹，写入清单供审计")
    parser.add_argument("--publisher", default="",
                        help="可选：证书主体中必须包含的发布者文本")
    parser.add_argument("--signing-key", default=os.environ.get(
        "OMNIFORM_UPDATE_SIGNING_KEY", ""),
                        help="Ed25519 清单签名私钥；不填则生成未签名清单")
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "update.json")
    args = parser.parse_args()

    signing_key = args.signing_key.strip()
    if not signing_key:
        default_key = ROOT / ".secrets" / "update-signing-key.pem"
        if default_key.is_file():
            signing_key = str(default_key)

    try:
        manifest = make_manifest(args.version, args.installer, args.base_url,
                                 notes=args.notes, platform=args.platform,
                                 signer_thumbprint=args.signer_thumbprint,
                                 publisher=args.publisher,
                                 signing_key=signing_key or None)
    except (UpdateError, OSError) as exc:
        print(f"生成失败：{exc}")
        return 1
    if not signing_key:
        print("警告：未找到清单签名私钥，生成的是未签名清单；"
              "生产环境会被拒绝。")
    else:
        from infrastructure.update_signing import (
            UpdateSignatureError,
            verify_manifest,
        )
        try:
            key_id = verify_manifest(manifest)
        except UpdateSignatureError as exc:
            print(f"签名自检失败：{exc}")
            return 2
        print(f"清单签名自检通过，key_id={key_id}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    entry = manifest["platforms"][args.platform]
    print(f"已生成：{args.output}")
    print(f"版本：{manifest['version']}  大小：{entry['size']} 字节")
    print(f"下载：{entry['url']}")
    print(f"SHA-256：{entry['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
