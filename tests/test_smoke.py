"""快速冒烟：不依赖外部二进制，只验证组装、注册表与插件声明能起来。

慢的真实引擎测试在 test_suites.py 里，标记为 suite。
"""
from __future__ import annotations

from bootstrap import build_service
from domain.model import DATA, IMAGE, Format


def test_data_domain_targets():
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("csv", DATA))}
    assert {"xlsx", "json", "jsonl", "tsv"} <= exts


def test_image_domain_targets():
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("png", IMAGE))}
    # jpeg 是 jpg 的别名：不重复出现在目标列表，但转换时允许产出 .jpeg
    assert {"jpg", "webp", "gif", "bmp", "tiff"} <= exts


def test_archive_folder_targets():
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("dir", "folder"))}
    assert {"zip", "7z", "tar", "tar.gz", "tar.xz"} <= exts
