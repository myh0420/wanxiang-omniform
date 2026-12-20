"""压缩归档域插件：压缩（任意文件/文件夹 → ZIP/TAR 系列）与解压。

与其他域同构：策略声明支持的格式对，模板方法负责探测与校验，
差异步骤只有"规划输出路径 + 调引擎"。
"""
from __future__ import annotations

import shutil

from domain.converter import BaseConverter
from domain.model import (
    ARCHIVE,
    Format,
    Formats,
    Job,
    Result,
)
from domain.ports import Engine
from infrastructure.output_naming import output_suffix

ARCHIVE_OUTPUTS = [Formats.ZIP, Formats.SEVEN_Z, Formats.TAR,
                   Formats.TAR_GZ, Formats.TAR_XZ, Formats.TAR_BZ2,
                   Formats.TAR_ZST, Formats.GZ, Formats.XZ, Formats.BZ2,
                   Formats.ZST, Formats.BR, Formats.LZ4,
                   Formats.ZIP_SPLIT, Formats.SEVEN_Z_SPLIT]
_SPLIT_TARGETS = {"zip-split", "7z-split"}
_STREAM_TARGETS = {"gz", "xz", "bz2", "zst", "br", "lz4"}


class ArchiveConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return ARCHIVE

    def supported_targets(self, src: Format) -> list[Format]:
        # 压缩包 → 解压到文件夹；其他任意格式 → 可压缩为 ZIP/TAR 系列
        if src.category == ARCHIVE:
            return [Formats.UNZIP]
        return list(ARCHIVE_OUTPUTS)

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        if job.target_format.ext == "unzip":
            output = self.storage.plan_output_dir(job.primary_source)
        elif job.target_format.ext in _SPLIT_TARGETS:
            # 分卷产物是一组文件，统一放进独立目录，避免和已有文件混在一起
            output = self.storage.plan_output_dir(
                job.primary_source,
                suffix=output_suffix(job.language, "volumes", "volumes"),
            )
        elif job.target_format.ext in _STREAM_TARGETS:
            # gzip/xz/bz2 是单文件流，保留原文件名做前缀：报告.txt → 报告.txt.gz
            output = self.storage.plan_output(
                job.primary_source, job.target_format.ext,
                name=job.primary_source.name,
            )
        else:
            output = self.storage.plan_output(
                job.primary_source, job.target_format.ext,
                name=job.preset.get("output_name"),
            )
        try:
            result = engine.run(job, job.preset, output)
            # 密码用后即清，不长期留在任务对象内存里
            if job.preset:
                job.preset.pop("password", None)
            # 失败时清掉本次尝试创建的产物/空目录，避免污染输出区或占住名字导致下次 -1
            if not result.ok:
                try:
                    if output.is_dir():
                        shutil.rmtree(output, ignore_errors=True)
                    elif output.exists():
                        output.unlink()
                except OSError:
                    pass
            return result
        finally:
            self.storage.release_reservation(output)
