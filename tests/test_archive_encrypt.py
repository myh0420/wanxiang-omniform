"""加密压缩包创建验收：ZIP（AES-256）/ 7Z（内容 + 头部加密）。

覆盖：
- ZIP / 7Z 带密码创建，产物能被对应库读回；
- 无密码 / 错误密码解压给出可读中文原因；
- TAR.GZ 等不支持加密的格式明确拒绝，不产出半成品；
- 密码用后从任务 preset 清除；
- 不带密码时仍是普通 ZIP，标准库可直接读取。
"""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import py7zr  # noqa: E402
import pyzipper  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Formats  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_archive_encrypt"

PREFIX = "arcenc_test"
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
secret = TMP / f"{PREFIX}_机密.txt"
secret.write_text("这是一份需要密码的内容", encoding="utf-8")
folder = TMP / f"{PREFIX}_目录"
(folder / "子目录").mkdir(parents=True)
(folder / "子目录" / "深层.txt").write_text("deep", encoding="utf-8")


def run_convert(sources, target, preset=None):
    jid = svc.convert(sources, target, preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


print("\n=== 1. 加密 ZIP：AES-256 创建与解压 ===")
job = run_convert([secret, folder], Formats.ZIP, {
    "password": "pw123",
    "output_name": f"{PREFIX}_加密包",
})
out = job.output if job else None
check("多文件/文件夹加密 ZIP 创建完成",
      job is not None and job.status == "done" and out and out.exists(),
      (job.error if job else "") or str(out))
if out and out.exists():
    with zipfile.ZipFile(out) as zf:
        infos = zf.infolist()
    check("条目使用 AES 加密方式（compress_type=99）",
          bool(infos) and all(i.compress_type == 99 for i in infos),
          str([(i.filename, i.compress_type) for i in infos]))
    check("条目带加密标记", all(i.flag_bits & 0x1 for i in infos),
          str([(i.filename, i.flag_bits) for i in infos]))
    with pyzipper.AESZipFile(out) as zf:
        zf.setpassword(b"pw123")
        names = zf.namelist()
        check("加密包内保留中文文件名与子目录",
              any("机密.txt" in n for n in names)
              and any("子目录/深层.txt" in n for n in names), str(names))
        content = zf.read(next(n for n in names if n.endswith("机密.txt")))
        check("密码正确解出原始内容", content.decode("utf-8") == "这是一份需要密码的内容")
    check("密码用后从任务 preset 清除",
          not (job.preset or {}).get("password"), str(job.preset))

job = run_convert([out], Formats.UNZIP, {"password": "pw123"})
check("加密 ZIP 正确密码解压完成",
      job is not None and job.status == "done", job.error if job else "")
job = run_convert([out], Formats.UNZIP, {"password": "bad"})
check("加密 ZIP 错误密码失败且提示可读",
      job is not None and job.status == "failed"
      and "密码错误" in (job.error or ""), str(job.error if job else ""))
job = run_convert([out], Formats.UNZIP)
check("加密 ZIP 无密码失败且提示需要密码",
      job is not None and job.status == "failed"
      and "加密" in (job.error or ""), str(job.error if job else ""))

print("\n=== 2. 普通 ZIP 不因曾支持加密而改变 ===")
plain = run_convert([secret], Formats.ZIP, {"output_name": f"{PREFIX}_普通包"})
plain_out = plain.output if plain else None
check("无密码 ZIP 创建完成",
      plain is not None and plain.status == "done" and plain_out and plain_out.exists(),
      plain.error if plain else "")
if plain_out and plain_out.exists():
    with zipfile.ZipFile(plain_out) as zf:
        info = zf.infolist()[0]
        raw = zf.read(info)
    check("无密码 ZIP 可被标准库直接读取",
          raw.decode("utf-8") == "这是一份需要密码的内容")
    check("无密码条目不加密", not (info.flag_bits & 0x1), str(info.flag_bits))

print("\n=== 3. 加密 7Z：内容 + 头部加密 ===")
job = run_convert([secret, folder], Formats.SEVEN_Z, {
    "password": "pw123",
    "output_name": f"{PREFIX}_加密7z",
})
out7 = job.output if job else None
check("加密 7Z 创建完成",
      job is not None and job.status == "done" and out7 and out7.exists(),
      (job.error if job else "") or str(out7))
if out7 and out7.exists():
    with py7zr.SevenZipFile(out7, "r", password="pw123") as zf:
        names = zf.getnames()
        check("7Z 加密包内容可读",
              any("机密.txt" in n for n in names)
              and any("子目录/深层.txt" in n for n in names), str(names))
    header_locked = False
    try:
        with py7zr.SevenZipFile(out7, "r") as zf:
            zf.getnames()
    except Exception:
        header_locked = True
    check("7Z 头部加密：无密码连文件名都读不到", header_locked)
    job = run_convert([out7], Formats.UNZIP, {"password": "pw123"})
    check("加密 7Z 正确密码解压完成",
          job is not None and job.status == "done", job.error if job else "")
    job = run_convert([out7], Formats.UNZIP, {"password": "bad"})
    check("加密 7Z 错误密码失败且提示可读",
          job is not None and job.status == "failed"
          and "密码错误" in (job.error or ""), str(job.error if job else ""))

print("\n=== 4. 不支持加密的格式明确拒绝 ===")
for target in (Formats.TAR_GZ, Formats.TAR, Formats.GZ):
    job = run_convert([secret], target, {"password": "pw123"})
    check(f"{target.ext} 带密码被拒绝",
          job is not None and job.status == "failed"
          and "不支持加密" in (job.error or ""),
          str(job.error if job else ""))
    if job and job.output:
        check(f"{target.ext} 失败后不残留产物", not job.output.exists(), str(job.output))

# 只清理本测试创建的文件
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
sys.exit(1 if failed else 0)
