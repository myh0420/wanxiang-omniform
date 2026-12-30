"""JPEG XL（可选引擎 pillow-jxl-plugin）测试。

未安装插件时打印 SKIP 并以 0 退出，和 Parquet/ORC 的处理一致：
缺可选引擎不算转换失败，但安装后的双向读写必须真实跑通。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _suite_paths  # noqa: E402,F401  产物落 .runtime/temp/suite_out，不写用户目录

from bootstrap import build_service  # noqa: E402
from domain.model import IMAGE, Format  # noqa: E402
from infrastructure.engines import jxl as jxl_engine  # noqa: E402
from infrastructure.engines.jxl import available  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "jxl_test"
passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name}  {detail}")


def convert(svc, src: Path, ext: str):
    jid = svc.convert([src], Format(ext, IMAGE))
    svc.wait_all()
    job = svc.status(jid)
    return (job.status if job else "?"), (job.output if job else None), (
        job.error if job else "job missing")


def main() -> int:
    if not available():
        print("SKIP：未安装 pillow-jxl-plugin，跳过 JPEG XL 实体测试")
        return 0

    from PIL import Image

    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)
    svc = build_service()
    svc.storage.set_default_dir(TMP / "out")

    base = TMP / "base.png"
    Image.new("RGBA", (72, 48), (20, 160, 220, 200)).save(base)

    print("\n=== 1. 目标列表与引擎状态 ===")
    targets = {t.ext for t in svc.targets_for(base) if t.category == IMAGE}
    check("PNG 目标包含 JXL", "jxl" in targets, str(targets))
    original = jxl_engine.available
    jxl_engine.available = lambda: False
    try:
        hidden = {t.ext for t in svc.targets_for(base) if t.category == IMAGE}
        check("插件缺失时隐藏 JXL 目标", "jxl" not in hidden, str(hidden))
    finally:
        jxl_engine.available = original
    from infrastructure.engines.manager import JxlManager

    manager = JxlManager(TMP)
    status = manager.status()
    check("JXL 引擎状态可展示", status["id"] == "jxl" and status["optional"] is True,
          str(status))
    check("JXL 安装目录为 tools/jxl",
          str(manager._target()) == str(TMP / "tools" / "jxl"), str(manager._target()))
    from interfaces import web_api

    check("JXL 安装请求按 id 路由", web_api.engine_manager("jxl") is web_api.JXL_MANAGER,
          "engine_manager 未返回 JXL_MANAGER")
    names = {item["name"] for item in web_api.engine_status()}
    check("设置页引擎列表包含 JPEG XL", any("JPEG XL" in name for name in names),
          str(names))

    print("\n=== 2. PNG → JXL ===")
    status, out, err = convert(svc, base, "jxl")
    check("png → jxl 完成", status == "done" and bool(out), f"{status} {err}")
    jxl = Path(out) if out else None
    if jxl:
        head = jxl.read_bytes()[:12]
        check("JXL 魔数正确", head[:2] == b"\xff\x0a"
              or head == b"\x00\x00\x00\x0cJXL \r\n\x87\n", head.hex())
        check("JXL 文件非空", jxl.stat().st_size > 50, str(jxl.stat().st_size))
        from infrastructure.detector import HeaderDetector

        detected = HeaderDetector().detect(jxl)
        check("JXL 可被探测器识别", detected.ext == "jxl", str(detected))

    print("\n=== 3. JXL 作为源 ===")
    if jxl:
        for ext in ("png", "webp"):
            status, out, err = convert(svc, jxl, ext)
            check(f"jxl → {ext} 完成", status == "done" and bool(out), f"{status} {err}")
            if out:
                with Image.open(out) as im:
                    check(f"jxl → {ext} 尺寸保持", im.size == (72, 48), str(im.size))

    print("\n=== 4. 长边缩放 ===")
    status, out, err = convert_with_preset(svc, base, "jxl", {"max_edge": 36})
    check("JXL 支持长边缩放", status == "done" and bool(out), f"{status} {err}")
    if out:
        import pillow_jxl  # noqa: F401  注册 JXL 读取器

        with Image.open(out) as im:
            check("缩放后长边为 36", max(im.size) == 36, str(im.size))

    print("\n=== 5. 坏文件与容器魔数 ===")
    bad = TMP / "bad.jxl"
    bad.write_bytes(b"\xff\x0a\x00\x00\x00\x00")
    status, out, err = convert(svc, bad, "png")
    check("坏 JXL 失败且原因可读", status == "failed" and bool(err), f"{status} {err}")

    fake = TMP / "container.bin"
    fake.write_bytes(b"\x00\x00\x00\x0cJXL \r\n\x87\n" + b"\x00" * 32)
    check("JXL 容器魔数识别",
          svc.detector.detect(fake).ext == "jxl", str(svc.detector.detect(fake)))

    print(f"\n结果：{passed} 通过，{failed} 失败")
    return 0 if failed == 0 else 1


def convert_with_preset(svc, src: Path, ext: str, preset: dict):
    jid = svc.convert([src], Format(ext, IMAGE), preset=preset)
    svc.wait_all()
    job = svc.status(jid)
    return (job.status if job else "?"), (job.output if job else None), (
        job.error if job else "job missing")


if __name__ == "__main__":
    raise SystemExit(main())
