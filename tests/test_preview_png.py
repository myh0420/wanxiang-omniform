# -*- coding: utf-8 -*-
"""预览页图改成可要 PNG（1.66.1）：为「存本页」提供无损单页图。

覆盖三件事：
1. render_pdf_page 的 fmt 分支：默认仍是 JPEG（预览翻页用），fmt=png 出真 PNG、
   宽度照旧夹到 2000，认不出的 fmt 一律回落 JPEG。
2. 缓存键带上格式：同一页的 PNG 与 JPEG 不能互相顶掉。
3. HTTP 层：/api/preview/page?fmt=png 的 Content-Type 与字节，大写/乱填都不崩。

测试产物统一落到 .runtime/preview_png_tmp，不碰用户真实输出目录。
"""

from __future__ import annotations

import http.client
import io
import shutil
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import fitz  # noqa: E402
from PIL import Image  # noqa: E402

from domain.model import Format  # noqa: E402
from interfaces import lan  # noqa: E402
from interfaces import preview  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "preview_png_tmp"
OUT = TMP / "out"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(host: str, port: int, path: str):
    conn = http.client.HTTPConnection(host, port, timeout=30)
    conn.request("GET", path)
    res = conn.getresponse()
    data = res.read()
    status = res.status
    head = dict(res.getheaders())
    conn.close()
    return status, data, head


def make_pdf(path: Path, pages: int = 3) -> Path:
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 120), f"Page {i + 1} of png test", fontsize=24)
        page.draw_rect(fitz.Rect(72, 160, 520, 420), color=(0.2, 0.5, 0.4), width=2)
    doc.save(path)
    doc.close()
    return path


def main() -> int:
    TMP.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)
    pdf_src = make_pdf(TMP / "png_src.pdf")
    print("\n=== 1. render_pdf_page：fmt 分支 ===")
    jpg, jpg_mime = preview.render_pdf_page(pdf_src, 1, 1240)
    ok(jpg_mime == "image/jpeg", "默认出 JPEG", jpg_mime)
    ok(jpg[:2] == b"\xff\xd8", "默认字节是 FFD8")

    png, png_mime = preview.render_pdf_page(pdf_src, 1, 1240, fmt="png")
    ok(png_mime == "image/png", "fmt=png 出 PNG", png_mime)
    ok(png[:8] == PNG_MAGIC, "PNG 魔数对", png[:8].hex())
    ok(png != jpg, "同一页的 PNG 与 JPEG 不是同一份字节")
    with Image.open(io.BytesIO(png)) as im:
        ok(im.format == "PNG", "PIL 认得出 PNG", str(im.format))
        ok(im.size[0] == 1240, "宽度按 w 给", str(im.size))

    big, _ = preview.render_pdf_page(pdf_src, 1, 5000, fmt="png")
    with Image.open(io.BytesIO(big)) as im:
        ok(im.size[0] == 2000, "w=5000 夹到 2000", str(im.size))

    weird, weird_mime = preview.render_pdf_page(pdf_src, 1, 800, fmt="webp")
    ok(weird_mime == "image/jpeg", "认不出的 fmt 回落 JPEG", weird_mime)
    ok(weird[:2] == b"\xff\xd8", "回落后的字节是 JPEG")

    upper, upper_mime = preview.render_pdf_page(pdf_src, 2, 800, fmt="PNG")
    ok(upper_mime == "image/png", "大写 PNG 也认", upper_mime)

    print("\n=== 2. 缓存：格式进 key，不互相顶掉 ===")
    again_png, again_mime = preview.render_pdf_page(pdf_src, 1, 1240, fmt="png")
    ok(again_mime == "image/png" and again_png == png, "同参数再取一次，仍是 PNG 且字节一致")
    again_jpg, again_jpg_mime = preview.render_pdf_page(pdf_src, 1, 1240)
    ok(again_jpg_mime == "image/jpeg" and again_jpg == jpg,
       "JPEG 没被 PNG 顶掉（缓存键含格式）")

    print("\n=== 3. HTTP：/api/preview/page?fmt=png ===")
    svc = web_api.get_service()
    svc.storage.default_dir = OUT
    # 产物用「三张图 → PDF」造：同格式 PDF→PDF 会被当成不必转换，那样样本转不出来
    sheets = []
    for i in range(3):
        p = TMP / f"page{i + 1}.png"
        Image.new("RGB", (900, 1200), (250 - i * 6, 246, 240)).save(p)
        sheets.append(p)
    jid = svc.convert(sheets, Format("pdf", "document"))
    svc.wait_all()
    job = svc.status(jid)
    ok(job.status == "done", "样本 PDF 转好了", str(job.error or job.status))

    lan.set_enabled(True)
    srv = web_api.create_server("0.0.0.0", 0)
    lan.set_enabled(True)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        status, body, head = call("127.0.0.1", port,
                                  f"/api/preview/page?id={jid}&page=2&w=2000&fmt=png")
        ok(status == 200, "fmt=png 200", str(status))
        ok(head.get("Content-Type") == "image/png", "Content-Type 是 image/png",
           str(head.get("Content-Type")))
        ok(body[:8] == PNG_MAGIC, "返回真 PNG")
        with Image.open(io.BytesIO(body)) as im:
            # 样本是 900×1200 的图合成的 PDF，页面窄，zoom 会被 4 倍上限夹住；
            # 这里要的是「明显比预览的 1240 档更清楚」，不是死磕 2000
            ok(1200 <= im.size[0] <= 2000, "存本页给的是高清图", str(im.size))

        status, body2, head2 = call("127.0.0.1", port,
                                    f"/api/preview/page?id={jid}&page=2&w=2000")
        ok(head2.get("Content-Type") == "image/jpeg", "不传 fmt 仍是 JPEG",
           str(head2.get("Content-Type")))
        ok(body2 != body, "JPEG 与 PNG 内容不同")

        status, _junk, head3 = call("127.0.0.1", port,
                                    f"/api/preview/page?id={jid}&page=2&fmt=gif")
        ok(status == 200 and head3.get("Content-Type") == "image/jpeg",
           "fmt=gif 不报错，回落 JPEG", str(status))

        status, err, _ = call("127.0.0.1", port,
                              f"/api/preview/page?id={jid}&page=99&fmt=png")
        ok(status == 400, "页码越界仍是 400（fmt 不影响错误分支）", str(status))
        ok(b"preview_page_range" in err or b"page" in err, "越界错误码照旧", err[:80].decode("utf-8", "replace"))

        status, body4, head4 = call("127.0.0.1", port,
                                    f"/api/preview/page?id={jid}&page=2&w=2000&fmt=PNG")
        ok(head4.get("Content-Type") == "image/png" and body4 == body,
           "大写 PNG 走同一份缓存")
    finally:
        srv.shutdown()

    failed = [name for good, name in checks if not good]
    print(f"\n共 {len(checks)} 项，通过 {len(checks) - len(failed)}，失败 {len(failed)}")
    if failed:
        for name in failed:
            print("  失败：", name)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
