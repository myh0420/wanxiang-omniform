"""为分发包准备外部引擎（FFmpeg / UnRAR）。

为什么要这个脚本：CI 里 `tools/` 是空的（`.gitignore` 排除了二进制），
手动打包时是本机预先放好 FFmpeg 才得到 192 MB 的安装包。发版流水线如果
不补这一步，自动打出来的包会比手动包少掉音视频引擎，用户装上后
「音视频转换不可用」——包能装、功能残缺，最难被发现的那种问题。

  python scripts/fetch_tools.py            # 当前平台，已就绪则跳过
  python scripts/fetch_tools.py --force    # 强制重下
  python scripts/fetch_tools.py --check    # 只报告状态，缺则退出码 1

只处理 Windows：macOS / Linux 的分发包按 README 约定「引擎自备」，
官方也不发静态二进制，硬塞进去反而要处理一堆动态库。

UnRAR 已经直接入库（550 KB），正常情况下这里只会真正下载 FFmpeg；
保留 UnRAR 的下载分支只是为了仓库被裁掉该文件时还能自愈。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"

# 官方渠道，见 tools/README.md。URL 变了就改这里，别在 workflow 里散着写。
FFMPEG_WIN = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
UNRAR_WIN = "https://www.rarlab.com/rar/unrarw64.exe"

UA = "OmniForm-Tools/1.0"


def _download(url: str, dest: Path) -> None:
    print(f"下载 {url}")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=600) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out, 1024 * 256)
    size = dest.stat().st_size / 1024 / 1024
    print(f"  已保存 {dest.name}（{size:.1f} MB）")


def _find(root: Path, name: str) -> Path | None:
    hits = sorted(root.rglob(name))
    return hits[0] if hits else None


def _runs(exe: Path, flag: str = "-version") -> bool:
    try:
        proc = subprocess.run([str(exe), flag], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def status() -> dict[str, bool]:
    ffmpeg = TOOLS / "ffmpeg" / "ffmpeg.exe"
    ffprobe = TOOLS / "ffmpeg" / "ffprobe.exe"
    unrar = TOOLS / "unrar" / "UnRAR.exe"
    return {
        "ffmpeg": ffmpeg.is_file() and ffprobe.is_file() and _runs(ffmpeg),
        "unrar": unrar.is_file() and _runs(unrar, "-?"),
    }


def fetch_ffmpeg(force: bool) -> None:
    target = TOOLS / "ffmpeg"
    if status()["ffmpeg"] and not force:
        print("FFmpeg 已就绪，跳过")
        return
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        archive = tmp_dir / "ffmpeg.zip"
        _download(FFMPEG_WIN, archive)
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(tmp_dir / "x")
        exe = _find(tmp_dir / "x", "ffmpeg.exe")
        if exe is None:
            raise SystemExit("FFmpeg 压缩包里没找到 ffmpeg.exe")
        bin_dir = exe.parent
        target.mkdir(parents=True, exist_ok=True)
        for name in ("ffmpeg.exe", "ffprobe.exe"):
            src = bin_dir / name
            if not src.is_file():
                raise SystemExit(f"FFmpeg 压缩包里缺 {name}")
            shutil.copy2(src, target / name)
        # 许可证必须随包走：GPLv3 全文，缺了就等于违规分发
        license_src = _find(tmp_dir / "x", "LICENSE")
        if license_src is None:
            raise SystemExit("FFmpeg 压缩包里没找到 LICENSE")
        shutil.copy2(license_src, target / "LICENSE")
    if not status()["ffmpeg"]:
        raise SystemExit("FFmpeg 放进 tools/ffmpeg 后仍无法运行")
    print("FFmpeg 就绪：", target)


def _extract_with_7z(archive: Path, dest: Path) -> bool:
    seven = shutil.which("7z") or shutil.which("7za")
    if not seven:
        for candidate in (r"C:\Program Files\7-Zip\7z.exe",
                          r"C:\Program Files (x86)\7-Zip\7z.exe"):
            if Path(candidate).is_file():
                seven = candidate
                break
    if not seven:
        return False
    proc = subprocess.run([seven, "x", "-y", f"-o{dest}", str(archive)],
                          capture_output=True, text=True, errors="replace")
    return proc.returncode == 0


def fetch_unrar(force: bool) -> None:
    target = TOOLS / "unrar"
    if status()["unrar"] and not force:
        print("UnRAR 已就绪，跳过")
        return
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        archive = tmp_dir / "unrarw64.exe"
        _download(UNRAR_WIN, archive)
        if not _extract_with_7z(archive, tmp_dir / "x"):
            raise SystemExit("解 UnRAR 自解压包失败（需要 7-Zip）")
        exe = _find(tmp_dir / "x", "UnRAR.exe")
        if exe is None:
            raise SystemExit("UnRAR 包里没找到 UnRAR.exe")
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(exe, target / "UnRAR.exe")
        for name in ("license.txt", "readme.txt", "rar.txt"):
            src = exe.parent / name
            if src.is_file():
                shutil.copy2(src, target / name)
    if not status()["unrar"]:
        raise SystemExit("UnRAR.exe 放进 tools/unrar 后仍无法运行")
    print("UnRAR 就绪：", target)


def main() -> int:
    parser = argparse.ArgumentParser(description="准备分发包内的 FFmpeg / UnRAR")
    parser.add_argument("--force", action="store_true", help="已存在也重新下载")
    parser.add_argument("--check", action="store_true", help="只检查状态")
    args = parser.parse_args()

    if not sys.platform.startswith("win"):
        print("当前平台分发包按 README 约定自备引擎，本脚本只处理 Windows。")
        return 0

    state = status()
    print("当前状态：FFmpeg", "就绪" if state["ffmpeg"] else "缺失",
          "| UnRAR", "就绪" if state["unrar"] else "缺失")
    if args.check:
        return 0 if all(state.values()) else 1
    fetch_ffmpeg(args.force)
    fetch_unrar(args.force)
    final = status()
    print("完成：FFmpeg", "就绪" if final["ffmpeg"] else "缺失",
          "| UnRAR", "就绪" if final["unrar"] else "缺失")
    return 0 if all(final.values()) else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    raise SystemExit(main())
