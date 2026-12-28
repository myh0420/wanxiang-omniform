"""托盘与完成通知（1.65.0）。

这一层不碰转换内核，值得测的是三件事：

1. 不带 pystray 的机器上，整块必须安静降级 —— 不抛异常、不挡住启动；
2. 通知文案对得上号：成功给「源 → 产物」， skipped 说清是跳过，失败带原因；
3. 托盘图标能读成 64×64 的 RGBA 图，路径不对时返回 None 而不是炸。

真机上的气泡弹窗没法自动断言（系统通知不进 DOM），由 .runtime 里的截图脚本
人工核对；这里只锁纯逻辑与降级路径。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from infrastructure import tray  # noqa: E402
from domain.model import Result  # noqa: E402

checks = 0

LABELS = tray.labels_for(
    "转换完成", "转换失败", "已跳过", "同名产物已存在", "{n} 个文件",
    "显示主窗口", "打开输出目录", "退出", "产物抽检有告警",
)


def check(label: str, ok: bool, detail: object = "") -> None:
    global checks
    checks += 1
    if not ok:
        raise AssertionError(f"{label}：{detail}")
    print(f"  ✓ {label}")


def make_job(name: str = "报告.pdf", count: int = 1, **extra):
    if count <= 1:
        sources = [Path(name)]
    else:
        sources = [Path(f"{i}-{name}") for i in range(1, count + 1)]
    fields = {
        "sources": sources,
        "primary_source": sources[0],   # Job 上是 property，这里用普通字段顶替
        "target_format": SimpleNamespace(value="docx"),
        "status": "done",
        "verify_code": None,
    }
    fields.update(extra)
    return SimpleNamespace(**fields)


def ok_result(path: str, note_code: str | None = None) -> Result:
    return Result(output=Path(path), ok=True, note_code=note_code,
                  note_params={"name": Path(path).name} if note_code else {})


def main() -> int:
    print("托盘可用性探测")
    check("supported() 返回布尔", isinstance(tray.supported(), bool))
    check("available() 返回布尔", isinstance(tray.available(), bool))
    check("当前机器（Windows）判定为支持", tray.supported() is True)

    print("\n图标加载")
    logo = ROOT / "src" / "resources" / "brand" / "logo.ico"
    image = tray.load_icon(logo)
    check("logo.ico 能读出图", image is not None)
    check("尺寸缩到托盘规格", image.size == (tray.TRAY_SIZE, tray.TRAY_SIZE), image.size)
    check("转成 RGBA", image.mode == "RGBA", image.mode)
    check("缺文件返回 None", tray.load_icon(Path("不存在.ico")) is None)
    check("None 入参返回 None", tray.load_icon(None) is None)

    print("\n完成文案：成功")
    title, body = tray.done_text(make_job(), ok_result("/out/报告.docx"), LABELS)
    check("标题是转换完成", title == "转换完成", title)
    check("正文带源名与产物名", body == "报告.pdf → 报告.docx", body)

    print("\n完成文案：多源")
    title, body = tray.done_text(make_job(count=3), ok_result("/out/合集.zst"), LABELS)
    check("多源用数量开头", body == "3 个文件 → 合集.zst", body)

    print("\n完成文案：跳过")
    title, body = tray.done_text(
        make_job(), ok_result("/out/报告.docx", note_code="job.skipped"), LABELS)
    check("标题是已跳过", title == "已跳过", title)
    check("正文点明同名产物已存在", "同名产物已存在" in body and "报告.pdf" in body, body)

    print("\n完成文案：抽检告警")
    job = make_job()
    job.verify_code = "verify.page_mismatch"
    title, body = tray.done_text(job, ok_result("/out/报告.docx"), LABELS)
    check("正文补一句抽检告警", body.endswith("（产物抽检有告警）"), body)

    print("\n完成文案：失败")
    title, body = tray.done_text(make_job(), None, LABELS, error="磁盘空间不足")
    check("标题是转换失败", title == "转换失败", title)
    check("正文带原因", body == "报告.pdf：磁盘空间不足", body)
    title, body = tray.done_text(make_job(), None, LABELS)
    check("没有原因时只报文件名", body == "报告.pdf", body)
    failed = Result(output=None, ok=False, error="引擎缺失")
    title, body = tray.done_text(make_job(), failed, LABELS)
    check("result 自带错误也能取到", "引擎缺失" in body, body)

    print("\n标签兜底")
    check("空标签不崩", tray.done_text(make_job(), ok_result("/o/a.docx"))[0] == "转换完成")
    check("labels_for 键齐全",
          set(LABELS) == {"done", "failed", "skipped", "exists", "multi",
                          "show", "output", "quit", "verify"},
          sorted(LABELS))

    print("\n降级路径")
    controller = tray.TrayController(title="万象 OmniForm", icon_path=logo, labels=LABELS)
    check("没 start 时 notify 返回 False", controller.notify("t", "m") is False)
    check("没 start 时 stop 是安全的", controller.stop() is None)

    original = tray.available
    tray.available = lambda: False
    try:
        fresh = tray.TrayController(title="t", icon_path=logo, labels=LABELS)
        check("pystray 缺失时 start 返回 False", fresh.start() is False)
    finally:
        tray.available = original

    check("空标题判断前台为 False", tray.window_is_foreground("") is False)
    check("空标题置前返回 False", tray.bring_to_front("") is False)

    print("\n设置页开关口径")
    from interfaces import web_api  # noqa: E402

    check("DESKTOP_SHELL 默认 False", web_api.DESKTOP_SHELL is False)
    check("tray_available() 返回布尔", isinstance(web_api.tray_available(), bool))

    print(f"\n全部通过：{checks} 项")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
