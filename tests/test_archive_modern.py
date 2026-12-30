"""现代压缩格式验收：Zstandard（zst / tar.zst）与 Brotli（br）。

Zstandard 依赖 Python 3.14+ 内置 compression.zstd；旧解释器跳过本套件。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import ARCHIVE, Format  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402

try:
    from compression import zstd  # noqa: F401
    HAVE_ZSTD = True
except ImportError:
    HAVE_ZSTD = False
try:
    import brotli  # noqa: F401
    HAVE_BROTLI = True
except ImportError:
    HAVE_BROTLI = False
try:
    import lz4.frame  # noqa: F401
    HAVE_LZ4 = True
except ImportError:
    HAVE_LZ4 = False

if not HAVE_ZSTD and not HAVE_BROTLI and not HAVE_LZ4:
    print("SKIP: 当前环境没有 zstd / brotli / lz4")
    sys.exit(0)

TMP = ROOT / ".runtime" / "temp" / "test_archive_modern"

PREFIX = "modern_test_"
TMP.mkdir(parents=True, exist_ok=True)

for p in TMP.glob("*"):
    if p.is_file() or p.is_dir():
        shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_file() or p.is_dir():
        shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink()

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
detector = HeaderDetector()


def convert(source: Path, target: str) -> tuple[object, str | None]:
    jid = svc.convert_one(source, Format(target, ARCHIVE))
    svc.wait_all()
    job = svc.status(jid)
    return job, (job.error if job is not None else None)


def only_file(root: Path) -> Path | None:
    files = [p for p in root.rglob("*") if p.is_file()]
    return files[0] if len(files) == 1 else None


src = TMP / f"{PREFIX}note.txt"
payload = "万象 Zstandard 与 Brotli 测试\n" * 100
src.write_text(payload, encoding="utf-8")

if HAVE_ZSTD:
    print("=== 1. Zstandard 单文件 ===")
    job, err = convert(src, "zst")
    check("zst 压缩成功", job.status == "done" and job.output, err or "")
    if job.status == "done" and job.output:
        raw = job.output.read_bytes()
        check("zst 魔数正确", raw[:4] == b"\x28\xb5\x2f\xfd", raw[:4].hex())
        check("单文件保留原文件名", job.output.name == f"{PREFIX}note.txt.zst",
              job.output.name)
        check("detector 识别 zst",
              detector.detect(job.output).ext == "zst",
              str(detector.detect(job.output)))

        out, err = convert(job.output, "unzip")
        check("zst 解压成功", out.status == "done" and out.output, err or "")
        if out.status == "done" and out.output:
            target = only_file(out.output)
            check("解压出唯一文件", target is not None, str(out.output))
            if target:
                check("zst 内容一致", target.read_text(encoding="utf-8") == payload,
                      target.name)

    print("=== 2. tar.zst 归档 ===")
    job, err = convert(src, "tar.zst")
    check("tar.zst 压缩成功", job.status == "done" and job.output, err or "")
    if job.status == "done" and job.output:
        check("tar.zst 魔数正确",
              job.output.read_bytes()[:4] == b"\x28\xb5\x2f\xfd", "")
        check("detector 识别 tar.zst",
              detector.detect(job.output).ext == "tar.zst",
              str(detector.detect(job.output)))
        out, err = convert(job.output, "unzip")
        check("tar.zst 解压成功", out.status == "done" and out.output, err or "")
        if out.status == "done" and out.output:
            target = only_file(out.output)
            check("tar.zst 内容一致",
                  target is not None
                  and target.read_text(encoding="utf-8") == payload,
                  str(target))

    print("=== 3. 改名的 tar.zst 仍按 tar 解 ===")
    tar_zst = OUT / f"{PREFIX}note.tar.zst"
    renamed = TMP / f"{PREFIX}renamed.zst"
    if tar_zst.exists():
        shutil.copyfile(tar_zst, renamed)
        check("改名后 detector 只看到 zst",
              detector.detect(renamed).ext == "zst",
              str(detector.detect(renamed)))
        out, err = convert(renamed, "unzip")
        check("按内容识别为 tar 并解压", out.status == "done" and out.output, err or "")
        if out.status == "done" and out.output:
            check("改名包内容仍正确",
                  (only_file(out.output) or Path("/nonexistent")).read_text(
                      encoding="utf-8") == payload, str(out.output))
    else:
        check("tar.zst 产物存在", False, "前置压缩未产出")

if HAVE_BROTLI:
    print("=== 4. Brotli 单文件 ===")
    job, err = convert(src, "br")
    check("br 压缩成功", job.status == "done" and job.output, err or "")
    if job.status == "done" and job.output:
        check("br 保留原文件名", job.output.name == f"{PREFIX}note.txt.br",
              job.output.name)
        check("detector 按扩展名识别 br",
              detector.detect(job.output).ext == "br",
              str(detector.detect(job.output)))
        out, err = convert(job.output, "unzip")
        check("br 解压成功", out.status == "done" and out.output, err or "")
        if out.status == "done" and out.output:
            target = only_file(out.output)
            check("br 内容一致",
                  target is not None
                  and target.read_text(encoding="utf-8") == payload,
                  str(target))

print("=== 5. 边界：中文名、空文件、损坏包、目录与压缩炸弹 ===")
if HAVE_ZSTD:
    cn = TMP / f"{PREFIX}中文 报告.txt"
    cn.write_text("中文文件名与内容", encoding="utf-8")
    job, err = convert(cn, "zst")
    check("zst 中文文件名压缩成功", job.status == "done" and job.output, err or "")
    if job.status == "done" and job.output:
        out, err = convert(job.output, "unzip")
        target = only_file(out.output) if out.status == "done" else None
        check("zst 中文文件名还原",
              target is not None and target.name == f"{PREFIX}中文 报告.txt",
              str(target))
        check("zst 中文内容还原",
              target is not None
              and target.read_text(encoding="utf-8") == "中文文件名与内容", "")

    empty = TMP / f"{PREFIX}空文件.bin"
    empty.write_bytes(b"")
    job, err = convert(empty, "zst")
    check("zst 空文件压缩成功", job.status == "done" and job.output, err or "")
    if job.status == "done" and job.output:
        out, err = convert(job.output, "unzip")
        target = only_file(out.output) if out.status == "done" else None
        check("zst 空文件解压为空", target is not None and target.read_bytes() == b"",
              err or "")

    good = OUT / f"{PREFIX}note.txt.zst"
    broken = TMP / "broken.zst"
    broken.write_bytes(good.read_bytes()[:12] + b"not-a-zstd-frame")
    out, err = convert(broken, "unzip")
    check("损坏 zst 失败且原因可读",
          out is not None and out.status == "failed" and bool(err)
          and "Traceback" not in str(err), str(err))

    folder = TMP / f"{PREFIX}资料包"
    (folder / "子目录").mkdir(parents=True)
    (folder / "子目录" / "说明.txt").write_text("目录内容", encoding="utf-8")
    (folder / "空目录").mkdir()
    jid = svc.convert([folder], Format("tar.zst", ARCHIVE))
    svc.wait_all()
    arch = svc.status(jid)
    check("tar.zst 目录压缩成功", arch is not None and arch.status == "done",
          arch.error if arch else "no job")
    if arch is not None and arch.status == "done" and arch.output:
        out, err = convert(arch.output, "unzip")
        check("tar.zst 目录解压成功", out.status == "done" and out.output, err or "")
        if out.status == "done" and out.output:
            check("tar.zst 保留中文子目录与内容",
                  (out.output / "子目录" / "说明.txt").read_text(encoding="utf-8")
                  == "目录内容", str(out.output))
            check("tar.zst 保留空目录",
                  (out.output / "空目录").is_dir(), str(out.output))

    import infrastructure.engines.archive as archive_engine

    big = TMP / f"{PREFIX}big.txt"
    big.write_text("压缩炸弹防护" * 20000, encoding="utf-8")
    job, err = convert(big, "tar.zst")
    if job.status == "done" and job.output:
        old_limit = archive_engine.MAX_EXTRACT_BYTES
        archive_engine.MAX_EXTRACT_BYTES = 1024
        try:
            out, err = convert(job.output, "unzip")
            check("tar.zst 解压体积超限中止",
                  out.status == "failed" and "压缩炸弹" in str(err), str(err))
        finally:
            archive_engine.MAX_EXTRACT_BYTES = old_limit
    else:
        check("tar.zst 炸弹样本压缩成功", False, err or "")

if HAVE_BROTLI:
    empty = TMP / f"{PREFIX}空文件.bin"
    if not empty.exists():
        empty.write_bytes(b"")
    job, err = convert(empty, "br")
    check("br 空文件压缩成功", job.status == "done" and job.output, err or "")
    if job.status == "done" and job.output:
        out, err = convert(job.output, "unzip")
        target = only_file(out.output) if out.status == "done" else None
        check("br 空文件解压为空", target is not None and target.read_bytes() == b"",
              err or "")

    good = OUT / f"{PREFIX}note.txt.br"
    broken = TMP / "broken.br"
    broken.write_bytes(good.read_bytes()[:12] + b"not-brotli")
    out, err = convert(broken, "unzip")
    check("损坏 br 失败且原因可读",
          out is not None and out.status == "failed" and bool(err)
          and "Traceback" not in str(err), str(err))

if HAVE_LZ4:
    print("=== 5b. LZ4 单文件 ===")
    job, err = convert(src, "lz4")
    check("lz4 压缩成功", job.status == "done" and job.output, err or "")
    if job.status == "done" and job.output:
        check("lz4 魔数正确", job.output.read_bytes()[:4] == b"\x04\x22\x4d\x18",
              job.output.read_bytes()[:4].hex())
        check("lz4 保留原文件名", job.output.name == f"{PREFIX}note.txt.lz4",
              job.output.name)
        check("detector 识别 lz4",
              detector.detect(job.output).ext == "lz4",
              str(detector.detect(job.output)))
        out, err = convert(job.output, "unzip")
        check("lz4 解压成功", out.status == "done" and out.output, err or "")
        if out.status == "done" and out.output:
            target = only_file(out.output)
            check("lz4 内容一致",
                  target is not None
                  and target.read_text(encoding="utf-8") == payload,
                  str(target))

        renamed = TMP / f"{PREFIX}renamed-lz4.bin"
        shutil.copyfile(job.output, renamed)
        check("改名后仍按魔数识别 lz4",
              detector.detect(renamed).ext == "lz4",
              str(detector.detect(renamed)))
        out, err = convert(renamed, "unzip")
        check("改名 lz4 仍可解压", out.status == "done" and out.output, err or "")

    cn = TMP / f"{PREFIX}中文 lz4.txt"
    cn.write_text("LZ4 中文内容", encoding="utf-8")
    job, err = convert(cn, "lz4")
    check("lz4 中文名压缩成功", job.status == "done" and job.output, err or "")
    if job.status == "done" and job.output:
        out, err = convert(job.output, "unzip")
        target = only_file(out.output) if out.status == "done" else None
        check("lz4 中文名还原",
              target is not None and target.name == f"{PREFIX}中文 lz4.txt",
              str(target))
        check("lz4 中文内容还原",
              target is not None
              and target.read_text(encoding="utf-8") == "LZ4 中文内容", "")

    empty = TMP / f"{PREFIX}lz4空.bin"
    empty.write_bytes(b"")
    job, err = convert(empty, "lz4")
    check("lz4 空文件压缩成功", job.status == "done" and job.output, err or "")
    if job.status == "done" and job.output:
        out, err = convert(job.output, "unzip")
        target = only_file(out.output) if out.status == "done" else None
        check("lz4 空文件解压为空",
              target is not None and target.read_bytes() == b"", err or "")

    good = OUT / f"{PREFIX}note.txt.lz4"
    if good.exists():
        broken = TMP / "broken.lz4"
        broken.write_bytes(good.read_bytes()[:10] + b"not-lz4-frame")
        out, err = convert(broken, "unzip")
        check("损坏 lz4 失败且原因可读",
              out is not None and out.status == "failed" and bool(err)
              and "Traceback" not in str(err), str(err))

        import infrastructure.engines.archive as archive_engine
        big = TMP / f"{PREFIX}lz4炸弹.txt"
        big.write_text("LZ4 压缩炸弹防护" * 20000, encoding="utf-8")
        job, err = convert(big, "lz4")
        if job.status == "done" and job.output:
            old_limit = archive_engine.MAX_EXTRACT_BYTES
            archive_engine.MAX_EXTRACT_BYTES = 1024
            try:
                out, err = convert(job.output, "unzip")
                check("lz4 解压体积超限中止",
                      out.status == "failed" and "压缩炸弹" in str(err), str(err))
            finally:
                archive_engine.MAX_EXTRACT_BYTES = old_limit
        else:
            check("lz4 炸弹样本压缩成功", False, err or "")

print("=== 6. 目标能力与加密限制 ===")
targets = {t.ext for t in svc.targets_for(src)}
expected = set()
if HAVE_ZSTD:
    expected |= {"zst", "tar.zst"}
if HAVE_BROTLI:
    expected |= {"br"}
if HAVE_LZ4:
    expected |= {"lz4"}
check("文件源目标含现代压缩格式", expected <= targets, str(targets))

if HAVE_ZSTD:
    job, err = convert(src, "zst")
    if job.status == "done":
        check("zst 可作为解压源",
              "unzip" in {t.ext for t in svc.targets_for(job.output)},
              "")

    jid = svc.convert_one(src, Format("zst", ARCHIVE),
                          preset={"password": "x"})
    svc.wait_all()
    enc = svc.status(jid)
    check("zst 加密被明确拒绝",
          enc is not None and enc.status == "failed"
          and "不支持加密" in (enc.error or ""), str(enc.error if enc else ""))

if HAVE_LZ4:
    job, err = convert(src, "lz4")
    if job.status == "done" and job.output:
        check("lz4 可作为解压源",
              "unzip" in {t.ext for t in svc.targets_for(job.output)}, "")
    jid = svc.convert_one(src, Format("lz4", ARCHIVE), preset={"password": "x"})
    svc.wait_all()
    enc = svc.status(jid)
    check("lz4 加密被明确拒绝",
          enc is not None and enc.status == "failed"
          and "不支持加密" in (enc.error or ""), str(enc.error if enc else ""))

for p in OUT.glob(f"{PREFIX}*"):
    if p.is_file():
        p.unlink()
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
shutil.rmtree(TMP, ignore_errors=True)

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
