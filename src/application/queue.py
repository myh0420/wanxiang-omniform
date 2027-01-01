"""任务队列：命令模式 + 并发调度 + 进度事件。"""
from __future__ import annotations

import contextvars
import os
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext as _null_context
from threading import Condition, Lock

from domain.model import ARCHIVE, MEDIA, Job, Result
from domain.ports import Converter

from .events import EventBus, Events

# 按域分流并发：视频转码吃 CPU/GPU，文档转换要抢 LibreOffice 锁，
# 统一 4 个 worker 会让它们互相拖慢。
_DOMAIN_POOLS = {
    MEDIA: 2,          # 同时最多 2 个 FFmpeg 进程
    "document": 1,     # LibreOffice 已有跨进程锁，多开无益
    ARCHIVE: 2,        # 压缩/解压是磁盘密集
}

# 「其它」池：图片、文本、数据表、字幕、字体这些都落在这里。
# 实测 24 张 2400x1800 的图转 webp：1 个 worker 约 23~45 秒，4 个约 9~25 秒，
# 8 个约 6.5~11.6 秒（Pillow 在 C 层放了 GIL，多开确实并得起来）。
# 文档类反过来：3 份 xlsx→pdf，1 个 worker 60.7s、2 个 56.0~66.8s，
# 差异落在噪声里，还要冒 LibreOffice 抢锁的风险，所以那里保持 1。
FILES_WORKERS_MIN = 1
FILES_WORKERS_MAX = 16


def default_files_workers() -> int:
    """按核数给个能用的默认值：半核起步，夹在 2~8 之间。"""
    cpu = os.cpu_count() or 4
    return max(2, min(8, cpu // 2))


# 只自动重试“换一次就可能好”的错误：引擎锁、临时占用、超时。
# 文件损坏、密码错误、格式不支持等确定性失败重试只会拖慢终态。
_TRANSIENT_ERRORS = (
    "正被其他任务占用",
    "资源忙",
    "另一个程序",
    "文件被占用",
    "拒绝访问",
    "permission denied",
    "being used",
    "temporarily",
    "timeout",
    "timed out",
    "超时",
    "稍后重试",
    "锁定",
)


class JobQueue:
    def __init__(self, registry, bus: EventBus, detector, max_workers: int | None = None,
                 max_jobs: int = 0, retry_attempts: int = 1,
                 retry_delay: float = 0.5, retry_max_delay: float = 4.0,
                 history=None, start_seq: int = 0, verifier=None,
                 storage=None) -> None:
        self.registry = registry
        self.bus = bus
        self.detector = detector
        self.max_jobs = max_jobs        # 0 = 不限制（CLI 批量需要回查每个任务）
        self.retry_attempts = max(0, int(retry_attempts))
        self.retry_delay = max(0.0, float(retry_delay))
        self.retry_max_delay = max(self.retry_delay, float(retry_max_delay))
        # 历史落盘者：None 表示不记（CLI 一次性进程没必要）
        self.history = history
        # 产物抽检器：签名同 infrastructure.verify.verify_output，None 表示不验
        self.verifier = verifier
        # 输出目录策略的持有者：只用来在动手前判「同名冲突＝跳过」
        self.storage = storage
        # 序号接历史最大值往上走：重启后不会再把新任务叫成 job-1 撞上历史里的 job-1
        self._seq = max(0, int(start_seq))
        self._pools: dict[str, ThreadPoolExecutor] = {
            category: ThreadPoolExecutor(max_workers=size,
                                         thread_name_prefix=category[:4])
            for category, size in _DOMAIN_POOLS.items()
        }
        self._default_pool = ThreadPoolExecutor(
            max_workers=FILES_WORKERS_MAX, thread_name_prefix="files")
        # 单文件池的「真正同时跑几个」由这个闸门控制，而不是线程池的 max_workers：
        # ThreadPoolExecutor 往上调立刻见效，往下降却不生效（已开的 worker 线程还在，
        # 一有空闲就会被唤醒继续干活），用户把 8 调成 2、界面显示 2、实际还跑 8 个。
        self._files_limit = int(max(FILES_WORKERS_MIN,
                                    min(FILES_WORKERS_MAX,
                                        max_workers if max_workers is not None
                                        else default_files_workers())))
        self._files_running = 0
        self._files_gate = Condition()
        self._futures: dict[str, Future] = {}
        self._jobs: dict[str, Job] = {}
        self._lock = Lock()

    def submit(self, job: Job, converter: Converter) -> str:
        pool = self._pools.get(converter.target_category(), self._default_pool)
        with self._lock:
            self._seq += 1
            jid = f"job-{self._seq}"
            job.max_attempts = 1 + self.retry_attempts
            self._jobs[jid] = job
            self._prune_locked()
        self.bus.emit(Events.QUEUED, job_id=jid, job=job)
        # 把提交方的上下文带进工作线程：storage.use_output_dir 这类 contextvar
        # 覆盖（监听文件夹按目录落产物）只有在执行时还看得见才生效。
        ctx = contextvars.copy_context()
        if pool is self._default_pool:
            future = pool.submit(ctx.run, self._run_gated, jid, job, converter)
        else:
            future = pool.submit(ctx.run, self._run, jid, job, converter)
        with self._lock:
            self._futures[jid] = future
        return jid

    @staticmethod
    def _is_transient(error: str | None) -> bool:
        text = (error or "").casefold()
        return any(marker.casefold() in text for marker in _TRANSIENT_ERRORS)

    def _retry_delay_for(self, attempt: int) -> float:
        # attempt 是刚失败的那一次（1 基）：第 1 次失败后等 base，之后指数退避
        return min(self.retry_max_delay,
                   self.retry_delay * (2 ** max(0, attempt - 1)))

    def files_workers(self) -> int:
        """「单文件」池当前允许同时跑几个。"""
        return self._files_limit

    def set_files_workers(self, workers) -> int:
        """运行中调整「单文件」池的并发，返回实际的落定值。

        只改闸门、不重建线程池：重建会把正在跑的转换连同排队中的任务一起丢掉；
        改闸门则是「已经在跑的做完，新进的按新额度放行」，升和降都立刻生效。
        """
        n = max(FILES_WORKERS_MIN, min(FILES_WORKERS_MAX, int(workers)))
        with self._files_gate:
            self._files_limit = n
            self._files_gate.notify_all()
        return n

    def _run_gated(self, jid: str, job: Job, converter: Converter) -> Result:
        """单文件池的入口：拿不到名额就在这儿等，不占 CPU 也不占转换引擎。"""
        with self._files_gate:
            while self._files_running >= self._files_limit:
                self._files_gate.wait()
            self._files_running += 1
        try:
            return self._run(jid, job, converter)
        finally:
            with self._files_gate:
                self._files_running -= 1
                self._files_gate.notify()

    def _prune_locked(self) -> None:
        """常驻服务里清理已结束的旧任务，避免任务表无限增长。

        只删 done/failed 的条目；运行中的任务永远保留。
        """
        limit = self.max_jobs
        if limit <= 0 or len(self._jobs) <= limit:
            return
        for jid in list(self._jobs.keys()):
            if len(self._jobs) <= limit:
                break
            if self._jobs[jid].status in ("done", "failed"):
                self._jobs.pop(jid, None)
                self._futures.pop(jid, None)

    def _run(self, jid: str, job: Job, converter: Converter) -> Result:
        # 排队期间被撤掉的：直接终态，不必再占一个 worker 跑一遍
        event = job.preset.get("cancel_event") if isinstance(job.preset, dict) else None
        if event is not None and event.is_set():
            return self._finish_canceled(jid, job)
        job.status = "running"
        if job.started_at is None:
            # 只记第一次：自动重试的等待时间也要算进总耗时，否则「用时」会偏乐观
            job.started_at = time.time()
        self.bus.emit(Events.PROGRESS, job_id=jid, job=job, percent=0.0)

        result: Result
        max_attempts = max(1, job.max_attempts)
        # 「另存为」的名字在这里落地：插件各自调 plan_output，改不动几十处调用，
        # 就在 worker 线程里覆盖产物主名（上下文变量，线程间互不串）。
        wanted = job.preset.get("output_name") if isinstance(job.preset, dict) else None
        namer = (self.storage.use_output_name if self.storage is not None
                 else _null_context)
        for attempt in range(1, max_attempts + 1):
            job.attempt = attempt
            try:
                with namer(wanted):
                    result = self._skip_result(job) or converter.convert(job)
            except Exception as exc:            # 插件抛穿时也要落一个终态，不能永远 running
                result = Result.failure(
                    f"{type(exc).__name__}: {exc}",
                    code="job.exception",
                    params={"detail": f"{type(exc).__name__}: {exc}"},
                )
            if result.ok or attempt >= max_attempts:
                break
            if not self._is_transient(result.error):
                break

            delay = self._retry_delay_for(attempt)
            job.error = result.error
            job.error_code = result.error_code
            job.error_params = dict(result.error_params)
            self.bus.emit(Events.RETRY, job_id=jid, job=job,
                          attempt=attempt, max_attempts=max_attempts,
                          delay=delay, error=result.error)
            if delay:
                time.sleep(delay)

        # 转换引擎内部可能已更新进度，这里兜底到 100 或 0
        percent = 100.0 if result.ok else job.progress
        self.bus.emit(Events.PROGRESS, job_id=jid, job=job, percent=percent)

        # 先落「结束时刻」再发终态事件：订阅者和前端可能在事件里立刻查一次视图，
        # 那时状态已经是终态，duration 不能还是 None（回归里就撞见过这个时间窗）
        job.finished_at = time.time()

        if result.ok:
            job.status = "done"
            job.output = result.output
            job.error = None
            job.error_code = None
            job.error_params = {}
            job.note_code = result.note_code
            job.note_params = dict(result.note_params or {})
            self._verify_job(job)
            self.bus.emit(Events.DONE, job_id=jid, job=job, result=result)
        else:
            job.status = "failed"
            job.error = result.error
            job.error_code = result.error_code
            job.error_params = dict(result.error_params)
            self.bus.emit(Events.FAILED, job_id=jid, job=job, error=result.error)
        self._record_history(jid, job)
        with self._lock:
            self._prune_locked()      # 结束后再清一次，常驻服务不会拖着一堆旧任务
        return result

    def _finish_canceled(self, jid: str, job: Job) -> Result:
        """排队中就被撤掉的任务：给终态，但不写历史。

        取消是用户自己的决定，不该混进「转换历史」里去污染成功/失败统计；
        但界面上仍要给出终态与原因，所以按 failed + common.canceled 落，
        前端和接口层早就在按这个错误码认「取消」。
        """
        job.status = "failed"
        job.error = "已取消"
        job.error_code = "common.canceled"
        job.error_params = {}
        job.progress = 0.0
        job.finished_at = time.time()
        self.bus.emit(Events.FAILED, job_id=jid, job=job, error=job.error)
        with self._lock:
            self._prune_locked()
        return Result.failure("已取消", code="common.canceled")

    def _skip_result(self, job: Job) -> Result | None:
        """同名「跳过」档：目标名已经有货，就整个任务不跑，直接指向现成文件。

        为什么在队列这一层判：插件内部命名规则太多（分目录、-split、合并 PDF），
        逐个改不现实；这里只按「同源同名同扩展名」这一公开规则预判，判不准就正常
        转换——退化方向是「照旧转」，不会把该转的跳掉。

        返回的 Result 仍是 ok：用户要的产物本来就在那儿，标成失败反而让他拿不到路径。
        跳过属于「有话说」而不是「出错」，所以走 note 不走 error，抽检也会照常跑一遍。
        """
        if self.storage is None:
            return None
        # 只对「单源文件」启用：多源合并（多图合 PDF、多文件打包）的输出名不等于
        # 任何一个源的 stem，跳过会把用户刚改的参数连带吞掉，一律照旧转换。
        if len(job.sources) != 1:
            return None
        target = job.target_format
        name = job.preset.get("output_name") if job.preset else None
        try:
            hit = self.storage.skip_target(
                job.primary_source, target.ext,
                name=str(name) if name else None,
                category=target.category,
            )
        except Exception:            # 预判失败就照旧转换，不能因此把任务弄挂
            return None
        if hit is None:
            return None
        return Result.success(hit, note_code="job.skipped",
                              note_params={"name": hit.name})

    def _verify_job(self, job: Job) -> None:
        """成功后再抽检一遍产物；不合格只挂标记，不改「完成」这个结论。

        不翻转状态是有意的：产物确实生成了，用户要能打开、能定位；
        把它变成失败反而拿不到路径。界面上用 ⚠ 单独提示「打开看过再说」。
        """
        if self.verifier is None or job.output is None:
            return
        try:
            code, params = self.verifier(job.output, job.target_format.ext,
                                         job.target_format.category)
        except Exception:          # 校验器自身出错：沉默，绝不据此判失败
            return
        if not code:
            return
        job.verify_code = code
        job.verify_params = dict(params or {})

    def _record_history(self, jid: str, job: Job) -> None:
        """终态落盘，重启后历史页还能看到；写失败不影响本次结果。"""
        if self.history is None:
            return
        try:
            self.history.record({
                "job_id": jid,
                "sources": [str(p) for p in job.sources],
                "target": job.target_format.ext,
                "category": job.target_format.category,
                "codec": job.target_format.codec,
                "status": job.status,
                "output": str(job.output) if job.output else None,
                "created_at": job.created_at,
                "started_at": job.started_at,
                "finished_at": job.finished_at,
                "error": job.error,
                "error_code": job.error_code,
                "error_params": dict(job.error_params or {}),
                "note_code": job.note_code,
                "note_params": dict(job.note_params or {}),
                "verify_code": job.verify_code,
                "verify_params": dict(job.verify_params or {}),
            })
        except Exception:            # 磁盘满、路径被删……都只丢历史，不改转换结论
            pass

    def recent(self, limit: int = 50) -> list[tuple[str, Job]]:
        """最近的已完成任务（含失败），新的在前，供转换历史页使用。"""
        with self._lock:
            items = [(jid, job) for jid, job in self._jobs.items()
                     if job.status in ("done", "failed")]
        items.sort(key=lambda kv: kv[1].created_at, reverse=True)
        return items[:max(1, limit)]

    def locked(self):
        """借用队列锁：改 job 的可见状态时用它把「半截状态」挡在 history 与 status 之外。

        起因：失败任务的上传目录要先 rename 进重试缓存，再改 job.sources；这两步之间
        目录已在新位置、sources 还指着旧路径，此刻被 /api/history 读到就是一条
        「失败但点不了重试」的假记录（CI 上就这么丢的重试按钮）。history 的
        recent() 与 status() 都在这把锁里，所以包进去就再没有中间态可看。
        只做属性赋值与 rename 这类毫秒级动作，别在锁里做删目录、拷大文件。
        """
        return self._lock

    def status(self, jid: str) -> Job | None:
        with self._lock:
            return self._jobs.get(jid)

    def forget(self, job_ids) -> tuple[list[str], list[str]]:
        """把已结束的任务从本次运行的内存台账里丢掉，返回（丢掉的, 动不了的）。

        为什么必须有这一步：历史页合并「内存里的任务」和「磁盘上的记录」，
        只删磁盘的话，用户在当前进程里转过的那些照样列出来 —— 点了删除、刷新
        又回来，等于骗人。正在排队/正在跑的任务一律不动（把一条还在写产物的
        记录删掉，既丢进度也没意义），原样报回去让界面说清「这条还在跑」。
        """
        removed: list[str] = []
        running: list[str] = []
        with self._lock:
            for jid in job_ids:
                job = self._jobs.get(jid)
                if job is None:
                    continue
                if job.status in ("pending", "running"):
                    running.append(jid)
                    continue
                self._jobs.pop(jid, None)
                removed.append(jid)
        return removed, running

    def restore(self, recent_seconds: float = 600.0,
                recent_limit: int = 5) -> list[tuple[str, Job]]:
        """页面刷新后重建队列用：没结束的全给，已结束的只给最近一小段。

        为什么不像 recent() 那样只给结束的：正在排队/正在跑的任务如果刷新一下就
        从界面上消失，用户既看不到进度、也点不到取消，只能去历史页猜——手机切后台
        被系统回收再回来就是这个处境。已结束的给一小段是为了还能点下载/取件。
        """
        now = time.time()
        with self._lock:
            items = list(self._jobs.items())
        active: list[tuple[str, Job]] = []
        finished: list[tuple[str, Job]] = []
        for jid, job in items:
            if job.status in ("pending", "running"):
                active.append((jid, job))
            elif job.status in ("done", "failed"):
                if now - float(job.created_at or 0.0) <= recent_seconds:
                    finished.append((jid, job))
        finished.sort(key=lambda kv: kv[1].created_at, reverse=True)
        out = active + finished[:max(0, recent_limit)]
        out.sort(key=lambda kv: kv[1].created_at)      # 最旧的在前，前端依次挂上去
        return out

    def wait_all(self) -> None:
        with self._lock:
            futures = list(self._futures.values())
        for f in futures:
            f.result()
