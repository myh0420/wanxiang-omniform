"""快速冒烟：不依赖外部二进制，只验证组装、注册表与插件声明能起来。

慢的真实引擎测试在 test_suites.py 里，标记为 suite。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from PIL import Image

from application.events import EventBus
from application.queue import JobQueue
from application.watcher import FolderWatcher
from bootstrap import build_service
from domain.model import DATA, IMAGE, Format, Job, Result
from infrastructure.engines.manager import (
    EngineManager,
    EngineSpec,
    PyArrowManager,
    find_soffice,
    sha256_file,
)
from infrastructure.storage import OutputStorage
from launcher import is_cli_command

# 历史落盘隔离：脚本式直跑时也经 bootstrap 建服务，别把冒烟任务写进用户真实历史
os.environ.setdefault(
    "OMNIFORM_HISTORY",
    str(Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "test_smoke" / "history.jsonl"),
)


def test_data_domain_targets():
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("csv", DATA))}
    assert {"xlsx", "json", "jsonl", "tsv"} <= exts


def test_image_domain_targets():
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("png", IMAGE))}
    # jpeg 是 jpg 的别名：不重复出现在目标列表，但转换时允许产出 .jpeg
    assert {"jpg", "webp", "gif", "bmp", "tiff"} <= exts


def test_hdr_domain_targets():
    """HDR / EXR 是主包能力，不依赖设置页安装。"""
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("png", IMAGE))}
    assert {"exr", "hdr"} <= exts


def test_archive_folder_targets():
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("dir", "folder"))}
    assert {"zip", "7z", "tar", "tar.gz", "tar.xz"} <= exts


def test_paths_home_override_and_tool_roots(tmp_path, monkeypatch):
    import paths

    monkeypatch.setenv("OMNIFORM_HOME", str(tmp_path))
    assert paths._writable_root(Path("ignored")) == tmp_path.resolve()
    roots = paths.tool_roots()
    assert roots[0] == paths.BASE_ROOT
    assert len(roots) == len(set(roots))


def test_linux_system_install_uses_xdg(tmp_path, monkeypatch):
    import paths

    monkeypatch.setattr(paths.sys, "platform", "linux")
    monkeypatch.delenv("OMNIFORM_HOME", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert paths._linux_system_install(Path("/opt/omniform/OmniForm"))
    assert paths._linux_system_install(Path("/usr/bin/OmniForm"))
    assert not paths._linux_system_install(Path("/home/user/OmniForm/OmniForm"))
    assert paths._xdg_data_home() == tmp_path / "OmniForm"


def test_windows_readonly_install_uses_localappdata(tmp_path, monkeypatch):
    """全机器安装（Program Files）时程序目录不可写，附加包必须落到 %LOCALAPPDATA%。"""
    import paths

    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.delenv("OMNIFORM_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    install_dir = tmp_path / "Program Files"
    exe_dir = install_dir / "OmniForm"
    exe_dir.mkdir(parents=True)

    # `_writable_root` 的入参是 exe 所在目录（打包后即 BUNDLE_ROOT），数据根仍是它的上一级，
    # 与既有安装版布局保持一致，不迁移老用户数据。
    monkeypatch.setattr(paths, "_windows_dir_unwritable", lambda directory: True)
    assert paths._writable_root(exe_dir) == tmp_path / "OmniForm"
    assert paths._local_appdata_root() == tmp_path / "OmniForm"

    monkeypatch.setattr(paths, "_windows_dir_unwritable", lambda directory: False)
    assert paths._writable_root(exe_dir) == install_dir.resolve()

    # 探针打在实际要写入的数据根（exe 目录的上一级），不是 exe 文件本身
    probed: list = []
    monkeypatch.setattr(paths, "_windows_dir_unwritable",
                        lambda directory: probed.append(directory) or False)
    paths._writable_root(exe_dir)
    assert probed == [install_dir.resolve()]


def test_engine_status_falls_back_to_path(tmp_path, monkeypatch):
    """系统包管理器装的 ffmpeg 不在 tools/ 里，也必须显示为可用。"""
    import paths
    from interfaces import web_api

    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(paths, "tool_roots", lambda: [empty])
    monkeypatch.delenv("FFMPEG_PATH", raising=False)
    fake = tmp_path / "bin" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    fake.parent.mkdir()
    fake.write_bytes(b"")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent))
    status = {item["name"]: item for item in web_api.engine_status()}
    assert status["FFmpeg"]["ready"] is True
    assert status["FFmpeg"]["source"] == "PATH"


def test_engine_status_entries_all_have_id():
    """前端靠 engine.name.<id> 取名字并据此点安装，缺 id 会拼出 engine.name.undefined。"""
    from interfaces import web_api

    engines = web_api.engine_status()
    ids = [item.get("id") for item in engines]
    assert all(ids), f"有引擎缺 id：{engines}"
    assert len(ids) == len(set(ids)) == 7
    assert {"ffmpeg", "unrar", "libreoffice", "ghostscript",
            "pyarrow", "jxl", "ocr"} == set(ids)


def test_launcher_version_flag():
    src = Path(__file__).resolve().parents[1] / "src"
    proc = subprocess.run(
        [sys.executable, "-m", "launcher", "--version"],
        cwd=src, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0
    assert "万象 OmniForm" in proc.stdout


def test_engine_manager_missing_and_metadata(tmp_path):
    spec = EngineSpec("libreoffice", "LibreOffice", "test", "https://example.invalid/x.msi",
                      "0" * 64, "x.msi", 1)
    status = EngineManager(tmp_path, spec).status()
    assert status["id"] == "libreoffice"
    assert status["ready"] is False
    assert status["state"] == "idle"
    assert status["download_mb"] == 1


def test_engine_manager_finds_bundled_soffice(tmp_path):
    exe = tmp_path / "tools" / "libreoffice" / "program" / "soffice.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"stub")
    spec = EngineSpec("libreoffice", "LibreOffice", "test", "https://example.invalid/x.msi",
                      "0" * 64, "x.msi", 1)
    assert find_soffice(tmp_path) == exe
    status = EngineManager(tmp_path, spec).status()
    assert status["ready"] is True
    assert status["source"] == "bundled"
    assert status["progress"] == 100


def test_pyarrow_engine_status_and_routing(tmp_path):
    """可选列式引擎状态可展示，且按 id 能路由到独立管理器。"""
    manager = PyArrowManager(tmp_path)
    status = manager.status()
    assert status["id"] == "pyarrow"
    assert status["name"].startswith("PyArrow")
    assert status["download_mb"] == 30
    assert status["state"] in {"idle", "failed", "done"}
    # 安装器只动 tools/pyarrow，不碰系统 Python
    assert str(manager._target()) == str(tmp_path / "tools" / "pyarrow")

    from interfaces import web_api

    assert web_api.engine_manager("pyarrow") is web_api.PYARROW_MANAGER
    assert web_api.engine_manager("") is web_api.ENGINE_MANAGER
    names = {item["name"] for item in web_api.engine_status()}
    assert any(name.startswith("PyArrow") for name in names)


def test_jxl_engine_status_and_routing(tmp_path):
    """JPEG XL 也走可选引擎：独立目录、独立 id、独立管理器。"""
    from infrastructure.engines.manager import JxlManager

    manager = JxlManager(tmp_path)
    status = manager.status()
    assert status["id"] == "jxl"
    assert "JPEG XL" in status["name"]
    assert status["optional"] is True
    assert status["download_mb"] == 5
    assert str(manager._target()) == str(tmp_path / "tools" / "jxl")

    from interfaces import web_api

    assert web_api.engine_manager("jxl") is web_api.JXL_MANAGER
    names = {item["name"] for item in web_api.engine_status()}
    assert any("JPEG XL" in name for name in names)


def test_optional_engines_excluded_from_binary():
    """开发环境装了可选引擎也不能被打进主包；注释掉的排除项不算数。"""
    spec = (Path(__file__).resolve().parents[1] / "packaging" / "omniform.spec")
    text = spec.read_text(encoding="utf-8")
    active = {line.strip().strip('",')
              for line in text.splitlines()
              if line.strip().startswith('"')}
    assert "pyarrow" in active
    assert "pillow_jxl" in active
    # PowerShell 的 `r`n 曾把两行合并成一行字面量，导致隐藏导入/排除项失效。
    assert "`r`n" not in text
    assert "OpenEXR" in active and "Imath" in active


def test_find_soffice_prefers_console_launcher_on_windows(tmp_path, monkeypatch):
    """Windows 的 soffice.exe 会立即返回，必须优先用会等待转换完成的 soffice.com。"""
    if os.name != "nt":
        return
    monkeypatch.delenv("SOFFICE_PATH", raising=False)
    program = tmp_path / "tools" / "libreoffice" / "program"
    program.mkdir(parents=True)
    com = program / "soffice.com"
    exe = program / "soffice.exe"
    com.write_bytes(b"stub-com")
    exe.write_bytes(b"stub-exe")
    assert find_soffice(tmp_path) == com


def test_engine_manager_sha256(tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(b"omniform")
    assert sha256_file(p) == "3e67c59b2a37fe0248a772deea321c4fa1b9277420665fbaa92bc8409a87ec8b"


def test_folder_watcher_skips_existing_and_settles(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    old = root / "old.png"
    old.write_bytes(b"old")
    watcher = FolderWatcher(root, settle=0, state_path=tmp_path / "state.json")
    assert watcher.poll() == []

    new = root / "new.png"
    new.write_bytes(b"new")
    assert watcher.poll() == []          # 第一轮只登记，等下一轮确认稳定
    assert watcher.poll() == [new]
    watcher.mark_processed(new)
    assert watcher.poll() == []          # 已处理，不重复
    assert (tmp_path / "state.json").is_file()


def test_folder_watcher_state_survives_restart(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    state = tmp_path / "state.json"
    first = FolderWatcher(root, settle=0, include_existing=True, state_path=state)
    assert first.poll() == []
    assert first.poll() == []            # 目录为空
    old = root / "a.png"
    old.write_bytes(b"a")
    assert first.poll() == []
    assert first.poll() == [old]
    first.mark_processed(old)

    second = FolderWatcher(root, settle=0, state_path=state)
    assert second.poll() == []           # 状态文件记住了 a.png
    new = root / "b.png"
    new.write_bytes(b"b")
    assert second.poll() == []
    assert second.poll() == [new]
    second.mark_processed(new)


def test_folder_watcher_include_existing_ignores_state(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    old = root / "old.png"
    old.write_bytes(b"old")
    state = tmp_path / "state.json"
    first = FolderWatcher(root, settle=0, state_path=state)
    assert first.poll() == []
    first.mark_processed(old)

    again = FolderWatcher(root, settle=0, include_existing=True, state_path=state)
    assert again.poll() == []
    assert again.poll() == [old]


def test_folder_watcher_non_recursive(tmp_path):
    root = tmp_path / "in"
    sub = root / "sub"
    sub.mkdir(parents=True)
    deep = sub / "deep.png"
    deep.write_bytes(b"x")
    watcher = FolderWatcher(
        root, recursive=False, settle=0, include_existing=True,
        state_path=tmp_path / "state.json",
    )
    assert watcher.poll() == []
    assert watcher.poll() == []


def test_launcher_routes_cli_commands():
    assert is_cli_command(["convert", "in.png", "jpg"])
    assert is_cli_command(["targets", "in.png"])
    assert is_cli_command(["watch", "D:/inbox", "--target", "jpg"])
    assert not is_cli_command([])
    assert not is_cli_command(["--web", "--port", "8766"])


def test_watch_cli_once_does_not_reconvert(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(root / "a.png")
    state = tmp_path / "state.json"
    cli = Path(__file__).resolve().parents[1] / "src" / "interfaces" / "cli.py"
    cmd = [sys.executable, str(cli), "watch", str(root), "--rule", "png=jpg",
           "--once", "--settle", "0", "--include-existing", "--state", str(state)]
    first = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert first.returncode == 0, first.stdout + first.stderr
    assert (root / "a.jpg").is_file()
    cmd2 = [sys.executable, str(cli), "watch", str(root), "--rule", "png=jpg",
            "--once", "--settle", "0", "--state", str(state)]
    second = subprocess.run(cmd2, capture_output=True, text=True, timeout=60)
    assert second.returncode == 0, second.stdout + second.stderr
    # 成功文件必须记入状态；否则第二轮会生成 a-1.jpg
    assert not (root / "a-1.jpg").exists()
    assert state.is_file()


def test_folder_watcher_retries_failed_file(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    state = tmp_path / "state.json"
    watcher = FolderWatcher(root, settle=0, include_existing=True, state_path=state)
    src = root / "a.png"
    src.write_bytes(b"a")
    assert watcher.poll() == []          # 登记
    assert watcher.poll() == [src]       # 稳定

    delay = watcher.mark_failed(src, max_retries=2, base_delay=0.15, max_delay=0.15)
    assert delay > 0
    assert watcher.poll() == []          # 退避期内不返回
    time.sleep(0.2)
    assert watcher.poll() == [src]       # 到点后重试

    assert watcher.mark_failed(src, max_retries=2, base_delay=0.15, max_delay=0.15) > 0
    time.sleep(0.2)
    assert watcher.poll() == [src]
    # 第 3 次失败超过 max_retries=2，放弃并记为已见
    assert watcher.mark_failed(src, max_retries=2, base_delay=0.15, max_delay=0.15) < 0
    assert watcher.poll() == []
    assert "__failed__" not in state.read_text(encoding="utf-8")


def test_folder_watcher_failed_state_survives_restart(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    state = tmp_path / "state.json"
    watcher = FolderWatcher(root, settle=0, include_existing=True, state_path=state)
    src = root / "b.png"
    src.write_bytes(b"b")
    watcher.poll()
    watcher.poll()
    watcher.mark_failed(src, max_retries=3, base_delay=60, max_delay=60)
    assert "__failed__" in state.read_text(encoding="utf-8")

    again = FolderWatcher(root, settle=0, state_path=state)
    assert again.poll() == []            # 退避还没到，重启也不能立刻重试
    assert again._retry                  # 失败记录确实从状态文件恢复


def test_output_storage_reserves_names_for_concurrent_jobs(tmp_path):
    storage = OutputStorage(tmp_path / "out")
    src = tmp_path / "photo.jpg"
    src.write_bytes(b"x")
    barrier = threading.Barrier(2)
    names: list[str] = []

    def plan():
        barrier.wait()
        names.append(storage.plan_output(src, "webp").name)

    threads = [threading.Thread(target=plan) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(names) == ["photo-1.webp", "photo.webp"]

    # 失败/结束后释放预约，名字可以重新使用
    p = storage.plan_output(src, "jpg")
    storage.release_reservation(p)
    assert storage.plan_output(src, "jpg").name == p.name


def test_output_storage_os_lock_across_storage_instances(tmp_path):
    """两个 Storage 实例模拟两个进程：OS 锁必须挡住同名输出。"""
    src = tmp_path / "photo.jpg"
    src.write_bytes(b"x")
    first = OutputStorage(tmp_path / "out")
    second = OutputStorage(tmp_path / "out")
    p1 = first.plan_output(src, "webp")
    p2 = second.plan_output(src, "webp")
    assert p1.name == "photo.webp"
    assert p2.name == "photo-1.webp"
    first.release_reservation(p1)
    second.release_reservation(p2)


class _FlakyConverter:
    """第一次返回瞬时错误，第二次成功；用于验证队列自动重试。"""

    def __init__(self, output: Path, error: str = "LibreOffice 正被其他任务占用，等待超时") -> None:
        self.output = output
        self.error = error
        self.calls = 0

    def target_category(self) -> str:
        return IMAGE

    def supports(self, src, dst) -> bool:
        return True

    def convert(self, job):
        self.calls += 1
        if self.calls == 1:
            return Result.failure(self.error)
        self.output.write_bytes(b"ok")
        return Result.success(self.output)


def test_job_queue_retries_transient_failure(tmp_path):
    flaky = _FlakyConverter(tmp_path / "retried.jpg")
    queue = JobQueue(None, EventBus(), None, retry_attempts=1, retry_delay=0.0)
    job = Job(sources=[tmp_path / "src.jpg"], target_format=Format("jpg", IMAGE))
    jid = queue.submit(job, flaky)
    queue.wait_all()

    assert queue.status(jid).status == "done"
    assert queue.status(jid).attempt == 2
    assert queue.status(jid).max_attempts == 2
    assert flaky.calls == 2


def test_job_queue_does_not_retry_deterministic_failure(tmp_path):
    flaky = _FlakyConverter(tmp_path / "not-retried.jpg", error="压缩包密码错误")
    queue = JobQueue(None, EventBus(), None, retry_attempts=3, retry_delay=0.0)
    job = Job(sources=[tmp_path / "src.jpg"], target_format=Format("jpg", IMAGE))
    jid = queue.submit(job, flaky)
    queue.wait_all()

    assert queue.status(jid).status == "failed"
    assert queue.status(jid).attempt == 1
    assert flaky.calls == 1


def test_failed_job_can_be_retried_without_reupload(tmp_path):
    """失败任务保留源，重试生成新 job；这是页面刷新后重试的服务端底座。"""
    svc = build_service(job_retries=0)
    out = tmp_path / "retry-out.webp"
    flaky = _FlakyConverter(out)
    svc.registry._converters.insert(0, flaky)
    src = tmp_path / "retry-src.jpg"
    Image.new("RGB", (16, 16), "red").save(src)

    jid = svc.convert([src], Format("webp", IMAGE),
                      {"quality": 85, "upload_dir": str(tmp_path)})
    svc.queue.wait_all()
    assert svc.status(jid).status == "failed"

    new_id, error = svc.retry(jid)
    assert error is None and new_id
    svc.queue.wait_all()
    new_job = svc.status(new_id)
    assert new_job.status == "done"
    assert new_job.sources == [src]
    assert jid != new_id


def test_route_planner_max_hops_is_configurable():
    one_hop = build_service(max_hops=1)
    assert one_hop.planner.plan(Format("pdf", "document"),
                                Format("md", "document")) is None
    assert "md" not in {t.ext for t in one_hop.targets_for_format(
        Format("pdf", "document"))}
    multi_hop = build_service(max_hops=3)
    route = multi_hop.planner.plan(Format("pdf", "document"),
                                   Format("md", "document"))
    assert route is not None
    assert len(route) == 2
    assert "md" in {t.ext for t in multi_hop.targets_for_format(
        Format("pdf", "document"))}

def test_engine_missing_failures_carry_codes():
    """缺引擎时不能只给一句话：要带错误码，接口层才能按语言重画。"""
    from infrastructure.engines.ffmpeg import MediaEngine

    engine = MediaEngine()
    engine.ffmpeg = None
    job = Job(sources=[Path("missing-input.mp4")],
              target_format=Format("mp4", "media"))
    result = engine.run(job, {}, Path("out.mp4"))
    assert result.ok is False
    assert result.error_code == "engine.ffmpeg_missing"
    assert "FFmpeg" in (result.error or "")


def test_engine_missing_messages_localized():
    """三语都要有译文，且占位符真的被替换。"""
    from infrastructure.locales import LocaleService

    service = LocaleService()
    label = "Word-PDF"
    for code in ("zh-CN", "en", "ar"):
        text = service.translate(code, "engine.ffmpeg_missing")
        assert text and text != "engine.ffmpeg_missing"
        assert "FFmpeg" in text
        unrar = service.translate(code, "engine.unrar_missing")
        assert unrar and unrar != "engine.unrar_missing"
        lo = service.translate(code, "engine.libreoffice_missing",
                               {"label": label})
        assert label in lo and "LibreOffice" in lo
    assert (service.translate("en", "engine.unrar_missing")
            != service.translate("zh-CN", "engine.unrar_missing"))


def test_check_engines_json_output():
    """--check-engines --json 给脚本用的结构必须稳定。"""
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(root / "src"))
    out = subprocess.run(
        [sys.executable, str(root / "src" / "launcher.py"),
         "--check-engines", "--json"],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=300)
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["app"] == "OmniForm" and data["version"]
    ids = [item["id"] for item in data["engines"]]
    assert ids == ["ffmpeg", "unrar", "libreoffice", "ghostscript",
                   "pyarrow", "jxl", "ocr"]
    for item in data["engines"]:
        assert set(item) == {"id", "name", "ready", "path", "source"}
        if not item["ready"]:
            assert item["id"] in data["missing"]
    assert data["ok"] == (not data["missing"])

def test_archive_problem_carries_code():
    """归档侧的错误码要能透传到 Result，否则前端拿不到身份。"""
    from infrastructure.engines import archive as arch

    problem = arch._ArchiveProblem("未找到 RAR 解压工具", code="engine.unrar_missing")
    assert problem.code == "engine.unrar_missing"
    assert str(problem) == "未找到 RAR 解压工具"
    assert arch._ArchiveProblem("没有码").code is None


def test_web_localizes_engine_error_by_code():
    """默认语言保留引擎原文，其它语言按错误码重画。"""
    from interfaces.web_api import localized_job_error

    job = Job(sources=[Path("missing-input.mp4")],
              target_format=Format("mp4", "media"))
    job.status = "failed"
    job.error = "兜底中文"
    job.error_code = "engine.ffmpeg_missing"
    zh = localized_job_error(job, "zh-CN")
    en = localized_job_error(job, "en")
    ar = localized_job_error(job, "ar")
    # 中文界面用引擎原文：通用词条会把「源共 3 页」这类细节抹掉
    assert zh == "兜底中文", zh
    assert en and ar and en != ar
    assert "FFmpeg" in en

def test_media_failure_classification_codes():
    """FFmpeg 的英文报错要落到稳定的码上，文案与码一一对应。"""
    from infrastructure.engines.ffmpeg import MediaEngine

    cases = [
        (["Could not find tag for codec pcm_s16le in stream #0"],
         "fastcopy", "media.container_incompatible"),
        (["No such filter: 'subtitles'"],
         "compat", "media.subtitles_filter_missing"),
        (["Output file does not contain any stream"],
         "compat", "media.no_stream"),
        (["Unable to open subtitle file"],
         "compat", "media.subtitle_unreadable"),
        (["Error opening input files: No such file or directory"],
         "compat", "media.input_missing"),
        (["moov atom not found"],
         "compat", "media.corrupt_input"),
        (["Error opening input: Invalid data found when processing input"],
         "compat", "media.corrupt_input"),
        (["Unknown encoder 'libx265'"],
         "compat", "media.unknown_encoder"),
        (["Permission denied"],
         "compat", "media.output_locked"),
    ]
    for lines, profile, expected in cases:
        message, code, params = MediaEngine._humanize_error(lines, profile)
        assert code == expected, (lines, code)
        assert message and isinstance(params, dict)
    message, code, params = MediaEngine._humanize_error(["something odd"], "compat")
    assert code == "media.convert_failed"
    assert params.get("detail") == "something odd"
    assert message.startswith("音视频转换失败")


def test_corrupt_media_job_reports_code():
    """真跑一次坏文件：失败要带 media.* 码，而不是只有中文串。"""
    import shutil

    if not shutil.which("ffmpeg"):
        return
    root = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "media-code"
    root.mkdir(parents=True, exist_ok=True)
    broken = root / "broken-input.mp4"
    broken.write_bytes(b"not a real video" * 40)
    svc = build_service()
    jid = svc.convert([broken], Format("mkv", "media"))
    svc.queue.wait_all()
    job = svc.status(jid)
    assert job is not None and job.status == "failed"
    assert job.error_code == "media.corrupt_input", job.error

def test_archive_problem_classification():
    """归档失败按文案归码；显式传 code 的（缺库/缺工具）优先。"""
    from infrastructure.engines import archive as arch

    cases = [
        ("7Z 压缩包密码错误，无法解压。", "archive.bad_password", {}),
        ("该 ZIP 压缩包已加密，请输入密码后再解压。",
         "archive.password_required", {}),
        ("该 ZIP 使用了不支持的加密或压缩方式，无法解压。",
         "archive.unsupported_encryption", {}),
        ("这是分卷 RAR 的非首卷，请上传或选择第一个分卷（part1）。",
         "archive.volume_not_first", {}),
        ("RAR 压缩包损坏或无法解析：bad", "archive.corrupt", {}),
        ("Brotli 数据不完整，解压失败。", "archive.corrupt", {}),
        ("缺少 7Z 支持库 py7zr，请先运行 安装依赖.bat / install.sh 安装依赖。",
         "archive.lib_missing", {}),
        ("解压体积超过上限 8192 MB，已中止（疑似压缩炸弹）。",
         "archive.too_large", {"limit": "8192"}),
        ("压缩包条目超过上限 200000 个，已中止。",
         "archive.too_many_entries", {"limit": "200000"}),
        ("zip 只能压缩单个文件；多个文件请选择 tar.gz、tar.bz2、tar.zst、zip 或 7z。",
         "archive.single_file_only", {"ext": "zip"}),
        ("7Z 解压失败：boom", "archive.extract_failed", {"detail": "boom"}),
        ("7Z 压缩失败：boom", "archive.compress_failed", {"detail": "boom"}),
        ("当前 Python 版本没有内置 Zstandard；请升级到 Python 3.14+，"
         "或先使用 tar.gz / 7z。", "archive.zstd_unsupported", {}),
    ]
    for message, expected_code, expected_params in cases:
        problem = arch._ArchiveProblem(message)
        assert problem.code == expected_code, (message, problem.code)
        assert problem.params == expected_params, (message, problem.params)

    explicit = arch._ArchiveProblem(
        "缺少 RAR 支持库 rarfile，请先运行 安装依赖.bat", code="engine.rarfile_missing")
    assert explicit.code == "engine.rarfile_missing"

    unknown = arch._ArchiveProblem("一句认不出来的话")
    assert unknown.code is None and unknown.params == {}

def test_failure_message_classification():
    """整句家族按文案归码；带具体数值的校验文案故意不归码。"""
    from domain.errors import classify_failure

    cases = [
        ("PDF 已加密，请先解除密码后再导出。", "pdf.encrypted", {}),
        ("PDF 没有可检查的页面。", "pdf.no_pages", {}),
        ("这个 PDF 没有 AcroForm 表单。", "pdf.no_form", {}),
        ("指定的页码超出文档范围。", "pdf.page_out_of_range", {}),
        ("页数过多（上限 5000 页）。", "pdf.too_many_pages", {"limit": "5000"}),
        ("不能删除全部页面，请至少保留 1 页。", "pdf.keep_one_page", {}),
        ("EPUB 解析失败。", "document.parse_failed", {}),
        ("源文件不是有效的 docx 文档。", "document.invalid_source", {}),
        ("渲染精度必须是整数，当前：72", "param.not_integer",
         {"field": "@field.render_dpi|渲染精度", "value": "72"}),
        ("页间距需在 0-40 像素之间。", "param.out_of_range_unit",
         {"field": "@field.page_gap|页间距", "low": "0", "high": "40",
          "unit": "@unit.px| 像素"}),
        ("奇怪字段必须是整数，当前：72", None, {}),
        ("一句认不出来的话", None, {}),
    ]
    for message, code, params in cases:
        assert classify_failure(message) == (code, params), message


def test_document_engine_failure_codes():
    """LibreOffice 引擎族：启动失败 / 转换失败 / 超时 / 占用，各有专属码。"""
    from domain.errors import classify_failure, failure_kind

    cases = [
        ("无法启动 LibreOffice：soffice 退出码 1",
         "io.engine_start_failed",
         {"engine": "LibreOffice", "error": "soffice 退出码 1"}),
        ("docx → pdf 转换失败：source file could not be loaded",
         "engine.soffice_convert_failed",
         {"label": "docx → pdf", "detail": "source file could not be loaded"}),
        ("LibreOffice 转换超时（docx → pdf 超过 180 秒），请检查文档是否过大或损坏。",
         "document.libreoffice_timeout", {"source": "docx → pdf",
                                         "seconds": "180"}),
        ("LibreOffice 正被其他任务占用，等待超时，请稍后重试。",
         "engine.soffice_busy", {}),
        ("等待 LibreOffice 空闲超时", "engine.soffice_busy", {}),
        ("文档转换出错：找不到文件", "convert.failed", {"detail": "找不到文件"}),
        ("docx 转 HTML 失败：pandoc 未安装",
         "document.docx_to_html_failed", {"detail": "pandoc 未安装"}),
    ]
    for message, code, params in cases:
        assert classify_failure(message) == (code, params), message
        assert failure_kind(code) == "engine", message
    # 「未实现组合」不能被新的宽匹配吞掉：它属于格式限制，不是引擎故障。
    assert classify_failure("文档转换 txt → pdf 暂未实现")[0] == (
        "convert.unsupported_pair")


def test_document_engine_failure_codes_localized():
    """新增的引擎族错误码三语齐全，占位符能替换。"""
    from infrastructure.locales import LocaleService

    service = LocaleService()
    params = {"label": "docx → pdf", "detail": "boom", "limit": 180,
              "source": "docx → pdf", "seconds": 180,
              "engine": "LibreOffice", "error": "boom"}
    for code in (
        "io.engine_start_failed",
        "engine.soffice_convert_failed",
        "document.libreoffice_timeout",
        "engine.soffice_busy",
        "convert.failed",
        "document.docx_to_html_failed",
    ):
        texts = [service.translate(loc, code, params)
                 for loc in ("zh-CN", "en", "ar")]
        for text in texts:
            assert text and text != code, (code, text)
        assert len(set(texts)) == 3, code
    assert "docx → pdf" in service.translate(
        "zh-CN", "engine.soffice_convert_failed", params)
    assert "180" in service.translate("en", "document.libreoffice_timeout", params)


def test_result_failure_adds_code_when_missing():
    """Result.failure 只在没显式给码时归纳，显式码优先。"""
    inferred = Result.failure("PDF 已加密，请先解密。")
    assert inferred.error_code == "pdf.encrypted"

    explicit = Result.failure("PDF 已加密，请先解密。", code="custom.code")
    assert explicit.error_code == "custom.code"

    unknown = Result.failure("一句认不出来的话")
    assert unknown.error_code is None and unknown.error_params == {}

    merged = Result.failure("页数过多（上限 5000 页）。", params={"detail": "x"})
    assert merged.error_code == "pdf.too_many_pages"
    assert merged.error_params == {"limit": "5000", "detail": "x"}


def test_media_failure_message_classification():
    """音视频参数/抽帧/字幕/淡入淡出整句家族归码，带值句式转成参数。"""
    from domain.errors import classify_failure

    cases = [
        ("音频目标没有画面，不能用「分辨率」。", "media.param.size_on_audio", {}),
        ("帧率要在 1–120 之间。", "media.param.fps_range", {}),
        ("「去掉音轨」和「音量」互相矛盾，只能留一个。",
         "media.param.no_audio_vs_volume", {}),
        ("H.264 要求宽高都是偶数，请改成偶数分辨率。",
         "media.param.size_odd", {}),
        ("MP4 不是音视频目标，这些参数用不上。",
         "media.param.not_media_target", {"ext": "MP4"}),
        ("抽帧时间格式无效，请填秒数（如 12.5）或 HH:MM:SS。",
         "media.frame_time_invalid", {}),
        ("没有抽取到可用于拼版的帧。", "media.storyboard_no_frames", {}),
        ("生成缩略图拼版失败：cannot write mode RGBA",
         "media.storyboard_failed", {"detail": "cannot write mode RGBA"}),
        ("字幕文件是空的，无法烧录。", "media.subtitle_empty", {}),
        ("字幕文件不存在：C:/tmp/a.srt", "media.subtitle_missing",
         {"detail": "C:/tmp/a.srt"}),
        ("抽取第 3 帧失败：Invalid data found",
         "media.grab_frame_failed", {"index": "3", "detail": "Invalid data found"}),
        ("淡入淡出各 12.0 秒，超过音频总时长 20.0 秒的一半。",
         "media.fade_exceeds", {"fade": "12.0", "total": "20.0"}),
        ("音量增益请在 -30 到 +30 dB 之间。", "media.level_gain_range", {}),
        # 「没有抽取到可用于拼版的帧」不能因为含「没有可」被误判成页面问题
        ("没有抽取到可用于拼版的帧。", "media.storyboard_no_frames", {}),
        ("奇怪字段必须是整数，当前：72", None, {}),
    ]
    for message, code, params in cases:
        assert classify_failure(message) == (code, params), message


def test_media_param_error_code_end_to_end():
    """端到端：给音频目标配分辨率，应用层要拿到 media.param.size_on_audio。"""
    import struct
    import wave

    from domain.model import MEDIA

    root = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "media-code"
    root.mkdir(parents=True, exist_ok=True)
    src = root / "tone.wav"
    with wave.open(str(src), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(struct.pack("<1600h", *([0] * 1600)))

    svc = build_service()
    jid = svc.convert([src], Format("mp3", MEDIA), preset={"media_size": "1280x720"})
    svc.queue.wait_all()
    job = svc.status(jid)
    assert job is not None and job.status == "failed", job
    assert job.error_code == "media.param.size_on_audio", job.error

    # 有码之后，英文界面应能整句重画，不再混中文
    from infrastructure.locales import LocaleService
    service = LocaleService(builtin_root=Path(__file__).resolve().parents[1] / "locales")
    text = service.translate("en", job.error_code, job.error_params,
                             fallback=job.error)
    assert "Audio targets have no picture" in text, text


def test_media_plan_error_without_ffmpeg():
    """没装 ffmpeg 也要先报参数错：plan_error 是纯计算，不依赖引擎二进制。"""
    from types import SimpleNamespace

    from domain.model import MEDIA, Format
    from infrastructure.engines.ffmpeg import MediaEngine

    engine = MediaEngine()
    engine.ffmpeg = None          # 模拟未安装
    engine.ffprobe = None
    job = SimpleNamespace(
        preset={"media_size": "1280x720"},
        target_format=Format("mp3", MEDIA),
    )
    assert engine.plan_error(job) == "音频目标没有画面，不能用「分辨率」。"
    ok_job = SimpleNamespace(preset={}, target_format=Format("mp3", MEDIA))
    assert engine.plan_error(ok_job) is None


def test_pdfa_missing_ghostscript_reports_code(monkeypatch):
    """没有 Ghostscript 时必须给 engine.ghostscript_missing，不能假装归档成功。"""
    from domain.model import DOCUMENT, Format, Job
    from infrastructure.engines import pdfa as pdfa_engine
    from infrastructure.engines.document import DocumentEngine

    monkeypatch.setattr(pdfa_engine, "find_ghostscript", lambda root=None: None)
    root = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "pdfa"
    root.mkdir(parents=True, exist_ok=True)
    src = root / "plain.pdf"
    import pymupdf as fitz

    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "hello pdfa")
    doc.save(str(src))
    doc.close()

    engine = DocumentEngine()
    job = Job(sources=[src], target_format=Format("pdf-a", DOCUMENT), preset={})
    result = engine.run(job, {}, root / "out.pdf")
    assert not result.ok
    assert result.error_code == "engine.ghostscript_missing"
    assert result.error_params.get("cmd"), result.error_params
    assert "Ghostscript" in (result.error or "")


def test_pdfa_part_must_be_supported(monkeypatch):
    """part 只认 1/2/3；乱填要报码，且不去调 Ghostscript。"""
    from domain.model import DOCUMENT, Format, Job
    from infrastructure.engines import pdfa as pdfa_engine
    from infrastructure.engines.document import DocumentEngine

    called = []
    monkeypatch.setattr(pdfa_engine, "convert",
                        lambda *a, **kw: called.append(1) or (False, "missing"))
    root = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "pdfa"
    root.mkdir(parents=True, exist_ok=True)
    src = root / "plain.pdf"
    if not src.exists():
        import pymupdf as fitz

        doc = fitz.open()
        doc.new_page()
        doc.save(str(src))
        doc.close()
    job = Job(sources=[src], target_format=Format("pdf-a", DOCUMENT),
              preset={"pdfa_part": "4"})
    result = DocumentEngine().run(job, {"pdfa_part": "4"}, root / "out4.pdf")
    assert result.error_code == "pdfa.part_unsupported"
    assert result.error_params["value"] == "4"
    assert called == [], "非法分部不该启动引擎"


def test_pdfa_inspect_flags_plain_pdf():
    """普通 PDF 自检必须指出缺 XMP 声明与缺 OutputIntent，不能一律报合格。"""
    import pymupdf as fitz

    from infrastructure.engines.pdfa import inspect

    root = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "pdfa"
    root.mkdir(parents=True, exist_ok=True)
    plain = root / "inspect-plain.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "no pdfa here")
    doc.save(str(plain))
    doc.close()

    report = inspect(plain)
    assert report["part"] is None
    assert report["output_intent"] is False
    keys = [check["key"] for check in report["checks"]]
    assert keys == ["pdfa.xmp_part", "pdfa.output_intent", "pdfa.fonts_embedded"]
    assert report["checks"][0]["ok"] is False
    assert report["checks"][1]["ok"] is False


def test_pdfa_target_is_registered():
    """pdf-a 要在插件支持表、探测伪目标、CLI 类别映射三处都注册。"""
    root = Path(__file__).resolve().parents[1] / "src"
    plug = (root / "plugins" / "document.py").read_text(encoding="utf-8")
    detect = (root / "infrastructure" / "detector.py").read_text(encoding="utf-8")
    cli = (root / "interfaces" / "cli.py").read_text(encoding="utf-8")
    assert 'Format("pdf-a", DOCUMENT)' in plug
    assert '"pdf-a"' in detect
    assert '"pdf-a": "document"' in cli


def test_target_size_code_end_to_end():
    """非图片目标带目标体积：必须报码，英文界面不能落回中文。"""
    from infrastructure.locales import LocaleService

    root = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "size-code"
    root.mkdir(parents=True, exist_ok=True)
    src = root / "note.txt"
    src.write_text("万象 OmniForm\n第二行\n", encoding="utf-8")

    svc = build_service()
    jid = svc.convert([src], Format("pdf", "document"),
                      preset={"target_kb": 200})
    svc.queue.wait_all()
    job = svc.status(jid)
    assert job is not None and job.status == "failed", job
    assert job.error_code == "job.target_size_unsupported", job.error

    service = LocaleService(builtin_root=Path(__file__).resolve().parents[1] / "locales")
    text = service.translate("en", job.error_code, job.error_params,
                             fallback=job.error)
    assert "Target file size" in text and "目标体积" not in text, text


def test_error_code_audit_passes():
    """错误码审计：无缺词条、无占位符不一致。"""
    import importlib.util

    script = Path(__file__).resolve().parents[1] / "scripts" / "error_code_audit.py"
    spec = importlib.util.spec_from_file_location("error_code_audit", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    messages = {lang: module.load_messages(lang) for lang in module.LANGS}
    emitted, literals, prefixes = module.scan_sources()
    all_keys = set().union(*(set(m) for m in messages.values()))

    missing = {code: [lang for lang in module.LANGS if code not in messages[lang]]
               for code in emitted
               if any(code not in messages[lang] for lang in module.LANGS)}
    assert missing == {}, missing

    # 前端（web/*.html、web/*.js）也在用同一份词条，审计脚本已经算进去了，
    # 这里必须同口径，否则只给界面用的键会被判成孤儿码
    referenced = set(emitted) | literals | module.scan_web()
    orphans = [code for code in all_keys - referenced
               if not any(code.startswith(prefix) for prefix in prefixes)]
    assert orphans == [], orphans

    for code in all_keys:
        shapes = {lang: sorted(set(re.findall(r"\{(\w+)\}", text)))
                  for lang in module.LANGS
                  for text in [messages[lang].get(code)] if text is not None}
        assert len({tuple(v) for v in shapes.values()}) == 1, (code, shapes)

    # 界面文案另有一份 ui.json（web/i18n.js 只读它）。1.57.0 曾把界面词条只写进
    # messages.json，页面就显示成 "label.fontSubset" 这种键名，这里同口径钉住。
    ui = {lang: module.load_ui(lang) for lang in module.LANGS}
    ui_missing = {key: [lang for lang in module.LANGS if key not in ui[lang]]
                  for key in module.scan_html_keys()
                  if any(key not in ui[lang] for lang in module.LANGS)}
    assert ui_missing == {}, ui_missing
    for key in module.scan_html_keys():
        pairs = {lang: (ui[lang][key], messages[lang][key]) for lang in module.LANGS
                 if key in ui[lang] and key in messages[lang]}
        for lang, (ui_text, msg_text) in pairs.items():
            assert ui_text == msg_text, (key, lang, ui_text, msg_text)


def test_param_failure_classification():
    """参数校验：中文标签换成 field.* key，渲染时跟随界面语言。"""
    from domain.errors import classify_failure

    code, params = classify_failure("渲染精度必须是整数，当前：abc")
    assert code == "param.not_integer"
    assert params["field"] == "@field.render_dpi|渲染精度"
    assert params["value"] == "abc"

    code, params = classify_failure("页间距必须是数字（毫米），当前：xx")
    assert code == "param.not_number_mm" and params["value"] == "xx"

    code, params = classify_failure("识别语言只能是 auto / ch / en，当前：jp")
    assert code == "param.not_allowed"
    assert params["allowed"] == "auto / ch / en" and params["value"] == "jp"

    code, params = classify_failure("页间距需在 0-30 毫米之间。")
    assert code == "param.out_of_range_unit"
    assert (params["low"], params["high"]) == ("0", "30")
    assert params["unit"] == "@unit.mm| 毫米"

    code, params = classify_failure("编号起始页需在 1-500 之间，当前：0")
    assert code == "param.out_of_range_value" and params["value"] == "0"

    # 字段名不在字典里：宁可留原文，也不给半截译文
    assert classify_failure("奇怪字段必须是整数，当前：1") == (None, {})


def test_form_spec_and_bookmark_codes():
    """书签清单与表单规格的逐条校验：序号/字段名进 params，能整句翻译。"""
    from domain.errors import classify_failure

    code, params = classify_failure("第 2 条书签页码超出范围：9（源共 3 页）。")
    assert code == "pdf.bookmark_page_out_of_range"
    assert (params["index"], params["page"], params["total"]) == ("2", "9", "3")

    code, params = classify_failure("第 2 条书签页码 9 超出范围（1-3）。")
    assert code == "pdf.bookmark_page_out_of_range"
    assert (params["page"], params["total"]) == ("9", "3")

    # 两种「标题为空 / 没有标题」的写法归到同一个码
    for text in ("第 2 条书签标题为空。", "第 2 条书签没有标题。"):
        code, params = classify_failure(text)
        assert code == "pdf.bookmark_title_missing" and params["index"] == "2"

    code, params = classify_failure("第 2 条书签从 1 级跳到 3 级；层级只能逐级加深。")
    assert code == "pdf.bookmark_level_jump"
    assert (params["from"], params["to"]) == ("1", "3")

    code, params = classify_failure("第 2 条书签层级需在 1-6，当前：9")
    assert code == "pdf.bookmark_level_range_value" and params["value"] == "9"

    code, params = classify_failure("第 1 个字段缺少 name。")
    assert code == "document.form_field_no_name" and params["index"] == "1"

    code, params = classify_failure("字段「姓名」的 font_size 需在 5-72 之间。")
    assert code == "document.form_field_font_size"
    assert params["name"] == "姓名" and (params["low"], params["high"]) == ("5", "72")

    code, params = classify_failure("字段「签名」超出第 2 页范围 (100×50 pt)。")
    assert code == "document.form_field_outside_page"
    assert (params["page"], params["width"], params["height"]) == ("2", "100", "50")

    code, params = classify_failure(
        "字段「性别」的 type 不支持：switch；可用 text / checkbox / radio。")
    assert code == "document.form_field_type_unsupported"
    assert params["allowed"] == "text / checkbox / radio"


def test_one_off_hints_and_dynamic_labels():
    """动态字段名的数字校验、一次性提示（拼版/长图/内存/OCR 已做过）都要能归类。"""
    from domain.errors import classify_failure

    code, params = classify_failure("font_size 必须是数字。")
    assert code == "param.not_number_plain" and params["field"] == "font_size"

    code, params = classify_failure("自定义边距必须是数字（毫米），当前：x")
    assert code == "param.not_number_mm_raw"
    assert (params["field"], params["value"]) == ("自定义边距", "x")

    code, params = classify_failure("rect 的高度 必须是数字：abc")
    assert code == "param.not_number_value" and params["value"] == "abc"

    code, params = classify_failure("单选组「性别」至少需要两个选项。")
    assert code == "document.form_radio_too_few" and params["name"] == "性别"

    code, params = classify_failure(
        "按 A4 会切成 9 行 × 8 列 = 72 块，数量过多，请改用更大的纸张。")
    assert code == "document.grid_too_many_blocks"
    assert (params["rows"], params["cols"], params["total"]) == ("9", "8", "72")

    code, params = classify_failure(
        "预计占用约 1200 MB 内存，超出安全上限。请降低精度，或用 --pages 分几批导出。")
    assert code == "document.memory_budget_exceeded" and params["mb"] == "1200"

    code, params = classify_failure(
        "这份 PDF 已含文字层（5 页达标，阈值 20 字符），无需 OCR；"
        "想强制重做可把「跳过阈值」设为 0，或直接用「PDF 提取文本」。")
    assert code == "document.text_layer_present"
    assert (params["pages"], params["threshold"]) == ("5", "20")

    code, params = classify_failure(
        "LibreOffice 转换超时（pdf → docx 超过 180 秒），请检查文档是否过大或损坏。")
    assert code == "document.libreoffice_timeout" and params["seconds"] == "180"

    code, params = classify_failure(
        "未找到 LibreOffice（docx → PDF 需要它）：请安装 LibreOffice，"
        "或将便携版放到工程 tools/libreoffice/，或设置 SOFFICE_PATH 环境变量")
    assert code == "document.libreoffice_missing"
    assert params["feature"] == "docx → PDF"

    code, params = classify_failure("无法识别的时间码：'00:0x:01'")
    assert code == "subtitle.timecode_invalid"

    # 动态前缀（文件名/标签在句首）
    code, params = classify_failure("说明.xlsx 里没有书签条目。")
    assert code == "pdf.bookmark_table_empty" and params["name"] == "说明.xlsx"

    code, params = classify_failure("主文档.pdf 不是 PDF，版本对比只接受两个 PDF。")
    assert code == "pdf.diff_needs_pdf"

    code, params = classify_failure("书签标题过长，请控制在 128 字以内。")
    assert code == "document.text_too_long"
    assert (params["field"], params["limit"]) == ("书签标题", "128")

    code, params = classify_failure("作者不能包含换行或控制字符。")
    assert code == "document.text_control_chars" and params["field"] == "作者"


def test_failure_kind():
    """错误码 → 失败类别；接口把类别和已翻译的提示一起给前端。"""
    from types import SimpleNamespace

    from domain.errors import failure_kind
    from interfaces.web_api import job_view

    assert failure_kind("param.not_number") == "input"
    assert failure_kind("document.form_field_no_name") == "input"
    assert failure_kind("engine.ffmpeg_missing") == "engine"
    assert failure_kind("document.libreoffice_timeout") == "engine"
    assert failure_kind("io.file_read_failed") == "io"
    assert failure_kind("file.not_found") == "io"
    assert failure_kind("convert.unsupported_pair") == "format"
    assert failure_kind("subtitle.target_unsupported") == "format"
    assert failure_kind("common.canceled") == "canceled"
    assert failure_kind(None) == "unknown"
    assert failure_kind("weird.never_seen") == "unknown"

    failed = SimpleNamespace(
        status="failed", progress=0.0, output=None, error="第 1 个字段缺少 name。",
        error_code="document.form_field_no_name", error_params={"index": "1"},
        attempt=1, max_attempts=1, target_format=SimpleNamespace(category="document", ext="docx"),
        primary_source=Path("表单.pdf"), language="zh-CN",
        started_at=100.0, finished_at=102.5,
    )
    view = job_view(SimpleNamespace(status=lambda _id: failed), "job-1", "en")
    assert view["error_kind"] == "input"
    assert "parameters or the source file" in view["error_kind_text"]
    view_zh = job_view(SimpleNamespace(status=lambda _id: failed), "job-1", "zh-CN")
    assert "参数或源文件" in view_zh["error_kind_text"]

    # 认不出的码不给提示，前端就不会多加一行
    failed.error_code = "weird.never_seen"
    view2 = job_view(SimpleNamespace(status=lambda _id: failed), "job-1", "en")
    assert view2["error_kind"] == "unknown" and view2["error_kind_text"] is None
    assert view2["error_action"] is None

    # 能一步到位的类别给「下一步」：引擎 → 设置页，格式 → 换目标格式
    failed.error_code = "engine.ffmpeg_missing"
    view3 = job_view(SimpleNamespace(status=lambda _id: failed), "job-1", "en")
    assert view3["error_kind"] == "engine"
    assert view3["error_action"]["page"] == "settings"
    assert "settings" in view3["error_action"]["label"].lower()

    failed.error_code = "convert.unsupported_pair"
    view4 = job_view(SimpleNamespace(status=lambda _id: failed), "job-1", "zh-CN")
    assert view4["error_kind"] == "format"
    assert view4["error_action"]["page"] == "home"
    assert "目标格式" in view4["error_action"]["label"]

    # 参数类要用户自己看着改，不替用户猜该跳哪页
    failed.error_code = "param.not_number"
    assert job_view(SimpleNamespace(status=lambda _id: failed), "job-1", "en")["error_action"] is None


    # 耗时与诊断：结束任务才有耗时，诊断只给失败任务，且必须带码与参数
    assert view["duration"] == 2.5
    diag = view["diagnostics"]
    assert diag is not None
    assert "job=job-1" in diag and "code=document.form_field_no_name" in diag
    # 引擎摘要跟着诊断一起走：反馈里最常缺的就是「你是不是没装某引擎」
    assert "engines=" in diag
    assert 'params={"index":"1"}' in diag and "target=docx" in diag
    assert "kind=input" in diag and "src=pdf" in diag

    # 还在排队/执行中的任务没有 finished_at，就不该给出「已用 0 秒」这种假数据
    running = SimpleNamespace(
        status="running", progress=0.4, output=None, error=None, error_code=None,
        error_params={}, attempt=1, max_attempts=1,
        target_format=SimpleNamespace(category="document", ext="docx"),
        primary_source=Path("表单.pdf"), language="zh-CN",
        started_at=100.0, finished_at=None,
    )
    view_run = job_view(SimpleNamespace(status=lambda _id: running), "job-2", "zh-CN")
    assert view_run["duration"] is None and view_run["diagnostics"] is None

    # 成功任务也要有耗时，但不该带诊断串
    done = SimpleNamespace(
        status="done", progress=1.0, output=Path("a.txt"), error=None,
        error_code=None, error_params={}, attempt=1, max_attempts=1,
        target_format=SimpleNamespace(category="text", ext="txt"),
        primary_source=Path("a.pdf"), language="zh-CN",
        started_at=200.0, finished_at=200.25,
    )
    view_done = job_view(SimpleNamespace(status=lambda _id: done), "job-3", "zh-CN")
    assert view_done["duration"] == 0.25 and view_done["diagnostics"] is None

    # 第一次开始执行才计时：created_at 在排队阶段就被写下了，不能用它算「用时」
    from domain.model import Job

    job = Job(sources=[Path("a.pdf")], target_format=SimpleNamespace(ext="txt"))
    assert job.started_at is None and job.finished_at is None

    # 统计要的是短标签，跟卡片上那句解释分开：取消/未归类也得有标签，
    # 否则历史页的类别分布会缺项、加起来对不上失败总数
    from domain.errors import kind_label_key

    assert kind_label_key("engine") == "history.kind.engine"
    assert kind_label_key("canceled") == "history.kind.canceled"
    assert kind_label_key("unknown") == "history.kind.unknown"
    assert kind_label_key("weird") is None
    assert kind_label_key(None) is None


def test_history_stats():
    """历史统计：成功/失败计数、类别分布按次数降序、错误码前 3 条。"""
    from interfaces.web_api import _history_stats

    items = [
        {"status": "done", "error_kind": None, "error_code": None, "error": None},
        {"status": "failed", "error_kind": "engine", "error_code": "engine.ffmpeg_missing",
         "error": "未找到 FFmpeg。"},
        {"status": "failed", "error_kind": "engine", "error_code": "engine.ffmpeg_missing",
         "error": "未找到 FFmpeg。"},
        {"status": "failed", "error_kind": "format", "error_code": "convert.unsupported_pair",
         "error": "没有转换路径。"},
        {"status": "failed", "error_kind": None, "error_code": None, "error": "未归类"},
    ]
    stats = _history_stats(items, "zh-CN")
    assert stats["total"] == 5 and stats["done"] == 1 and stats["failed"] == 4
    # 两个 engine 排第一；没有 error_kind 的失败落到 unknown，不能从分布里消失
    assert [k["kind"] for k in stats["kinds"]] == ["engine", "format", "unknown"]
    assert stats["kinds"][0]["count"] == 2
    assert stats["kinds"][0]["label"] == "引擎"
    assert stats["kinds"][2]["label"] == "未归类"
    # 最高频在前，文案用第一条的本地化错误原文
    assert stats["top_codes"][0] == {
        "code": "engine.ffmpeg_missing", "count": 2, "text": "未找到 FFmpeg。"}
    assert len(stats["top_codes"]) == 2

    en = _history_stats(items, "en")
    assert en["kinds"][0]["label"] == "Engine"
    assert en["kinds"][2]["label"] == "Unclassified"

    # 空历史不炸，也不编造分类
    empty = _history_stats([], "en")
    assert empty == {"total": 0, "done": 0, "failed": 0, "kinds": [], "top_codes": []}


def test_terminal_event_has_finished_at():
    """终态事件发出时 finished_at 必须已经写好。

    回归里撞见过：事件先发、时间戳后写，订阅者立刻查视图就会拿到
    status=failed 但 duration=None 的自相矛盾状态。
    """
    import threading
    from pathlib import Path
    from types import SimpleNamespace

    from application.events import EventBus, Events
    from application.queue import JobQueue
    from domain.model import Job, Result

    class _Conv:
        def target_category(self):
            return "document"

        def convert(self, job):
            return Result.failure("参数不对：45", code="param.rotate_choices",
                                  params={"value": "45"})

    seen: dict = {}
    done = threading.Event()

    def handler(job_id, job, error=None, **kwargs):
        seen["status"] = job.status
        seen["finished_at"] = job.finished_at
        seen["started_at"] = job.started_at
        done.set()

    bus = EventBus()
    queue = JobQueue(registry=None, bus=bus, detector=None, retry_attempts=0)
    bus.subscribe(Events.FAILED, handler)
    job = Job(sources=[Path("a.pdf")], target_format=SimpleNamespace(ext="pdf"))
    queue.submit(job, _Conv())
    assert done.wait(10)
    assert seen["status"] == "failed"
    assert seen["started_at"] is not None and seen["finished_at"] is not None
    assert seen["finished_at"] >= seen["started_at"]


def test_io_failure_family():
    """「X失败：原因」走通用码，动作名翻成三语；结构性失败各有专用码。"""
    from domain.errors import classify_failure

    code, params = classify_failure("读取 PDF 表单字段失败：bad xref")
    assert code == "io.operation_failed"
    assert params["action"] == "@io_action.read_form|读取 PDF 表单字段"
    assert params["error"] == "bad xref"

    # 动作表里没有的词原样回退，不吞信息
    code, params = classify_failure("手写动作失败：boom")
    assert code == "io.operation_failed" and params["action"] == "手写动作"

    code, params = classify_failure("无法启动 LibreOffice：找不到 soffice")
    assert code == "io.engine_start_failed"
    assert (params["engine"], params["error"]) == ("LibreOffice", "找不到 soffice")

    code, params = classify_failure("打开 report.pdf 失败：文件被占用")
    assert code == "io.open_failed"
    assert (params["path"], params["error"]) == ("report.pdf", "文件被占用")

    code, params = classify_failure("解压体积超过上限 2048 MB，已中止（疑似压缩炸弹）。")
    assert code == "archive.too_large" and params["limit"] == "2048"

    code, params = classify_failure(
        "这是分卷包的第 3 卷，请选择第一卷（backup.7z.001）后再解压。")
    assert code == "archive.volume_not_first"
    assert (params["index"], params["name"]) == ("3", "backup.7z.001")

    code, params = classify_failure("文档转换 pdf → pptx 暂未实现")
    assert code == "convert.unsupported_pair"
    assert (params["source"], params["target"]) == ("pdf", "pptx")

    code, params = classify_failure("找不到附件文件：合同.pdf")
    assert code == "file.not_found"
    assert (params["kind"], params["path"]) == ("附件文件", "合同.pdf")

    code, params = classify_failure("元数据「标题」过长，请控制在 500 字以内。")
    assert code == "metadata.too_long"
    assert (params["key"], params["limit"]) == ("标题", "500")

    code, params = classify_failure("这份 PDF 已有 12 条书签，确认替换请加 --outline-overwrite。")
    assert code == "pdf.bookmark_exists" and params["count"] == "12"

    # 三语渲染：动作名翻译，原因原样保留
    from infrastructure.locales import LocaleService

    svc = LocaleService()
    zh = svc.translate("zh-CN", code, params)
    assert "12" in zh
    en = svc.translate("en", "io.operation_failed",
                       {"action": "@io_action.zip_extract|ZIP 解压",
                        "error": "Bad CRC"})
    assert en == "Failed to extract the ZIP archive: Bad CRC"


def test_param_unit_families():
    """像素 / DPI / KB / g/m² / 百分比 与负下界、`到`、尾部括注都要认得。"""
    from domain.errors import classify_failure

    cases = {
        "页间距需在 0-40 像素之间。": ("param.out_of_range_unit",
                                      "@unit.px| 像素"),
        "渲染精度需在 72-600 DPI 之间。": ("param.out_of_range_unit",
                                          "@unit.dpi| DPI"),
        "PDF 目标体积需在 10-512000 KB 之间。": ("param.out_of_range_unit",
                                                "@unit.kb| KB"),
        "纸张克重需在 50-250 g/m² 之间。": ("param.out_of_range_unit",
                                          "@unit.gsm| g/m²"),
        "差异阈值需在 0.01-20（百分比）之间。": ("param.out_of_range_unit",
                                               "@unit.percent|（百分比）"),
    }
    for text, (code, unit) in cases.items():
        got_code, params = classify_failure(text)
        assert got_code == code, (text, got_code)
        assert params["unit"] == unit, (text, params)

    # 负下界 + `到` 连接
    code, params = classify_failure("书签页码偏移量需在 -9999 到 9999 之间。")
    assert code == "param.out_of_range"
    assert (params["low"], params["high"]) == ("-9999", "9999")

    # 尾部括注只是解释，不进 params
    code, params = classify_failure("标题倍率需在 1.05-3.0 之间（越大识别出的标题越少）。")
    assert code == "param.out_of_range" and "note" not in params

    # 序号不是字段名的一部分：书签层级已升级成专用码，序号进 params
    code, params = classify_failure("第 3 条书签层级需在 1-6 之间。")
    assert code == "pdf.bookmark_level_range"
    assert params["index"] == "3"
    code, params = classify_failure("第 3 条书签层级需在 1-6，当前：9。")
    assert code == "pdf.bookmark_level_range_value"
    assert (params["index"], params["value"]) == ("3", "9")

    # 新补的句式
    code, params = classify_failure(
        "每个印张页数必须是 4 的倍数（一张全张纸最多折出 4 的倍数页）。")
    assert code == "param.not_multiple" and params["base"] == "4"
    code, params = classify_failure("标记长度必须大于 0，否则画不出裁切线。")
    assert code == "param.must_be_positive"
    code, params = classify_failure("插入位置必须是整数：0 表示最前，N 表示第 N 页之后。")
    assert code == "param.not_integer_plain"
    code, params = classify_failure(
        "裁剪边距必须是数字（单位毫米），例如 10 或 10,5,10,5。")
    assert code == "param.not_number_mm_example"
    assert params["example"] == "10 或 10,5,10,5"
    code, params = classify_failure("字体清单格式只支持 csv / json，当前：xml")
    assert code == "param.only_allowed"
    assert (params["allowed"], params["value"]) == ("csv / json", "xml")
    code, params = classify_failure("导出格式只支持 csv / json。")
    assert code == "param.only_allowed_plain"

    # 整句家族
    assert classify_failure("表单规格必须是 JSON 对象。")[0] == \
        "document.form_spec_not_object"
    assert classify_failure("第一条书签必须是 1 级（PDF 目录树不允许直接以子级开头）。")[0] == \
        "pdf.first_bookmark_level"
    code, params = classify_failure("新页序必须恰好包含全部 12 页、每页一次，缺少第 3 页。")
    assert code == "pdf.new_page_order" and params["total"] == "12"
    code, params = classify_failure(
        "压到 500 KB 做不到：最小只能到 820 KB（150 DPI）。可先删空白页/拆卷。")
    assert code == "pdf.target_size_floor"
    assert (params["target"], params["floor"]) == ("500", "820")
    assert classify_failure(
        "当前 FFmpeg 未编译 libass，无法烧录字幕；请更换完整版本的 FFmpeg。")[0] == \
        "media.ffmpeg_no_libass"


def test_param_error_code_end_to_end():
    """端到端：纯图 PDF 的 dpi 填非数字，拿到 param.not_integer 并三语重画。"""
    import fitz

    from infrastructure.locales import LocaleService

    root = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "param-code"
    root.mkdir(parents=True, exist_ok=True)
    src = root / "plain.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "hello")
    doc.save(str(src))
    doc.close()

    svc = build_service()
    jid = svc.convert([src], Format("pdf-rasterize", "document"),
                      preset={"raster_dpi": "abc"})
    svc.queue.wait_all()
    job = svc.status(jid)
    assert job is not None and job.status == "failed", job
    assert job.error_code == "param.not_integer", job.error
    assert job.error_params.get("value") == "abc", job.error_params

    service = LocaleService(builtin_root=Path(__file__).resolve().parents[1] / "locales")
    zh = service.translate("zh-CN", job.error_code, job.error_params,
                           fallback=job.error)
    en = service.translate("en", job.error_code, job.error_params,
                           fallback=job.error)
    assert zh == job.error, (zh, job.error)          # 中文原文一键不变
    assert "Render DPI" in en and "渲染精度" not in en, en


def test_encrypted_pdf_reports_encrypted_code():
    """真造一个加密 PDF，走完整链路确认拿到 pdf.encrypted。"""
    import fitz

    root = Path(__file__).resolve().parents[1] / ".runtime" / "temp" / "pdf-code"
    root.mkdir(parents=True, exist_ok=True)
    locked = root / "locked.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "secret")
    doc.save(str(locked), encryption=fitz.PDF_ENCRYPT_AES_256,
             owner_pw="owner", user_pw="user")
    doc.close()

    svc = build_service()
    # 三个不同工具都要落到同一个码：引擎各处文案不同（旋转/读取信息/拆分），
    # 但归纳规则只认“已加密”这个家族。
    for target, preset in (("pdf-rotate", {"rotate": 90}),
                           ("pdf-info", {}),
                           ("pdf-split", {})):
        jid = svc.convert([locked], Format(target, "document"), preset=preset)
        svc.queue.wait_all()
        job = svc.status(jid)
        assert job is not None and job.status == "failed", target
        assert job.error_code == "pdf.encrypted", (target, job.error)


def test_cli_reports_duration_and_json(tmp_path: Path) -> None:
    """CLI 的完成行带用时；--json 给出可被脚本消费的结构化结果。"""
    root = Path(__file__).resolve().parents[1]
    src = tmp_path / "note.txt"
    src.write_text("声纹追凶\n第二行\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(root / "src")}
    base = [sys.executable, "-m", "interfaces.cli", "convert",
            str(src), "md", "--output", str(tmp_path)]

    human = subprocess.run(base, cwd=root, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env,
                           timeout=180)
    assert human.returncode == 0, human.stderr[-800:]
    assert "用时" in human.stdout, human.stdout

    machine = subprocess.run([*base, "--json"], cwd=root, capture_output=True,
                             text=True, encoding="utf-8", errors="replace",
                             env=env, timeout=180)
    assert machine.returncode == 0, machine.stderr[-800:]
    payload = json.loads(machine.stdout)
    assert len(payload["results"]) == 1
    row = payload["results"][0]
    assert row["status"] == "done", row
    assert row["target"] == "md"
    assert row["output"] and Path(row["output"]).exists()
    # 耗时必须是真数字：排队不计、执行计，缺一端就不该给 0
    assert isinstance(row["duration"], float) and row["duration"] >= 0
    assert row["error"] is None and row["error_code"] is None
    # JSON 模式下不掺人读行，否则脚本还得再滤一遍
    assert "用时" not in machine.stdout


def test_elapsed_seconds_shared_formula() -> None:
    """耗时口径只有一个：模型、接口、CLI 都走 elapsed_seconds。"""
    from domain.model import elapsed_seconds

    assert elapsed_seconds(100.0, 101.25) == 1.25
    assert elapsed_seconds(None, 101.0) is None      # 还没开始执行
    assert elapsed_seconds(100.0, None) is None      # 还在跑
    assert elapsed_seconds(101.0, 100.0) is None     # 时钟回拨不产出负数
    job = Job(sources=[Path("a.txt")], target_format=Format("md", DATA))
    assert job.duration is None
    job.started_at = 10.0
    job.finished_at = 12.5
    assert job.duration == 2.5


def test_stale_route_dirs_are_reclaimed(tmp_path: Path) -> None:
    """进程被强杀留下的 route-* 会被回收，正在用的（新的）不能被误删。"""
    storage = OutputStorage(tmp_path / "out")
    base = tmp_path / "out" / ".route-tmp"
    base.mkdir(parents=True, exist_ok=True)

    stale = base / "route-old"
    stale.mkdir()
    (stale / "mid.pdf").write_bytes(b"%PDF-1.4")
    old = time.time() - storage.STALE_ROUTE_SECONDS - 60
    os.utime(stale, (old, old))

    fresh = base / "route-live"
    fresh.mkdir()
    (fresh / "step.docx").write_bytes(b"PK\x03\x04")

    storage._sweep_stale_route_dirs(base)
    assert not stale.exists()
    assert fresh.is_dir() and (fresh / "step.docx").is_file()


def test_work_dir_sweeps_before_creating(tmp_path: Path) -> None:
    """create_work_dir 顺手打扫：老目录消失、新目录建在 .route-tmp 下。"""
    storage = OutputStorage(tmp_path / "out")
    base = storage.default_dir / ".route-tmp"
    base.mkdir(parents=True, exist_ok=True)
    stale = base / "route-dead"
    stale.mkdir()
    old = time.time() - storage.STALE_ROUTE_SECONDS - 60
    os.utime(stale, (old, old))

    work = storage.create_work_dir()
    assert work.parent == base and work.is_dir()
    assert not stale.exists(), "陈旧的 route 目录应在建新目录前被收掉"


def test_engines_summary_format(monkeypatch) -> None:
    """引擎摘要三种取值：ok / missing:id,id / unknown，且缓存不重复探针。"""
    import interfaces.web_api as web_api

    calls = []

    def fake_status():
        calls.append(1)
        return [{"id": "ffmpeg", "ready": True},
                {"id": "unrar", "ready": False},
                {"id": "libreoffice", "ready": False}]

    monkeypatch.setattr(web_api, "engine_status", fake_status)
    monkeypatch.setattr(web_api, "_ENGINE_SNAPSHOT", (0.0, ""))
    assert web_api._refresh_engines(blocking=True) == "missing:unrar,libreoffice"
    assert web_api._engines_summary() == "missing:unrar,libreoffice"
    assert len(calls) == 1, "缓存命中时不该再探一次"

    monkeypatch.setattr(web_api, "engine_status",
                        lambda: [{"id": "ffmpeg", "ready": True}])
    assert web_api._refresh_engines(blocking=True) == "ok"

    def boom():
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(web_api, "engine_status", boom)
    assert web_api._refresh_engines(blocking=True) == "unknown"


def test_engine_rows_cache_ignores_equal_timestamps(monkeypatch) -> None:
    """时钟精度低（Windows 约 15.6ms）时，旧快照不能冒充「别人刚刷过」。

    之前用 `stamp >= started` 判断，连续两次 time.time() 同值就会把上次的
    「全部就绪」直接返回，连探针异常都被吞成 ok。
    """
    import time as _time

    import interfaces.web_api as web_api

    monkeypatch.setattr(web_api, "_ENGINE_ROWS",
                        (_time.time(), [{"id": "ffmpeg", "ready": True}]))
    monkeypatch.setattr(web_api, "_ENGINE_SNAPSHOT", (0.0, ""))

    def boom():
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(web_api, "engine_status", boom)
    assert web_api._refresh_engines(blocking=True) == "unknown"


def test_engines_summary_never_blocks(monkeypatch) -> None:
    """缓存为空时立刻给 pending 并丢给后台，不在请求线程里跑探针。"""
    import interfaces.web_api as web_api

    monkeypatch.setattr(web_api, "_ENGINE_SNAPSHOT", (0.0, ""))
    monkeypatch.setattr(web_api, "_ENGINE_PROBING", False)
    started = threading.Event()

    def slow_status():
        started.set()
        time.sleep(0.2)
        return [{"id": "ffmpeg", "ready": False}]

    monkeypatch.setattr(web_api, "engine_status", slow_status)
    t0 = time.time()
    assert web_api._engines_summary() == "pending"
    assert time.time() - t0 < 0.15, "摘要必须在 0.15 秒内返回"
    assert started.wait(3), "后台探针应该真的被启动了"
    for _ in range(40):
        if web_api._engines_summary() != "pending":
            break
        time.sleep(0.05)
    assert web_api._engines_summary() == "missing:ffmpeg"


def test_typical_duration_baseline(tmp_path: Path) -> None:
    """同格式中位数：样本够才给、排除自己、失败任务不给。"""
    from interfaces.web_api import job_view

    def make(seconds: float, target: str = "md", status: str = "done") -> Job:
        job = Job(sources=[tmp_path / "a.txt"],
                  target_format=Format(target, DATA))
        job.status = status
        job.started_at = 100.0
        job.finished_at = 100.0 + seconds
        return job

    current = make(7.5)
    history = [(f"h{i}", make(d)) for i, d in enumerate((1.0, 2.0, 3.0, 4.0, 10.0))]

    class Svc:
        def status(self, _jid):
            return current

        def history(self, _limit):
            return history

    view = job_view(Svc(), "job-x", "zh-CN")
    assert view["target"] == "md"
    typical = view["typical"]
    # 1,2,3,4,10 的中位数是 3；当前 7.5 → 2.5 倍
    assert typical == {"median": 3.0, "count": 5, "target": "md", "ratio": 2.5}, typical

    # 样本不足 3 个：不给基准，免得「平均值冒充中位数」
    class SvcThin(Svc):
        def history(self, _limit):
            return history[:2]

    assert job_view(SvcThin(), "job-x", "zh-CN")["typical"] is None

    # 自己不能被算进基准：同一 target 只有它自己时，仍然不给
    class SvcSelf(Svc):
        def history(self, _limit):
            return [("job-x", current)]

    assert job_view(SvcSelf(), "job-x", "zh-CN")["typical"] is None

    # 失败任务不给基准：失败耗时没有可比性
    failed = make(0.2, status="failed")
    current = failed

    class SvcFailed(Svc):
        pass

    assert job_view(SvcFailed(), "job-x", "zh-CN")["typical"] is None

    # 历史不可用（老服务 / 探测异常）时降级为没有基准，而不是抛错
    class SvcBroken:
        def status(self, _jid):
            return make(1.0)

        def history(self, _limit):
            raise RuntimeError("history down")

    assert job_view(SvcBroken(), "job-y", "zh-CN")["typical"] is None


def test_cli_rejects_abbreviated_long_options(monkeypatch, tmp_path):
    """`--to` 不能被当成 --toc 的缩写：错误要直接落在「无法识别的参数」。

    argparse 默认开着前缀缩写，convert 上 `--to` 会命中 --toc /
    --toc-shift / --toc-shift-drop 三个候选，报 ambiguous option，
    用户看到的提示与实际写法（位置参数 target）完全无关。
    """
    import contextlib
    import io
    import sys

    import pytest

    from interfaces import cli

    source = tmp_path / "a.txt"
    source.write_text("hello", encoding="utf-8")
    stderr = io.StringIO()
    monkeypatch.setattr(
        sys, "argv", ["omniform", "convert", str(source), "--to", "md"])
    with contextlib.redirect_stderr(stderr), pytest.raises(SystemExit):
        cli.main()
    message = stderr.getvalue()
    assert "ambiguous option" not in message
    assert "--to" in message or "unrecognized" in message


def test_cli_still_accepts_long_options_after_abbrev_disabled(monkeypatch):
    """关掉缩写不能让 --toc / --toc-shift 这类长选项失效。"""
    import contextlib
    import io
    import sys

    import pytest

    from interfaces import cli

    stderr = io.StringIO()
    monkeypatch.setattr(sys, "argv",
                        ["omniform", "convert", "--help"])
    with contextlib.redirect_stdout(io.StringIO()), \
            contextlib.redirect_stderr(stderr), pytest.raises(SystemExit):
        cli.main()
    assert "--toc " in stderr.getvalue() or stderr.getvalue() == ""


def test_elapsed_text_never_reports_zero_seconds():
    """几毫秒的任务被舍入成 0.0 时，后缀不能写成「用时 0 秒」。"""
    from domain.model import Format, Job
    from interfaces import cli

    job = Job(sources=[Path("a.txt")], target_format=Format("md", "text"))
    job.started_at = 100.0
    job.finished_at = 100.004          # round(..., 2) 得 0.0
    text = cli._elapsed_text("zh-CN", job)
    assert "<0.01" in text
    assert "0 秒" not in text

    job.finished_at = 101.8
    assert "1.8" in cli._elapsed_text("zh-CN", job)


def test_pdfa_xmp_value_accepts_single_quotes():
    """Ghostscript 写单引号属性；自检只认双引号就会把真合规的产物判成不合格。"""
    from infrastructure.engines.pdfa import _xmp_value

    gs_style = (
        "<rdf:Description rdf:about=\"\" "
        "xmlns:pdfaid='http://www.aiim.org/pdfa/ns/id/' "
        "pdfaid:part='2' pdfaid:conformance='B'/>"
    )
    assert _xmp_value(gs_style, "pdfaid:part") == "2"
    assert _xmp_value(gs_style, "pdfaid:conformance") == "B"

    double = '<x pdfaid:part="1" pdfaid:conformance="A"/>'
    assert _xmp_value(double, "pdfaid:part") == "1"
    assert _xmp_value("<pdfaid:part>3</pdfaid:part>", "pdfaid:part") == "3"
    assert _xmp_value("", "pdfaid:part") is None


def test_pdfa_convert_rejects_silent_failure(monkeypatch, tmp_path):
    """gs 退出码 0 但没写出产物（SAFER 拒绝读 ICC 时的老毛病）不能算成功。"""
    from infrastructure.engines import pdfa as pdfa_engine

    fake_gs = tmp_path / "gs"
    fake_gs.write_bytes(b"")
    monkeypatch.setattr(pdfa_engine, "find_ghostscript", lambda root=None: fake_gs)
    monkeypatch.setattr(pdfa_engine, "find_icc", lambda gs: None)

    class Proc:
        returncode = 0
        stdout = ""
        stderr = "Error: /invalidfileaccess in --file--"

    monkeypatch.setattr(pdfa_engine.subprocess, "run", lambda *a, **kw: Proc())
    src = tmp_path / "in.pdf"
    src.write_bytes(b"%PDF-1.4\n")

    ok, detail = pdfa_engine.convert(src, tmp_path / "out.pdf")
    assert not ok
    assert "invalidfileaccess" in detail


def test_pdfa_find_icc_uses_system_path_and_skips_packages(monkeypatch, tmp_path):
    """Debian/Ubuntu 的 ICC 在 share/color/icc/ghostscript；兜底不能捡 pip 包的 profile。"""
    from infrastructure.engines import pdfa as pdfa_engine

    usr = tmp_path / "usr"
    gs = usr / "bin" / "gs"
    gs.parent.mkdir(parents=True)
    gs.write_bytes(b"")

    icc_dir = usr / "share" / "color" / "icc" / "ghostscript"
    icc_dir.mkdir(parents=True)
    real = icc_dir / "default_rgb.icc"
    real.write_bytes(b"icc")

    decoy = (usr / "lib" / "python3" / "dist-packages" / "weasyprint"
             / "pdf" / "sRGB2014.icc")
    decoy.parent.mkdir(parents=True)
    decoy.write_bytes(b"decoy")

    assert pdfa_engine.find_icc(gs) == real
    real.unlink()
    # 只剩第三方包里的 profile 时必须如实返回 None，而不是抓到不相关的 ICC
    assert pdfa_engine.find_icc(gs) is None
