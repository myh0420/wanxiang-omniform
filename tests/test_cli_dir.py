"""CLI 目录输入与 `--dry-run`：把「拖一个文件夹」这件事补到命令行。

网页投放区一直支持拖文件夹（`webkitGetAsEntry` 递归展开），命令行这条路
以前把目录当文件交给探测器，直接回一句「不支持 dir → webp」——同一个工具
换个入口就做不到，是这轮要补的真缺口。这里锁住四件事：

1. 目录展开成文件：递归默认开、`--no-recursive` 只取第一层；
2. 隐藏项与临时文件（`.git/`、`.DS_Store`、`~$x.docx`、`.part`）不算待转文件；
3. 压缩目标保持「把整个目录打成一个包」的老语义，不能展开；
4. `--dry-run` 只打印计划不建任务，且同一行不说两遍。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"

from interfaces.cli import expand_directory  # noqa: E402

IMAGE_MOD = pytest.importorskip("PIL.Image")


def _make_png(path: Path, color=(200, 30, 30)) -> None:
    IMAGE_MOD.new("RGB", (48, 32), color).save(path)


def _run_cli(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    env = {**os.environ,
           "PYTHONPATH": str(SRC),
           "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-m", "interfaces.cli", *args],
        cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=240,
    )


class TestExpandDirectory:
    """展开规则本身：不跑进程，纯路径判定。"""

    @pytest.fixture()
    def tree(self, tmp_path: Path) -> Path:
        root = tmp_path / "batch"
        (root / "sub").mkdir(parents=True)
        (root / ".git").mkdir()
        _make_png(root / "a.png")
        _make_png(root / "b.png", (30, 30, 200))
        _make_png(root / "sub" / "c.png", (30, 200, 30))
        (root / "readme.xyz").write_text("x", encoding="utf-8")
        (root / ".hidden.png").write_bytes(b"x")
        (root / ".git" / "HEAD").write_text("ref", encoding="utf-8")
        (root / "~$draft.docx").write_bytes(b"x")
        (root / "movie.mp4.part").write_bytes(b"x")
        return root

    def test_recursive_by_default(self, tree: Path):
        files, noise = expand_directory(tree, recursive=True)
        names = [p.name for p in files]
        assert names == ["a.png", "b.png", "readme.xyz", "c.png"]
        # .hidden.png / .git/HEAD / ~$draft.docx / movie.mp4.part
        assert noise == 4

    def test_non_recursive_stops_at_first_level(self, tree: Path):
        files, _ = expand_directory(tree, recursive=False)
        assert [p.name for p in files] == ["a.png", "b.png", "readme.xyz"]

    def test_sorted_and_stable(self, tree: Path):
        first, _ = expand_directory(tree, recursive=True)
        second, _ = expand_directory(tree, recursive=True)
        assert [str(p) for p in first] == [str(p) for p in second]
        # 顶层先出现，子目录排后：只比字符串时 sub\c.png 会插在 b.png 前，
        # 这里断言的是「相对路径小写比较」的稳定顺序，不是资源管理器顺序
        assert first[0].name == "a.png"
        assert first[-1].name == "c.png"

    def test_empty_dir(self, tmp_path: Path):
        root = tmp_path / "empty"
        root.mkdir()
        files, noise = expand_directory(root, recursive=True)
        assert files == [] and noise == 0


class TestConvertDirectory:
    """端到端：目录真的转出文件，且压缩目标仍打成一包。"""

    @pytest.fixture()
    def workdir(self, tmp_path: Path) -> Path:
        root = tmp_path / "pics"
        (root / "sub").mkdir(parents=True)
        _make_png(root / "a.png")
        _make_png(root / "b.png", (30, 30, 200))
        _make_png(root / "sub" / "c.png", (30, 200, 30))
        (root / "notes.xyz").write_text("not a format", encoding="utf-8")
        (root / ".hidden.png").write_bytes(b"x")
        return tmp_path

    def test_dir_converts_every_image(self, workdir: Path):
        proc = _run_cli(["convert", "pics", "webp", "-o", "out"], workdir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        produced = sorted(p.name for p in (workdir / "out").iterdir()
                          if not p.name.startswith("."))
        assert produced == ["a.webp", "b.webp", "c.webp"]
        assert "[展开]" in proc.stdout
        # 扩展名不认识的说明文件说了一遍、没建任务
        assert proc.stdout.count("notes.xyz") == 1

    def test_no_recursive_skips_subdir(self, workdir: Path):
        proc = _run_cli(
            ["convert", "pics", "webp", "-o", "out", "--no-recursive"], workdir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert sorted(p.name for p in (workdir / "out").iterdir()
                      if not p.name.startswith(".")) == ["a.webp", "b.webp"]

    def test_archive_target_still_bundles_dir(self, workdir: Path):
        proc = _run_cli(["convert", "pics", "zip", "-o", "out"], workdir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        out = sorted(p.name for p in (workdir / "out").iterdir()
                     if not p.name.startswith("."))
        assert out == ["pics.zip"]
        assert "[展开]" not in proc.stdout

    def test_empty_dir_fails_with_reason(self, tmp_path: Path):
        (tmp_path / "empty").mkdir()
        proc = _run_cli(["convert", "empty", "webp", "-o", "out"], tmp_path)
        assert proc.returncode == 1
        assert "没有可转换的文件" in proc.stdout

    def test_all_unknown_fails(self, tmp_path: Path):
        root = tmp_path / "odd"
        root.mkdir()
        (root / "a.xyz").write_text("x", encoding="utf-8")
        (root / "README").write_text("x", encoding="utf-8")
        proc = _run_cli(["convert", "odd", "webp", "-o", "out"], tmp_path)
        assert proc.returncode == 1
        assert "没有可转换的文件" in proc.stdout

    def test_mixed_dir_and_file(self, workdir: Path):
        proc = _run_cli(
            ["convert", "pics", "pics/a.png", "webp", "-o", "out"], workdir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        # 4 个源：目录里 3 张图 + 直接给的那张
        assert proc.stdout.count("[完成]") == 4


class TestDryRun:
    """`--dry-run` 只看计划：不落产物，退出码反映「有没有能转的」。"""

    @pytest.fixture()
    def workdir(self, tmp_path: Path) -> Path:
        root = tmp_path / "pics"
        root.mkdir()
        _make_png(root / "a.png")
        _make_png(root / "b.png", (30, 30, 200))
        (root / "notes.xyz").write_text("x", encoding="utf-8")
        return tmp_path

    def test_prints_plan_without_converting(self, workdir: Path):
        proc = _run_cli(
            ["convert", "pics", "webp", "--dry-run", "-o", "out"], workdir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "[计划] 2 个任务" in proc.stdout
        assert "a.png → webp" in proc.stdout
        # set_default_dir 会先把目录建出来（并放锁文件），但一个产物都不该有
        out_dir = workdir / "out"
        produced = [] if not out_dir.exists() else [
            p.name for p in out_dir.iterdir() if not p.name.startswith(".")]
        assert produced == []

    def test_skip_line_not_duplicated(self, workdir: Path):
        proc = _run_cli(
            ["convert", "pics", "webp", "--dry-run", "-o", "out"], workdir)
        assert proc.stdout.count("notes.xyz") == 1

    def test_output_dir_shown(self, workdir: Path):
        proc = _run_cli(
            ["convert", "pics", "webp", "--dry-run", "-o", "out"], workdir)
        assert "输出到" in proc.stdout
        assert "out" in proc.stdout

    def test_json_plan_shape(self, workdir: Path):
        proc = _run_cli(
            ["convert", "pics", "auto", "--dry-run", "--json", "-o", "out"],
            workdir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        data = json.loads(proc.stdout)
        assert data["dry_run"] is True
        assert [row["target"] for row in data["plan"]] == ["webp", "webp"]
        assert data["skipped"][0]["code"] == "unknown_type"
        assert data["skipped"][0]["source"].endswith("notes.xyz")

    def test_auto_without_default_target_listed(self, tmp_path: Path):
        (tmp_path / "pack.zip").write_bytes(b"PK\x05\x06" + b"\0" * 18)
        proc = _run_cli(
            ["convert", "pack.zip", "auto", "--dry-run"], tmp_path)
        # 压缩包没有默认动作：计划为空、退出码 1、说明「写一个目标格式」
        assert proc.returncode == 1
        assert "还没有默认动作" in proc.stdout

    def test_nothing_convertible_exit_code(self, tmp_path: Path):
        root = tmp_path / "odd"
        root.mkdir()
        (root / "a.xyz").write_text("x", encoding="utf-8")
        proc = _run_cli(["convert", "odd", "webp", "--dry-run"], tmp_path)
        assert proc.returncode == 1
