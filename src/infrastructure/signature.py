"""Windows 安装包 Authenticode 签名校验。

自动安装前必须确认安装包已签名且证书链受信任；只比对 SHA-256 不足以防
下载地址被替换。这里直接调用系统 WinVerifyTrust，不依赖 PowerShell 模块，
打包后的程序在离线环境也能判断。
"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path


class SignatureError(RuntimeError):
    """无法完成签名校验；消息直接给用户看。"""


@dataclass(frozen=True)
class SignatureInfo:
    status: str
    detail: str = ""

    @property
    def valid(self) -> bool:
        return self.status == "Valid"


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
