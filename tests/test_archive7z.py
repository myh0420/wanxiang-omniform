"""压缩域 7Z 支持验收：魔数识别、目标过滤、压缩/解压往返、安全与错误路径。

覆盖：
- 7z 魔数识别（不信任扩展名）、targets_for 目标过滤；
- 文件夹/多文件/相对路径压缩 → 7Z，中文名、嵌套、空目录；
- 解压：单顶层自动剥离、Mac 元数据剥离、路径穿越拦截；
- 加密包、损坏包给出可读中文错误；产物清理只动本测试前缀文件。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import py7zr  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from application.events import Events  # noqa: E402,F401
from bootstrap import build_service  # noqa: E402
from domain.model import Formats  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_7z"

PREFIX = "sevenz_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

# 只清理本测试自建前缀的残留，不碰用户产物
shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)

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


print("\n=== 1. 魔数识别（不信任扩展名）与目标过滤 ===")
sample_dir = TMP / f"{PREFIX}_素材"
(sample_dir / "子目录").mkdir(parents=True)
(sample_dir / "空目录").mkdir()
(sample_dir / "中文名.txt").write_text("你好，万象", encoding="utf-8")
(sample_dir / "子目录" / "深层.txt").write_text("深层内容", encoding="utf-8")
(sample_dir / "子目录" / "数据.bin").write_bytes(bytes(range(256)) * 4)

detector = HeaderDetector()
folder_targets = [t.ext for t in svc.targets_for(sample_dir)]
check("文件夹可压缩目标含 7z", "7z" in folder_targets, str(folder_targets))
check("文件夹目标仍含 zip/tar 系列",
      all(e in folder_targets for e in ("zip", "tar", "tar.gz", "tar.xz")),
      str(folder_targets))

print("\n=== 2. 文件夹 → 7Z：压缩产物与内容 ===")
job = run_convert([sample_dir], Formats.SEVEN_Z)
check("文件夹压缩为 7z 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
sevenz_path = job.output if job and job.status == "done" else None
check("产物扩展名为 .7z",
      sevenz_path is not None and sevenz_path.suffix == ".7z" and sevenz_path.exists(),
      str(sevenz_path))
if sevenz_path and sevenz_path.exists():
    check("产物非空且有 7z 魔数",
          sevenz_path.stat().st_size > 0
          and sevenz_path.read_bytes()[:6] == b"7z\xbc\xaf\x27\x1c")
    with py7zr.SevenZipFile(sevenz_path, "r") as zf:
        names = zf.getnames()
    check("条目保留顶层文件夹", f"{PREFIX}_素材/中文名.txt" in names, str(names))
    check("条目保留子目录中文名", f"{PREFIX}_素材/子目录/深层.txt" in names, str(names))
    check("条目保留空目录", f"{PREFIX}_素材/空目录" in names, str(names))
    renamed = TMP / f"{PREFIX}_改名文件.dat"
    shutil.copyfile(sevenz_path, renamed)
    fmt = detector.detect(renamed)
    check("改名为 .dat 后仍按魔数识别为 7z",
          fmt.ext == "7z" and fmt.category == "archive", str(fmt))
    targets_7z = [t.ext for t in svc.targets_for(sevenz_path)]
    check("7z 源只提供 unzip 目标", targets_7z == ["unzip"], str(targets_7z))

print("\n=== 3. 解压 7Z：还原内容、中文名、空目录、单顶层剥离 ===")
job = run_convert([renamed], Formats.UNZIP)
check("7z 解压完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
un_dir = job.output if job and job.status == "done" else None
check("解压产物是目录", un_dir is not None and un_dir.is_dir(), str(un_dir))
if un_dir and un_dir.is_dir():
    check("中文文件内容还原",
          (un_dir / "中文名.txt").read_text(encoding="utf-8") == "你好，万象")
    check("子目录深层文件还原",
          (un_dir / "子目录" / "深层.txt").read_text(encoding="utf-8") == "深层内容")
    check("二进制文件字节一致",
          (un_dir / "子目录" / "数据.bin").read_bytes() == bytes(range(256)) * 4)
    check("空目录还原", (un_dir / "空目录").is_dir())
    check("单顶层目录被剥离（无同名双层嵌套）",
          not (un_dir / f"{PREFIX}_素材").exists())

print("\n=== 4. 多文件压缩 → 7Z 与相对路径保留 ===")
f1 = TMP / f"{PREFIX}_one.txt"
f2 = TMP / f"{PREFIX}_two.txt"
f1.write_text("one", encoding="utf-8")
f2.write_text("two", encoding="utf-8")
job = run_convert([f1, f2], Formats.SEVEN_Z)
check("多文件压缩为 7z 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    with py7zr.SevenZipFile(job.output, "r") as zf:
        names = sorted(zf.getnames())
    check("多文件各自成条目", names == [f"{PREFIX}_one.txt", f"{PREFIX}_two.txt"], str(names))

rel_out = OUT / f"{PREFIX}_rel.7z"
rel_out.unlink(missing_ok=True)
g1 = TMP / "资料" / "甲.txt"
g2 = TMP / "资料" / "乙.txt"
g1.parent.mkdir(parents=True, exist_ok=True)
g1.write_text("甲", encoding="utf-8")
g2.write_text("乙", encoding="utf-8")
job = run_convert(
    [g1, g2], Formats.SEVEN_Z,
    preset={"relative_paths": {str(g1): "资料/甲.txt", str(g2): "资料/乙.txt"},
            "output_name": f"{PREFIX}_rel"},
)
check("带相对路径的 7z 压缩完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    check("output_name 生效", job.output.name == f"{PREFIX}_rel.7z", job.output.name)
    with py7zr.SevenZipFile(job.output, "r") as zf:
        names = sorted(zf.getnames())
    check("相对路径写入条目", names == ["资料/乙.txt", "资料/甲.txt"], str(names))

print("\n=== 5. 安全：路径穿越拦截与 Mac 元数据剥离 ===")
slip = TMP / f"{PREFIX}_slip.7z"
with py7zr.SevenZipFile(slip, "w") as zf:
    zf.write(f1, arcname="../sevenz_test_evil.txt")
    zf.write(f2, arcname="safe.txt")
job = run_convert([slip], Formats.UNZIP)
check("含穿越条目的 7z 仍解出安全条目", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    check("穿越文件未落盘", not (job.output.parent / "sevenz_test_evil.txt").exists())
    check("安全条目正常解出", (job.output / "safe.txt").read_text(encoding="utf-8") == "two")

mac = TMP / f"{PREFIX}_mac.7z"
with py7zr.SevenZipFile(mac, "w") as zf:
    zf.write(f1, arcname="__MACOSX/x")
    zf.write(f1, arcname=".DS_Store")
    zf.write(f1, arcname="._doc.txt")
    zf.write(f1, arcname="doc.txt")
job = run_convert([mac], Formats.UNZIP)
check("含 Mac 元数据的 7z 解压完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    files = sorted(p.name for p in job.output.rglob("*") if p.is_file())
    check("Mac 元数据被剥离，仅留真实文件", files == ["doc.txt"], str(files))

print("\n=== 6. 失败路径：加密包、损坏包给出可读中文原因 ===")
enc = TMP / f"{PREFIX}_enc.7z"
with py7zr.SevenZipFile(enc, "w", password="pw") as zf:
    zf.write(f1, arcname="secret.txt")
job = run_convert([enc], Formats.UNZIP)
check("内容加密 7z 无密码解压失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("加密错误提示可读（含“加密”）",
          bool(job.error) and "加密" in job.error, str(job.error))

henc = TMP / f"{PREFIX}_henc.7z"
with py7zr.SevenZipFile(henc, "w", password="pw", header_encryption=True) as zf:
    zf.write(f1, arcname="secret.txt")
job = run_convert([henc], Formats.UNZIP)
check("头部加密 7z 无密码解压失败", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("头部加密错误提示含“加密”",
          bool(job.error) and "加密" in job.error, str(job.error))

bad = TMP / f"{PREFIX}_bad.7z"
bad.write_bytes(b"7z\xbc\xaf\x27\x1c" + b"\x00garbage-not-a-real-archive" * 4)
job = run_convert([bad], Formats.UNZIP)
check("损坏 7z 解压失败而非崩溃", job is not None and job.status == "failed",
      f"{job.status if job else 'no job'}")
if job:
    check("损坏包错误提示可读（含“7Z”）",
          bool(job.error) and "7Z" in job.error and "Traceback" not in job.error,
          str(job.error))

print("\n=== 7. 压缩等级预设与重名冲突 ===")
job = run_convert([sample_dir], Formats.SEVEN_Z, preset={"compress_level": 1})
check("compress_level=1 压缩完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    check("同名再压自动加 -1 不覆盖",
          job.output.name == f"{PREFIX}_素材-1.7z", job.output.name)
    with py7zr.SevenZipFile(job.output, "r") as zf:
        check("低等级产物仍可读", f"{PREFIX}_素材/中文名.txt" in zf.getnames())

print("\n=== 8. 解压后同名目录冲突自动加 -1 ===")
job = run_convert([sevenz_path], Formats.UNZIP)
check("首次解压目录用包名",
      job is not None and job.status == "done" and job.output.name == f"{PREFIX}_素材",
      f"{job.status if job else 'no job'} {job.output.name if job and job.output else ''}")
job = run_convert([sevenz_path], Formats.UNZIP)
check("重复解压完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    check("同名解压目录自动加 -1",
          job.output.name == f"{PREFIX}_素材-1", job.output.name)

# 只清理本测试创建的产物
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
sys.exit(1 if failed else 0)
