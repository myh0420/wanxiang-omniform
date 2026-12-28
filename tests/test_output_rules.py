"""输出目录规则与同名冲突（1.64.0，1.65.0 补跳过档）。

四档目录规则（平铺/按日期/按源文件夹/按类型）+ 三档同名策略（改名/覆盖/跳过）。
这里钉的是「规则只在没显式指定输出目录时生效」、「覆盖删不掉时退回改名」
和「跳过只预判不改名、且目录产物永不跳过」这几条容易写反的行为。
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

        # 11. 跳过档（1.65.0）：同名已存在就整件跳过，不改名不覆盖
        skip_out = tmp / "skip"
        skip_store = OutputStorage(skip_out, conflict="skip")
        check("跳过档可被 set_rules 接受", skip_store.conflict == "skip",
              skip_store.conflict)
        check("目标名空着时不预判跳过",
              skip_store.skip_target(source, "docx", category="document") is None)
        (skip_out / "季度报告.docx").write_bytes(b"old")
        hit = skip_store.skip_target(source, "docx", category="document")
        check("目标名已存在则命中跳过", hit == skip_out / "季度报告.docx", hit)
        check("跳过预判不改名（不是 -1）",
              skip_store.skip_target(source, "docx", category="document").name
              == "季度报告.docx")
        # 改名/覆盖两档不该触发跳过预判
        skip_store.set_rules(conflict="rename")
        check("改名档不预判跳过",
              skip_store.skip_target(source, "docx", category="document") is None)
        skip_store.set_rules(conflict="overwrite")
        check("覆盖档不预判跳过",
              skip_store.skip_target(source, "docx", category="document") is None)

        # 12. 跳过档下 plan_output 仍按改名走，绝不覆盖已有文件
        skip_store.set_rules(conflict="skip")
        still_old = (skip_out / "季度报告.docx").read_bytes()
        planned = skip_store.plan_output(source, "docx", category="document")
        check("跳过档 plan_output 不覆盖", planned.name == "季度报告-1.docx",
              planned.name)
        check("已有产物字节未变",
              (skip_out / "季度报告.docx").read_bytes() == still_old)
        skip_store.release_reservation(planned)

        # 13. 显式 name（压缩包命名）参与跳过判定
        (skip_out / "打包.zip").write_bytes(b"zip")
        named = skip_store.skip_target(source, "zip", name="打包", category="archive")
        check("显式输出名参与跳过判定", named == skip_out / "打包.zip", named)
        # 目录产物永远不跳过：跳一个文件夹等于丢掉里面整批内容
        check("目录源不预判跳过",
              skip_store.skip_target(src_dir, "zip", category="archive") is None)

        # 14. 按源文件夹分目录时，跳过判定跟着规则走
        nested = skip_out / "源文件夹"
        nested.mkdir(parents=True, exist_ok=True)
        (nested / "季度报告.docx").write_bytes(b"old")
        skip_store.set_rules(subdirs="source")
        dated = skip_store.skip_target(source, "docx", category="document")
        check("按源文件夹分目录时判到子目录",
              dated == nested / "季度报告.docx", dated)
        skip_store.set_rules(subdirs="none")

        print(f"\ntest_output_rules：{checks} 项通过")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
