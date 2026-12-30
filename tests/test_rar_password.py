"""RAR 只读解压 + 加密压缩包密码入口验收。

RAR 样本来源：开源项目 markokr/rarfile 的 test/files（ISC 许可），
仅作离线测试夹具；zipcrypto.zip 为本地 7-Zip 生成。各夹具密码：
rar5-psw.rar / rar5-hpsw.rar → "password"；zipcrypto.zip → "zip123"。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import py7zr  # noqa: E402
import pyzipper  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Formats  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_rar_crypto"

RAR_FIX = ROOT / "tests" / "fixtures" / "rar"
ZIP_FIX = ROOT / "tests" / "fixtures" / "archive"
PREFIX = "rar_test"
TMP.mkdir(parents=True, exist_ok=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name} {detail}")


svc = build_service()


def run_convert(sources, target, preset=None):
    jid = svc.convert(sources, target, preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def copy_fixture(src: Path, name: str) -> Path:
    dst = TMP / f"{PREFIX}_{name}"
    shutil.copyfile(src, dst)
    return dst


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


print("\n=== 1. RAR 识别与目标过滤（只读，不提供压缩输出）===")
detector = HeaderDetector()
rar3 = copy_fixture(RAR_FIX / "rar3-subdirs.rar", "rar3.rar")
renamed = TMP / f"{PREFIX}_改名文件.bin"
shutil.copyfile(rar3, renamed)
fmt = detector.detect(renamed)
check("改名为 .bin 仍按魔数识别为 rar",
      fmt.ext == "rar" and fmt.category == "archive", str(fmt))
targets = [t.ext for t in svc.targets_for(rar3)]
check("RAR 源只提供 unzip 目标", targets == ["unzip"], str(targets))
plain_file = TMP / f"{PREFIX}_普通文件.txt"
plain_file.write_text("x", encoding="utf-8")
targets_plain = [t.ext for t in svc.targets_for(plain_file)]
check("普通文件不提供 RAR 压缩输出（只读）", "rar" not in targets_plain, str(targets_plain))

print("\n=== 2. RAR4 / RAR5 解压：目录、中文/Unicode、空目录、单顶层剥离 ===")
job = run_convert([rar3], Formats.UNZIP)
check("RAR4 解压完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
out = job.output if job and job.status == "done" else None
if out and out.is_dir():
    check("dir1 文件内容还原", read_text(out / "dir1" / "file1.txt").strip() == "file1")
    check("dir2 文件内容还原", read_text(out / "dir2" / "file2.txt").strip() == "file2")
    check("带空格长文件名还原",
          read_text(out / "with space" / "long fn.txt").strip() == "long fn")
    check("空目录还原", (out / "empty").is_dir())
    uni_dirs = [p for p in out.iterdir() if p.is_dir() and not p.name.isascii()]
    check("Unicode 目录名保留且含文件",
          len(uni_dirs) == 1 and (uni_dirs[0] / "file.txt").is_file(),
          str([p.name for p in out.iterdir()]))
    check("单顶层目录 sub 被剥离（无双层嵌套）", not (out / "sub").exists())

rar5 = copy_fixture(RAR_FIX / "rar5-subdirs.rar", "rar5.rar")
job = run_convert([rar5], Formats.UNZIP)
check("RAR5 解压完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
out5 = job.output if job and job.status == "done" else None
if out5 and out5.is_dir():
    check("RAR5 内容还原",
          read_text(out5 / "dir1" / "file1.txt").strip() == "file1"
          and read_text(out5 / "dir2" / "file2.txt").strip() == "file2")
    check("RAR5 顶层目录已剥离", not (out5 / "sub").exists())

print("\n=== 3. 加密 RAR：缺密码 / 密码错误 / 正确密码 ===")
psw_rar = copy_fixture(RAR_FIX / "rar5-psw.rar", "rar5psw.rar")
job = run_convert([psw_rar], Formats.UNZIP)
check("内容加密 RAR 缺密码失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("缺密码提示含“加密”", bool(job.error) and "加密" in job.error, str(job.error))
check("RAR 解压失败不残留空输出目录",
      not (OUT / f"{PREFIX}_rar5psw").exists(), "存在残留目录")
job = run_convert([psw_rar], Formats.UNZIP, preset={"password": "wrong"})
check("内容加密 RAR 密码错误失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("错误密码提示含“密码错误”",
          bool(job.error) and "密码错误" in job.error, str(job.error))
job = run_convert([psw_rar], Formats.UNZIP, preset={"password": "password"})
check("内容加密 RAR 正确密码解压完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    files = {p.name: p.stat().st_size for p in job.output.rglob("*") if p.is_file()}
    check("解出 stest1.txt / stest2.txt（各 2048B）",
          files == {"stest1.txt": 2048, "stest2.txt": 2048}, str(files))
    check("解压完成后任务内存中不保留密码",
          "password" not in (job.preset or {}), str(job.preset))

hpsw_rar = copy_fixture(RAR_FIX / "rar5-hpsw.rar", "rar5hpsw.rar")
job = run_convert([hpsw_rar], Formats.UNZIP)
check("头部加密 RAR 缺密码失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("头部加密缺密码提示含“加密”",
          bool(job.error) and "加密" in job.error, str(job.error))
job = run_convert([hpsw_rar], Formats.UNZIP, preset={"password": "wrong"})
check("头部加密 RAR 密码错误失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("头部加密错误密码提示含“密码错误”",
          bool(job.error) and "密码错误" in job.error, str(job.error))
job = run_convert([hpsw_rar], Formats.UNZIP, preset={"password": "password"})
check("头部加密 RAR 正确密码解压完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    files = {p.name: p.stat().st_size for p in job.output.rglob("*") if p.is_file()}
    check("头部加密 RAR 内容完整",
          files == {"stest1.txt": 2048, "stest2.txt": 2048}, str(files))

print("\n=== 4. 加密 7Z：内容加密与头部加密 ===")
src7 = TMP / "机密.txt"
src7.write_text("这是加密 7Z 内容", encoding="utf-8")
enc7 = TMP / f"{PREFIX}_enc.7z"
with py7zr.SevenZipFile(enc7, "w", password="7zpass") as zf:
    zf.write(src7, arcname="机密.txt")
job = run_convert([enc7], Formats.UNZIP)
check("加密 7Z 缺密码失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("加密 7Z 缺密码提示含“加密”", bool(job.error) and "加密" in job.error, str(job.error))
job = run_convert([enc7], Formats.UNZIP, preset={"password": "bad"})
check("加密 7Z 密码错误失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("加密 7Z 错误密码提示含“密码错误”",
          bool(job.error) and "密码错误" in job.error, str(job.error))
job = run_convert([enc7], Formats.UNZIP, preset={"password": "7zpass"})
check("加密 7Z 正确密码解压完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    check("加密 7Z 内容还原", read_text(job.output / "机密.txt") == "这是加密 7Z 内容")

henc7 = TMP / f"{PREFIX}_henc.7z"
with py7zr.SevenZipFile(henc7, "w", password="7zpass", header_encryption=True) as zf:
    zf.write(src7, arcname="机密.txt")
job = run_convert([henc7], Formats.UNZIP)
check("头部加密 7Z 缺密码失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("头部加密 7Z 缺密码提示含“加密”",
          bool(job.error) and "加密" in job.error, str(job.error))
job = run_convert([henc7], Formats.UNZIP, preset={"password": "wrong"})
check("头部加密 7Z 密码错误失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("头部加密 7Z 错误密码提示含“密码错误”",
          bool(job.error) and "密码错误" in job.error, str(job.error))
job = run_convert([henc7], Formats.UNZIP, preset={"password": "7zpass"})
check("头部加密 7Z 正确密码解压完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    check("头部加密 7Z 内容还原", read_text(job.output / "机密.txt") == "这是加密 7Z 内容")

print("\n=== 5. 加密 ZIP：AES 与 ZipCrypto ===")
aes = TMP / f"{PREFIX}_aes.zip"
with pyzipper.AESZipFile(aes, "w", compression=pyzipper.ZIP_DEFLATED,
                         encryption=pyzipper.WZ_AES) as zf:
    zf.setpassword(b"aes123")
    zf.writestr("中文目录/文件.txt", "你好 AES")
for label, preset, want_done in (
    ("缺密码", None, False),
    ("密码错误", {"password": "bad"}, False),
    ("正确密码", {"password": "aes123"}, True),
):
    job = run_convert([aes], Formats.UNZIP, preset=preset)
    if want_done:
        check(f"AES ZIP {label}解压完成",
              job is not None and job.status == "done",
              f"{job.status if job else 'no job'} {job.error if job else ''}")
        if job and job.status == "done":
            check("AES ZIP 中文内容还原且剥离顶层",
                  read_text(job.output / "文件.txt") == "你好 AES"
                  and not (job.output / "中文目录").exists())
    else:
        check(f"AES ZIP {label}失败", job is not None and job.status == "failed",
              f"{job.status if job else 'no job'}")
        if job:
            key = "加密" if preset is None else "密码错误"
            check(f"AES ZIP {label}提示含“{key}”",
                  bool(job.error) and key in job.error, str(job.error))

legacy = copy_fixture(ZIP_FIX / "zipcrypto.zip", "zipcrypto.zip")
job = run_convert([legacy], Formats.UNZIP)
check("ZipCrypto 缺密码失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("ZipCrypto 缺密码提示含“加密”",
          bool(job.error) and "加密" in job.error, str(job.error))
job = run_convert([legacy], Formats.UNZIP, preset={"password": "bad"})
check("ZipCrypto 密码错误失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("ZipCrypto 错误密码提示含“密码错误”",
          bool(job.error) and "密码错误" in job.error, str(job.error))
job = run_convert([legacy], Formats.UNZIP, preset={"password": "zip123"})
check("ZipCrypto 正确密码解压完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    check("ZipCrypto 内容还原",
          read_text(job.output / "secret.txt") == "你好 ZipCrypto")

print("\n=== 6. 非加密压缩包带密码框留空/误填不影响解压 ===")
plain_zip = TMP / f"{PREFIX}_plain.zip"
with pyzipper.ZipFile(plain_zip, "w", compression=pyzipper.ZIP_DEFLATED) as zf:
    zf.writestr("普通.txt", "普通内容")
job = run_convert([plain_zip], Formats.UNZIP, preset={"password": "ignored"})
check("未加密 ZIP 带密码仍可解压",
      job is not None and job.status == "done"
      and read_text(job.output / "普通.txt") == "普通内容",
      f"{job.status if job else 'no job'} {job.error if job else ''}")

# 清理本测试产物
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
sys.exit(1 if failed else 0)
