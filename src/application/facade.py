"""外观：对外唯一 API。

三个入口（CLI/Web/桌面）只调这里，不接触队列、注册表、事件总线。
换 UI 框架成本极低。
"""
from __future__ import annotations

from pathlib import Path

from domain.model import MEDIA, Format, Job
from domain.ports import Detector

from .events import EventBus, Events
from .queue import JobQueue
from .registry import ConverterRegistry
from .routing import RouteConverter, RoutePlanner


class ConversionService:
    """外观门面：转换能力的唯一出口。"""

    MAX_REJECTED = 200

    def __init__(self, detector: Detector, registry: ConverterRegistry,
                 bus: EventBus, max_workers: int | None = None,
                 max_jobs: int = 0, storage=None, max_hops: int = 3,
                 job_retries: int = 1, retry_delay: float = 0.5,
                 history=None, verifier=None) -> None:
        self.detector = detector
        self.registry = registry
        self.bus = bus
        self.storage = storage          # 输出目录的持有者，设置页改目录时直接改它
        # 历史落盘者（可选）：有它，转换历史与任务编号才能跨进程接续
        self.history_store = history
        start_seq = 0
        if history is not None:
            try:
                start_seq = history.max_sequence()
            except Exception:
                start_seq = 0
        self.queue = JobQueue(registry, bus, detector, max_workers, max_jobs,
                              retry_attempts=job_retries,
                              retry_delay=retry_delay,
                              history=history, start_seq=start_seq,
                              verifier=verifier, storage=storage)
        self.planner = RoutePlanner(registry, max_hops=min(8, max(1, int(max_hops))))
        self._rejected: dict[str, Job] = {}

    # 统一转换入口：普通格式 sources 一项，压缩多项/目录
    def convert(self, sources: list[Path], target: Format,
                preset: dict | None = None,
                language: str | None = None) -> str:
        preset = dict(preset or {})
        retry_preset = {k: v for k, v in preset.items()
                        if k != "cancel_event"}
        # 每个任务都挂取消标志：排队中被撤就能整个跳过，音视频在跑也能中途中断。
        # retry_preset 在挂之前算好，重试时不会再复用上一个任务的标志。
        if "cancel_event" not in preset:
            import threading
            preset["cancel_event"] = threading.Event()
        job = Job(sources=list(sources), target_format=target,
                  preset=preset, retry_preset=retry_preset,
                  language=language or "zh-CN")
        try:
            src = self.detector.detect(job.primary_source)
        except Exception as exc:
            # 源文件不可读（权限 / 已被删除）也要给出可读原因，不能抛穿入口层
            return self._reject(job, f"无法识别源文件：{exc}",
                                code="job.source_unreadable",
                                params={"detail": exc})
        route = self.planner.plan(src, target)
        if route is None:
            fallback, code, params = self.planner.explain_parts(src, target)
            return self._reject(job, fallback, code=code, params=params)
        if len(route) == 1:
            converter = route.steps[0].converter
        else:
            converter = RouteConverter(route, self.storage)
        return self.queue.submit(job, converter)

    def _reject(self, job: Job, error: str, *, code: str | None = None,
                params: dict | None = None) -> str:
        """无可用策略/源文件不可读：生成可追踪 job id 并缓存失败状态。"""
        import uuid
        job.status = "failed"
        job.error = error
        job.error_code = code
        job.error_params = {
            key: value if isinstance(value, (str, int, float, bool))
            else str(value)
            for key, value in (params or {}).items()
        }
        jid = f"rejected-{uuid.uuid4().hex[:8]}"
        self._rejected[jid] = job
        while len(self._rejected) > self.MAX_REJECTED:
            self._rejected.pop(next(iter(self._rejected)))
        self.bus.emit(Events.FAILED, job_id=jid, job=job, error=error)
        return jid

    def convert_one(self, source: Path, target: Format,
                    preset: dict | None = None,
                    language: str | None = None) -> str:
        return self.convert([source], target, preset, language=language)

    def retry(self, job_id: str) -> tuple[str | None, str | None]:
        """重跑一个失败任务；源文件还在才允许，返回 (新 job_id, 错误)。"""
        new_id, error, _, _ = self.retry_detail(job_id)
        return new_id, error

    def retry_detail(self, job_id: str) -> tuple[
            str | None, str | None, str | None, dict]:
        """同 retry，但额外返回错误码与参数，供接口层按语言渲染。"""
        old = self.status(job_id)
        if old is None:
            return None, "任务不存在或已被清理", "retry.job_missing", {}
        if old.status != "failed":
            return (None,
                    f"任务当前状态为 {old.status}，只有失败任务可以重试",
                    "retry.not_failed", {"status": old.status})
        if old.error_code == "common.canceled" or old.error == "已取消":
            return None, "已取消的任务不自动重跑", "retry.canceled", {}
        sources = [Path(p) for p in old.sources]
        if not sources or any(not p.exists() for p in sources):
            return (None, "源临时文件已清理，请重新上传",
                    "retry.source_missing", {})
        preset = dict(old.retry_preset or {
            k: v for k, v in old.preset.items() if k != "cancel_event"
        })
        if old.target_format.category == MEDIA:
            import threading
            preset["cancel_event"] = threading.Event()
        try:
            src = self.detector.detect(sources[0])
        except Exception as exc:
            return (None, f"无法识别源文件：{exc}",
                    "retry.source_unreadable", {"detail": exc})
        route = self.planner.plan(src, old.target_format)
        if route is None:
            fallback, code, params = self.planner.explain_parts(
                src, old.target_format)
            return None, fallback, code, params
        converter = (route.steps[0].converter if len(route) == 1
                     else RouteConverter(route, self.storage))
        new_job = Job(sources=sources, target_format=old.target_format,
                      preset=preset,
                      language=old.language,
                      retry_preset=dict(old.retry_preset or {
                          k: v for k, v in preset.items() if k != "cancel_event"
                      }))
        return self.queue.submit(new_job, converter), None, None, {}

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

    def forget_jobs(self, job_ids) -> tuple[list[str], list[str]]:
        """从本次运行的内存台账里丢掉已结束的任务（删除历史记录时用）。"""
        return self.queue.forget(job_ids)

    def history(self, limit: int = 50) -> list[tuple[str, Job]]:
        """转换历史：本次进程里的终态任务 + 从磁盘读回的历史，按时间倒序合并。

        同一 job_id 以内存里的为准（那是正在这次运行里产生的，字段最新）。
        没有 history_store 时退化为「只看本次运行」。
        """
        limit = max(1, int(limit))
        live = self.queue.recent(limit)
        if self.history_store is None:
            return live
        from infrastructure.job_history import job_from_record

        merged = list(live)
        seen = {jid for jid, _ in live}
        try:
            rows = self.history_store.load(limit)
        except Exception:
            rows = []
        for rec in rows:
            jid = str(rec.get("job_id") or "")
            if not jid or jid in seen:
                continue
            job = job_from_record(rec)
            if job is None:
                continue
            seen.add(jid)
            merged.append((jid, job))
        merged.sort(key=lambda kv: kv[1].created_at, reverse=True)
        return merged[:limit]
