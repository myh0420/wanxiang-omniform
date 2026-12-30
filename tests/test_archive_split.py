"""压缩域分卷验收：ZIP / 7Z 分卷创建、命名、拼接解压与错误提示。

覆盖：
- 体积阈值切卷：.001/.002/... 顺序命名，单卷不超过设定大小；
- 第一卷可直接按魔数/命名识别，后续卷按 .zip.NNN / .7z.NNN 识别；
- 分卷拼接后是完整归档，解压内容与原始字节一致；
- 选中非首卷、只有单卷、缺卷时给出可读中文原因。
"""
from __future__ import annotations

import os
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import py7zr  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Formats  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_split"

PREFIX = "split_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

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


print("\n=== 1. 目标与探测 ===")
source = TMP / f"{PREFIX}_数据.bin"
payload = os.urandom(2_500_000)
source.write_bytes(payload)
targets = [t.ext for t in svc.targets_for(source)]
check("普通文件目标含 zip-split", "zip-split" in targets, str(targets))
check("普通文件目标含 7z-split", "7z-split" in targets, str(targets))

for kind, fmt in (("zip", Formats.ZIP_SPLIT), ("7z", Formats.SEVEN_Z_SPLIT)):
    print(f"\n=== 2. {kind.upper()} 分卷创建与解压 ===")
    job = run_convert([source], fmt, preset={"volume_size": 1})
    check(f"{kind} 分卷完成", job is not None and job.status == "done",
          f"{job.status if job else 'no job'} {job.error if job else ''}")
    if not (job and job.status == "done"):
        continue
    out_dir = Path(job.output)
    volumes = sorted(out_dir.glob(f"*.{kind}.*"))
    check("产物是目录", out_dir.is_dir(), str(out_dir))
    check("切出 3 卷", len(volumes) == 3, str([v.name for v in volumes]))
    check("卷名从 .001 连续编号",
          [v.name.rsplit(".", 1)[1] for v in volumes] == ["001", "002", "003"],
          str([v.name for v in volumes]))
    check("每卷不超过 1 MB",
          all(v.stat().st_size <= 1024 * 1024 for v in volumes),
          str([v.stat().st_size for v in volumes]))
    magic = b"PK\x03\x04" if kind == "zip" else b"7z\xbc\xaf\x27\x1c"
    check("第一卷有完整归档头",
          bool(volumes) and volumes[0].read_bytes()[:len(magic)] == magic)

    first = volumes[0]
    check("第一卷识别为对应归档格式",
          svc.detector.detect(first).ext == kind,
          str(svc.detector.detect(first)))
    if len(volumes) > 1:
        follow = svc.detector.detect(volumes[1])
        check("后续卷按命名识别为对应归档格式",
              follow.ext == kind and follow.category == "archive", str(follow))

    extract = run_convert([first], Formats.UNZIP)
    check("从第一卷解压完成",
          extract is not None and extract.status == "done",
          f"{extract.status if extract else 'no job'} {extract.error if extract else ''}")
    if extract and extract.status == "done":
        restored = list(Path(extract.output).rglob("*.bin"))
        check("解压得到原文件", len(restored) == 1, str(restored))
        check("解压内容与原始字节一致",
              bool(restored) and restored[0].read_bytes() == payload)

    # 拼接后的完整归档必须能被标准库 / py7zr 独立打开
    joined = TMP / f"{PREFIX}.{kind}"
    with open(joined, "wb") as wf:
        for volume in volumes:
            wf.write(volume.read_bytes())
    if kind == "zip":
        with zipfile.ZipFile(joined) as zf:
            check("拼接后 ZIP 可读且含原条目", zf.namelist() == [source.name],
                  str(zf.namelist()))
    else:
        with py7zr.SevenZipFile(joined, "r") as zf:
            check("拼接后 7Z 可读且含原条目", zf.getnames() == [source.name],
                  str(zf.getnames()))

print("\n=== 3. 非首卷与缺卷提示 ===")
zip_dir = next(OUT.glob(f"{PREFIX}_数据-volumes"), None)
if zip_dir:
    second = sorted(zip_dir.glob("*.zip.*"))[1]
    job = run_convert([second], Formats.UNZIP)
    check("选第二卷解压失败", job is not None and job.status == "failed",
          str(job.status if job else "no job"))
    if job:
        check("第二卷提示选择第一卷",
              bool(job.error) and "第一卷" in job.error and "Traceback" not in job.error,
              str(job.error))

    lone = TMP / f"{PREFIX}_孤立.zip.001"
    lone.write_bytes(b"PK\x03\x04" + b"\x00" * 64)
    job = run_convert([lone], Formats.UNZIP)
    check("只有一卷时明确拒绝", job is not None and job.status == "failed",
          str(job.status if job else "no job"))
    if job:
        check("单卷提示需要 .002",
              bool(job.error) and ".002" in job.error and "Traceback" not in job.error,
              str(job.error))

    gap_dir = TMP / f"{PREFIX}_缺卷"
    gap_dir.mkdir(parents=True, exist_ok=True)
    gap_vols = sorted(zip_dir.glob("*.zip.*"))
    if len(gap_vols) >= 3:
        for vol in (gap_vols[0], gap_vols[2]):
            shutil.copy2(vol, gap_dir / vol.name)
        job = run_convert([gap_dir / gap_vols[0].name], Formats.UNZIP)
        check("中间缺卷时明确拒绝", job is not None and job.status == "failed",
              str(job.status if job else "no job"))
        if job:
            check("中间缺卷指出缺失卷号",
                  bool(job.error) and "缺少第 2 卷" in job.error
                  and "Traceback" not in job.error,
                  str(job.error))

print("\n=== 4. 体积参数钳制 ===")
job = run_convert([source], Formats.ZIP_SPLIT, preset={"volume_size": 0})
check("volume_size=0 被钳到 1 MB 仍可完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
if job and job.status == "done":
    vols = sorted(Path(job.output).glob("*.zip.*"))
    check("0 值不产生超小卷或空卷",
          all(v.stat().st_size > 0 for v in vols) and len(vols) >= 2,
          str([v.stat().st_size for v in vols]))

for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
sys.exit(1 if failed else 0)
