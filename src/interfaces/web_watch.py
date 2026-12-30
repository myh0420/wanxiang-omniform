"""网页端的文件夹监视：把 CLI 的 watch 搬进界面。

和 CLI 的差别（都是有意的）：

- 监听项和「开机自动启动」开关存在 data/config.json 的 watch 段里，重启后还在；
- 处理是串行的：提交一个文件就等它结束，避免和网页上的任务抢文档引擎，
  也让「同一批文件按顺序转」这件事有确定的观感；
- 输出目录用 storage.use_output_dir 落到具体任务上（队列提交时会复制上下文），
  不去改全局默认目录 —— 否则网页上正在排队的转换会被带去别的地方。
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from pathlib import Path

from application import auto_dispatch
from application.watcher import FolderWatcher

MAX_ITEMS = 8
EVENT_LIMIT = 60
MAX_RULES = 20
DEFAULT_SETTLE = 2.0
DEFAULT_INTERVAL = 1.0
DEFAULT_RETRIES = 3
JOB_TIMEOUT = 900.0
# 统一目标写 auto：每个文件按自己的类型各挑一个默认目标（规则表在
# application/auto_dispatch.py，与格式墙那颗胶囊、命令行 `convert … auto` 同一份）
AUTO_TARGET = auto_dispatch.AUTO_TARGET

_EXT_RE = re.compile(r"[a-z0-9][a-z0-9+._-]{0,11}")
_ARCHIVE_SUFFIXES = (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst", ".tgz", ".txz")
# 只作为输出、不会出现在源扩展名表里的几个（音频编码产物）
GOAL_ONLY_EXTS = {"alac"}


class WatchError(Exception):
    """带错误码的参数错误：接口层原样交给前端做本地化。"""

    def __init__(self, code: str, params: dict | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.params = params or {}


def _clean_ext(raw) -> str:
    text = str(raw or "").strip().lower().lstrip(".")
    if not text:
        return ""
    if not _EXT_RE.fullmatch(text):
        raise WatchError("http.watch_ext_invalid", {"ext": text})
    return text


def parse_rules(raw) -> dict[str, str]:
    """规则统一成 {源扩展名: 目标格式}。

    接受 'png=webp, jpg=jpg'、{'png': 'webp'}、[{'png': 'webp'}] 三种写法，
    界面上传的是第一种；另外两种留着给配置文件和后续的导入用。
    """
    rules: dict[str, str] = {}
    if not raw:
        return rules
    pairs: list[tuple[str, str]] = []
    if isinstance(raw, dict):
        pairs = [(str(key), str(value)) for key, value in raw.items()]
    elif isinstance(raw, (list, tuple)):
        for entry in raw:
            if isinstance(entry, dict):
                pairs.extend((str(k), str(v)) for k, v in entry.items())
            else:
                raise WatchError("http.watch_rule_invalid", {"rule": str(entry)})
    else:
        text = str(raw).replace("；", ";").replace("，", ",").replace("\n", ",")
        for piece in re.split(r"[;,]+", text):
            piece = piece.strip()
            if not piece:
                continue
            if "=" in piece:
                src, target = piece.split("=", 1)
            elif ":" in piece:
                src, target = piece.split(":", 1)
            else:
                raise WatchError("http.watch_rule_invalid", {"rule": piece})
            pairs.append((src, target))
    for src, target in pairs:
        src_ext = _clean_ext(src)
        target_ext = _clean_ext(target)
        if not src_ext or not target_ext:
            raise WatchError("http.watch_rule_invalid",
                             {"rule": f"{src}={target}"})
        rules[src_ext] = target_ext
    if len(rules) > MAX_RULES:
        raise WatchError("http.watch_rules_too_many", {"max": MAX_RULES})
    return rules


def source_ext(path: Path) -> str:
    """规则匹配用的扩展名；复合压缩包按 tar.gz 这种整体匹配（与 CLI 一致）。"""
    lower = path.name.lower()
    for suffix in _ARCHIVE_SUFFIXES:
        if lower.endswith(suffix):
            return suffix.lstrip(".")
    return path.suffix.lower().lstrip(".")


def parse_item(payload) -> dict:
    """校验并规整一个监听项；不合法就抛 WatchError。"""
    if not isinstance(payload, dict):
        raise WatchError("http.watch_item_invalid", {"detail": type(payload).__name__})
    raw_root = str(payload.get("root") or "").strip()
    if not raw_root:
        raise WatchError("http.watch_root_missing", {"path": ""})
    root = Path(raw_root).expanduser()
    if not root.is_dir():
        raise WatchError("http.watch_root_missing", {"path": str(root)})
    root = root.resolve()

    target = _clean_ext(payload.get("target"))
    rules = parse_rules(payload.get("rules"))
    if not target and not rules:
        raise WatchError("http.watch_target_missing", {"path": str(root)})

    raw_output = str(payload.get("output") or "").strip()
    output = None
    if raw_output:
        candidate = Path(raw_output).expanduser()
        output = (candidate if candidate.is_absolute() else root / candidate)
        output = output.resolve() if output.is_absolute() else output
    try:
        retries = int(payload.get("retries", DEFAULT_RETRIES))
    except (TypeError, ValueError):
        raise WatchError("http.watch_item_invalid", {"detail": "retries"}) from None
    return {
        "root": str(root),
        "target": target,
        "rules": rules,
        "preset": str(payload.get("preset") or "").strip()[:40],
        "output": str(output) if output else "",
        "recursive": bool(payload.get("recursive", True)),
        "flatten": bool(payload.get("flatten", False)),
        "include_existing": bool(payload.get("include_existing", False)),
        "retries": max(0, min(10, retries)),
    }


def _relative_dest(root: Path, src: Path, output: Path | None,
                   flatten: bool) -> Path:
    if output is None:
        return src.parent
    if flatten:
        return output
    try:
        rel = src.relative_to(root).parent
    except ValueError:
        rel = Path(".")
    return output / rel


class WebWatch:
    """一个进程一份监视器：启动后按秒轮询所有监听项。"""

    def __init__(self, config_store, service_factory, base_root: Path,
                 preset_resolver=None) -> None:
        self._cfg = config_store
        self._service_factory = service_factory
        # 预设解析器：名字 → (preset dict, 是否找到)。放在 web_api 一侧，
        # 那边本来就有高级参数校验与 config，watch 不必再依赖一遍。
        self._preset_resolver = preset_resolver
        self._state_path = Path(base_root) / "data" / "watch-state.json"
        # 可重入：start() 持锁时还会调 view()，普通 Lock 会自己把自己锁死
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._events: deque[dict] = deque(maxlen=EVENT_LIMIT)
        self._stats = {"processed": 0, "failed": 0, "skipped": 0}
        self._started_at: float | None = None
        self._known: set[str] = set()

    # ------------------------------------------------------------------ 配置
    @property
    def running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def _section(self) -> dict:
        raw = self._cfg.get("watch")
        return raw if isinstance(raw, dict) else {}

    def items(self) -> list[dict]:
        raw = self._section().get("items")
        if not isinstance(raw, list):
            return []
        out: list[dict] = []
        for entry in raw:
            try:
                out.append(parse_item(entry))
            except WatchError:
                # 配置被人手改坏了：跳过这条，不要让整页报错
                continue
        return out

    def auto_start(self) -> bool:
        return bool(self._section().get("auto_start"))

    def known_targets(self) -> set[str]:
        """认识的扩展名白名单，用来拦手打拼错（wepb）。

        原来是「遍历每个源格式再问一遍目标格式」，量出来第一次要 23 秒：
        连点一下「添加」都要等半分钟，还是同步堵在接口里。白名单只用于拼写
        拦截，用探测器自带的扩展名表（外加几个只作目标出现的）就够——
        源有、目标没有的组合交给转换器在运行时拒绝并记 error 事件。
        """
        with self._lock:
            if self._known:
                return self._known
        exts: set[str] = set()
        try:
            svc = self._service_factory()
            exts = {str(k).lower() for k in getattr(svc.detector, "EXT_MAP", {})}
        except Exception:
            exts = set()
        exts |= GOAL_ONLY_EXTS
        with self._lock:
            self._known = exts
        return exts

    def _check_known(self, item: dict) -> None:
        known = self.known_targets()
        if not known:
            return
        wanted = {item["target"]} if item["target"] else set()
        wanted |= set(item["rules"].values())
        # auto 是「按类型自动」这个动作，不是一种格式，白名单里当然没有它
        wanted.discard(AUTO_TARGET)
        for ext in sorted(wanted - known):
            raise WatchError("http.watch_target_unknown", {"ext": ext})

    def save_items(self, items, *, auto_start: bool | None = None) -> dict:
        if not isinstance(items, list):
            raise WatchError("http.watch_items_invalid", {})
        if len(items) > MAX_ITEMS:
            raise WatchError("http.watch_items_too_many", {"max": MAX_ITEMS})
        cleaned: list[dict] = []
        seen: set[str] = set()
        for entry in items:
            item = parse_item(entry)
            self._check_known(item)
            if item["root"] in seen:
                raise WatchError("http.watch_root_dup", {"path": item["root"]})
            seen.add(item["root"])
            cleaned.append(item)
        section = dict(self._section())
        section["items"] = cleaned
        if auto_start is not None:
            section["auto_start"] = bool(auto_start)
        self._cfg.set("watch", section)
        if self.running:
            # 改完立刻按新配置重来一遍：不用让用户自己先停再启
            self.stop()
            self.start()
        return self.view()

    # ------------------------------------------------------------------ 启停
    def start(self) -> dict:
        with self._lock:
            if self.running:
                return self.view()
            items = self.items()
            if not items:
                raise WatchError("http.watch_no_items", {})
            self._stop_event = threading.Event()
            self._thread = threading.Thread(
                target=self._loop, args=(items, self._stop_event),
                name="omniform-watch", daemon=True)
            self._started_at = time.time()
            self._stats = {"processed": 0, "failed": 0, "skipped": 0}
            self._thread.start()
        self._emit("start", message=str(len(items)))
        return self.view()

    def stop(self) -> dict:
        thread = self._thread
        # 本来就没在跑就别记一条「已停止」：界面上连点两下会刷出一串同样的记录
        was_running = thread is not None and thread.is_alive()
        if was_running:
            self._stop_event.set()
            thread.join(timeout=5.0)
        self._thread = None
        self._started_at = None
        if was_running:
            self._emit("stop")
        return self.view()

    def shutdown(self) -> None:
        """进程退出前收尾：只置停止位，不等待正在转的文件。"""
        self._stop_event.set()

    # ------------------------------------------------------------------ 状态
    def view(self) -> dict:
        with self._lock:
            events = list(self._events)
            stats = dict(self._stats)
            started_at = self._started_at
        return {
            "running": self.running,
            "items": self.items(),
            "events": events,
            "stats": stats,
            "started_at": started_at,
            "auto_start": self.auto_start(),
            "max_items": MAX_ITEMS,
            "event_limit": EVENT_LIMIT,
            "settle": float(self._section().get("settle", DEFAULT_SETTLE)),
            "interval": float(self._section().get("interval", DEFAULT_INTERVAL)),
        }

    def _emit(self, kind: str, **fields) -> None:
        record = {"ts": time.time(), "kind": kind}
        record.update({key: value for key, value in fields.items()
                       if value is not None})
        with self._lock:
            self._events.append(record)

    # ------------------------------------------------------------------ 主循环
    def _loop(self, items: list[dict], stop: threading.Event) -> None:
        svc = self._service_factory()
        settle = float(self._section().get("settle", DEFAULT_SETTLE))
        interval = max(0.2, float(self._section().get("interval", DEFAULT_INTERVAL)))
        pairs: list[tuple[FolderWatcher, dict]] = []
        for item in items:
            pairs.append((self._make_watcher(item, settle), item))
        try:
            while not stop.is_set():
                for watcher, item in pairs:
                    if stop.is_set():
                        break
                    try:
                        ready = watcher.poll()
                    except OSError as exc:
                        self._emit("error", root=item["root"], message=str(exc))
                        continue
                    for src in ready:
                        if stop.is_set():
                            break
                        self._handle(svc, watcher, item, src)
                stop.wait(interval)
        finally:
            # 收尾日志由 stop() 统一记一次；这里再记就成双份了
            if not stop.is_set():
                self._emit("stop")

    def _make_watcher(self, item: dict, settle: float) -> FolderWatcher:
        root = Path(item["root"])
        ignore: tuple[Path, ...] = ()
        output = Path(item["output"]) if item["output"] else None
        if output is not None:
            try:
                output.relative_to(root)
                ignore = (output,)
            except ValueError:
                pass
        return FolderWatcher(
            root, recursive=item["recursive"], settle=settle,
            include_existing=item["include_existing"],
            state_path=self._state_path, ignore_dirs=ignore)

    def _handle(self, svc, watcher: FolderWatcher, item: dict, src: Path) -> None:
        root = Path(item["root"])
        ext = source_ext(src)
        target_ext = item["rules"].get(ext) or item["target"]
        if target_ext == AUTO_TARGET:
            # 「跟随类型」：按源文件自己的类型挑默认目标；没有默认动作的类型
            # （压缩包、字体）记一条 skip 说清楚，不要让文件悄悄留在原地
            target_ext = auto_dispatch.auto_target(ext)
            if not target_ext:
                self._skipped(watcher, item, src, "no_auto_rule")
                return
        if not target_ext:
            self._skipped(watcher, item, src, "no_rule")
            return
        target = self._target_format(svc, target_ext, src)
        if target is None:
            self._skipped(watcher, item, src, "unsupported")
            return
        output = Path(item["output"]) if item["output"] else None
        dest = _relative_dest(root, src, output, item["flatten"])
        preset, gone = self._preset_for(item)
        if gone:
            # 预设被删了不该让整条监视停摆：按默认参数照转，但把这件事说清楚
            self._emit("error", root=item["root"], source=src.name,
                       message="preset_gone")
        try:
            dest.mkdir(parents=True, exist_ok=True)
            with svc.storage.use_output_dir(dest):
                jid = svc.convert_one(src, target, preset=preset,
                                      language=str(self._cfg.get("language") or "zh-CN"))
        except OSError as exc:
            self._failed(watcher, item, src, str(exc))
            return
        except Exception as exc:                       # 单个文件失败不能中断监听
            self._failed(watcher, item, src, f"{type(exc).__name__}: {exc}")
            return
        job = self._wait_job(svc, jid)
        if job is None:
            self._failed(watcher, item, src, "timeout")
            return
        if job.status == "done":
            produced = getattr(job, "output", None)
            if produced is not None:
                self._mark_output(watcher, Path(produced))
            watcher.mark_processed(src)
            with self._lock:
                self._stats["processed"] += 1
            self._emit("done", root=item["root"], source=src.name,
                       output=str(produced) if produced else None)
            return
        self._failed(watcher, item, src, job.error or "failed")

    def _wait_job(self, svc, jid: str):
        deadline = time.time() + JOB_TIMEOUT
        while time.time() < deadline:
            if self._stop_event.is_set():
                return None
            job = svc.status(jid)
            if job is None or job.status in ("done", "failed"):
                return job
            time.sleep(0.2)
        return None

    def _preset_for(self, item: dict) -> tuple[dict, bool]:
        """按名字取预设参数；没套预设就空字典（等于原来的默认参数）。

        返回 (preset, 是否「名字在、但已经找不到」)。名字为空时第二个值是 False：
        用户根本没套预设，不是异常，不该记一条错误。
        """
        name = (item.get("preset") or "").strip()
        if not name:
            return {}, False
        resolver = self._preset_resolver
        if resolver is None:
            return {}, True
        try:
            preset, found = resolver(name)
        except Exception:
            return {}, True
        if not found or not isinstance(preset, dict):
            return {}, True
        return dict(preset), False

    def _target_format(self, svc, target_ext: str, src: Path):
        try:
            source_format = svc.detector.detect(src)
        except Exception:
            return None
        for fmt in list(svc.targets_for_format(source_format)):
            if fmt.ext.lower() == target_ext:
                return fmt
        return None

    def _mark_output(self, watcher: FolderWatcher, output: Path) -> None:
        try:
            if output.is_dir():
                for child in output.rglob("*"):
                    if child.is_file():
                        watcher.mark_processed(child)
            elif output.is_file():
                watcher.mark_processed(output)
        except OSError:
            pass

    def _skipped(self, watcher: FolderWatcher, item: dict, src: Path,
                 reason: str) -> None:
        watcher.mark_processed(src)
        with self._lock:
            self._stats["skipped"] += 1
        self._emit("skip", root=item["root"], source=src.name, message=reason)

    def _failed(self, watcher: FolderWatcher, item: dict, src: Path,
                message: str) -> None:
        delay = watcher.mark_failed(
            src, max_retries=item["retries"], base_delay=5.0, max_delay=300.0)
        with self._lock:
            self._stats["failed"] += 1
        if delay < 0:
            self._emit("giveup", root=item["root"], source=src.name,
                       message=message)
        else:
            self._emit("retry", root=item["root"], source=src.name,
                       message=message, delay=round(delay, 1))
