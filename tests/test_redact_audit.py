"""脱敏自查：仓库与安装包里不该出现的凭据、用户名路径、邮箱、手机号。

流程上的位置：`git commit` 之前跑一遍，`scripts/build_exe.py` 与
`scripts/package_portable.py` 出包前各跑一遍。这几关共用同一批规则，
所以「仓库干净」与「包干净」不会各说各话。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import redact_audit as audit  # noqa: E402


def _codes(text: str) -> list[str]:
    return [item.code for item in audit.audit_text("x.md", text)]


def test_repository_tracked_files_are_clean():
    """真正会推上去的那批文件必须干净：这是提交前的最后一道闸。"""
    proc = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, "取 git 文件列表失败"
    files = [ROOT / name for name in proc.stdout.split("\0") if name]
    findings = audit.audit_paths(files)
    assert findings == [], "\n".join(item.as_text() for item in findings)


def test_detects_github_token_and_masks_it():
    raw = "token = ghp_" + "a1b2c3d4e5f6g7h8i9j0k1l2"
    findings = audit.audit_text("cfg.py", raw)
    assert [item.code for item in findings] == ["token.github"]
    # 报错本身不能把完整 token 再泄一次
    shown = findings[0].sample
    assert "a1b2c3d4e5f6g7h8i9j0k1l2" not in shown
    assert shown.count("*") == 6


def test_detects_private_key_block():
    assert "key.private_block" in _codes("-----BEGIN OPENSSH PRIVATE KEY-----")


def test_detects_plaintext_secret_assignment():
    assert "secret.assignment" in _codes('api_key = "abcdef0123456789xy"')


def test_detects_windows_home_path_but_allows_public():
    assert "personal.home_win" in _codes(r"copy C:\Users\zhangsan\Desktop\a.pdf")
    assert "personal.home_win" not in _codes(r"copy C:\Users\Public\a.pdf")
    assert "personal.home_win" not in _codes("C:/Users/Default/x")


def test_detects_posix_home_but_allows_ci_user():
    assert "personal.home_posix" in _codes("root = /home/zhangsan/work")
    assert "personal.home_posix" not in _codes("root = /home/runner/work")
    assert "personal.home_posix" not in _codes("root = /home/user/work")


def test_detects_email_but_allows_noreply_and_example():
    assert "personal.email" in _codes("联系 zhangsan@realcorp.cn")
    assert "personal.email" not in _codes("by myh0420@users.noreply.github.com")
    assert "personal.email" not in _codes("zhangsan@example.com")


def test_mobile_placeholder_is_not_a_leak():
    assert "personal.mobile_cn" in _codes("TEL:13912345678")
    assert "personal.mobile_cn" not in _codes("TEL:+8613800000000")
    assert "personal.mobile_cn" not in _codes("电话 138-0000-0000")


def test_allow_marker_keeps_intentional_examples():
    assert _codes("demo = 'ghp_" + "a" * 24 + "'  # redact-allow") == []


def test_package_scan_skips_runtime_and_binaries(tmp_path):
    """打包产物里 Python 运行时/框架目录与二进制不参与扫描，只看随包文本。"""
    (tmp_path / "README.md").write_text("干净的内容", encoding="utf-8")
    (tmp_path / "brand.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00")
    internal = tmp_path / "_internal"
    internal.mkdir()
    (internal / "module.py").write_text("ghp_" + "a" * 24, encoding="utf-8")
    picked = audit.package_files(tmp_path)
    assert [path.name for path in picked] == ["README.md"]


def test_cli_reports_zero_and_nonzero(tmp_path, capsys):
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "a.md").write_text("没有秘密", encoding="utf-8")
    assert audit.main(["--path", str(clean)]) == 0
    assert "通过" in capsys.readouterr().out

    leaky = tmp_path / "leaky"
    leaky.mkdir()
    (leaky / "b.md").write_text("token ghp_" + "b" * 24, encoding="utf-8")
    assert audit.main(["--path", str(leaky)]) == 1
    out = capsys.readouterr().out
    assert "token.github" in out
    assert "b" * 24 not in out


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
