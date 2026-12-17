"""生成更新清单的 Ed25519 密钥对。

私钥默认写到 .secrets/update-signing-key.pem（已在 .gitignore 中），
公钥写到 src/resources/update-public-key.pem 并随程序打包。
生成后请立刻备份私钥；丢失私钥将无法再签发可被旧版本接受的更新清单。

用法：
    python scripts/generate_update_key.py
    python scripts/generate_update_key.py --force
    python scripts/generate_update_key.py --password-env UPDATE_KEY_PASSWORD
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.update_signing import (  # noqa: E402
    UpdateSignatureError,
    generate_keypair,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成更新清单签名密钥")
    parser.add_argument("--private", type=Path,
                        default=ROOT / ".secrets" / "update-signing-key.pem")
    parser.add_argument("--public", type=Path,
                        default=ROOT / "src" / "resources" / "update-public-key.pem")
    parser.add_argument("--password-env", default="",
                        help="从该环境变量读取私钥加密口令；不填则不加密")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    password = os.environ.get(args.password_env, "").encode("utf-8") if args.password_env else None
    try:
        key_id = generate_keypair(args.private, args.public,
                                  password=password, force=args.force)
    except UpdateSignatureError as exc:
        print(str(exc))
        return 2
    print(f"已生成密钥对，key_id={key_id}")
    print(f"私钥：{args.private}（不要提交，务必离线备份）")
    print(f"公钥：{args.public}（随程序打包）")
    if not password:
        print("提示：私钥未加密；如需加密，删除后用 --password-env 重新生成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
