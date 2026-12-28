"""产物抽检（1.64.0）：验「能不能打开、有没有内容」，验不出来就放行。

钉住的是口径本身：真产物必须通过；空文件、缺成员的 Office 包、坏 JSON
必须报出来；目录产物要么有非空条目要么报空。校验器自己不抛异常——
抛了就说明「校验把好产物判成坏了」，那是比漏报更糟的错。
"""

from __future__ import annotations

import json
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from infrastructure.verify import verify_output  # noqa: E402

checks = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global checks
    checks += 1
    if not ok:
        raise AssertionError(f"{label}：{detail}")
    print(f"  ✓ {label}")


def make_pdf(path: Path) -> None:
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "hello", fontname="china-s")
    doc.save(str(path))
    doc.close()


def make_office(path: Path, member: str) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(member, "<x/>")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="omniform-verify-"))

    # 1. 真 PDF 通过；0 字节 PDF 报空；假 PDF 报结构坏
    pdf = tmp / "ok.pdf"
    make_pdf(pdf)
    check("真 PDF 通过", verify_output(pdf, "pdf", "document") == (None, {}),
          verify_output(pdf, "pdf", "document"))

    empty = tmp / "empty.pdf"
    empty.write_bytes(b"")
    check("0 字节产物报空", verify_output(empty, "pdf", "document")[0] == "verify.empty",
          verify_output(empty, "pdf", "document"))

    broken = tmp / "broken.pdf"
    broken.write_bytes(b"not a pdf at all")
    code = verify_output(broken, "pdf", "document")[0]
    check("假 PDF 报结构坏", code == "verify.broken", code)

    # 2. Office 包：必需成员在就通过；缺了就报坏
    good_docx = tmp / "good.docx"
    make_office(good_docx, "word/document.xml")
    check("完整 docx 通过", verify_output(good_docx, "docx", "document") == (None, {}),
          verify_output(good_docx, "docx", "document"))

    bad_docx = tmp / "bad.docx"
    make_office(bad_docx, "ppt/presentation.xml")
    code = verify_output(bad_docx, "docx", "document")[0]
    check("缺 word/document.xml 的 docx 报坏", code == "verify.broken", code)

    good_xlsx = tmp / "good.xlsx"
    make_office(good_xlsx, "xl/workbook.xml")
    check("完整 xlsx 通过", verify_output(good_xlsx, "xlsx", "data") == (None, {}),
          verify_output(good_xlsx, "xlsx", "data"))

    empty_zip = tmp / "empty.zip"
    with zipfile.ZipFile(empty_zip, "w"):
        pass
    code = verify_output(empty_zip, "zip", "archive")[0]
    check("空压缩包报空容器", code == "verify.empty_container", code)

    # 3. 图片：真图通过（走 PIL 解码，截断图会被抓出来）
    from PIL import Image

    png = tmp / "ok.png"
    Image.new("RGB", (12, 8), "white").save(png)
    check("真 PNG 通过", verify_output(png, "png", "image") == (None, {}),
          verify_output(png, "png", "image"))

    # 4. 结构化文本：坏 JSON 报坏、空文本报空、正常 JSON 通过
    bad_json = tmp / "bad.json"
    bad_json.write_text('{"a": 1,,}', encoding="utf-8")
    code = verify_output(bad_json, "json", "data")[0]
    check("坏 JSON 报坏", code == "verify.broken", code)

    blank = tmp / "blank.txt"
    blank.write_text("   \n  ", encoding="utf-8")
    check("纯空白文本报空", verify_output(blank, "txt", "document")[0] == "verify.empty",
          verify_output(blank, "txt", "document"))

    ok_json = tmp / "ok.json"
    ok_json.write_text(json.dumps({"a": 1}), encoding="utf-8")
    check("正常 JSON 通过", verify_output(ok_json, "json", "data") == (None, {}),
          verify_output(ok_json, "json", "data"))

    # 5. 目录产物：空目录报空；有 0 字节条目报空；正常目录通过
    empty_dir = tmp / "empty-dir"
    empty_dir.mkdir()
    check("空目录报空", verify_output(empty_dir, "zip", "archive")[0] == "verify.empty",
          verify_output(empty_dir, "zip", "archive"))

    zero_dir = tmp / "zero-dir"
    zero_dir.mkdir()
    (zero_dir / "a.txt").write_bytes(b"")
    check("目录里 0 字节文件报空",
          verify_output(zero_dir, "zip", "archive")[0] == "verify.empty",
          verify_output(zero_dir, "zip", "archive"))

    ok_dir = tmp / "ok-dir"
    ok_dir.mkdir()
    (ok_dir / "a.txt").write_text("x", encoding="utf-8")
    check("正常目录通过", verify_output(ok_dir, "zip", "archive") == (None, {}))

    # 6. 不存在 / 未知扩展名：前者报缺失，后者放行（不认识就别说话）
    missing = tmp / "gone.mp4"
    check("不存在的产物报缺失",
          verify_output(missing, "mp4", "media")[0] == "verify.missing",
          verify_output(missing, "mp4", "media"))

    odd = tmp / "odd.xyz"
    odd.write_text("whatever", encoding="utf-8")
    check("未知扩展名放行", verify_output(odd, "xyz", "") == (None, {}),
          verify_output(odd, "xyz", ""))

    print(f"\ntest_verify：{checks} 项通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
