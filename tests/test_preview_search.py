# -*- coding: utf-8 -*-
"""预览层「选字 + 查找」（1.65.0 第 5 项）。

预览把 PDF/Word/PPT 渲染成页面图，图上的字是选不出来、也搜不到的。这里补的
两件事都要靠后端给坐标：

1. `/api/preview/layer` 把某一页的文字块按页宽高归一化返回，前端铺成透明文字层；
2. `/api/preview/search` 全篇找词，返回每页命中的矩形，前端画色块并翻页。

坐标归一化是关键：统一在 0..1 之间，前端按百分比套在任意尺寸的图上，不必关心
PDF 的 pt 与图片的像素怎么换算。测试按这个约定校验每一处坐标。
"""

from __future__ import annotations

import http.client
import json
import shutil
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import fitz  # noqa: E402
from PIL import Image  # noqa: E402

from domain.model import Format  # noqa: E402
from interfaces import preview  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "preview_search_tmp"
OUT = TMP / "out"

checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(host: str, port: int, method: str, path: str, body: bytes | None = None,
         headers: dict | None = None):
    conn = http.client.HTTPConnection(host, port, timeout=30)
    conn.request(method, path, body=body, headers=headers or {})
    res = conn.getresponse()
    data = res.read()
    status = res.status
    head = dict(res.getheaders())
    conn.close()
    return status, data, head


def in_page(value: float, extra: float = 0.0) -> bool:
    return -0.01 <= value <= 1.0 + extra


def main() -> int:
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    # 文字 PDF：txt → pdf 走项目自己的排版，产物带真文字层（含中文）
    txt = TMP / "text.pdf.txt"
    txt.write_text("万象 OmniForm 查找测试\n第二行也写上 OmniForm\n", encoding="utf-8")
    # 图片 PDF：三张纯色图 → pdf，页面上没有一个字，用来验「没字层也照样能预览」
    shots = []
    for i in range(3):
        p = TMP / f"page{i + 1}.png"
        Image.new("RGB", (900, 1200), (238 + i, 242, 244)).save(p)
        shots.append(p)

    svc = web_api.get_service()
    old_dir = svc.storage.default_dir
    svc.storage.default_dir = OUT

    def run(tag, sources, target):
        jid = svc.convert(sources, target)
        svc.wait_all()
        job = svc.status(jid)
        print(f"  样本 {tag}: {job.status} → {job.output}")
        return jid, job

    try:
        text_jid, text_job = run("text", [txt], Format("pdf", "document"))
        image_jid, image_job = run("image", shots, Format("pdf", "document"))
        jpg_jid, jpg_job = run("jpg", [shots[0]], Format("jpg", "image"))

        print("\n=== 1. 文字层：一页的文字块与归一化坐标 ===")
        layer = preview.pdf_text_layer(Path(text_job.output), 1)
        ok(layer["page"] == 1, "page 回填 1")
        ok(layer["rotation"] == 0, "普通页 rotation=0", str(layer.get("rotation")))
        ok(layer["width"] > 0 and layer["height"] > 0, "带页面宽高（pt）",
           f"{layer.get('width')}×{layer.get('height')}")
        spans = layer["spans"]
        ok(len(spans) >= 2, "拆出文字块（至少两行）", str(len(spans)))
        joined = "".join(span["t"] for span in spans)
        ok("OmniForm" in joined, "文字块里含原文", joined[:60])
        ok("万象" in joined, "中文也在文字块里", joined[:60])
        ok(layer["truncated"] is False, "小页面没触发截断")
        good_box = all(
            in_page(span["x"]) and in_page(span["y"])
            and 0 < span["w"] <= 1 and 0 < span["h"] <= 1
            and span["x"] + span["w"] <= 1.01 and span["y"] + span["h"] <= 1.01
            for span in spans
        )
        ok(good_box, "所有文字块坐标都在 0..1 之间且不出页")
        good_size = all(0 < span["s"] <= 1 for span in spans)
        ok(good_size, "字号比例 s 都在 0..1 之间", str([span["s"] for span in spans][:5]))

        print("\n=== 2. 文字层：边界 ===")
        try:
            preview.pdf_text_layer(Path(text_job.output), 99)
            ok(False, "页码 99 应抛 IndexError")
        except IndexError:
            ok(True, "页码 99 抛 IndexError")
        try:
            preview.pdf_text_layer(Path(text_job.output), 0)
            ok(False, "页码 0 应抛 IndexError")
        except IndexError:
            ok(True, "页码 0 抛 IndexError")
        try:
            preview.pdf_text_layer(TMP / "nope.pdf", 1)
            ok(False, "不存在的文件应报错")
        except ValueError:
            ok(True, "不存在的文件抛 ValueError")

        empty_layer = preview.pdf_text_layer(Path(image_job.output), 1)
        ok(empty_layer["spans"] == [] and empty_layer["truncated"] is False,
           "纯图页没有文字块，返回空而不是报错", str(empty_layer["spans"])[:40])

        # 旋转页：取字坐标与可见页不一致，宁可空也不给错位的字
        rotated = TMP / "rotated.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 96), "Rotated Page Text", fontsize=14)
        page.set_rotation(90)
        doc.save(rotated)
        doc.close()
        rot_layer = preview.pdf_text_layer(rotated, 1)
        ok(rot_layer["rotation"] == 90, "旋转页回报 rotation=90", str(rot_layer["rotation"]))
        ok(rot_layer["spans"] == [], "旋转页不返回文字块（避免错位）")

        print("\n=== 2b. 部首形态折回汉字 ===")
        # 真实教材 PDF 里「人」「民」常被字体存成康熙部首与部首补充区字符，
        # 肉眼一样，复制出来却搜不到。这两个区必须折；全角标点与圈号必须不动。
        ok(preview._fold("⼈⺠") == "人民", "「⼈⺠」折成「人民」", preview._fold("⼈⺠"))
        ok(preview._fold("⺠族伟⼤复兴") == "民族伟大复兴", "一行里多处部首都折",
           preview._fold("⺠族伟⼤复兴"))
        ok(preview._fold("①尊重⺠族的宗教") == "①尊重民族的宗教",
           "圈号与全角标点原样保留", preview._fold("①尊重⺠族的宗教"))
        ok(preview._fold("，。：；！？") == "，。：；！？", "全角标点一个字都不改")
        ok(preview._fold("") == "", "空串安全")

        # 端到端：真把部首形态写进 PDF，再按正常汉字搜
        radical_pdf = TMP / "radical.pdf"
        doc = fitz.open()
        page = doc.new_page()
        try:
            page.insert_text((72, 96), "⺠族团结与⼈⺠群众", fontsize=16, fontname="china-s")
            wrote = True
        except Exception:
            wrote = False
        doc.save(radical_pdf)
        doc.close()
        if wrote:
            rl = preview.pdf_text_layer(radical_pdf, 1)
            rtext = "".join(span["t"] for span in rl["spans"])
            ok("民族" in rtext and "人民" in rtext,
               "部首形态的页面文字层折成了正常汉字", rtext)
            rfound = preview.pdf_search(radical_pdf, "民族")
            ok(rfound["total"] >= 1, "按「民族」能搜到部首形态的原文",
               str(rfound["total"]))
        else:
            ok(True, "当前字体写不出部首形态字符，跳过端到端检查")

        print("\n=== 3. 查找：命中页与矩形 ===")
        found = preview.pdf_search(Path(text_job.output), "OmniForm")
        ok(found["query"] == "OmniForm", "query 原样回填")
        ok(found["total"] == 2, "两处命中", str(found["total"]))
        ok(len(found["pages"]) == 1 and found["pages"][0]["page"] == 1,
           "命中都落在第 1 页", str([p["page"] for p in found["pages"]]))
        rects = found["pages"][0]["rects"]
        ok(all(len(rect) == 4 and all(in_page(v) for v in rect[:2])
               and 0 < rect[2] <= 1 and 0 < rect[3] <= 1 for rect in rects),
           "命中矩形是归一化的 (x, y, w, h)", str(rects)[:80])
        ok(found["truncated"] is False, "两处命中不触发截断")

        none = preview.pdf_search(Path(text_job.output), "这个词一定没有")
        ok(none["total"] == 0 and none["pages"] == [], "找不到时 total=0、pages 空")
        blank = preview.pdf_search(Path(text_job.output), "   ")
        ok(blank["total"] == 0 and blank["query"] == "", "空白关键字直接返回空，不去翻页")
        empty_pdf_hit = preview.pdf_search(Path(image_job.output), "OmniForm")
        ok(empty_pdf_hit["total"] == 0, "纯图 PDF 里搜不到字（0 命中，不报错）")

        print("\n=== 4. 接口：/api/preview/layer ===")
        srv = web_api.create_server("127.0.0.1", 0)
        port = srv.server_address[1]
        import threading
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/layer?id={text_jid}&page=1")
        data = json.loads(body)
        ok(status == 200 and data.get("ok"), "layer 返回 200", str(status))
        ok(data.get("name") == Path(text_job.output).name, "name 是产物文件名",
           str(data.get("name")))
        ok(len(data.get("spans") or []) >= 2, "接口带回文字块", str(len(data.get("spans") or [])))

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/layer?id={text_jid}")
        ok(status == 200 and json.loads(body).get("page") == 1, "不带 page 默认第 1 页")

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/layer?id={text_jid}&page=99")
        err = json.loads(body)
        ok(status == 400 and err.get("error_code") == "http.preview_page_range",
           "页码越界 → 400 preview_page_range", str(err.get("error_code")))

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/layer?id=job-does-not-exist&page=1")
        ok(status == 404, "任务号不存在 → 404", str(status))

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/layer?id={jpg_jid}&page=1")
        ok(status == 415, "图片没有文字层 → 415", str(status))

        print("\n=== 5. 接口：/api/preview/search ===")
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/search?id={text_jid}&q=OmniForm")
        data = json.loads(body)
        ok(status == 200 and data.get("total") == 2, "search 返回 2 处命中",
           str(data.get("total")))
        ok(data.get("pages") and data["pages"][0]["page"] == 1, "命中页号正确")

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/search?id={text_jid}&q=")
        err = json.loads(body)
        ok(status == 400 and err.get("error_code") == "http.preview_search_empty",
           "空关键字 → 400 preview_search_empty", str(err.get("error_code")))

        long_q = "长" * 81
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/search?id={text_jid}&q={quote(long_q)}")
        err = json.loads(body)
        ok(status == 400 and err.get("error_code") == "http.preview_search_too_long",
           "超长关键字 → 400 preview_search_too_long", str(err.get("error_code")))
        ok("80" in (err.get("error") or ""), "文案里说清上限 80", str(err.get("error")))

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/search?id={text_jid}&q=OmniForm",
                               headers={"Accept-Language": "en"})
        ok(status == 200, "英文请求同样能搜")

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/search?id={jpg_jid}&q=OmniForm")
        err = json.loads(body)
        ok(status == 415 and err.get("error_code") == "http.preview_unsupported",
           "图片产物没有可搜的字 → 415 preview_unsupported", str(err.get("error_code")))

        srv.shutdown()
        srv.server_close()

        print("\n=== 6. 词条 ===")
        for code in ("zh-CN", "en", "ar"):
            bundle = json.loads((ROOT / "locales" / code / "ui.json")
                                .read_text(encoding="utf-8"))
            keys = [f"preview.search{suffix}" for suffix in
                    ("", "Placeholder", "Prev", "Next", "Reading", "None",
                     "Count", "Truncated", "Failed")]
            missing = [key for key in keys if key not in bundle]
            ok(not missing, f"{code} 有全部查找词条", str(missing))
            messages = json.loads((ROOT / "locales" / code / "messages.json")
                                  .read_text(encoding="utf-8"))
            ok("http.preview_search_empty" in messages
               and "http.preview_search_too_long" in messages,
               f"{code} 有两条查找错误文案")
    finally:
        svc.storage.default_dir = old_dir

    failed = [name for good, name in checks if not good]
    print(f"\n共 {len(checks)} 项，通过 {len(checks) - len(failed)}，失败 {len(failed)}")
    if failed:
        for name in failed:
            print("  失败：", name)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
