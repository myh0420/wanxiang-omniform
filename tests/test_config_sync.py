"""配置文件的跨入口一致性：命令行刚写的东西，界面必须看得见，反之亦然。

界面是常驻进程，配置在内存里有一份；命令行每次都新起进程、读写同一个
data/config.json。原来的 ConfigStore「读一次缓存到死、写的时候整份覆盖」，
于是：命令行存完预设，界面刷新也看不见；界面再存一次设置，会把命令行刚写
的 presets 整段抹掉。这里盯住三条：外部改动能被读到、写前合并、原子落盘。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.config import ConfigStore  # noqa: E402


def _path(tmp_path: Path) -> Path:
    return tmp_path / "config.json"


def test_external_write_is_visible(tmp_path):
    path = _path(tmp_path)
    cli_style = ConfigStore(path)          # 想象成命令行那个进程
    cli_style.set("presets", [{"name": "网页压缩", "target": "webp"}])
    gui_style = ConfigStore(path)          # 界面进程（启动时读到旧快照）
    assert gui_style.get("presets")[0]["name"] == "网页压缩"
    # 界面进程的缓存还在：外部再改，get 要能跟上
    cli_style.set("presets", [{"name": "新的一套", "target": "pdf"}])
    assert gui_style.get("presets")[0]["name"] == "新的一套"


def test_save_merges_instead_of_clobbering(tmp_path):
    path = _path(tmp_path)
    gui = ConfigStore(path)
    gui.set("theme", "dark")               # 界面：先存了主题
    cli = ConfigStore(path)
    cli.set("presets", [{"name": "命令行建的", "target": "webp"}])
    # 界面此时内存里还没有 presets，但它写别的键时不能把这批抹掉
    gui.set("locale", "zh-CN")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"
    assert data["locale"] == "zh-CN"
    assert data["presets"][0]["name"] == "命令行建的"


def test_write_is_atomic_and_readable(tmp_path):
    path = _path(tmp_path)
    store = ConfigStore(path)
    store.set("presets", [{"name": "a", "target": "webp"}])
    # 落盘不能留 .tmp 尾巴，且文件要是完整 JSON
    assert not list(tmp_path.glob("*.tmp"))
    assert json.loads(path.read_text(encoding="utf-8"))["presets"][0]["name"] == "a"
