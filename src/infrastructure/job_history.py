"""转换历史落盘：一行一条 JSON，进程重启后仍能看到「转过什么、存哪了」。

只记展示需要的字段（源、目标、状态、产物、时间、错误身份），不记 preset
之类的执行参数：源文件可能早已被清理，历史用于回看与定位，不当重试依据。

写入策略：
- 正常情况追加一行，O(1)，不阻塞转换线程；
- 超过上限时读全部、留尾部 limit 条、写临时文件再 os.replace，
  避免边写边删把文件写坏（Windows 上更是不能边读边截断）。
- 任何 IO 异常都吞掉：历史写不进去不该改变一次转换的结果。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

MAX_RECORDS = 500


def job_from_record(rec: dict):
    """把一条历史记录还原成 Job（仅展示用，不参与执行）。"""
    from domain.model import Format, Job

    def _ts(key: str) -> float | None:
        value = rec.get(key)
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    sources = [Path(str(p)) for p in (rec.get("sources") or []) if p]
    if not sources:
        return None
    output = rec.get("output")
    job = Job(
        sources=sources,
        target_format=Format(str(rec.get("target") or ""),
                             str(rec.get("category") or "data"),
                             rec.get("codec") or None),
        status=str(rec.get("status") or "done"),
        output=Path(output) if output else None,
        error=rec.get("error"),
        error_code=rec.get("error_code"),
        error_params=dict(rec.get("error_params") or {}),
        note_code=rec.get("note_code"),
        note_params=dict(rec.get("note_params") or {}),
        verify_code=rec.get("verify_code"),
        verify_params=dict(rec.get("verify_params") or {}),
        created_at=_ts("created_at") or 0.0,
        started_at=_ts("started_at"),
        finished_at=_ts("finished_at"),
    )
    # 动态标记：区分「本次进程内的任务」与「从磁盘读回的历史」
    job.restored = True
    return job


def sequence_of(job_id: str | None) -> int:
    """从 job-N 里取出 N；不是这个形状就返回 0。"""
    text = str(job_id or "")
    if not text.startswith("job-"):
        return 0
    try:
        return int(text[4:])
    except ValueError:
        return 0


class HistoryStore:
    def __init__(self, path: Path, limit: int = MAX_RECORDS) -> None:
        self.path = Path(path)
        self.limit = max(1, int(limit))
        self._lock = threading.Lock()

    def record(self, entry: dict) -> None:
        """追加一条终态记录；失败静默。"""
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                return
            try:
                if self.path.stat().st_size and self._count_locked() > self.limit:
                    self._trim_locked()
            except OSError:
                pass

    def load(self, limit: int = 200) -> list[dict]:
        """读最近 limit 条（新的在前）；坏行跳过，不让一行写坏整份历史。"""
        if limit <= 0:
            return []
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        rows: list[dict] = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and item.get("job_id"):
                rows.append(item)
        rows.reverse()
        return rows[:limit]

    def max_sequence(self) -> int:
        """历史里出现过的最大 job 序号，供启动时把自增序号接上。"""
        return max((sequence_of(rec.get("job_id")) for rec in self.load(self.limit)),
                   default=0)

    def _count_locked(self) -> int:
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                return sum(1 for line in fh if line.strip())
        except OSError:
            return 0

    def clear(self) -> int:
        """清空历史文件，返回清掉几条。

        网页「历史」页的清空按钮和命令行 `history --clear` 共用这一份逻辑：
        数行在删之前做（删完就没得数了），文件删不掉就如实返回 0，不假装成功。
        """
        with self._lock:
            rows = self._count_locked()
            try:
                if self.path.exists():
                    self.path.unlink()
            except OSError:
                return 0
            return rows

    def _trim_locked(self) -> None:
        """只留最后 limit 条：写临时文件再 os.replace，避免写坏。"""
        keep: list[str] = []
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.strip():
                        keep.append(line if line.endswith("\n") else line + "\n")
        except OSError:
            return
        keep = keep[-self.limit:]
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".history-",
                                   suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.writelines(keep)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
