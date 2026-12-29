# -*- coding: utf-8 -*-
"""「同时转换几个文件」可调（1.67.0）：设置页改完立刻生效。

覆盖：
1. 默认值按核数算，夹在 2~8 之间。
2. 队列初始并发等于默认值（不传参时）。
3. set_files_workers 越界被夹到 1..16，非数字抛 ValueError。
4. 调大真的变快/变宽：设 6 就同时跑 6 个，设 1 就串行（用会阻塞的假转换器量峰值）。
5. HTTP：POST /api/settings 带 files_workers 落盘、视图里回读、非法值 400。
6. 新进程（新 ConfigStore + build_service）读回上次设置。

配置与产物都落在 .runtime/conc_tmp，不碰用户真实 data/config.json。
"""

from __future__ import annotations

import http.client
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application.events import EventBus  # noqa: E402
from application.queue import (FILES_WORKERS_MAX, FILES_WORKERS_MIN,  # noqa: E402
                               JobQueue, default_files_workers)
from application.registry import ConverterRegistry  # noqa: E402
from domain.model import Job, Result  # noqa: E402
from domain.model import Format  # noqa: E402
from infrastructure.config import ConfigStore  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "conc_tmp"
checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(port: int, path: str, body: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    if body is not None:
        conn.request("POST", path, body=json.dumps(body).encode(),
                     headers={"Content-Type": "application/json"})
    else:
        conn.request("GET", path)
    res = conn.getresponse()
    data = res.read()
    status = res.status
    conn.close()
    try:
        return status, json.loads(data.decode("utf-8"))
    except Exception:
        return status, {"raw": data.decode("utf-8", "replace")}


class BlockingConverter:
    """假转换器：占住 worker 一小会儿，用来数「同时跑了几个」。"""

    def __init__(self, hold: float = 0.35) -> None:
        self.hold = hold
        self.running = 0
        self.peak = 0

    def target_category(self) -> str:
        return "image"

    def convert(self, job: Job) -> Result:
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            time.sleep(self.hold)
            return Result.success(TMP / "out" / f"{job.primary_source.stem}.webp")
        finally:
            self.running -= 1


def measure(queue: JobQueue, converter: BlockingConverter, count: int) -> int:
    """提交 count 个任务，返回实际并发峰值。"""
    src = TMP / "src" / "a.png"
    for i in range(count):
        job = Job(sources=[src], target_format=Format("webp", "image"))
        queue.submit(job, converter)
    queue.wait_all()
    return converter.peak


def main() -> int:
    shutil.rmtree(TMP, ignore_errors=True)
    (TMP / "src").mkdir(parents=True, exist_ok=True)
    (TMP / "src" / "a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (TMP / "out").mkdir(parents=True, exist_ok=True)

    print("\n=== 1. 默认值 ===")
    default = default_files_workers()
    ok(FILES_WORKERS_MIN <= default <= 8, "默认并发夹在 1..8", str(default))
    ok(default >= 2, "默认至少 2 个（单核机器也别串着跑）", str(default))

    print("\n=== 2. 队列初始并发 ===")
    reg = ConverterRegistry()
    queue = JobQueue(reg, EventBus(), HeaderDetector())
    ok(queue.files_workers() == default, "不传参时用默认值", str(queue.files_workers()))
    explicit = JobQueue(reg, EventBus(), HeaderDetector(), max_workers=7)
    ok(explicit.files_workers() == 7, "显式传 7 就是 7", str(explicit.files_workers()))

    print("\n=== 3. 越界夹取 ===")
    ok(queue.set_files_workers(0) == FILES_WORKERS_MIN, "0 被夹到下限", str(FILES_WORKERS_MIN))
    ok(queue.set_files_workers(99) == FILES_WORKERS_MAX, "99 被夹到上限", str(FILES_WORKERS_MAX))
    try:
        queue.set_files_workers("abc")
        ok(False, "非数字应该抛 ValueError")
    except ValueError:
        ok(True, "非数字抛 ValueError")

    print("\n=== 4. 调到几就同时跑几 ===")
    queue.set_files_workers(1)
    slow = BlockingConverter(0.30)
    peak1 = measure(queue, slow, 6)
    ok(peak1 == 1, "设成 1 时严格串行", f"峰值 {peak1}")

    queue.set_files_workers(6)
    wide = BlockingConverter(0.30)
    peak6 = measure(queue, wide, 6)
    ok(peak6 == 6, "设成 6 时 6 个一起跑", f"峰值 {peak6}")

    queue.set_files_workers(3)
    mid = BlockingConverter(0.30)
    peak3 = measure(queue, mid, 9)
    ok(peak3 == 3, "设成 3 时峰值是 3（不是老的 4）", f"峰值 {peak3}")

    # 线程池已经开到 6 个 worker 之后往下降到 1 —— 老写法（只改 _max_workers）在
    # 这里仍然会 6 个并排跑，因为已开的空闲线程照样会被唤醒。
    queue.set_files_workers(1)
    back = BlockingConverter(0.30)
    peak_back = measure(queue, back, 4)
    ok(peak_back == 1, "从 6 降到 1 之后新任务真的是串行", f"峰值 {peak_back}")

    print("\n=== 5. 接口读写 ===")
    cfg_dir = TMP / "cfg"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    saved_store = web_api._config_store      # 用完恢复，别污染同一进程里的其他用例
    web_api._config_store = ConfigStore(cfg_dir / "config.json")
    server = web_api.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    import threading
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, data = call(port, "/api/settings")
        ok(status == 200, "GET /api/settings 正常", str(status))
        ok(data.get("files_workers") == default,
           "视图里带当前并发", str(data.get("files_workers")))
        ok(data.get("files_workers_default") == default,
           "视图里带默认值", str(data.get("files_workers_default")))
        ok(data.get("files_workers_max") == FILES_WORKERS_MAX,
           "视图里带上限", str(data.get("files_workers_max")))

        status, data = call(port, "/api/settings", {"files_workers": 6})
        ok(status == 200 and data.get("files_workers") == 6,
           "保存 6 后视图就是 6", str(data.get("files_workers")))
        ok(web_api.get_service().queue.files_workers() == 6,
           "运行中的队列也立刻是 6",
           str(web_api.get_service().queue.files_workers()))

        status, data = call(port, "/api/settings", {"files_workers": 99})
        ok(status == 200 and data.get("files_workers") == FILES_WORKERS_MAX,
           "填 99 被夹到上限并回显", str(data.get("files_workers")))

        status, data = call(port, "/api/settings", {"files_workers": "abc"})
        ok(status == 400 and data.get("error_code") == "http.bad_files_workers",
           "非数字回 400 http.bad_files_workers", str(data))
    finally:
        server.shutdown()
        server.server_close()

    print("\n=== 6. 新实例读回 ===")
    store = ConfigStore(cfg_dir / "config.json")
    ok(store.get("files_workers") == FILES_WORKERS_MAX,
       "配置落盘了", str(store.get("files_workers")))
    web_api._config_store = saved_store
    import bootstrap
    svc = bootstrap.build_service(max_jobs=0, files_workers=5)
    ok(svc.queue.files_workers() == 5,
       "启动参数 files_workers 能透传到队列", str(svc.queue.files_workers()))

    failed = [name for good, name in checks if not good]
    print(f"\n共 {len(checks)} 项，通过 {len(checks) - len(failed)}，失败 {len(failed)}")
    if failed:
        print("  失败：" + "，".join(failed))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
