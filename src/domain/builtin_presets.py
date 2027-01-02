"""内置参数档：不写配置文件，随时可选的质量取向。

网页「监视」页和命令行 `watch --preset` 共用这一份。名字带 ``builtin:`` 前缀，
存进监听项/命令行就是这个字符串：解析时前缀直接翻成参数，不去读配置，
所以用户删掉自己的预设不会把它一起带走，新机器一个预设都没有时也有可选值。

为什么放 domain：这里只有「名字 → 参数字典」这一层纯数据与查表，不碰配置、
不碰界面，两个入口都能引。
"""

from __future__ import annotations

BUILTIN_PREFIX = "builtin:"

# quality 只对图片、PDF 瘦身、音视频有意义；纯格式转换（docx→pdf）本来不吃它。
BUILTIN_PRESETS: dict[str, dict] = {
    "small": {"quality": 60, "profile": "compat"},
    "balanced": {"quality": 80, "profile": "compat"},
    "high": {"quality": 95, "profile": "compat"},
    "lossless": {"quality": 100, "profile": "compat"},
    "web": {"quality": 75, "profile": "web"},
}

# 命令行的顺序与网页下拉一致：体积小 → 均衡 → 高质量。
BUILTIN_ORDER: tuple[str, ...] = ("small", "balanced", "high", "lossless", "web")


def builtin_key(name: str) -> str:
    """`builtin:small` / `builtin:SMALL` / 多余空白 → `small`；不带前缀返回空串。"""
    text = str(name or "").strip()
    if not text.lower().startswith(BUILTIN_PREFIX):
        return ""
    return text[len(BUILTIN_PREFIX):].strip().lower()


def resolve_builtin(name: str) -> dict | None:
    """内置档名 → 参数字典的副本；不认识的名字返回 None。

    返回副本：调用方可能把 target/输出目录之类的键塞进去，不能脏了这张表。
    """
    key = builtin_key(name)
    if not key:
        return None
    entry = BUILTIN_PRESETS.get(key)
    return dict(entry) if entry else None


def builtin_names() -> list[str]:
    """给帮助文本与预设列表用：`builtin:small`、`builtin:balanced` …"""
    return [f"{BUILTIN_PREFIX}{key}" for key in BUILTIN_ORDER]
