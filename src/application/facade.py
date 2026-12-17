"""外观：对外唯一 API。

三个入口（CLI/Web/桌面）只调这里，不接触队列、注册表、事件总线。
换 UI 框架成本极低。
"""
from __future__ import annotations

from pathlib import Path

from domain.model import Job, Format, Result
from domain.ports import Detector, Converter
from .events import EventBus, Events
from .queue import JobQueue
from .registry import ConverterRegistry
from .routing import RouteConverter, RoutePlanner


class ConversionService:
    """外观门面：转换能力的唯一出口。"""

    MAX_REJECTED = 200

    def __init__(self, detector: Detector, registry: ConverterRegistry,
                 bus: EventBus, max_workers: int = 4,
                 max_jobs: int = 0, storage=None, max_hops: int = 3,
                 job_retries: int = 1, retry_delay: float = 0.5) -> None:
        self.detector = detector
        self.registry = registry
        self.bus = bus
        self.storage = storage          # 输出目录的持有者，设置页改目录时直接改它
        self.queue = JobQueue(registry, bus, detector, max_workers, max_jobs,
                              retry_attempts=job_retries,
                              retry_delay=retry_delay)
        self.planner = RoutePlanner(registry, max_hops=min(8, max(1, int(max_hops))))
        self._rejected: dict[str, Job] = {}

    # 统一转换入口：普通格式 sources 一项，压缩多项/目录
    def convert(self, sources: list[Path], target: Format,
                preset: dict | None = None) -> str:
        job = Job(sources=list(sources), target_format=target,
                  preset=preset or {})
        try:
            src = self.detector.detect(job.primary_source)
        except Exception as exc:
            # 源文件不可读（权限 / 已被删除）也要给出可读原因，不能抛穿入口层
            return self._reject(job, f"无法识别源文件：{exc}")
        route = self.planner.plan(src, target)
        if route is None:
            return self._reject(job, self.planner.explain(src, target))
        if len(route) == 1:
            converter = route.steps[0].converter
        else:
            converter = RouteConverter(route, self.storage)
        return self.queue.submit(job, converter)

    def _reject(self, job: Job, error: str) -> str:
        """无可用策略/源文件不可读：生成可追踪 job id 并缓存失败状态。"""
        import uuid
        job.status = "failed"
        job.error = error
        jid = f"rejected-{uuid.uuid4().hex[:8]}"
        self._rejected[jid] = job
        while len(self._rejected) > self.MAX_REJECTED:
            self._rejected.pop(next(iter(self._rejected)))
        self.bus.emit(Events.FAILED, job_id=jid, job=job, error=error)
        return jid

    def convert_one(self, source: Path, target: Format,
                    preset: dict | None = None) -> str:
        return self.convert([source], target, preset)

    def targets_for(self, source: Path) -> list[Format]:
        return self.targets_for_format(self.detector.detect(source))

    def targets_for_format(self, src: Format) -> list[Format]:
        """按格式给目标；Web 只拿得到扩展名时走这里。"""
        direct = self.registry.targets_for(src)
        extra = self.planner.extra_targets(src, direct)
        seen = {(f.ext.lower(), f.category, f.codec) for f in direct}
        for fmt in extra:
            key = (fmt.ext.lower(), fmt.category, fmt.codec)
            if key not in seen:
                seen.add(key)
                direct.append(fmt)
        return direct

    def status(self, job_id: str) -> Job | None:
        if job_id in self._rejected:
            return self._rejected[job_id]
        return self.queue.status(job_id)

    def subscribe(self, event: str, handler) -> None:
        self.bus.subscribe(event, handler)

    def wait_all(self) -> None:
        self.queue.wait_all()

    def history(self, limit: int = 50) -> list[tuple[str, Job]]:
        return self.queue.recent(limit)
