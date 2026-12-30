"""桌面壳的托盘与完成通知（可选能力）。

桌面版把窗口缩到托盘、转完弹一句「好了」，都靠这一层。pystray 是可选依赖：
装了就启用，没装就整块静默降级 —— 窗口照旧能开能关，只是没有托盘、不弹
通知。所有失败都吞掉并记一行 stderr，绝不让「通知发不出去」把转换带崩。

这一层只管窗口与系统交互，不碰转换内核，也不改任何产物。
"""
from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

TRAY_SIZE = 64          # 托盘图标实际像素；ico 里通常有 256，缩到托盘尺寸更清楚


def supported() -> bool:
    """本平台是否值得挂托盘。

    pystray 在 Windows 用 Shell_NotifyIcon、Linux 用 X11/AppIndicator、macOS 用
    PyObjC。无显示服务（headless 服务器、SSH 会话）上建不出来，交给 available()
    之后的运行时探测再兜一层。
    """
    return sys.platform.startswith(("win32", "linux", "darwin"))


def available() -> bool:
    """pystray 装没装、当前平台能不能用。调用方据此决定是否显示相关设置。"""
    if not supported():
        return False
    try:
        import pystray  # noqa: F401
    except Exception:
        return False
    return True


def load_icon(path: Path | None) -> Any:
    """读成 PIL 的 RGBA 方图；读不到就返回 None（pystray 会画个空图标）。"""
    if path is None:
        return None
    try:
        from PIL import Image

        with Image.open(str(path)) as raw:
            image = raw.convert("RGBA")
            image = image.resize((TRAY_SIZE, TRAY_SIZE))
            return image.copy()
    except Exception:
        return None


def window_is_foreground(title: str) -> bool:
    """窗口是不是正被用户看着。

    看着就不弹通知 —— 用户盯着任务卡等结果，再弹一个气泡是噪音。非 Windows
    平台没有可靠的判断办法，返回 False（照常通知，宁可多弹不漏弹）。
    """
    if not sys.platform == "win32" or not title:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.FindWindowW.restype = wintypes.HWND
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return False            # 窗口已缩进托盘：用户看不见，正是要通知的时候
        return bool(user32.GetForegroundWindow() == hwnd)
    except Exception:
        return False


def bring_to_front(title: str) -> bool:
    """把已存在的窗口从托盘叫回来并置前。

    pywebview 的 show() 只管窗口可见性，Windows 上不会把焦点抢回来：窗口弹出来
    却压在别的程序后面，用户会以为点了没反应。这里补一次还原 + 置前。
    """
    if not sys.platform == "win32" or not title:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.FindWindowW.restype = wintypes.HWND
        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return False
        SW_RESTORE = 9
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def done_text(job, result=None, labels: dict[str, str] | None = None,
              error: str | None = None) -> tuple[str, str]:
    """完成 / 失败 / 跳过三种终态的通知标题与正文。

    纯函数：只看任务与结果，词条全由调用方传入，便于按界面语言渲染，也便于
    单测。正文一律给出「能对上号」的两端 —— 源文件名与产物名，用户瞟一眼
    就知道是哪个文件转好了，不用回窗口里找。

    失败走 ``error``（调用方已本地化）；``result`` 只用来区分跳过与正常完成。
    """
    labels = labels or {}
    name = job.primary_source.name
    count = len(job.sources)

    failed = bool(error) or (result is not None and not result.ok)
    if failed:
        detail = (error or getattr(result, "error", "") or "").strip()
        body = f"{name}：{detail}" if detail else name
        return labels.get("failed", "转换失败"), body

    if result is not None and result.note_code == "job.skipped":
        exists = labels.get("exists", "同名产物已存在")
        return labels.get("skipped", "已跳过"), f"{name} → {exists}"

    title = labels.get("done", "转换完成")
    output = result.output.name if (result is not None and result.output) else ""
    if count > 1:
        head = labels.get("multi", "{n} 个文件").replace("{n}", str(count))
        body = f"{head} → {output}" if output else head
    else:
        body = f"{name} → {output}" if output else name
    if getattr(job, "verify_code", None):
        flag = labels.get("verify", "产物抽检有告警")
        body = f"{body}（{flag}）"
    return title, body


class TrayController:
    """托盘图标 + 气泡通知。

    pystray 的 run() 会阻塞并跑自己的消息循环，所以放到后台线程；主线程留给
    pywebview 的窗口循环。菜单三件事：显示窗口、打开输出目录、退出。
    """

    def __init__(self, *, title: str, icon_path: Path | None,
                 labels: dict[str, str],
                 on_show: Callable[[], None] | None = None,
                 on_open_output: Callable[[], None] | None = None,
                 on_quit: Callable[[], None] | None = None) -> None:
        self.title = title
        self.icon_path = icon_path
        self.labels = labels
        self.on_show = on_show
        self.on_open_output = on_open_output
        self.on_quit = on_quit
        self._icon = None
        self._thread: threading.Thread | None = None
        self._started = False

    # ------------------------------------------------------------ 生命周期
    def start(self) -> bool:
        """起托盘线程。成功返回 True；已起过或是后端不认，返回现状。"""
        if self._started:
            return True
        if not available():
            return False
        try:
            import pystray

            self._icon = pystray.Icon(
                "omniform",
                icon=load_icon(self.icon_path),
                title=self.title,
                menu=pystray.Menu(*self._menu_items(pystray)),
            )
            self._thread = threading.Thread(
                target=self._run, name="omniform-tray", daemon=True)
            self._thread.start()
            self._started = True
            return True
        except Exception as exc:      # 缺后端、没有显示服务——都不该挡住启动
            print(f"[托盘] 启动失败：{exc}", file=sys.stderr, flush=True)
            self._icon = None
            return False

    def _run(self) -> None:
        try:
            self._icon.run()
        except Exception as exc:
            print(f"[托盘] 运行中断：{exc}", file=sys.stderr, flush=True)

    def stop(self) -> None:
        """撤掉图标。退出前调用；异常吞掉，别在退出路径上再抛。"""
        icon = self._icon
        self._icon = None
        self._started = False
        if icon is None:
            return
        try:
            icon.stop()
        except Exception:
            pass

    # ---------------------------------------------------------------- 菜单
    def _menu_items(self, pystray):
        """菜单项。回调都在 pystray 的线程里执行，动作本身要足够短。"""
        items = []
        if self.on_show is not None:
            items.append(pystray.MenuItem(
                self.labels.get("show", "显示主窗口"),
                lambda *_: self._safe(self.on_show),
                default=True,        # 双击托盘 = 打开窗口
            ))
        if self.on_open_output is not None:
            items.append(pystray.MenuItem(
                self.labels.get("output", "打开输出目录"),
                lambda *_: self._safe(self.on_open_output),
            ))
        if items:
            items.append(pystray.Menu.SEPARATOR)
        if self.on_quit is not None:
            items.append(pystray.MenuItem(
                self.labels.get("quit", "退出"),
                lambda *_: self._safe(self.on_quit),
            ))
        return items

    @staticmethod
    def _safe(action: Callable[[], None]) -> None:
        try:
            action()
        except Exception as exc:
            print(f"[托盘] 菜单动作出错：{exc}", file=sys.stderr, flush=True)

    # ---------------------------------------------------------------- 通知
    def notify(self, title: str, message: str, timeout: int = 6) -> bool:
        """弹一条系统通知。

        pystray 的 notify 在 Windows 走 Shell_NotifyIcon 气泡（Win10/11 显示为
        toast），在 Linux 走 libnotify。调用方通常在转换线程里，这里再开一个小
        线程发出：通知失败、被系统屏蔽都不该拖慢队列。
        """
        icon = self._icon
        if icon is None:
            return False

        def send() -> None:
            try:
                icon.notify(message, title)
            except Exception as exc:
                print(f"[托盘] 通知发送失败：{exc}", file=sys.stderr, flush=True)

        threading.Thread(target=send, name="omniform-notify", daemon=True).start()
        return True


def labels_for(title_ok: str, title_failed: str, title_skipped: str,
               exists: str, multi: str, menu_show: str, menu_output: str,
               menu_quit: str, verify: str = "") -> dict[str, str]:
    """把调用方渲染好的词条收成一个扁平字典，供 done_text 与菜单使用。"""
    return {
        "done": title_ok,
        "failed": title_failed,
        "skipped": title_skipped,
        "exists": exists,
        "multi": multi,
        "show": menu_show,
        "output": menu_output,
        "quit": menu_quit,
        "verify": verify,
    }
