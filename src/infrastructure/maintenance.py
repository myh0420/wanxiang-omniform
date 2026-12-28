"""缓存与历史的体量统计、清理。设置页「清理」那一块用它。

只统计、只清理明确属于「可重建」的目录：
- 预览缓存（Office/PDF 排版结果，打开文件时会重新生成）
- 临时目录（多跳转换的中转、解压半成品）
- 下载缓存（引擎/字体安装包，需要时能重下）
- 输出目录里的 .route-tmp 与跨进程锁目录

用户自己的产物目录、已安装的语言包都不在这里的清理范围内。
"""
from __future__ import annotations

import shutil
from pathlib import Path

# 单次统计的上限：目录异常膨胀时不至于把设置页卡住
MAX_ENTRIES = 20000


def dir_usage(path: Path) -> tuple[int, int]:
    """返回 (字节数, 文件数)；目录不存在给 (0, 0)，读不了的条目跳过。"""
    total = 0
    files = 0
    try:
        if not path.exists():
            return 0, 0
        if path.is_file():
            return path.stat().st_size, 1
        seen = 0
        for entry in path.rglob("*"):
            seen += 1
            if seen > MAX_ENTRIES:      # 按遍历条目限流，文件数只数文件
                break
            try:
                if entry.is_file():
                    total += entry.stat().st_size
                    files += 1
            except OSError:
                continue
    except OSError:
        return total, files
    return total, files


def clear_dir(path: Path) -> tuple[int, int]:
    """清空目录内容但保留目录本身；返回 (释放字节数, 删除条目数)。

    删不掉的条目（正被预览占用的文件）跳过：清理是打扫，不是主线。
    """
    freed = 0
    removed = 0
    try:
        if not path.is_dir():
            return 0, 0
        for entry in list(path.iterdir()):
            try:
                if entry.is_dir() and not entry.is_symlink():
                    size, _ = dir_usage(entry)
                    shutil.rmtree(entry, ignore_errors=True)
                else:
                    size = entry.stat().st_size
                    entry.unlink()
                freed += size
                removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return freed, removed


def human_size(num: int) -> str:
    """给界面用的短格式：1.2 GB / 380 MB / 12 KB。"""
    value = float(max(0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"
