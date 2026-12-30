"""Office 文本型文档 → PDF，以及单文件 gz/xz/bz2 压缩验收。

Office 部分覆盖不依赖第三方 Office 库的 txt/rtf/html（真实走 LibreOffice），
压缩部分覆盖流式压缩与 tar.bz2，并验证解压回环。
"""
from __future__ import annotations

import bz2
import gzip
import lzma
import shutil
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import ARCHIVE, DOCUMENT, Format, Formats  # noqa: E402
from infrastructure.engines.manager import find_soffice  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_office_archive"

PREFIX = "oa_test"

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


def convert(svc, sources, target):
    jid = svc.convert(sources, target)
    svc.wait_all()
    job = svc.status(jid)
    return job


def main() -> int:
    svc = build_service()

    print("=== 1. Office 文本型文档 → PDF ===")
    if not find_soffice():
        print("  SKIP  未找到 LibreOffice，跳过 Office 部分")
    else:
        txt = TMP / f"{PREFIX}_说明.txt"
        txt.write_text("万象格式转换\n第二行中文内容\n", encoding="utf-8")
        check("txt 识别为文档", svc.detector.detect(txt).category == DOCUMENT)
        job = convert(svc, [txt], Format("pdf", DOCUMENT))
        check("TXT → PDF 成功", job is not None and job.status == "done",
              f"{job.status if job else '?'} {job.error if job else ''}")
        if job and job.status == "done" and job.output:
            check("产物为 PDF",
                  job.output.exists() and job.output.read_bytes()[:5] == b"%PDF-",
                  str(job.output))

        job = convert(svc, [txt], Format("docx", DOCUMENT))
        check("TXT → DOCX 成功", job is not None and job.status == "done",
              f"{job.status if job else '?'} {job.error if job else ''}")
        if job and job.status == "done" and job.output:
            check("DOCX 产物扩展名正确",
                  job.output.suffix.lower() == ".docx", str(job.output))
            import zipfile
            with zipfile.ZipFile(job.output) as zf:
                check("DOCX 内含 word/document.xml",
                      "word/document.xml" in zf.namelist(),
                      str(zf.namelist()[:5]))

        rtf = TMP / f"{PREFIX}_说明.rtf"
        rtf.write_text(
            r"{\rtf1\ansi\deff0 {\fonttbl {\f0 SimSun;}}"
            r"\f0\fs24 Hello Office\par 第二行\par}",
            encoding="utf-8",
        )
        job = convert(svc, [rtf], Format("pdf", DOCUMENT))
        check("RTF → PDF 成功", job is not None and job.status == "done",
              f"{job.status if job else '?'} {job.error if job else ''}")

        html = TMP / f"{PREFIX}_说明.html"
        html.write_text(
            "<!doctype html><html><meta charset='utf-8'><body>"
            "<h1>标题</h1><p>正文内容</p></body></html>",
            encoding="utf-8",
        )
        job = convert(svc, [html], Format("pdf", DOCUMENT))
        check("HTML → PDF 成功", job is not None and job.status == "done",
              f"{job.status if job else '?'} {job.error if job else ''}")

    print("\n=== 2. 单文件 gz / xz / bz2 ===")
    stream_src = TMP / f"{PREFIX}_流式.txt"
    payload = "万象压缩测试\n" * 100
    stream_src.write_text(payload, encoding="utf-8")
    stream_targets = {t.ext for t in svc.targets_for(stream_src)}
    check("目标列表含 gz/xz/bz2/tar.bz2",
          {"gz", "xz", "bz2", "tar.bz2"} <= stream_targets, str(stream_targets))

    readers = {"gz": gzip.decompress, "xz": lzma.decompress, "bz2": bz2.decompress}
    for ext, reader in readers.items():
        job = convert(svc, [stream_src], Format(ext, ARCHIVE))
        check(f"{ext} 压缩成功", job is not None and job.status == "done",
              f"{job.status if job else '?'} {job.error if job else ''}")
        if job and job.status == "done" and job.output:
            check(f"{ext} 保留原文件名前缀",
                  job.output.name == f"{PREFIX}_流式.txt.{ext}", job.output.name)
            try:
                restored = reader(job.output.read_bytes()).decode("utf-8")
            except Exception as exc:  # noqa: BLE001
                restored = f"<解压失败 {exc}>"
            check(f"{ext} 解压内容一致",
                  restored.replace("\r\n", "\n") == payload, restored[:40])

    print("\n=== 3. tar.bz2（多文件）===")
    second = TMP / f"{PREFIX}_第二个.txt"
    second.write_text("第二个文件", encoding="utf-8")
    job = convert(svc, [stream_src, second], Formats.TAR_BZ2)
    check("tar.bz2 压缩成功", job is not None and job.status == "done",
          f"{job.status if job else '?'} {job.error if job else ''}")
    if job and job.status == "done" and job.output:
        with tarfile.open(job.output, "r:bz2") as tf:
            names = tf.getnames()
        check("tar.bz2 含两个文件",
              any(n.endswith(stream_src.name) for n in names)
              and any(n.endswith(second.name) for n in names), str(names))

    print("\n=== 4. 多文件流压缩拒绝 ===")
    job = convert(svc, [stream_src, second], Formats.GZ)
    check("多文件 → gz 被拒绝",
          job is not None and job.status == "failed", str(job.status if job else "?"))
    check("拒绝原因可读", bool(job and job.error and "单个" in job.error),
          job.error if job else "")

    shutil.rmtree(TMP, ignore_errors=True)
    for p in OUT.glob(f"{PREFIX}*"):
        if p.is_file():
            p.unlink()

    print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
