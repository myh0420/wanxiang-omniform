"""把 macOS / Linux 的 onedir 产物打成便携包。

用法：
    python scripts/package_portable.py

- macOS：读取 dist/OmniForm.app，用 ditto 打成 zip（保留符号链接与扩展属性）。
- Linux：读取 dist/OmniForm/，打成 tar.gz。
- Windows：安装包由 Inno Setup 负责，本脚本直接退出。

产物与同名 `.sha256` 都写在 dist/，便于上传 GitHub Release 或做内测分发。
"""
from __future__ import annotations

import hashlib
import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
sys.path.insert(0, str(ROOT / "src"))
from version import __version__  # noqa: E402


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _write_checksum(path: Path) -> None:
    path.with_suffix(path.suffix + ".sha256").write_text(
        f"{_sha256(path)}  {path.name}\n", encoding="utf-8")


def package_macos() -> Path:
    app = DIST / "OmniForm.app"
    if not app.is_dir():
        raise SystemExit("未找到 dist/OmniForm.app，请先运行 scripts/build_exe.py")
    arch = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x86_64"
    out = DIST / f"OmniForm-{__version__}-macos-{arch}.zip"
    ditto = shutil.which("ditto")
    if not ditto:
        raise SystemExit("未找到 ditto，无法打包 macOS zip")
    if out.exists():
        out.unlink()
    subprocess.run(
        [ditto, "-c", "-k", "--sequesterRsrc", "--keepParent", str(app), str(out)],
        check=True,
    )
    return out


def package_linux() -> Path:
    folder = DIST / "OmniForm"
    if not folder.is_dir():
        raise SystemExit("未找到 dist/OmniForm，请先运行 scripts/build_exe.py")
    arch = platform.machine().lower().replace("amd64", "x86_64")
    out = DIST / f"OmniForm-{__version__}-linux-{arch}.tar.gz"
    if out.exists():
        out.unlink()
    with tarfile.open(out, "w:gz") as tar:
        tar.add(folder, arcname="OmniForm")
    return out


def main() -> int:
    if sys.platform == "darwin":
        out = package_macos()
    elif sys.platform.startswith("linux"):
        out = package_linux()
    else:
        print("Windows 请用 scripts/build_installer.py；本脚本只处理 macOS / Linux。")
        return 0
    _write_checksum(out)
    print(f"完成：{out}（{out.stat().st_size / 1024 / 1024:.1f} MB）")
    print(f"SHA-256：{_sha256(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
