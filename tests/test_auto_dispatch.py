"""按类型自动分派：规则纯度 + 命令行 `convert … auto` 端到端。

背景：网页格式墙 1.66.3 起有一颗「✦ 按类型自动」，20 张图 + 3 个 pdf + 2 个表格
一起拖进来，每个文件各走各的目标。但命令行只能一条命令一个目标，同一批文件得按
类型拆成几轮跑——同一个能力，两个入口只有一边有。这里把规则提到
`application/auto_dispatch.py` 作为唯一真源（网页经 `/api/auto-rules` 取），
并锁住命令行真的按类型分派、没有默认动作的文件如实报出来而不是静默丢掉。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from PIL import Image

from application.auto_dispatch import (
    AUTO_RULES,
    auto_target,
    auto_target_for,
    ext_of,
    rules_payload,
)

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"


class TestRulePurity:
    """扩展名 → 默认目标。"""

    def test_image_goes_webp(self):
        for ext in ("png", "jpg", "jpeg", "gif", "bmp", "tiff"):
            assert auto_target(ext) == "webp", ext

    def test_webp_is_not_recompressed_to_webp(self):
        # 链上跳过与源相同的项：webp 拖进来往 jpg 走
        assert auto_target("webp") == "jpg"

    def test_document_pdf_pairs_are_opposite(self):
        assert auto_target("docx") == "pdf"
        assert auto_target("pdf") == "docx"      # PDF 反过来是想变可编辑
        assert auto_target("txt") == "pdf"

    def test_sheet_slides_media(self):
        assert auto_target("csv") == "xlsx"
        assert auto_target("xlsx") == "csv"
        assert auto_target("pptx") == "pdf"
        assert auto_target("mp4") == "mkv"
        assert auto_target("mkv") == "mp4"
        assert auto_target("wav") == "mp3"

    def test_uncovered_types_return_empty(self):
        # 往哪儿转都说得通的类型：宁可让用户自己选，也不猜
        for ext in ("zip", "7z", "tar.gz", "ttf", "otf", "rar"):
            assert auto_target(ext) == "", ext

    def test_empty_and_unknown(self):
        assert auto_target("") == ""
        assert auto_target("  ") == ""
        assert auto_target("bogus") == ""

    def test_dot_and_case_tolerated(self):
        assert auto_target(".PNG") == "webp"
        assert auto_target("PDF") == "docx"


class TestExtOf:
    """路径取扩展名。"""

    def test_plain(self):
        assert ext_of("a.PNG") == "png"
        assert ext_of(Path("dir/b.csv")) == "csv"

    def test_compound_archive_kept_whole(self):
        # .tar.gz 不能只看末尾的 gz，否则会拿 gz 规则去猜
        assert ext_of("a.tar.gz") == "tar.gz"
        assert ext_of("A.TAR.XZ") == "tar.xz"

    def test_no_suffix(self):
        assert ext_of("README") == ""

    def test_target_for_path(self):
        assert auto_target_for(Path("x/表.csv")) == "xlsx"


class TestPayload:
    """给前端的形状：顺序即优先级，前端据它显示与分派。"""

    def test_shape(self):
        payload = rules_payload()
        assert [item["kind"] for item in payload] == [
            "image", "pdf", "document", "sheet", "slides", "video", "audio"]
        for item in payload:
            assert item["exts"] and item["chain"]
            assert isinstance(item["exts"], list)

    def test_chain_has_alternative_for_every_ext(self):
        # 链里只有一个目标时会「跳过源后为空」，那条规则等于没规则
        for rule in AUTO_RULES:
            for ext in rule.exts:
                assert auto_target(ext), f"{rule.kind}/{ext}"

    def test_no_ext_claimed_twice(self):
        seen: dict[str, str] = {}
        for rule in AUTO_RULES:
            for ext in rule.exts:
                assert ext not in seen, f"{ext} 同时属于 {seen.get(ext)} 与 {rule.kind}"
                seen[ext] = rule.kind

    def test_web_endpoint_route_exists(self):
        # 页面靠这条路由把规则换成服务端版本（离线时用 app.js 里的兜底）
        source = (SRC / "interfaces" / "web_api.py").read_text(encoding="utf-8")
        assert 'route == "/api/auto-rules"' in source
        assert "auto_dispatch.rules_payload()" in source


def _run_cli(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-m", "interfaces.cli", *args],
        cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=180,
    )


class TestCliAuto:
    """命令行 target 写 auto：一批不同类型各转各的。"""

    def _workdir(self, root: Path) -> Path:
        Image.new("RGB", (12, 12), "red").save(root / "shot.png")
        (root / "table.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        (root / "pack.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        return root

    def test_dispatch_by_type(self, tmp_path: Path):
        self._workdir(tmp_path)
        proc = _run_cli(
            ["convert", "shot.png", "table.csv", "auto", "-o", "out"], tmp_path)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert (tmp_path / "out" / "shot.webp").exists()
        assert (tmp_path / "out" / "table.xlsx").exists()

    def test_uncovered_reported_and_exit_1(self, tmp_path: Path):
        self._workdir(tmp_path)
        proc = _run_cli(
            ["convert", "shot.png", "pack.zip", "auto", "-o", "out"], tmp_path)
        out = proc.stdout + proc.stderr
        assert proc.returncode == 1, out
        # 图片照转，压缩包不猜也不静默丢
        assert (tmp_path / "out" / "shot.webp").exists()
        assert "pack.zip" in out
        assert "ZIP" in out
        assert not (tmp_path / "out" / "pack.zip").exists()

    def test_json_carries_uncovered_row(self, tmp_path: Path):
        self._workdir(tmp_path)
        proc = _run_cli(
            ["convert", "shot.png", "pack.zip", "auto", "-o", "out", "--json"],
            tmp_path)
        assert proc.returncode == 1, proc.stdout + proc.stderr
        payload = json.loads(proc.stdout)
        codes = [row.get("error_code") for row in payload["results"]]
        assert "auto_no_target" in codes
        done = [row for row in payload["results"] if row["status"] == "done"]
        assert done and done[0]["target"] == "webp"

    def test_report_includes_uncovered(self, tmp_path: Path):
        self._workdir(tmp_path)
        report = tmp_path / "out" / "r.md"
        proc = _run_cli(
            ["convert", "shot.png", "table.csv", "pack.zip", "auto",
             "-o", "out", "--report", str(report)], tmp_path)
        assert proc.returncode == 1, proc.stdout + proc.stderr
        text = report.read_text(encoding="utf-8")
        # 报告里必须三条都在：否则「这批 3 个」只看得到 2 行，会以为都转好了
        assert "shot.png" in text and "table.csv" in text and "pack.zip" in text
        assert "默认动作" in text

    def test_explicit_target_still_wins(self, tmp_path: Path):
        # 写死目标的旧用法不能被 auto 逻辑干扰：显式 jpg 就要 jpg，不是 auto 的 webp
        self._workdir(tmp_path)
        proc = _run_cli(
            ["convert", "shot.png", "jpg", "-o", "out"], tmp_path)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert (tmp_path / "out" / "shot.jpg").exists()
        assert not (tmp_path / "out" / "shot.webp").exists()
