"""引擎探针磁盘缓存：读写、作废条件、以及 web_api 的两层缓存。

跑法（`python_files` 只收 test_smoke / test_suites，本文件要显式给路径）：
    .venv\\Scripts\\python.exe -m pytest tests\\test_engine_cache.py -q
"""
from __future__ import annotations

import json
import time

from infrastructure.engines import cache as engine_cache


def _rows(tmp_path):
    tool = tmp_path / "tools" / "ffmpeg" / "ffmpeg.exe"
    tool.parent.mkdir(parents=True, exist_ok=True)
    tool.write_text("x", encoding="utf-8")
    return [
        {"id": "ffmpeg", "name": "FFmpeg", "path": str(tool), "ready": True,
         "source": "bundled"},
        {"id": "ocr", "name": "RapidOCR", "path": "", "ready": False,
         "source": "missing", "optional": True},
    ]


def _rewrite(tmp_path, mutate) -> None:
    path = engine_cache.cache_path(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_roundtrip(tmp_path):
    engine_cache.save(_rows(tmp_path), root=tmp_path)
    loaded = engine_cache.load(root=tmp_path)
    assert [row["id"] for row in loaded] == ["ffmpeg", "ocr"]
    assert loaded[0]["ready"] is True
    assert loaded[1]["ready"] is False
    # 安装器的实时字段不该落盘
    assert "state" not in loaded[0] and "progress" not in loaded[0]


def test_expired_entry_is_ignored(tmp_path, monkeypatch):
    engine_cache.save(_rows(tmp_path), root=tmp_path)
    monkeypatch.setenv(engine_cache.ENV_TTL, "1")
    _rewrite(tmp_path, lambda data: data.update({"probed_at": time.time() - 30}))
    assert engine_cache.load(root=tmp_path) is None


def test_ttl_env_extends_lifetime(tmp_path, monkeypatch):
    engine_cache.save(_rows(tmp_path), root=tmp_path)
    _rewrite(tmp_path, lambda data: data.update({"probed_at": time.time() - 30}))
    monkeypatch.setenv(engine_cache.ENV_TTL, "3600")
    assert engine_cache.load(root=tmp_path) is not None
    monkeypatch.setenv(engine_cache.ENV_TTL, "10")
    assert engine_cache.load(root=tmp_path) is None


def test_missing_engine_path_drops_the_whole_cache(tmp_path):
    rows = _rows(tmp_path)
    engine_cache.save(rows, root=tmp_path)
    (tmp_path / "tools" / "ffmpeg" / "ffmpeg.exe").unlink()
    assert engine_cache.load(root=tmp_path) is None


def test_fingerprint_mismatch_drops_cache(tmp_path):
    engine_cache.save(_rows(tmp_path), root=tmp_path)
    _rewrite(tmp_path, lambda data: data.update({"fingerprint": "old-build"}))
    assert engine_cache.load(root=tmp_path) is None


def test_wrong_cache_version_drops_cache(tmp_path):
    engine_cache.save(_rows(tmp_path), root=tmp_path)
    _rewrite(tmp_path, lambda data: data.update({"version": 0}))
    assert engine_cache.load(root=tmp_path) is None


def test_corrupt_file_is_ignored(tmp_path):
    path = engine_cache.cache_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    assert engine_cache.load(root=tmp_path) is None


def test_disable_env_skips_write_and_read(tmp_path, monkeypatch):
    monkeypatch.setenv(engine_cache.ENV_DISABLE, "1")
    engine_cache.save(_rows(tmp_path), root=tmp_path)
    assert not engine_cache.cache_path(tmp_path).exists()
    assert engine_cache.load(root=tmp_path) is None


def test_invalidate_removes_file(tmp_path):
    engine_cache.save(_rows(tmp_path), root=tmp_path)
    assert engine_cache.cache_path(tmp_path).is_file()
    engine_cache.invalidate(root=tmp_path)
    assert not engine_cache.cache_path(tmp_path).exists()


# ------------------------------------------------------------ web_api 两层缓存


def test_memory_snapshot_skips_second_probe(tmp_path, monkeypatch):
    from interfaces import web_api

    monkeypatch.setattr(engine_cache, "cache_path", lambda root=None: tmp_path / "c.json")
    monkeypatch.setattr(web_api, "_ENGINE_ROWS", (0.0, []))
    calls: list[int] = []

    def fake_status():
        calls.append(1)
        return _rows(tmp_path)

    monkeypatch.setattr(web_api, "engine_status", fake_status)
    first = web_api.engine_status_cached()
    second = web_api.engine_status_cached()
    assert first[0]["id"] == "ffmpeg" and second[0]["id"] == "ffmpeg"
    assert calls == [1]


def test_disk_cache_answers_without_probing(tmp_path, monkeypatch):
    from interfaces import web_api

    monkeypatch.setattr(engine_cache, "cache_path", lambda root=None: tmp_path / "c.json")
    engine_cache.save(_rows(tmp_path))
    monkeypatch.setattr(web_api, "_ENGINE_ROWS", (0.0, []))
    monkeypatch.setattr(web_api, "_refresh_engine_rows_in_background", lambda: None)

    def boom():
        raise AssertionError("磁盘缓存命中时不该再探测引擎")

    monkeypatch.setattr(web_api, "engine_status", boom)
    rows = web_api.engine_status_cached()
    assert rows[0]["id"] == "ffmpeg"
    assert rows[0]["cached"] is True
    assert rows[0]["state"] == "idle" and rows[0]["progress"] == 100
    assert rows[1]["progress"] == 0 and rows[1]["state"] == "idle"


def test_note_engine_ready_invalidates_only_when_stale(tmp_path, monkeypatch):
    from interfaces import web_api

    monkeypatch.setattr(engine_cache, "cache_path", lambda root=None: tmp_path / "c.json")
    rows = _rows(tmp_path)
    engine_cache.save(rows)
    monkeypatch.setattr(web_api, "_ENGINE_ROWS",
                        (time.time(), web_api._absolute_rows(rows)))
    assert engine_cache.cache_path(tmp_path).is_file()

    web_api.note_engine_ready("ffmpeg")          # 快照里已经是 ready，不该作废
    assert engine_cache.cache_path(tmp_path).is_file()
    assert web_api._ENGINE_ROWS[1]

    web_api.note_engine_ready("ocr")             # 快照里是缺失，整份作废
    assert not engine_cache.cache_path(tmp_path).exists()
    assert web_api._ENGINE_ROWS[1] == []
