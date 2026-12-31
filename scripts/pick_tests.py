"""改了哪几个文件，就该知道该跑哪几套测试：不要每次都等四五十分钟的全量。

问题很具体：全量 pytest 把 40 多个脚本式套件（真实拉起 FFmpeg / LibreOffice /
7z / Edge）一起跑，四五十分钟起步。改一行 `job_history.py` 也照跑全量，等的
时间里什么都没在验证；反过来「这次我只跑了看起来相关的那两个」又不敢信。

这个脚本做两件事：
1. 抓改动文件（默认相对 `HEAD`，也就是还没提交的那些；也可 `--since HEAD~1`）。
2. 按「测试文件里到底提到了哪个模块」反查该跑哪些，并把判断依据一并打出来。

它**不假装比全量更权威**：改动落在扇出面很宽的文件（`bootstrap.py`、
`domain/model.py`、`paths.py` 这类），或者有改动文件一个测试都没提到（等于没有
覆盖，正是最该多跑的场景），就直接建议跑全量，而不是给一张看着省时间的短清单。

用法：
    python scripts/pick_tests.py                  # 列出该跑哪些 + 可粘贴的命令
    python scripts/pick_tests.py --since HEAD~3   # 这三条提交加起来算
    python scripts/pick_tests.py --explain        # 每条命中是因为提到哪个模块
    python scripts/pick_tests.py --run            # 直接按挑出来的跑
    python scripts/pick_tests.py --json           # 机器可读
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
SRC = ROOT / "src"

# 兜底：这两个永远跑。smoke 是导入与错误码字面量自检，几秒钟，任何改动都该过。
GUARD_TESTS = ("test_smoke.py",)

# 扇出面很宽的东西：它们一变，影响的是「所有引擎 / 所有入口」，任何短清单都不可信。
FANOUT = {
    "src/bootstrap.py": "装配入口，所有引擎与四个入口都从这里拿服务",
    "src/domain/model.py": "格式与任务模型，几乎所有转换路径都在用",
    "src/paths.py": "路径解析，产物落哪儿全看它",
    "src/application/service.py": "转换服务本体，所有入口共用",
    "src/infrastructure/config.py": "配置存储，界面与命令行共用一份",
    "src/interfaces/web_api.py": "网页与手机页共用的接口层",
}

# 词条改动单列：词条完整性有自己的检查器，比任何测试都直接。
LOCALE_TOOL = "scripts/locales_tool.py"


def _git(*args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=ROOT, capture_output=True,
                          text=True, encoding="utf-8")
    if proc.returncode != 0:
        raise SystemExit(f"git {' '.join(args)} 失败：{proc.stderr.strip()}")
    return proc.stdout


def changed_files(since: str) -> list[str]:
    """相对某个提交的改动 + 未跟踪的新文件，都按仓库相对路径给。"""
    names = _git("diff", "--name-only", "--diff-filter=ACMR", since).splitlines()
    names += _git("ls-files", "--others", "--exclude-standard").splitlines()
    picked: list[str] = []
    for name in (item.strip() for item in names):
        if name and name not in picked:
            picked.append(name)
    return picked


def module_tokens(path: str) -> list[str]:
    """`src/infrastructure/job_history.py` → 能拿来在测试里搜的模块名。

    包内模块给全点路径（`infrastructure.job_history`）和不带包的点路径
    （`job_history`）；`src` 根下的模块（`paths`、`bootstrap`、`version`）
    只有一个名字。`__init__.py` 归到包本身。
    """
    if not path.startswith("src/") or not path.endswith(".py"):
        return []
    parts = path[len("src/"):].removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
        if not parts:
            return []
        tokens = [".".join(parts), parts[-1]]
    else:
        tokens = [".".join(parts)]
        if len(parts) > 1:
            tokens.append(parts[-1])
    return [token for token in dict.fromkeys(tokens) if token]


def build_index(tests: list[Path] | None = None) -> dict[str, str]:
    """测试文件名 → 全文。匹配靠「测试里到底写了什么」，不靠命名约定。"""
    index: dict[str, str] = {}
    for path in (tests if tests is not None else sorted(TESTS.glob("test_*.py"))):
        try:
            index[path.name] = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return index


def _mentions(text: str, token: str) -> bool:
    """按词边界找，`paths` 不该命中 `filepaths`、`job_history` 不该命中长名字。

    前面允许是点（`infrastructure.job_history` 里当然也算提到 `job_history`），
    但不允许是别的字母数字。
    """
    return re.search(rf"(?<![\w]){re.escape(token)}(?![\w])", text) is not None


def pick(changed: list[str], index: dict[str, str]) -> dict:
    """返回选中项、依据、以及「是不是干脆跑全量更靠谱」。"""
    if not changed:
        return {"picked": [], "suites": [], "hits": [], "fanout": [],
                "uncovered": [], "locale_changed": False, "code_changed": False,
                "full_hint": "", "changed": []}
    hits: list[dict] = []
    reasons: dict[str, list[str]] = {}
    fanout: list[tuple[str, str]] = []
    uncovered: list[str] = []
    locale_changed = False
    code_changed = False

    for path in changed:
        if path.startswith("locales/"):
            locale_changed = True
            continue
        if path.startswith("tests/") and path.endswith(".py"):
            name = Path(path).name
            if name in index:
                hits.append({"test": name, "reason": "改动就是这个测试文件本身"})
            continue
        if not path.startswith("src/"):
            continue
        code_changed = True
        if path in FANOUT:
            fanout.append((path, FANOUT[path]))
            continue
        tokens = module_tokens(path)
        matched = False
        for name, text in index.items():
            for token in tokens:
                if _mentions(text, token):
                    matched = True
                    hits.append({"test": name, "reason": f"提到 {token}"})
                    reasons.setdefault(path, []).append(token)
                    break
        if not matched:
            uncovered.append(path)

    picked: list[str] = list(GUARD_TESTS)
    for item in hits:
        if item["test"] not in picked:
            picked.append(item["test"])
    picked = [name for name in picked if name in index]

    # 脚本式套件（由 test_suites.py 统一拉起）也按同样口径认一遍：它们才是真跑
    # 引擎的那批，漏掉就等于把「真机验证」省了。
    suite_nodes: list[str] = []
    suites_text = index.get("test_suites.py", "")
    for path in changed:
        for token in module_tokens(path):
            for name in re.findall(r'"([\w.]+\.py)"', suites_text):
                body = index.get(name, "")
                if body and _mentions(body, token) and f"test_suite[{name.removesuffix('.py')}]" not in suite_nodes:
                    suite_nodes.append(f"test_suite[{name.removesuffix('.py')}]")

    full_hint = ""
    if fanout:
        detail = "；".join(f"`{p}`：{why}" for p, why in fanout)
        full_hint = f"改动了扇出面很宽的文件（{detail}），短清单不可信，跑全量"
    elif uncovered:
        full_hint = ("这些改动文件没有任何测试提到（等于没覆盖，正是最该多跑的场景，"
                     "跑全量别再挑）：" + "、".join(f"`{p}`" for p in uncovered))
    elif len(picked) > 15:
        full_hint = f"命中 {len(picked)} 个测试，已经不比全量省多少，直接跑全量"

    return {
        "picked": picked,
        "suites": suite_nodes,
        "hits": hits,
        "fanout": [path for path, _ in fanout],
        "uncovered": uncovered,
        "locale_changed": locale_changed,
        "code_changed": code_changed,
        "full_hint": full_hint,
        "changed": changed,
    }


def command_for(result: dict) -> list[str]:
    nodes = [f"tests/{name}" for name in result["picked"]]
    nodes += [f"tests/test_suites.py::{node}" for node in result["suites"]]
    return [sys.executable, "-m", "pytest", *nodes, "-o", "addopts=-q"] if nodes else []


def render(result: dict, explain: bool) -> str:
    lines: list[str] = []
    changed = result["changed"]
    lines.append(f"改动 {len(changed)} 个文件：" +
                 ("、".join(f"`{name}`" for name in changed) if changed else "（没有）"))
    if not changed:
        lines.append("没有改动，也就没有要跑的。")
        return "\n".join(lines)
    if result["picked"]:
        lines.append("")
        lines.append("该跑这些：")
        for name in result["picked"]:
            if explain:
                why = [item["reason"] for item in result["hits"] if item["test"] == name]
                lines.append(f"  - {name}   ← {'；'.join(why) or '兜底自检'}")
            else:
                lines.append(f"  - {name}")
    if result["suites"]:
        lines.append("")
        lines.append("脚本式套件（真跑引擎）：")
        for node in result["suites"]:
            lines.append(f"  - {node}")
    if result["locale_changed"]:
        lines.append("")
        lines.append(f"词条有改动，先跑 `python {LOCALE_TOOL} check`（三语键值对齐，比测试直接）")
    if not result["code_changed"] and not result["suites"]:
        lines.append("")
        lines.append("这次只动了文档/配置，代码没变；跑 smoke 足够，其余可以省。")
    cmd = command_for(result)
    if cmd:
        lines.append("")
        lines.append("直接跑：")
        lines.append("  python " + " ".join(cmd[1:]))
    if result["full_hint"]:
        lines.append("")
        lines.append(f"建议全量：{result['full_hint']}")
        lines.append("  python -m pytest tests -q")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pick_tests",
        description="按改动文件挑该跑的测试（扇出面宽就建议全量）")
    parser.add_argument("--since", default="HEAD", metavar="REF",
                        help="相对哪个提交算改动（默认 HEAD=还没提交的；"
                             "想看最近几条提交用 HEAD~3）")
    parser.add_argument("--path", action="append", default=[], metavar="FILE",
                        help="直接给改动文件（不走 git），可重复")
    parser.add_argument("--explain", action="store_true", help="打印每条命中的依据")
    parser.add_argument("--json", action="store_true", help="机器可读")
    parser.add_argument("--run", action="store_true", help="按挑出来的直接跑")
    args = parser.parse_args(argv)

    changed = args.path or changed_files(args.since)
    index = build_index()
    result = pick(changed, index)

    if args.json:
        payload = dict(result, command=command_for(result))
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(render(result, args.explain))
    if not args.run:
        return 0
    if result["full_hint"]:
        print("\n（按建议跑全量）")
    cmd = [sys.executable, "-m", "pytest", "tests", "-q"] if result["full_hint"] \
        else command_for(result)
    if not cmd:
        return 0
    print("\n> " + " ".join(cmd[1:]))
    return subprocess.run(cmd, cwd=ROOT, env=dict(os.environ)).returncode


if __name__ == "__main__":
    raise SystemExit(main())
