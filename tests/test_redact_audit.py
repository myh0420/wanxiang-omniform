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


# 用来验证规则的示例值全部用拼接拼出来：这个文件本身也要过脱敏闸门（它就是那道
# 闸的测试，会被 `git ls-files` 一起扫到），一行里直接写完整形态会把闸门自己弄红，
# 之后每次提交都得分不清「是测试夹具还是真泄漏」。
_DEMO = {
    "key": "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
    "secret": 'api_key = "' + "abcdef0123456789xy" + '"',
    "home_win": "copy " + r"C:\Users" + r"\zhangsan\Desktop\a.pdf",
    "home_win_public": "copy " + r"C:\Users" + r"\Public\a.pdf",
    "home_win_default": "C:/" + "Users/Default/x",
    "home_posix": "root = " + "/home" + "/zhangsan/work",
    "home_posix_runner": "root = " + "/home" + "/runner/work",
    "home_posix_user": "root = " + "/home" + "/user/work",
    "email": "联系 zhangsan@" + "realcorp.cn",
    "email_noreply": "by myh0420@" + "users.noreply.github.com",
    "email_example": "zhangsan@" + "example.com",
    "mobile": "TEL:139" + "12345678",
    "mobile_intl": "TEL:+8613800000000",
    "mobile_dash": "电话 138" + "-0000-0000",
}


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
    assert "key.private_block" in _codes(_DEMO["key"])


def test_detects_plaintext_secret_assignment():
    assert "secret.assignment" in _codes(_DEMO["secret"])


def test_detects_windows_home_path_but_allows_public():
    assert "personal.home_win" in _codes(_DEMO["home_win"])
    assert "personal.home_win" not in _codes(_DEMO["home_win_public"])
    assert "personal.home_win" not in _codes(_DEMO["home_win_default"])


def test_detects_posix_home_but_allows_ci_user():
    assert "personal.home_posix" in _codes(_DEMO["home_posix"])
    assert "personal.home_posix" not in _codes(_DEMO["home_posix_runner"])
    assert "personal.home_posix" not in _codes(_DEMO["home_posix_user"])


def test_detects_email_but_allows_noreply_and_example():
    assert "personal.email" in _codes(_DEMO["email"])
    assert "personal.email" not in _codes(_DEMO["email_noreply"])
    assert "personal.email" not in _codes(_DEMO["email_example"])


def test_mobile_placeholder_is_not_a_leak():
    assert "personal.mobile_cn" in _codes(_DEMO["mobile"])
    assert "personal.mobile_cn" not in _codes(_DEMO["mobile_intl"])
    assert "personal.mobile_cn" not in _codes(_DEMO["mobile_dash"])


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


def test_vendor_doc_email_is_skipped_but_credentials_still_checked(tmp_path):
    """第三方引擎原厂文档里的厂商邮箱不算隐私，凭据照查。

    1.66.5 的 Linux 包就是被 `tools/unrar/rar.txt` 里两个 rarlab 邮箱卡住的：那份文档
    不能改（改了等于篡改许可说明）也不能删，只能对这一类文件放过邮箱。
    """
    unrar = tmp_path / "tools" / "unrar"
    unrar.mkdir(parents=True)
    doc = unrar / "rar.txt"
    # 邮箱在这里拼出来：写死字面量会让本文件的「仓库跟踪文件必须干净」那条自测失败。
    vendor_mail = "support" + "@" + "rarlab" + ".com"
    doc.write_text(f"技术支持：{vendor_mail}\n", encoding="utf-8")
    exempted: list[str] = []
    assert audit.audit_paths([tmp_path], exempted) == []
    assert [Path(item).name for item in exempted] == ["rar.txt"]

    doc.write_text(f"技术支持：{vendor_mail}\ntoken ghp_" + "c" * 24,
                   encoding="utf-8")
    codes = [item.code for item in audit.audit_paths([tmp_path])]
    assert "token.github" in codes          # 凭据照查
    assert "personal.email" not in codes    # 只有厂商邮箱被放过


def test_vendor_doc_matches_nested_package_layout():
    """产物布局不止一种：onedir 是 tools/unrar，macOS 包在 .app/Contents/Resources 下。"""
    assert audit._is_vendor_doc(("dist", "OmniForm", "tools", "unrar", "rar.txt"))
    assert audit._is_vendor_doc(("OmniForm.app", "Contents", "Resources",
                                 "tools", "ffmpeg", "ffmpeg"))
    assert not audit._is_vendor_doc(("tools", "notes", "a.txt"))
    assert not audit._is_vendor_doc(("src", "tools", "unrar"))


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
