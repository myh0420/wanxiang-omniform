"""把 macOS / Linux 的 onedir 产物打成便携包与安装包。

用法：
    python scripts/package_portable.py [--no-dmg] [--no-deb] [--appimage-tool PATH]

- macOS：读取 dist/OmniForm.app，用 ditto 打 zip，再用 hdiutil 生成 .dmg。
- Linux：读取 dist/OmniForm/，打 tar.gz；有 dpkg-deb 时再生成 .deb；
  传入 appimagetool 时生成 .AppImage。
- Windows：安装包由 Inno Setup 负责，本脚本直接退出。

所有产物与同名 `.sha256` 都写在 dist/，便于上传 GitHub Release 或做内测分发。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from redact_audit import audit_paths, package_files  # noqa: E402

from version import __version__  # noqa: E402

APP_NAME = "万象 OmniForm"
DESKTOP_NAME = "omniform"
MAINTAINER = "myh0420 <myh0420@users.noreply.github.com>"

# Linux 的 .desktop 靠 Icon= 名字去图标主题里找同名文件；这里统一用品牌 512 PNG，
# 不再维护一套自绘 SVG（两套图标会让不同桌面显示不同图案）。
BRAND_ICON = ROOT / "src" / "resources" / "brand" / "logo-icon-512.png"


def _brand_icon_bytes() -> bytes:
    if not BRAND_ICON.is_file():
        raise SystemExit(f"缺少品牌图标：{BRAND_ICON}")
    return BRAND_ICON.read_bytes()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _write_checksum(path: Path) -> None:
    path.with_suffix(path.suffix + ".sha256").write_text(
        f"{_sha256(path)}  {path.name}\n", encoding="utf-8")


def _macos_arch() -> str:
    return "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x86_64"


def _linux_arch() -> str:
    machine = platform.machine().lower()
    if machine in {"x86_64", "amd64"}:
        return "x86_64"
    if machine in {"aarch64", "arm64"}:
        return "aarch64"
    return machine


def _deb_arch() -> str:
    return {"x86_64": "amd64", "aarch64": "arm64"}.get(_linux_arch(), _linux_arch())


def _desktop_entry() -> str:
    return f"""[Desktop Entry]
Type=Application
Name={APP_NAME}
Name[en]=OmniForm
Comment=本地文件格式转换：图片、文档、表格、压缩包、音视频
Comment[en]=Local file format converter
Exec={DESKTOP_NAME} %F
Icon={DESKTOP_NAME}
Terminal=false
Categories=Utility;FileTools;
StartupWMClass=OmniForm
"""


def _app_run() -> str:
    return """#!/bin/sh
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec "${APPDIR:-$HERE}/usr/bin/OmniForm" "$@"
"""


def _write_executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def package_macos(make_dmg: bool = True) -> list[Path]:
    app = DIST / "OmniForm.app"
    if not app.is_dir():
        raise SystemExit("未找到 dist/OmniForm.app，请先运行 scripts/build_exe.py")
    arch = _macos_arch()
    outputs: list[Path] = []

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
    outputs.append(out)

    if make_dmg:
        hdiutil = shutil.which("hdiutil")
        if not hdiutil:
            raise SystemExit("未找到 hdiutil，无法生成 macOS dmg")
        dmg = DIST / f"OmniForm-{__version__}-macos-{arch}.dmg"
        staging = DIST / ".dmg-staging"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir()
        shutil.copytree(app, staging / "OmniForm.app", symlinks=True)
        (staging / "Applications").symlink_to("/Applications")
        if dmg.exists():
            dmg.unlink()
        subprocess.run(
            [hdiutil, "create", "-volname", "OmniForm", "-srcfolder", str(staging),
             "-ov", "-format", "UDZO", str(dmg)],
            check=True,
        )
        shutil.rmtree(staging)
        outputs.append(dmg)
    return outputs


def _write_deb_tree(folder: Path, stage: Path) -> None:
    app_root = stage / "opt" / "omniform"
    shutil.copytree(folder, app_root, symlinks=True)
    (stage / "DEBIAN").mkdir(parents=True)
    (stage / "usr" / "bin").mkdir(parents=True)
    (stage / "usr" / "share" / "applications").mkdir(parents=True)
    (stage / "usr" / "share" / "icons" / "hicolor" / "512x512" / "apps").mkdir(
        parents=True)
    (stage / "usr" / "bin" / DESKTOP_NAME).symlink_to("/opt/omniform/OmniForm")
    (stage / "usr" / "share" / "applications" / f"{DESKTOP_NAME}.desktop").write_text(
        _desktop_entry(), encoding="utf-8")
    (stage / "usr" / "share" / "icons" / "hicolor" / "512x512" / "apps"
     / f"{DESKTOP_NAME}.png").write_bytes(_brand_icon_bytes())

    installed_kib = sum(
        p.stat().st_size for p in app_root.rglob("*") if p.is_file()) // 1024
    control = f"""Package: {DESKTOP_NAME}
Version: {__version__}
Section: utils
Priority: optional
Architecture: {_deb_arch()}
Maintainer: {MAINTAINER}
Installed-Size: {installed_kib}
Depends: libgtk-3-0, libwebkit2gtk-4.1-0 | libwebkit2gtk-4.0-37, gir1.2-gtk-3.0, gir1.2-webkit2-4.1 | gir1.2-webkit2-4.0
Recommends: ffmpeg
Description: 万象 OmniForm 本地文件格式转换器
 图片、PDF/Word、表格、压缩包与音视频互转，文件不上传云端。
"""
    (stage / "DEBIAN" / "control").write_text(control, encoding="utf-8")


def package_linux(make_deb: bool = True, appimage_tool: Path | None = None,
                  appimage_runtime: Path | None = None) -> list[Path]:
    folder = DIST / "OmniForm"
    if not folder.is_dir():
        raise SystemExit("未找到 dist/OmniForm，请先运行 scripts/build_exe.py")
    arch = _linux_arch()
    outputs: list[Path] = []

    out = DIST / f"OmniForm-{__version__}-linux-{arch}.tar.gz"
    if out.exists():
        out.unlink()
    with tarfile.open(out, "w:gz") as tar:
        tar.add(folder, arcname="OmniForm")
    outputs.append(out)

    dpkg = shutil.which("dpkg-deb")
    if make_deb and dpkg:
        deb = DIST / f"OmniForm-{__version__}-linux-{_deb_arch()}.deb"
        stage = DIST / ".deb-staging"
        if stage.exists():
            shutil.rmtree(stage)
        _write_deb_tree(folder, stage)
        if deb.exists():
            deb.unlink()
        subprocess.run(
            [dpkg, "--build", "--root-owner-group", str(stage), str(deb)],
            check=True,
        )
        shutil.rmtree(stage)
        outputs.append(deb)
    elif make_deb:
        print("未找到 dpkg-deb，跳过 .deb")

    if appimage_tool:
        tool = appimage_tool.resolve()
        if not tool.is_file():
            raise SystemExit(f"appimagetool 不存在：{tool}")
        appdir = DIST / ".AppDir"
        if appdir.exists():
            shutil.rmtree(appdir)
        (appdir / "usr" / "bin").mkdir(parents=True)
        shutil.copytree(folder, appdir / "usr" / "bin", dirs_exist_ok=True,
                        symlinks=True)
        (appdir / f"{DESKTOP_NAME}.desktop").write_text(
            _desktop_entry(), encoding="utf-8")
        # AppImage 约定：图标放 AppDir 根目录，.DirIcon 是文件管理器/缩略器读的那份
        (appdir / f"{DESKTOP_NAME}.png").write_bytes(_brand_icon_bytes())
        (appdir / ".DirIcon").symlink_to(f"{DESKTOP_NAME}.png")
        _write_executable(appdir / "AppRun", _app_run())
        image = DIST / f"OmniForm-{__version__}-linux-{arch}.AppImage"
        if image.exists():
            image.unlink()
        env = {**os.environ, "ARCH": arch, "VERSION": __version__,
               "APPIMAGE_EXTRACT_AND_RUN": "1"}
        command = [str(tool), str(appdir), str(image)]
        # 不给 --runtime-file 时 appimagetool 会现场去 GitHub 下 runtime，
        # 遇到 429 就直接失败（2026-12-24 的 1.43.6 构建就卡在这里）。
        if appimage_runtime:
            runtime = Path(appimage_runtime).resolve()
            if not runtime.is_file():
                raise SystemExit(f"AppImage runtime 不存在：{runtime}")
            command += ["--runtime-file", str(runtime)]
        subprocess.run(command, check=True, env=env)
        shutil.rmtree(appdir)
        outputs.append(image)
    return outputs


def redact_gate(root: Path) -> None:
    """打包前的脱敏闸门：产物里的文本不许带凭据、用户名路径、邮箱、手机号。

    用户的要求是「打包也一样注意脱敏」——一个内测包发出去就收不回来，所以这里
    宁可中止构建，也不带着疑似隐私的文本出包。
    """
    exempted: list[str] = []
    findings = audit_paths(package_files(root), exempted)
    if not findings:
        print("脱敏自查：产物文本通过")
        if exempted:
            print(f"  第三方引擎文档 {len(set(exempted))} 个：只查凭据/本机路径/手机号，"
                  f"厂商邮箱按原厂文本放过")
        return
    for item in findings:
        print("  " + item.as_text())
    raise SystemExit(f"打包中止：{root} 里有 {len(findings)} 处需要脱敏（值已打码）")


def main() -> int:
    parser = argparse.ArgumentParser(description="打包 macOS/Linux 产物")
    parser.add_argument("--no-dmg", action="store_true", help="不生成 macOS dmg")
    parser.add_argument("--no-deb", action="store_true", help="不生成 Linux deb")
    parser.add_argument("--appimage-tool", type=Path, help="appimagetool 路径")
    parser.add_argument("--appimage-runtime", type=Path,
                        help="type2 runtime 文件；给了就不让 appimagetool 联网下载")
    args = parser.parse_args()

    if sys.platform == "darwin":
        redact_gate(DIST / "OmniForm.app")
        outputs = package_macos(make_dmg=not args.no_dmg)
    elif sys.platform.startswith("linux"):
        redact_gate(DIST / "OmniForm")
        outputs = package_linux(
            make_deb=not args.no_deb, appimage_tool=args.appimage_tool,
            appimage_runtime=args.appimage_runtime)
    else:
        print("Windows 请用 scripts/build_installer.py；本脚本只处理 macOS / Linux。")
        return 0

    for path in outputs:
        _write_checksum(path)
        print(f"完成：{path}（{path.stat().st_size / 1024 / 1024:.1f} MB）")
        print(f"SHA-256：{_sha256(path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
