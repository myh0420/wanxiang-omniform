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

    # 下载兜底：源站回 0 字节 / 回错误页 / 少传字节，都必须在落盘当场被判失败。
    # 1.47.0 的 Linux 打包就是被 johnvansickle 的 0 字节响应卡的，报错点却落在
    # tarfile 那层，看不出真正原因。
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        empty = tmp_dir / "empty.bin"
        empty.write_bytes(b"")
        try:
            ft._check_payload(empty)
        except ft.DownloadRejected as exc:
            check("0 字节响应被判失败", "0 字节" in str(exc), str(exc))
        else:
            check("0 字节响应被判失败", False, "没有抛 DownloadRejected")

        short = tmp_dir / "short.bin"
        short.write_bytes(b"P" * 100)
        try:
            ft._check_payload(short, 4096)
        except ft.DownloadRejected as exc:
            check("字节数与 Content-Length 不符被判失败", "不完整" in str(exc), str(exc))
        else:
            check("字节数与 Content-Length 不符被判失败", False, "没有抛 DownloadRejected")

        html = tmp_dir / "err.bin"
        html.write_bytes(b"<!DOCTYPE html><html><body>403 Forbidden</body></html>")
        try:
            ft._check_payload(html)
        except ft.DownloadRejected as exc:
            check("错误页被判失败", "不是文件" in str(exc), str(exc))
        else:
            check("错误页被判失败", False, "没有抛 DownloadRejected")

        ok = tmp_dir / "ok.zip"
        ok.write_bytes(b"PK\x03\x04" + b"\x00" * 60)
        check("正常压缩包放行", ft._check_payload(ok, 64) == 64)

    # 备用源：主源挂了要能自动切过去，全挂时把每个源的原因都报出来
    check("Linux FFmpeg 配了备用源", bool(ft.FFMPEG_LINUX_FALLBACKS),
          str(ft.FFMPEG_LINUX_FALLBACKS))
    check("备用源都是 https 的静态 tar.xz",
          all(url.startswith("https://") and url.endswith(".tar.xz")
              for _label, url in ft.FFMPEG_LINUX_FALLBACKS),
          str([url for _label, url in ft.FFMPEG_LINUX_FALLBACKS]))

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        archive = tmp_dir / "fb.tar.xz"
        real_download = ft._download
        tried: list[str] = []

        def fake_download(url: str, dest: Path, **_kw: object) -> None:
            tried.append(url)
            if len(tried) == 1:
                raise ft.DownloadRejected("模拟 0 字节")
            dest.write_bytes(b"xx")

        ft._download = fake_download
        try:
            used = ft._download_any([("主源", "https://a/x.tar.xz"),
                                     ("备用", "https://b/x.tar.xz")], archive)
            check("主源失败自动切备用源", used == "备用" and len(tried) == 2, str(tried))

            tried.clear()

            def always_fail(url: str, dest: Path, **_kw: object) -> None:
                tried.append(url)
                raise ft.DownloadRejected("模拟失败")

            ft._download = always_fail
            try:
                ft._download_any([("主源", "https://a/x.tar.xz"),
                                  ("备用", "https://b/x.tar.xz")], archive, "测试包")
            except SystemExit as exc:
                text = str(exc)
                check("全部源失败时汇总每个原因",
                      "主源" in text and "备用" in text and "测试包" in text, text)
            else:
                check("全部源失败时汇总每个原因", False, "没有抛 SystemExit")
        finally:
            ft._download = real_download

    # 备用包目录是 <root>/bin/ffmpeg，比主源多一层；层数写死会让备用源白加
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        archive = tmp_dir / "btbn.tar.gz"
        make_tar(archive, {
            "ffmpeg-n9.1-latest-linux64-gpl-9.1/bin/ffmpeg": b"BIN",
            "ffmpeg-n9.1-latest-linux64-gpl-9.1/bin/ffprobe": b"PROBE",
            "ffmpeg-n9.1-latest-linux64-gpl-9.1/LICENSE.txt": b"GPL",
        })
        picked = ft._tar_pick(archive, {"ffmpeg", "ffprobe", "LICENSE.txt"})
        check("三层目录的归档也能挑出文件",
              set(picked) == {"ffmpeg", "ffprobe", "LICENSE.txt"}, str(sorted(picked)))

    # 与发版工作流对齐：两个平台都要在打包前补引擎
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for job, anchor in (("windows", "Build onedir"), ("linux", "Build onedir")):
        block = workflow.split(f"  {job}:", 1)[-1]
        check(f"{job} job 里有 fetch_tools",
              "fetch_tools.py" in block.split("- uses: actions/upload-artifact")[0])
        check(f"{job} job 先补引擎再构建",
              block.find("fetch_tools.py") < block.find(anchor)
              if "fetch_tools.py" in block and anchor in block else False)

    # 引擎来源与体积随包带走：1.66.5 那次 Linux 三包各胖约 27%，只能翻 CI 日志的
    # 下载行才看出是回退到了 BtbN。写进 tools/ffmpeg/SOURCE.txt 后，事后一条 cat 就能答。
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp)
        (target / "ffmpeg").write_bytes(b"x" * (12 * 1024 * 1024))
        (target / "ffprobe").write_bytes(b"y" * (3 * 1024 * 1024))
        summary = ft.write_source(target, "BtbN n9.1", ("ffmpeg", "ffprobe"))
        check("体积摘要带两个二进制",
              "ffmpeg 12.0 MB" in summary and "ffprobe 3.0 MB" in summary, summary)
        text = (target / "SOURCE.txt").read_text(encoding="utf-8")
        check("SOURCE.txt 记下来源与体积",
              "BtbN n9.1" in text and "ffprobe 3.0 MB" in text,
              text.replace("\n", " | "))
        check("只统计存在的二进制",
              ft.engine_sizes(target, ("ffmpeg", "missing")) == "ffmpeg 12.0 MB",
              ft.engine_sizes(target, ("ffmpeg", "missing")))

    # 缓存 tools/：引擎每次现抓，主源一抖就换成更大的备源，缓存后下成功即长期复用
    for job in ("windows", "linux"):
        block = workflow.split(f"  {job}:", 1)[-1].split("Prepare engines")[0]
        check(f"{job} job 缓存 tools/",
              "actions/cache" in block and "path: tools" in block, block[-160:])

    total = len(failures)
    print(f"\n{'fetch_tools 测试全部通过' if total == 0 else f'{total} 项失败'}")
    return 1 if total else 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    raise SystemExit(main())
