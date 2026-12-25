"""`scripts/fetch_tools.py` 的结构与解包逻辑校验。

这个脚本只在 CI 里跑，平时没人看，坏了的后果是「自动包悄悄少掉引擎」——
本机手动打包一切正常，线上包装上后音视频和 RAR 直接不可用。所以把它的
关键假设钉死：官方源域名、平台文件名、只从归档顶层取文件（别把
manpages 里的同名文件当二进制）、许可证跟着一起解出来。

不联网，所有下载都在测试里用现场构造的归档替代。
"""
from __future__ import annotations

import io
import os
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fetch_tools as ft  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def make_tar(path: Path, entries: dict[str, bytes]) -> None:
    with tarfile.open(path, "w:gz") as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(data))


def main() -> int:
    # 官方源：换成任何第三方镜像都要先过一遍安全评审，这里直接拦下
    check("FFmpeg Windows 源是 gyan.dev",
          ft.FFMPEG_WIN.startswith("https://www.gyan.dev/"))
    check("FFmpeg Linux 源是 johnvansickle",
          ft.FFMPEG_LINUX.startswith("https://johnvansickle.com/"))
    check("UnRAR 两个源都在 rarlab",
          ft.UNRAR_WIN.startswith("https://www.rarlab.com/")
          and ft.UNRAR_LINUX.startswith("https://www.rarlab.com/"))
    check("Linux 静态包是 amd64 版本", "amd64" in ft.FFMPEG_LINUX)

    # 平台文件名：Windows 带 .exe，Linux 不带；unrar 在 Linux 是小写
    check("ffmpeg 文件名按平台加后缀",
          ft._exe("ffmpeg") == ("ffmpeg.exe" if sys.platform.startswith("win") else "ffmpeg"))
    expect_unrar = "UnRAR.exe" if sys.platform.startswith("win") else "unrar"
    check("UnRAR 文件名按平台区分", ft._unrar_name() == expect_unrar, ft._unrar_name())

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        archive = tmp_dir / "tools.tar.gz"
        make_tar(archive, {
            "ffmpeg-7.1-amd64-static/ffmpeg": b"BINARY",
            "ffmpeg-7.1-amd64-static/ffprobe": b"PROBE",
            "ffmpeg-7.1-amd64-static/GPLv3.txt": b"GPL",
            # 干扰项：同名但在 manpages 下，长度不是两层，必须被忽略
            "ffmpeg-7.1-amd64-static/manpages/man1/ffmpeg.1": b"MAN",
            "ffmpeg-7.1-amd64-static/README.txt": b"HELLO",
        })
        picked = ft._tar_pick(archive, {"ffmpeg", "ffprobe", "GPLv3.txt"})
        check("只挑归档顶层一层文件",
              set(picked) == {"ffmpeg", "ffprobe", "GPLv3.txt"}, str(sorted(picked)))
        check("manpages 下的同名文件没被当成二进制",
              picked.get("ffmpeg") is not None
              and picked["ffmpeg"].name.split("/")[-1] == "ffmpeg"
              and picked["ffmpeg"].name.count("/") == 1, str(picked["ffmpeg"].name))

        target = tmp_dir / "out"
        ft._extract_tar(archive, {"ffmpeg", "ffprobe"}, target,
                        {"ffmpeg", "ffprobe"}, ("GPLv3.txt", "README.txt"))
        check("二进制解到位", (target / "ffmpeg").read_bytes() == b"BINARY")
        check("许可证跟着解出来", (target / "GPLv3.txt").read_bytes() == b"GPL")
        if not sys.platform.startswith("win"):
            mode = (target / "ffmpeg").stat().st_mode
            check("Linux 上二进制可执行", bool(mode & 0o111), oct(mode))
        else:
            print("[skip] Windows 上 chmod 只影响只读位，跳过可执行位检查")

        try:
            ft._extract_tar(archive, {"nonexistent"}, tmp_dir / "missing",
                            set(), ())
        except SystemExit as exc:
            check("缺文件时明确报错", "nonexistent" in str(exc), str(exc))
        else:
            check("缺文件时明确报错", False, "没有抛 SystemExit")

        # 仓库为 Windows 收录了 tools/unrar/UnRAR.exe，Linux 构建机 checkout
        # 后会把它一起打进包：多一个无用 PE，设置页还报「UnRAR 就绪」。
        # 1.43.11 的 Linux 包就这样混进过 UnRAR.exe，这里把清理行为钉住。
        fake_dir = tmp_dir / "unrar_purge"
        fake_dir.mkdir()
        fake_exe = fake_dir / "UnRAR.exe"
        fake_exe.write_bytes(b"PE")
        ft._purge_windows_unrar(fake_dir)
        if sys.platform.startswith("win"):
            check("Windows 上保留 UnRAR.exe", fake_exe.is_file())
            real_platform = ft.sys.platform
            try:
                ft.sys.platform = "linux"
                ft._purge_windows_unrar(fake_dir)
                check("Linux 上清掉 UnRAR.exe", not fake_exe.is_file())
            finally:
                ft.sys.platform = real_platform
        else:
            check("Linux 上清掉 UnRAR.exe", not fake_exe.is_file())

    # 与发版工作流对齐：两个平台都要在打包前补引擎
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for job, anchor in (("windows", "Build onedir"), ("linux", "Build onedir")):
        block = workflow.split(f"  {job}:", 1)[-1]
        check(f"{job} job 里有 fetch_tools",
              "fetch_tools.py" in block.split("- uses: actions/upload-artifact")[0])
        check(f"{job} job 先补引擎再构建",
              block.find("fetch_tools.py") < block.find(anchor)
              if "fetch_tools.py" in block and anchor in block else False)

    total = len(failures)
    print(f"\n{'fetch_tools 测试全部通过' if total == 0 else f'{total} 项失败'}")
    return 1 if total else 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    raise SystemExit(main())
