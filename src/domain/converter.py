"""转换器基类：模板方法。

定义不可变的转换骨架，子类只填差异步骤（do_convert / 前置校验）。
可靠性由骨架保证，不会漏掉探测、校验、落盘、通知。
"""
from __future__ import annotations

from .model import ARCHIVE, Format, Job, Result
from .ports import Detector, Engine


class BaseConverter:
    """模板方法：一次转换的固定流程。"""

    # 打印这类动作的成果是纸，不是文件：产物校验要跳过它，否则会被判「产物为空」
    produces_output = True

    def __init__(self, detector: Detector, engine: Engine) -> None:
        self.detector = detector
        self.engine = engine

    # ---- 子类必须实现 ----
    def supported_targets(self, src: Format) -> list[Format]:
        """给定源格式，返回可转的目标格式列表（供界面智能过滤）。"""
        raise NotImplementedError

    def target_category(self) -> str:
        """本转换器负责的目标域。"""
        raise NotImplementedError

    # ---- 模板方法骨架 ----
    def supports(self, src: Format, dst: Format) -> bool:
        return dst.category == self.target_category() and dst in self.supported_targets(src)

    def precheck(self, job: Job) -> Result | None:
        """不需要引擎在位就能判定的参数校验；返回 None 表示放行。

        引擎缺失时不先跑这一层，用户只会看到「转换引擎未就绪」，
        真正可操作的「音频目标不能设分辨率」被盖住（CI 无 ffmpeg 时暴露）。
        """
        return None

    def convert(self, job: Job, engine: Engine | None = None) -> Result:
        eng = engine or self.engine

        # 0. 参数预检：纯计算，必须早于引擎检查
        pre = self.precheck(job)
        if pre is not None:
            return pre

        # 1. 引擎可用性检查
        if not eng.available():
            return Result.failure("转换引擎未就绪，请先安装。",
                                  code="job.engine_unavailable")

        # 2. 探测真实格式（不信任扩展名）
        try:
            real_src = self.detector.detect(job.primary_source)
        except Exception as exc:
            return Result.failure(f"无法识别源文件：{exc}",
                                  code="job.source_unreadable",
                                  params={"detail": exc})

        # 3. 校验格式对是否支持
        if not self.supports(real_src, job.target_format):
            return Result.failure(
                f"不支持 {real_src.ext} → {job.target_format.ext} 的转换",
                code="job.unsupported_pair",
                params={"src": real_src.ext, "dst": job.target_format.ext},
            )

        # 3.5 目标体积只对图片域有意义：其它域收到这个参数必须明说，
        #     否则用户会以为「压到 200KB」生效了，实际是静默忽略
        target_kb = (job.preset or {}).get("target_kb")
        size_ok = (job.target_format.category == "image"
                   or job.target_format.ext == "pdf-shrink")
        if target_kb not in (None, "") and not size_ok:
            return Result.failure(
                "目标体积只对图片目标（jpg / webp / png / avif / heic / jxl）"
                "和「PDF 瘦身」有效；其它 PDF 目标请改用「PDF 瘦身」。",
                code="job.target_size_unsupported",
            )

        # 4. 执行转换（子类只关心这一步）
        try:
            result = self.do_convert(job, eng, real_src)
        except Exception as exc:
            return Result.failure(f"转换失败：{exc}",
                                  code="job.convert_failed",
                                  params={"detail": exc})

        # 5. 结果校验：产物必须存在且非空（解压产物是目录：存在即可）
        #    打印这类「成果是纸不是文件」的动作没有产物，跳过这一步
        if result.ok and self.produces_output:
            out = result.output
            if out is None or not out.exists():
                return Result.failure("转换产物为空，请检查源文件。",
                                      code="job.empty_output")
            if out.is_file() and out.stat().st_size == 0:
                # 单文件压缩流解出的空文件是合法结果；其他空产物仍视为失败
                if not (job.target_format.ext == "unzip"
                        and real_src.category == ARCHIVE):
                    return Result.failure("转换产物为空，请检查源文件。",
                                          code="job.empty_output")

        return result

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        """留给子类的差异步骤。"""
        raise NotImplementedError
