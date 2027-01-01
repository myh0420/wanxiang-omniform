"""守卫：函数式测试文件必须进 pyproject 的 python_files 白名单。

这个项目的 pytest 用白名单收集（`python_files`），因为大量老测试是「自己跑完
sys.exit」的脚本式用例，由 test_suites.py 用子进程调度。白名单省事，但代价是
新写的纯函数式测试文件只要忘了登记，就会永远只在自己单跑时执行，全量回归根本
不收集它——CI 一片绿，实际没跑。

本文件把这条规则钉住：tests/ 下每一个没有 `sys.exit` 顶层脚本入口的 test_*.py，
都必须出现在 python_files 里。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _listed_files() -> set[str]:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    # 清单以行首 "]" 收尾；不能按第一个 "]" 切，注释里有 "[3/12]" 这种方括号
    match = re.search(r"python_files = \[(.*?)\n\]", text, re.S)
    assert match, "pyproject 里找不到 python_files 清单"
    return set(re.findall(r'"([^"]+\.py)"', match.group(1)))


def _suite_files() -> set[str]:
    text = (ROOT / "tests" / "test_suites.py").read_text(encoding="utf-8")
    match = re.search(r"SUITES = \[(.*?)\n\]", text, re.S)
    assert match, "test_suites.py 里找不到 SUITES 清单"
    return set(re.findall(r'"([^"]+\.py)"', match.group(1)))


def test_every_function_style_test_file_is_listed_for_collection():
    listed = _listed_files()
    assert "test_engine_lazy.py" in listed, "白名单没读出来，先看 pyproject 的写法"
    suites = _suite_files()
    missing = []
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        src = path.read_text(encoding="utf-8")
        if not re.search(r"^def test_", src, re.M):
            continue  # 模块级脚本（自建 check() 顶层跑），pytest 本来就收不到
        if path.name not in listed and path.name not in suites:
            missing.append(path.name)
    assert not missing, (
        "这些函数式测试既没进 python_files 也没进 test_suites.SUITES，"
        f"全量回归与套件都不会跑它们：{missing}"
    )
