"""Web 失败任务重试：服务端保留源，页面刷新后 /api/retry 仍能重跑。"""
from __future__ import annotations

import http.client
import json
import threading
import time
import uuid
from pathlib import Path

from PIL import Image

import interfaces.web_api as wa


class FlakyImage:
    """第一次确定性失败，第二次成功；避免触发队列的瞬时错误自动重试。"""

    def __init__(self, output: Path) -> None:
        self.output = output
        self.calls = 0

    def target_category(self) -> str:
        return "image"

    def supports(self, src, dst) -> bool:
        return True

    def convert(self, job):
        from domain.model import Result
        self.calls += 1
        if self.calls == 1:
            return Result.failure("图片损坏")
        self.output.write_bytes(b"retry-ok")
        return Result.success(self.output)


def _multipart(filename: str, content: bytes, target: str) -> tuple[bytes, str]:
    boundary = "----retry" + uuid.uuid4().hex
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"target\"\r\n\r\n{target}\r\n".encode(),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"quality\"\r\n\r\n85\r\n".encode(),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
         f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
        + content + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), boundary


def _post(conn, path: str, body: bytes = b"", headers: dict | None = None):
    conn.request("POST", path, body=body, headers=headers or {})
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


def _get(conn, path: str):
    conn.request("GET", path)
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


def _wait(conn, jid: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        _, data = _get(conn, f"/api/job?id={jid}")
        if data.get("status") in ("done", "failed"):
            return data
        time.sleep(0.05)
    raise AssertionError(f"job {jid} 超时")


def _retry_diag(jid: str, row: dict) -> str:
    """不可重试时把「到底哪一条不满足」摊开。

    retryable 要求同时满足：非磁盘读回、状态 failed、不是取消、sources 非空且都还在。
    这几个条件里只要有一个不成立，页面上的「重试」就没了，光看 assert 只能靠猜；
    CI 上曾经只在云端红、本机怎么跑都绿，所以把判据全打出来。
    """
    parts = [f"row={row}"]
    job = None
    try:
        job = wa.get_service().status(jid)
    except Exception as exc:                     # noqa: BLE001
        parts.append(f"取 job 失败: {exc}")
    if job is not None:
        srcs = list(getattr(job, "sources", []) or [])
        preset = job.preset if isinstance(job.preset, dict) else {}
        parts.append(
            f"restored={getattr(job, 'restored', None)} status={job.status} "
            f"error={job.error!r} code={job.error_code!r} "
            f"sources={[str(p) for p in srcs]} exists={[Path(p).exists() for p in srcs]} "
            f"upload_dir={preset.get('upload_dir')}"
        )
    for name in ("UPLOAD_ROOT", "RETRY_ROOT"):
        root = Path(getattr(wa, name))
        kids = sorted(p.name for p in root.iterdir()) if root.is_dir() else None
        parts.append(f"{name}={root} exists={root.is_dir()} kids={kids}")
    return " || ".join(parts)


def test_history_never_reports_a_half_moved_job(tmp_path):
    """搬上传目录期间，history 不能读到「目录已走、sources 还指旧位置」的半截状态。

    CI 上就是这么丢的重试按钮：rename 成功、job.sources 还没改，/api/history 正好插进
    这个空档，retryable 变 False。现在搬移连同改 sources 一起在队列锁里做完，
    history 的 recent() 也在同一把锁上，读到的要么是搬之前、要么是搬之后。
    """
    from domain.model import Format, Job

    svc = wa.get_service()
    old = tmp_path / "batch-probe" / "src.jpg"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"x")
    new = tmp_path / "moved" / "src.jpg"
    new.parent.mkdir(parents=True, exist_ok=True)

    job = Job(sources=[old], target_format=Format("webp", "image", None),
              status="failed", output=None, error="图片损坏")
    jid = "job-probe-half-move"
    svc.queue._jobs[jid] = job

    server = wa.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)

    def mover() -> None:
        with svc.queue.locked():
            old.rename(new)
            job.sources = [new]
            time.sleep(0.15)          # 故意拖长，让任何中间态都跑不掉

    try:
        worker = threading.Thread(target=mover)
        worker.start()
        seen = []
        for _ in range(8):
            code, data = _get(conn, "/api/history?limit=50")
            assert code == 200
            row = next(it for it in data["items"] if it["job_id"] == jid)
            seen.append((row["retryable"], row["restored"]))
            time.sleep(0.02)
        worker.join()
        assert seen, "一条都没读到，测试本身没跑起来"
        assert all(retryable for retryable, _ in seen), f"读到过半截状态：{seen}"
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        svc.queue._jobs.pop(jid, None)


def test_stale_retry_dirs_are_swept_on_startup():
    """重试缓存的定时清理会随进程消失，所以开机要补扫；只扫过期的，别碰刚放进去的。"""
    import os
    import shutil

    root = wa.RETRY_ROOT
    root.mkdir(parents=True, exist_ok=True)
    stale = root / "job-sweep-stale"
    fresh = root / "job-sweep-fresh"
    for d in (stale, fresh):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()
        (d / "src.jpg").write_bytes(b"x")
    old = time.time() - 7200            # 两小时没动过，远超 TTL
    os.utime(stale, (old, old))
    os.utime(stale / "src.jpg", (old, old))

    try:
        assert wa._sweep_stale_retries() >= 1
        assert not stale.exists(), "过期批次该被清掉"
        assert fresh.is_dir(), "刚失败的批次还在等用户重试，别当垃圾扫了"
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def test_retry_hands_the_cache_lease_back_when_submit_blows_up(
        tmp_path, monkeypatch):
    """重试中途炸了也要把缓存目录的租约还回去。

    重试前会先撤掉旧任务「TTL 后删缓存」的定时器，免得清理线程撞上新任务。
    但新任务如果提交失败（队列满、识别抛异常），租约就没还回去——那份失败副本
    从此再没有清理者，只能等下次开机扫描。这条盯住它是还回去的。
    """
    from domain.model import Format, Job

    svc = wa.get_service()
    d = tmp_path / "retry-lease"
    d.mkdir(parents=True, exist_ok=True)
    (d / "src.jpg").write_bytes(b"x")
    job = Job(sources=[d / "src.jpg"], target_format=Format("webp", "image", None),
              status="failed", output=None, error="图片损坏")
    job.preset = {"upload_dir": str(d)}
    jid = "job-lease-probe"
    svc.queue._jobs[jid] = job

    def boom(*_a, **_k):
        raise RuntimeError("队列满了")

    monkeypatch.setattr(svc, "retry_detail", boom)
    key = str(d.resolve())
    wa._retry_timers.pop(key, None)

    server = wa.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        code, data = _post(conn, f"/api/retry?id={jid}")
        assert code == 500, data
        assert key in wa._retry_timers, "提交失败后缓存目录没人管了"
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        svc.queue._jobs.pop(jid, None)
        wa._cancel_retry_timer(d)


def test_clear_retry_cache_drops_batches_and_their_timers():
    """「清空重试缓存」：批次目录要真删掉，挂在它们身上的清理定时器也要撤掉。

    清完还留着定时器的话，几十分钟后它会对着一堆已经不存在的路径干活；
    更麻烦的是界面上还显示「有 N 条待重试」。
    """
    import shutil

    root = wa.RETRY_ROOT
    root.mkdir(parents=True, exist_ok=True)
    batch = root / "job-clear-probe"
    shutil.rmtree(batch, ignore_errors=True)
    batch.mkdir()
    (batch / "src.jpg").write_bytes(b"x" * 1024)
    wa._schedule_retry_cleanup(batch)
    key = str(batch.resolve())
    assert key in wa._retry_timers
    assert wa.retry_cache_view()["count"] >= 1

    server = wa.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        code, data = _post(conn, "/api/settings/clear-retry-cache")
        assert code == 200, data
        assert not batch.exists(), "批次目录该被删掉"
        assert key not in wa._retry_timers, "定时器该跟着撤掉"
        assert data["retry"]["count"] == 0
    finally:
        conn.close()
        server.shutdown()
        server.server_close()


def test_retry_cache_view_never_walks_the_tree_on_request(tmp_path, monkeypatch):
    """设置页那行不能等递归：6000 个小文件实测 1.2 秒，每次 /api/settings 都付不起。

    条数现算（只列一层目录），体量交给后台线程 + 30 秒缓存，算之前先回 stale，
    让前端过一会儿再问。这里把 dir_usage 换成睡 1.5 秒的假函数，验证请求不等它。
    """
    import infrastructure.maintenance as maint

    base = tmp_path / "retry-view"
    batch = base / "job-view-probe"
    batch.mkdir(parents=True)
    (batch / "src.jpg").write_bytes(b"x" * 100)
    monkeypatch.setattr(wa, "RETRY_ROOT", base)
    monkeypatch.setattr(wa, "_RETRY_SIZE",
                        {"count": -1, "bytes": 0, "at": 0.0, "busy": False})

    def slow_usage(path):
        time.sleep(1.5)
        return 100, 1

    monkeypatch.setattr(maint, "dir_usage", slow_usage)

    started = time.perf_counter()
    view = wa.retry_cache_view()
    elapsed = time.perf_counter() - started
    assert elapsed < 0.3, f"请求里又去递归了：{elapsed:.2f}s"
    assert view["count"] == 1
    assert view["stale"] is True, "体量还没算出来，得让前端知道要再问一次"

    deadline = time.time() + 6
    while time.time() < deadline:
        view = wa.retry_cache_view()
        if not view["stale"]:
            break
        time.sleep(0.1)
    assert view["stale"] is False, "后台那次没算回来"
    assert view["bytes"] == 100 and view["size"] == "100 B"


def test_startup_sweep_does_not_block_listening(monkeypatch):
    """开机清扫放后台：扫几千个陈年目录要几秒，不能让首屏等它。"""
    calls = []
    gate = threading.Event()

    def slow_sweep(*_a, **_k):
        gate.wait(5)
        calls.append(1)
        return 0

    monkeypatch.setattr(wa, "_sweep_stale_uploads", slow_sweep)
    monkeypatch.setattr(wa, "_sweep_stale_retries", slow_sweep)

    started = time.perf_counter()
    server = wa.create_server("127.0.0.1", 0)
    elapsed = time.perf_counter() - started
    try:
        assert elapsed < 1.5, f"create_server 被清扫拖住了：{elapsed:.2f}s"
        assert calls == [], "清扫还没放行，这里不该已经有结果"
        assert server.server_address[1] > 0, "监听该已经起来了"
    finally:
        gate.set()
        server.server_close()
    deadline = time.time() + 3
    while time.time() < deadline and len(calls) < 2:
        time.sleep(0.05)
    assert len(calls) == 2, "清扫该在后台被叫到（上传死档 + 重试缓存）"


def test_retry_api_after_failed_upload(tmp_path):
    svc = wa.get_service()
    flaky = FlakyImage(tmp_path / "retry-api-out.webp")
    svc.registry._converters.insert(0, flaky)

    server = wa.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        img = tmp_path / "src.jpg"
        Image.new("RGB", (8, 8), "red").save(img)
        body, boundary = _multipart("src.jpg", img.read_bytes(), "webp")
        code, data = _post(conn, "/api/convert", body, {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        })
        assert code == 200 and data["job_id"]
        old_id = data["job_id"]
        assert _wait(conn, old_id)["status"] == "failed"

        code, hist = _get(conn, "/api/history?limit=10")
        assert code == 200
        row = next(it for it in hist["items"] if it["job_id"] == old_id)
        assert row["retryable"] is True, _retry_diag(old_id, row)

        code, new = _post(conn, f"/api/retry?id={old_id}")
        assert code == 200 and new["job_id"] and new["job_id"] != old_id
        final = _wait(conn, new["job_id"])
        assert final["status"] == "done"
        assert flaky.calls == 2
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        import shutil
        shutil.rmtree(wa.RETRY_ROOT, ignore_errors=True)
        try:
            (tmp_path / "retry-api-out.webp").unlink(missing_ok=True)
        except PermissionError:
            # 服务线程可能还没松手，收尾时删不掉不算失败（文件在 pytest 的临时目录里）
            pass
