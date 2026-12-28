"""输出目录规则与同名冲突（1.64.0）。

四档目录规则（平铺/按日期/按源文件夹/按类型）+ 两档同名策略（改名/覆盖）。
这里钉的是「规则只在没显式指定输出目录时生效」和「覆盖删不掉时退回改名」
这两条容易写反的行为。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from infrastructure.storage import OutputStorage  # noqa: E402

checks = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global checks
    checks += 1
    if not ok:
        raise AssertionError(f"{label}：{detail}")
    print(f"  ✓ {label}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="omniform-rules-"))
    try:
        out = tmp / "out"
        src_dir = tmp / "源文件夹"
        src_dir.mkdir()
        source = src_dir / "季度报告.pdf"
        source.write_bytes(b"pdf")

        # 1. 默认：平铺
        store = OutputStorage(out)
        plan = store.plan_output(source, "docx", category="document")
        check("默认平铺在输出目录", plan.parent == out, plan)
        check("默认按源文件名命名", plan.name == "季度报告.docx", plan.name)
        store.release_reservation(plan)

        # 2. 按日期分目录
        store.set_rules(subdirs="date")
        plan = store.plan_output(source, "docx", category="document")
        check("按日期分目录", plan.parent.name == time.strftime("%Y-%m-%d"), plan)
        store.release_reservation(plan)

        # 3. 按源文件夹名分目录
        store.set_rules(subdirs="source")
        plan = store.plan_output(source, "docx", category="document")
        check("按源文件夹名分目录", plan.parent.name == "源文件夹", plan)
        store.release_reservation(plan)

        # 4. 按类型分目录：域优先，没有域就按扩展名推断
        store.set_rules(subdirs="type")
        plan = store.plan_output(source, "docx", category="document")
        check("按类型分目录（域）", plan.parent.name == "documents", plan)
        store.release_reservation(plan)
        img = tmp / "a.png"
        img.write_bytes(b"png")
        plan = store.plan_output(img, "png", category="")
        check("按类型分目录（扩展名兜底）", plan.parent.name == "images", plan)
        store.release_reservation(plan)

        # 5. 显式给了 out_dir 就不套规则（插件自己知道该放哪）
        explicit = tmp / "explicit"
        plan = store.plan_output(source, "docx", out_dir=explicit, category="document")
        check("显式输出目录不套规则", plan.parent == explicit, plan)
        store.release_reservation(plan)

        # 6. 改名策略：同名不覆盖，拿 -1
        store.set_rules(subdirs="none", conflict="rename")
        first = store.plan_output(source, "docx", category="document")
        store.release_reservation(first)
        first.write_bytes(b"old")            # 模拟上一次转换留下的同名文件
        second = store.plan_output(source, "docx", category="document")
        check("同名改名为 -1", second.name == "季度报告-1.docx", second.name)
        check("改名策略不动旧文件", first.read_bytes() == b"old")
        store.release_reservation(second)

        # 7. 覆盖策略：同名文件被删掉，名字保持不变
        store.set_rules(conflict="overwrite")
        third = store.plan_output(source, "docx", category="document")
        check("覆盖策略保留原名", third.name == "季度报告.docx", third.name)
        check("覆盖策略删掉旧文件", not first.exists(), first)
        store.release_reservation(third)

        # 8. 目录产物永远改名：覆盖一个文件夹等于毁掉里面的东西
        dir_first = store.plan_output_dir(source)
        store.release_reservation(dir_first)
        dir_first.mkdir()
        (dir_first / "inner.txt").write_text("keep", encoding="utf-8")
        dir_second = store.plan_output_dir(source)
        check("目录产物仍是改名", dir_second.name == "季度报告-1",
              dir_second.name)
        check("已有目录内容没被动", (dir_first / "inner.txt").exists(), dir_first)
        store.release_reservation(dir_second)

        # 9. 非法规则值被忽略（保持当前值），不抛异常
        store.set_rules(subdirs="none", conflict="overwrite")
        store.set_rules(subdirs="whatever", conflict="whatever")
        check("非法目录规则被忽略", store.subdirs == "none", store.subdirs)
        check("非法冲突策略被忽略", store.conflict == "overwrite", store.conflict)

        # 10. 构造参数非法同样退回默认
        store2 = OutputStorage(tmp / "out2", subdirs="bad", conflict="bad")
        check("构造非法值退回默认",
              (store2.subdirs, store2.conflict) == ("none", "rename"),
              (store2.subdirs, store2.conflict))

        print(f"\ntest_output_rules：{checks} 项通过")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
