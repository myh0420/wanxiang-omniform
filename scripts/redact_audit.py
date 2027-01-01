"""提交前与打包前的脱敏自查：把不该公开的东西挡在仓库和安装包之外。

为什么要有一道自动闸门：用户反复强调「注意脱敏再提交推送，打包也一样」。
靠人眼在几十个改动文件里找「有没有把 token、家目录、真实文档名带进去」必然漏，
而且漏一次就留在 git 历史里，之后只能改写历史才能收回。

查三类东西（**只报错、不打印原值**，报错信息里命中的中间段一律打码）：

1. 凭据：GitHub token、云厂商 access key、私钥块、``api_key = "..."`` 这类赋值。
2. 个人环境：``C:\\Users\\<某人>``、``/home/<某人>``、邮箱、中国大陆手机号。
3. 二进制与压缩包不扫（扫不出结论），超大文本文件跳过并计数。

用法：
    python scripts/redact_audit.py                  # 扫 git 已跟踪的文件（提交前）
    python scripts/redact_audit.py --path dist/OmniForm   # 扫打包产物里的文本文件
    python scripts/redact_audit.py --tracked --json # 机器可读，给 CI / 测试用

退出码：0 干净；1 有命中（列出 文件:行 与类别）；2 参数错误。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 文本文件才扫；二进制（exe/dll/png/woff2…）扫不出结论，硬扫只会造噪音。
TEXT_SUFFIXES = {
    "", ".md", ".txt", ".rst", ".py", ".pyi", ".toml", ".cfg", ".ini", ".json",
    ".jsonl", ".yml", ".yaml", ".html", ".htm", ".css", ".js", ".mjs", ".ts",
    ".svg", ".spec", ".sh", ".bat", ".ps1", ".cmd", ".iss", ".desktop", ".csv",
    ".xml", ".plist", ".env", ".example", ".gitignore", ".editorconfig",
}
MAX_TEXT_BYTES = 4 << 20        # 4MB：再大就不是配置文件了
ALLOW_MARKER = "redact-allow"   # 该行确实要保留示例值时，行尾写上它

# 打包产物里跟运行时无关的大目录：Python 运行时/库里的字符串不是我们的内容。
PACKAGE_SKIP_DIRS = {"_internal", "Frameworks", "frameworks", "__pycache__"}

# 第三方引擎的原厂分发包文档（UnRAR 的 rar.txt、FFmpeg 的授权说明）里写着厂商邮箱。
# 那是原厂文本：改了就成篡改许可说明，删了分发不完整。所以只对这类目录放过「邮箱」
# 一类，凭据 / 本机用户目录 / 手机号照查——风险面本来也不在 rarlab 的邮箱上。
# 1.66.5 发版时 Linux 包正是被 rar.txt 第 1627、2616 行的两个厂商邮箱卡住的。
VENDOR_DOC_DIRS = {("tools", "unrar"), ("tools", "ffmpeg")}
VENDOR_DOC_SKIP_RULES = frozenset({"personal.email"})

@dataclass(frozen=True)
class Rule:
    """一条检查规则：类别、正则、以及给用户的说明。"""

    code: str
    pattern: re.Pattern[str]
    hint: str


RULES: tuple[Rule, ...] = (
    Rule("token.github",
         re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b"),
         "GitHub 访问令牌"),
    Rule("token.github_fine",
         re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
         "GitHub 细粒度令牌"),
    Rule("token.cloud",
         re.compile(r"\b(?:AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16})\b"),
         "AWS access key"),
    Rule("token.openai",
         re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
         "OpenAI 风格密钥"),
    Rule("token.slack",
         re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
         "Slack token"),
    Rule("token.google",
         re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
         "Google API key"),
    Rule("key.private_block",
         re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----"),
         "私钥块"),
    Rule("secret.assignment",
         re.compile(r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token"
                    r"|client[_-]?secret|password|passwd)\b\s*[:=]\s*"
                    r"[\"'][^\"'\s]{12,}[\"']"),
         "疑似明文口令/密钥赋值"),
    Rule("personal.home_win",
         re.compile(r"(?i)\b[A-Za-z]:[\\/]+Users[\\/]+"
                    r"(?!public\b|default\b|shared\b|all users\b)[A-Za-z0-9._-]{2,}"),
         "Windows 用户目录（含用户名）"),
    Rule("personal.home_posix",
         re.compile(r"(?<![\w/])/(?:home|Users)/"
                    r"(?!runner\b|user\b|public\b|shared\b|test(?:user)?\b"
                    r"|alice\b|bob\b|someone\b)[A-Za-z0-9._-]{2,}"),
         "/home 或 /Users 下的用户名"),
    Rule("personal.email",
         re.compile(r"\b[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com\b"
                    r"|example\.(?:com|org)\b|localhost\b|omniform\.local\b)"
                    r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
         "邮箱地址"),
    Rule("personal.mobile_cn",
         re.compile(r"(?<![\d.])(?:\+?86[- ]?)?1[3-9]\d{9}(?![\d.%])"),
         "中国大陆手机号"),
)


def mask(text: str) -> str:
    """命中内容打码：只留首尾各两个字符，中间换成固定长度星号。

    报错里绝不能把完整 token 打出来——那等于在 CI 日志里又泄一次。
    """
    text = text.strip()
    if len(text) <= 6:
        return "*" * len(text)
    return f"{text[:2]}{'*' * 6}{text[-2:]}"


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    code: str
    hint: str
    sample: str

    def as_text(self) -> str:
        return (f"{self.path}:{self.line}  [{self.code}] {self.hint}："
                f"{self.sample}")

    def as_dict(self) -> dict:
        return {"path": self.path, "line": self.line, "code": self.code,
                "hint": self.hint, "sample": self.sample}


def is_text_file(path: Path) -> bool:
    suffix = path.suffix.lower()
    if path.name in {".gitignore", ".gitattributes", ".editorconfig"}:
        return True
    return suffix in TEXT_SUFFIXES


def _is_placeholder_mobile(text: str) -> bool:
    """138-0000-0000 这类明显是占位的号不该报——文档示例里必须能写一个电话号码。"""
    digits = re.sub(r"\D", "", text)
    if digits.startswith("86") and len(digits) > 11:
        digits = digits[2:]
    if len(digits) != 11 or not digits.startswith("1"):
        return digits.endswith("13800138000") or set(digits) == {"0"}
    return set(digits[3:]) <= {"0"} or digits == "13800138000"


def _is_vendor_doc(parts: tuple[str, ...]) -> bool:
    """路径是否落在第三方引擎文档目录。

    按「相邻两段」匹配而不是前缀：打包产物可能是 `dist/OmniForm/tools/unrar/rar.txt`，
    也可能是 `OmniForm.app/Contents/Resources/tools/unrar/rar.txt`，前缀各不相同。
    """
    dirs = tuple(part.lower() for part in parts[:-1])
    return any(dirs[i:i + 2] in VENDOR_DOC_DIRS for i in range(len(dirs) - 1))


def audit_text(rel: str, text: str,
               skip_rules: frozenset[str] = frozenset()) -> list[Finding]:
    """逐行跑规则；命中行里带允许标记的整行放过，明显占位的示例值也放过。

    skip_rules 里的类别不查，只给第三方引擎原厂文档用（见 VENDOR_DOC_SKIP_RULES）。
    """
    found: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for rule in RULES:
            if rule.code in skip_rules:
                continue
            match = rule.pattern.search(line)
            if match is None:
                continue
            if rule.code == "personal.mobile_cn" and _is_placeholder_mobile(
                    match.group(0)):
                continue
            found.append(Finding(rel, number, rule.code, rule.hint,
                                 mask(match.group(0))))
    return found


def audit_paths(paths: list[Path],
                exempted: list[str] | None = None) -> list[Finding]:
    """扫给定路径（文件逐个、目录递归）；二进制与超大文件跳过。

    第三方引擎原厂文档只查凭据 / 本机路径 / 手机号，被放过的文件名收进 `exempted`
    （调用方打印出来，别做成静默放行）。
    """
    found: list[Finding] = []
    for target in paths:
        files = [target] if target.is_file() else sorted(target.rglob("*"))
        for path in files:
            if not path.is_file() or not is_text_file(path):
                continue
            try:
                if path.stat().st_size > MAX_TEXT_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "\x00" in text[:2048]:
                continue
            try:
                rel = str(path.resolve().relative_to(ROOT))
            except ValueError:
                rel = str(path)
            rel = rel.replace("\\", "/")
            skip = frozenset()
            if _is_vendor_doc(path.parts):
                skip = VENDOR_DOC_SKIP_RULES
                if exempted is not None:
                    exempted.append(rel)
            found.extend(audit_text(rel, text, skip_rules=skip))
    return found


def tracked_files() -> list[Path]:
    """git 已跟踪的文件（=真正会推上去的东西）。"""
    proc = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT,
                          capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise SystemExit("取 git 文件列表失败：先确认这里是 git 仓库")
    return [ROOT / name for name in proc.stdout.split("\0") if name]


def package_files(root: Path) -> list[Path]:
    """打包产物里该扫的文本：跳过 Python 运行时与框架目录。"""
    if not root.exists():
        return []
    picked: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or not is_text_file(path):
            continue
        parts = set(path.relative_to(root).parts[:-1])
        if parts & PACKAGE_SKIP_DIRS:
            continue
        picked.append(path)
    return picked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="redact_audit",
        description="提交前/打包前的脱敏自查：凭据、用户名路径、邮箱、手机号")
    parser.add_argument("--tracked", action="store_true", default=False,
                        help="扫 git 已跟踪的文件（默认在没有 --path 时就是它）")
    parser.add_argument("--path", action="append", default=[],
                        metavar="PATH", help="扫这些路径（打包产物用），可重复")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    args = parser.parse_args(argv)

    if args.path:
        targets = [Path(item) for item in args.path]
        files: list[Path] = []
        for item in targets:
            files.extend([item] if item.is_file() else package_files(item))
        exempted: list[str] = []
        findings = audit_paths(files, exempted) if files else []
    else:
        exempted = []
        findings = audit_paths(tracked_files())

    if args.json:
        print(json.dumps({"count": len(findings),
                          "findings": [item.as_dict() for item in findings],
                          "vendor_docs": sorted(set(exempted))},
                         ensure_ascii=False, indent=2))
    elif findings:
        for item in findings:
            print(item.as_text())
        print(f"\n共 {len(findings)} 处需要处理：值已打码，照类别去对应文件里删掉或用 "
              f"`{ALLOW_MARKER}` 标注（只用于确实是示例值的行）。")
    else:
        print("脱敏自查通过：没有凭据、个人路径、邮箱或手机号。")
    if exempted and not args.json:
        print(f"第三方引擎文档 {len(set(exempted))} 个只查凭据/本机路径/手机号，"
              f"厂商邮箱按原厂文本放过：{', '.join(sorted(set(exempted))[:3])}")
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
