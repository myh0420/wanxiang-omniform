"""桌面壳的浏览器数据目录：固定一处，关窗时不再删临时目录。

pywebview 默认 private_mode=True：每次启动 mkdtemp，关闭时 rmtree。WebView2 子
进程没退干净就抛 WinError 32 并把它刷到控制台，目录还留在 %TEMP% 里越积越多。
这两条回归把「必须传 private_mode=False + storage_path」和「只清旧残留」钉住。
"""
from __future__ import annotations

import inspect
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from interfaces import desktop  # noqa: E402


class _FakeWebview:
    """只实现 start_ui 用到的签名探测与 start 调用。"""

    def __init__(self) -> None:
        self.captured: dict = {}

    def start(self, func=None, args=None, *, private_mode=True,
              storage_path: str | None = None, icon: str | None = None,
              debug: bool = False) -> None:
        self.captured = {"private_mode": private_mode,
                         "storage_path": storage_path, "icon": icon,
                         "func": func}


def test_start_ui_disables_private_mode_and_pins_storage(monkeypatch, tmp_path) -> None:
    fake = _FakeWebview()
    monkeypatch.setattr(desktop, "webview_storage_dir", lambda: tmp_path / "cache" / "webview")
    monkeypatch.setattr(desktop, "purge_stale_webview_temp", lambda *a, **k: 0)

    desktop.start_ui(fake, None)

    assert fake.captured["private_mode"] is False, "隐私模式会建临时目录并在关窗时删它"
    storage = Path(str(fake.captured["storage_path"]))
    assert storage == tmp_path / "cache" / "webview"
    assert storage.is_dir(), "目录要提前建好，否则 pywebview 会退回共享目录"


def test_start_ui_survives_old_signature(monkeypatch, tmp_path) -> None:
    """更老的 pywebview 没有这两个参数：不能 TypeError 起不来。"""

    class _Old:
        captured: dict = {}

        def start(self, func=None, args=None, icon: str | None = None) -> None:
            _Old.captured = {"icon": icon}

    monkeypatch.setattr(desktop, "webview_storage_dir", lambda: tmp_path / "x")
    monkeypatch.setattr(desktop, "purge_stale_webview_temp", lambda *a, **k: 0)
    old = _Old()
    desktop.start_ui(old, None)
    assert _Old.captured == {"icon": None}


def test_purge_only_removes_stale_webview_dirs(monkeypatch, tmp_path) -> None:
    old = tmp_path / "tmpold001"
    (old / "EBWebView" / "Default").mkdir(parents=True)
    fresh = tmp_path / "tmpfresh01"
    (fresh / "EBWebView").mkdir(parents=True)
    other = tmp_path / "tmpother01"
    other.mkdir()
    (other / "notes.txt").write_text("keep", encoding="utf-8")

    stale = time.time() - 7200
    for p in (old, fresh):
        for child in [p, *p.rglob("*")]:
            os.utime(child, (stale, stale))
    # fresh 的目录树刚被写过：只把根目录时间刷新回现在
    os.utime(fresh, None)

    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("TEMP", str(tmp_path))
    monkeypatch.setenv("TMP", str(tmp_path))
    import tempfile

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

    removed = desktop.purge_stale_webview_temp()
    assert removed == 1
    assert not old.exists(), "旧 WebView 临时目录应被清掉"
    assert fresh.exists(), "刚改过的目录可能正在被用，不能删"
    assert other.exists(), "没有 EBWebView 的目录不许动"


def test_launcher_reuses_desktop_start() -> None:
    """launcher 的桌面入口不能自己再 webview.start()，否则又回到删临时目录的老路。"""
    text = (ROOT / "src" / "launcher.py").read_text(encoding="utf-8")
    assert "start_ui" in text, "launcher 应复用 interfaces.desktop.start_ui"
    assert "webview.start()" not in text
