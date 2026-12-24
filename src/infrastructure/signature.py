"""Windows 安装包 Authenticode 签名校验。

自动安装前必须确认安装包已签名且证书链受信任；只比对 SHA-256 不足以防
下载地址被替换。这里直接调用系统 WinVerifyTrust，不依赖 PowerShell 模块，
打包后的程序在离线环境也能判断。
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import shutil
import subprocess
import tempfile
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from infrastructure.win_shell import powershell_env


class SignatureError(RuntimeError):
    """无法完成签名校验；消息直接给用户看。"""


@dataclass(frozen=True)
class SignatureInfo:
    status: str
    detail: str = ""

    @property
    def valid(self) -> bool:
        return self.status == "Valid"


@dataclass(frozen=True)
class SignerIdentity:
    """签名证书主体信息；未签名时各字段为空。"""
    subject: str = ""
    thumbprint: str = ""
    issuer: str = ""
    not_after: str = ""


def normalize_thumbprint(value: str) -> str:
    return "".join(str(value or "").split()).upper()


def _normalize_subject(value: str) -> str:
    return " ".join(str(value or "").split()).casefold()


def publisher_matches(subject: str, expected: str) -> bool:
    """证书主体包含清单声明的发布者；忽略大小写和多余空白。"""
    expected_text = _normalize_subject(expected)
    return bool(expected_text) and expected_text in _normalize_subject(subject)


def require_expected_signer(identity: SignerIdentity, publisher: str = "",
                            thumbprint: str = "") -> None:
    """清单声明了发布者/指纹时，安装前必须匹配，避免任意受信证书通过。"""
    expected_thumb = normalize_thumbprint(thumbprint)
    if expected_thumb and normalize_thumbprint(identity.thumbprint) != expected_thumb:
        raise SignatureError(
            f"安装包证书指纹不匹配：期望 {expected_thumb}，"
            f"实际 {identity.thumbprint or '无'}")
    if publisher and not publisher_matches(identity.subject, publisher):
        raise SignatureError(
            f"安装包发布者不匹配：期望包含 {publisher!r}，"
            f"实际 {identity.subject or '无'}")


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def inspect_signer(path: Path, timeout: float = 20.0) -> SignerIdentity:
    """读取 Authenticode 签名证书的主体、指纹、颁发者和到期时间。

    通过 Windows PowerShell 的 Get-AuthenticodeSignature 读取，结果先写
    临时 JSON 再解析，避免控制台编码把中文主体弄乱。
    """
    if os.name != "nt":
        raise SignatureError("仅 Windows 支持读取 Authenticode 证书")
    path = Path(path)
    if not path.is_file():
        raise SignatureError(f"安装包不存在：{path}")

    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False, encoding="utf-8")
    out_path = Path(handle.name)
    handle.close()
    out_path.unlink(missing_ok=True)
    script = "\n".join([
        "$ErrorActionPreference = 'Stop'",
        f"$sig = Get-AuthenticodeSignature -LiteralPath {_ps_quote(str(path))}",
        "$cert = $sig.SignerCertificate",
        "if ($null -eq $cert) {",
        "  $payload = [ordered]@{subject=''; thumbprint=''; issuer=''; not_after=''}",
        "} else {",
        "  $payload = [ordered]@{",
        "    subject = [string]$cert.Subject;",
        "    thumbprint = [string]$cert.Thumbprint;",
        "    issuer = [string]$cert.Issuer;",
        "    not_after = $cert.NotAfter.ToUniversalTime().ToString('o')",
        "  }",
        "}",
        f"$payload | ConvertTo-Json -Compress | Set-Content -LiteralPath "
        f"{_ps_quote(str(out_path))} -Encoding UTF8",
        "",
    ])
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    powershell = shutil.which("powershell.exe") or "powershell.exe"
    flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        proc = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True, timeout=timeout, creationflags=flags,
            env=powershell_env(),
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or b"").decode(
                "utf-8", "replace").strip()[:300]
            raise SignatureError(f"读取签名证书失败：{detail or proc.returncode}")
        try:
            data = json.loads(out_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            raise SignatureError(f"签名证书信息无法解析：{exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise SignatureError("读取签名证书超时") from exc
    finally:
        out_path.unlink(missing_ok=True)

    if not isinstance(data, dict):
        raise SignatureError("签名证书信息格式错误")
    return SignerIdentity(
        subject=str(data.get("subject", "") or ""),
        thumbprint=normalize_thumbprint(data.get("thumbprint", "")),
        issuer=str(data.get("issuer", "") or ""),
        not_after=str(data.get("not_after", "") or ""),
    )


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _WINTRUST_FILE_INFO(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wintypes.DWORD),
        ("pcwszFilePath", wintypes.LPCWSTR),
        ("hFile", wintypes.HANDLE),
        ("pgKnownSubject", ctypes.POINTER(_GUID)),
    ]


class _WINTRUST_DATA(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wintypes.DWORD),
        ("pPolicyCallbackData", wintypes.LPVOID),
        ("pSIPClientData", wintypes.LPVOID),
        ("dwUIChoice", wintypes.DWORD),
        ("fdwRevocationChecks", wintypes.DWORD),
        ("dwUnionChoice", wintypes.DWORD),
        ("pFile", ctypes.POINTER(_WINTRUST_FILE_INFO)),
        ("dwStateAction", wintypes.DWORD),
        ("hWVTStateData", wintypes.HANDLE),
        ("pwszURLReference", wintypes.LPCWSTR),
        ("dwProvFlags", wintypes.DWORD),
        ("dwUIContext", wintypes.DWORD),
        ("pSignatureSettings", wintypes.LPVOID),
    ]


# WINTRUST_ACTION_GENERIC_VERIFY_V2
_ACTION = _GUID(
    0x00AAC56B, 0xCD44, 0x11D0,
    (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
)
_STATUS = {
    0x800B0100: "NotSigned",
    0x800B0109: "UntrustedRoot",
    0x800B010A: "UntrustedChain",
    0x80096010: "BadDigest",
    0x800B0111: "ExplicitDistrust",
    0x800B0003: "UnknownSubject",
    0x800B0001: "UnknownProvider",
}


def verify_authenticode(path: Path) -> SignatureInfo:
    """返回签名状态；未签名返回 NotSigned，而不是抛异常。"""
    if os.name != "nt":
        raise SignatureError("仅 Windows 支持 Authenticode 校验")
    path = Path(path)
    if not path.is_file():
        raise SignatureError(f"安装包不存在：{path}")

    file_info = _WINTRUST_FILE_INFO()
    file_info.cbStruct = ctypes.sizeof(_WINTRUST_FILE_INFO)
    file_info.pcwszFilePath = str(path)
    file_info.hFile = None
    file_info.pgKnownSubject = None

    data = _WINTRUST_DATA()
    data.cbStruct = ctypes.sizeof(_WINTRUST_DATA)
    data.dwUIChoice = 2          # WTD_UI_NONE
    data.fdwRevocationChecks = 0  # 不做在线吊销检查，离线也能安装
    data.dwUnionChoice = 1        # WTD_CHOICE_FILE
    data.pFile = ctypes.pointer(file_info)
    data.dwStateAction = 1        # WTD_STATEACTION_VERIFY
    data.dwProvFlags = 0x100      # WTD_SAFER_FLAG
    data.dwUIContext = 0

    fn = None
    try:
        trust = ctypes.WinDLL("wintrust.dll")
        fn = trust.WinVerifyTrust
        fn.argtypes = [wintypes.HWND, ctypes.POINTER(_GUID), wintypes.LPVOID]
        fn.restype = ctypes.c_long
        result = int(fn(None, ctypes.byref(_ACTION), ctypes.byref(data)))
    except OSError as exc:
        raise SignatureError(f"加载系统签名校验失败：{exc}") from exc
    finally:
        if fn is not None and data.hWVTStateData:
            data.dwStateAction = 2  # WTD_STATEACTION_CLOSE
            try:
                fn(None, ctypes.byref(_ACTION), ctypes.byref(data))
            except Exception:
                pass

    if result == 0:
        return SignatureInfo("Valid")
    code = result & 0xFFFFFFFF
    return SignatureInfo(_STATUS.get(code, "Unknown"),
                         f"0x{code:08X}")


def describe_code_signature(path: Path) -> SignatureInfo:
    """按平台给安装包的代码签名状态。

    只有 Windows 有 Authenticode；macOS 的包未签名也未公证（`.codesign` 校验需要
    额外工具，且未签名时必然失败），这里返回 `NotApplicable`。调用方用
    `status == "NotSigned"` 判断「拒绝未签名包」，别用 `not valid`，
    否则 macOS 会被当成未签名而永远装不上。
    """
    if os.name != "nt":
        return SignatureInfo("NotApplicable", "当前平台不做 Authenticode 校验")
    return verify_authenticode(path)
