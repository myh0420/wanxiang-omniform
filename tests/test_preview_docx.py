# -*- coding: utf-8 -*-
"""Word 稿子在线预览 + 缩略图导航（1.62.0）。

覆盖：
1. docx 产物：meta 走「排成页面」分支（kind=pdf / layout=pages / pages>0），
   第 1 页是 JPEG，缩略图宽度确实更小。
2. 排版结果落盘缓存：第二次数 meta 不再新增缓存文件。
3. 缩略图与正文用两套内存缓存：连续要缩略图不会把正文挤出去。
4. 排不了版面（引擎缺失）时降级成文字预览，且 /api/preview/page 明确报错码。
5. office_text 抽正文保留标题层级与表格。
"""

from __future__ import annotations

import http.client
import json
import shutil
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402

import infrastructure.engines.document as doc_engine  # noqa: E402
from domain.model import Format  # noqa: E402
from interfaces import lan  # noqa: E402
from interfaces import preview  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "preview_tmp"
OUT = TMP / "out_docx"

checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(host: str, port: int, method: str, path: str, body: bytes | None = None,
         headers: dict | None = None):
    conn = http.client.HTTPConnection(host, port, timeout=180)
    conn.request(method, path, body=body, headers=headers or {})
    res = conn.getresponse()
    data = res.read()
    status = res.status
    head = dict(res.getheaders())
    conn.close()
    return status, data, head


def jpeg_size(data: bytes) -> tuple[int, int]:
    from io import BytesIO

    with Image.open(BytesIO(data)) as im:
        return im.size


def cache_files() -> list[Path]:
    d = preview._office_cache_dir()
    return sorted(d.glob("*.pdf")) if d.is_dir() else []


def main() -> int:
    svc = web_api.get_service()
    old_dir = svc.storage.default_dir
    svc.storage.default_dir = OUT
    TMP.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)

    # 造一份有小标题、正文、表格的 Markdown，交给项目自己的 md→docx 生成 Word 产物
    md = TMP / "docx-preview-source.md"
    md.write_text(
        "# 第一章 总则\n\n"
        "这是用于验证 Word 预览的中文正文，包含数字 12345 与英文 OmniForm。\n\n"
        "## 第一节 适用范围\n\n"
        + "".join(f"第 {i} 段：用于验证逐页渲染是否正常，句子长度接近真实稿子。\n\n"
                  for i in range(1, 41))
        + "| 项目 | 数值 |\n| --- | --- |\n| 页数 | 3 |\n| 字数 | 1200 |\n",
        encoding="utf-8",
    )

    jid = svc.convert([md], Format("docx", "document"))
    svc.wait_all()
    job = svc.status(jid)
    print(f"  样本 docx: {job.status} → {job.output}")
    if job.status != "done":
        print("docx 样本没造出来，后面的断言没有意义")
        svc.storage.default_dir = old_dir
        return 1

    lan.set_enabled(True)
    srv = web_api.create_server("0.0.0.0", 0)
    lan.set_enabled(True)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        print("\n=== 1. docx：meta 走「排成页面」分支 ===")
        before = len(cache_files())
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/meta?id={jid}")
        meta = json.loads(body)
        ok(status == 200 and meta.get("ok"), "meta 返回 200", f"{status} {meta}")
        ok(meta.get("kind") == "pdf", "kind=pdf（按页面看，不是纯文本）", str(meta.get("kind")))
        ok(meta.get("layout") == "pages", "layout=pages（标出是排版得到的）", str(meta.get("layout")))
        ok(meta.get("ext") == "docx", "ext=docx（保留原始扩展名）", str(meta.get("ext")))
        ok((meta.get("pages") or 0) >= 1, "页数 ≥ 1", str(meta.get("pages")))
        after = len(cache_files())
        ok(after == before + 1, "排版结果落盘缓存一份", f"{before} → {after}")

        print("\n=== 2. 页图与缩略图 ===")
        status, page1, head = call("127.0.0.1", port, "GET",
                                   f"/api/preview/page?id={jid}&page=1&w=1240")
        ok(status == 200 and head.get("Content-Type") == "image/jpeg",
           "第 1 页是 image/jpeg", f"{status} {head.get('Content-Type')}")
        ok(page1[:2] == b"\xff\xd8", "第 1 页是真 JPEG")
        w_big, _ = jpeg_size(page1)

        status, thumb, _ = call("127.0.0.1", port, "GET",
                                f"/api/preview/page?id={jid}&page=1&w=150")
        ok(status == 200 and thumb[:2] == b"\xff\xd8", "缩略图（w=150）是 JPEG")
        w_small, _ = jpeg_size(thumb)
        ok(w_small <= 200 and w_small < w_big, "缩略图真的更小",
           f"{w_small} vs {w_big}")
        ok(len(thumb) < len(page1), "缩略图字节数更少", f"{len(thumb)} vs {len(page1)}")

        print("\n=== 3. 两套缓存互不挤占 ===")
        pages = meta.get("pages") or 1
        for n in range(1, min(pages, 4) + 1):
            call("127.0.0.1", port, "GET", f"/api/preview/page?id={jid}&page={n}&w=150")
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/meta?id={jid}")
        ok(len(preview._thumb_cache) >= 1, "缩略图进了缩略图缓存", str(len(preview._thumb_cache)))
        ok(len(cache_files()) == after, "第二次 meta 不再新增缓存文件（命中已有）")

        print("\n=== 4. 引擎缺失时降级成文字 ===")
        real_engine = doc_engine.DocumentEngine

        class NoEngine:
            def convert_office_to(self, job, src, output, target_ext):
                from domain.model import Result

                return Result.failure(
                    "未找到 LibreOffice（docx → pdf 需要它）",
                    code="engine.libreoffice_missing",
                    params={"label": "docx → pdf"},
                )

            def convert_office_to_pdf(self, job, src, output):
                return self.convert_office_to(job, src, output, "pdf")

        # 先把这个产物的缓存清掉，否则会直接命中而不走引擎
        for p in cache_files():
            p.unlink(missing_ok=True)
        doc_engine.DocumentEngine = NoEngine
        try:
            status, body, _ = call("127.0.0.1", port, "GET",
                                   f"/api/preview/meta?id={jid}")
            dmeta = json.loads(body)
            ok(status == 200, "降级后 meta 仍是 200", str(status))
            ok(dmeta.get("kind") == "text", "kind=text（退成文字）", str(dmeta.get("kind")))
            ok(dmeta.get("layout") == "text", "layout=text", str(dmeta.get("layout")))
            ok(dmeta.get("layout_note") == "preview.office_no_engine",
               "给出可本地化的原因码", str(dmeta.get("layout_note")))

            status, body, _ = call("127.0.0.1", port, "GET", f"/api/preview?id={jid}")
            text = json.loads(body)
            ok(status == 200 and "第一章 总则" in (text.get("text") or ""),
               "文字兜底能读到正文", str((text.get("text") or "")[:40]))
            ok((text.get("text") or "").startswith("# "), "标题保留为 Markdown 一级")

            status, body, _ = call("127.0.0.1", port, "GET",
                                   f"/api/preview/page?id={jid}&page=1")
            err = json.loads(body)
            ok(status == 415, "页图请求在降级状态下 415", str(status))
            ok(err.get("error_code") == "http.preview_office_unavailable",
               "错误码 http.preview_office_unavailable", str(err.get("error_code")))
        finally:
            doc_engine.DocumentEngine = real_engine

        print("\n=== 5. office_text 直接抽正文 ===")
        src_docx = Path(job.output)
        if src_docx.is_file():
            text = preview.office_text(src_docx)
            ok("## 第一节 适用范围" in text, "二级标题抽成 ## ")
            ok("| 项目 | 数值 |" in text, "表格抽成 Markdown 管道行")
            ok(preview.office_text(Path(__file__)) == "", "非 docx 不给乱抽")
        else:
            ok(False, "docx 产物不见了", str(src_docx))
    finally:
        srv.shutdown()
        svc.storage.default_dir = old_dir

    passed = sum(1 for c, _ in checks if c)
    print(f"\n共 {len(checks)} 项，通过 {passed}，失败 {len(checks) - passed}")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
