"""用 Azure Trusted Signing 给 Windows 安装包签名。

前置：
1. 在 Azure 创建 Trusted Signing 账户和证书配置文件，并完成身份验证；
2. 安装 Windows SDK 的 signtool.exe；
3. 安装 Microsoft.Trusted.Signing.Client，拿到 Azure.CodeSigning.Dlib.dll；
4. 用 `az login` 或服务主体环境变量完成认证。

环境变量：
    AZURE_TRUSTED_SIGNING_ENDPOINT   https://<region>.codesigning.azure.net
    AZURE_TRUSTED_SIGNING_ACCOUNT    账户名
    AZURE_TRUSTED_SIGNING_PROFILE    证书配置文件名
    AZURE_TRUSTED_SIGNING_DLIB       Azure.CodeSigning.Dlib.dll 路径
    SIGNTOOL_PATH                     可选，signtool.exe 路径

用法：
    python scripts/sign_windows.py --installer dist/OmniForm-Setup-1.0.0.exe
    python scripts/sign_windows.py --check-only --installer dist/OmniForm-Setup-1.0.0.exe
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.signature import (  # noqa: E402
    SignatureError,
    inspect_signer,
    verify_authenticode,
)

DEFAULT_TIMESTAMP = "http://timestamp.acs.microsoft.com"


def find_signtool() -> Path | None:
    env = os.environ.get("SIGNTOOL_PATH", "").strip()
    if env and Path(env).is_file():
        return Path(env)
    found = subprocess.run(["where.exe", "signtool.exe"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
    for line in (found.stdout or "").splitlines():
        if line.strip() and Path(line.strip()).is_file():
            return Path(line.strip())
    kits = Path(r"C:\Program Files (x86)\Windows Kits\10\bin")
    if kits.is_dir():
        for path in sorted(kits.glob(r"*\x64\signtool.exe"), reverse=True):
            if path.is_file():
                return path
    return None


def metadata(endpoint: str, account: str, profile: str) -> dict:
    return {
        "Endpoint": endpoint.rstrip("/"),
        "CodeSigningAccountName": account,
        "CertificateProfileName": profile,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Azure Trusted Signing 签名")
    parser.add_argument("--installer", type=Path,
                        default=ROOT / "dist" / "OmniForm-Setup-1.0.0.exe")
    parser.add_argument("--endpoint",
                        default=os.environ.get("AZURE_TRUSTED_SIGNING_ENDPOINT", ""))
    parser.add_argument("--account",
                        default=os.environ.get("AZURE_TRUSTED_SIGNING_ACCOUNT", ""))
    parser.add_argument("--profile",
                        default=os.environ.get("AZURE_TRUSTED_SIGNING_PROFILE", ""))
    parser.add_argument("--dlib",
                        default=os.environ.get("AZURE_TRUSTED_SIGNING_DLIB", ""))
    parser.add_argument("--timestamp", default=os.environ.get(
        "AZURE_TRUSTED_SIGNING_TIMESTAMP", DEFAULT_TIMESTAMP))
    parser.add_argument("--metadata-output", type=Path, default=None)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()

    installer = args.installer
    if not installer.is_file():
        print(f"安装包不存在：{installer}")
        return 2

    if args.check_only:
        try:
            info = verify_authenticode(installer)
        except SignatureError as exc:
            print(f"签名校验失败：{exc}")
            return 3
        print(f"签名状态：{info.status} {info.detail}".rstrip())
        if info.valid:
            identity = inspect_signer(installer)
            print(f"证书主体：{identity.subject}")
            print(f"证书指纹：{identity.thumbprint}")
        return 0 if info.valid else 4

    missing = [name for name, value in (
        ("endpoint", args.endpoint), ("account", args.account),
        ("profile", args.profile), ("dlib", args.dlib),
    ) if not str(value).strip()]
    if missing:
        print("缺少 Azure Trusted Signing 配置：" + "、".join(missing))
        return 2
    dlib = Path(args.dlib)
    if not dlib.is_file():
        print(f"找不到签名 DLL：{dlib}")
        return 2
    signtool = find_signtool()
    if signtool is None:
        print("找不到 signtool.exe；请安装 Windows SDK 或设置 SIGNTOOL_PATH。")
        return 2

    meta = metadata(args.endpoint, args.account, args.profile)
    if args.metadata_output:
        meta_path = args.metadata_output
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                             encoding="utf-8")
        cleanup = False
    else:
        tmp = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        tmp.write(json.dumps(meta, ensure_ascii=False))
        tmp.close()
        meta_path = Path(tmp.name)
        cleanup = True

    cmd = [
        str(signtool), "sign", "/v", "/fd", "SHA256", "/td", "SHA256",
        "/tr", args.timestamp, "/dlib", str(dlib), "/dmdf", str(meta_path),
        str(installer),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"无法启动 signtool：{exc}")
        return 2
    else:
        print(proc.stdout or "")
        if proc.stderr:
            print(proc.stderr, file=sys.stderr)
    finally:
        if cleanup:
            meta_path.unlink(missing_ok=True)

    if proc.returncode != 0:
        print(f"签名失败，signtool 返回码 {proc.returncode}")
        return proc.returncode
    try:
        info = verify_authenticode(installer)
    except SignatureError as exc:
        print(f"签名后校验失败：{exc}")
        return 4
    print(f"签名完成，系统校验状态：{info.status} {info.detail}".rstrip())
    if info.valid:
        identity = inspect_signer(installer)
        print(f"证书主体：{identity.subject}")
        print(f"证书指纹：{identity.thumbprint}")
    return 0 if info.valid else 4


if __name__ == "__main__":
    raise SystemExit(main())
