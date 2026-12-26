"""XLSX 合并单元格与多工作表：读得出来、写回去还在、CSV 不假装有合并。

跑法：python tests/test_xlsx_merge.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from infrastructure.engines.tabular import DataEngine  # noqa: E402

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  通过  {name}")
    else:
        failed += 1
        print(f"  失败  {name}{('  ' + detail) if detail else ''}")


class Job:
    def __init__(self, path: Path | None = None) -> None:
        self.progress = 0.0
        self.preset: dict[str, object] = {}
        self.primary_source = path or Path("x.csv")


def read_table(path: Path, preset: dict | None = None):
    ext = path.suffix.lstrip(".").lower()
    merged = {"src_ext": ext, **(preset or {})}
    return DataEngine()._read(Job(path), ext, merged)  # noqa: SLF001


def convert(src: Path, target: str, outdir: Path, extra: list[str] | None = None):
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}
    args = [sys.executable, "-m", "interfaces.cli", "convert", str(src), target,
            "-o", str(outdir), *(extra or [])]
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, cwd=str(ROOT), timeout=300)


def make_book(path: Path) -> None:
    """两张表：报价（带合并与公式）、名单（另一套表头）。"""
    from openpyxl import Workbook

    wb = Workbook()
    quote = wb.active
    quote.title = "报价"
    quote.append(["分类", "品名", "数量", "金额"])
    quote.append(["文具", "铅笔", None, "=C2*3"])
    quote.append([None, "橡皮", 5, "=C3*2"])          # 分类列上下合并
    quote.append(["办公", "订书机", 2, "=C4*12"])
    quote.append([None, "订书钉", 10, "=C5*1"])        # 同上
    quote.merge_cells("A2:A3")
    quote.merge_cells("A4:A5")
    quote.merge_cells("A6:D6")                          # 表尾跨整行的合计说明
    quote["A6"] = "以上价格含税"
    quote["D2"].number_format = "#,##0.00"

    roster = wb.create_sheet("名单")
    roster.append(["姓名", "部门"])
    roster.append(["张三", "内容"])
    roster.append(["李四", "运营"])
    roster.merge_cells("B2:B3")

    wb.save(path)


def main() -> int:
    from openpyxl import load_workbook

    with tempfile.TemporaryDirectory(prefix="omni-merge-") as tmp:
        tmpdir = Path(tmp)
        src = tmpdir / "台账.xlsx"
        make_book(src)

        print("[1] 读入：合并区映射到数据行下标")
        table = read_table(src)
        check("默认读活动表（报价）", table.headers == ["分类", "品名", "数量", "金额"],
              str(table.headers))
        check("5 行数据（含表尾合计说明）", len(table.rows) == 5, str(len(table.rows)))
        merges = table.merges or []
        check("收到 3 块合并", len(merges) == 3, str(merges))
        check("A2:A3 → (0,0,1,0)", (0, 0, 1, 0) in merges, str(merges))
        check("表尾 A6:D6 → (4,0,4,3)", (4, 0, 4, 3) in merges, str(merges))
        check("合并区左上角是值、其余为空",
              table.rows[0][0] == "文具" and table.rows[1][0] is None,
              f"{table.rows[0][0]!r} {table.rows[1][0]!r}")
        check("公式仍在", table.formulas and table.formulas[0][3] == "=C2*3",
              str(table.formulas))

        print("[2] 指定工作表：只读那一张，合并跟着走")
        roster = read_table(src, {"sheet": "名单"})
        check("名单 2 行", len(roster.rows) == 2, str(len(roster.rows)))
        check("名单合并 (0,1,1,1) 在", (0, 1, 1, 1) in (roster.merges or []),
              str(roster.merges))

        print("[3] xlsx → xlsx：两张表都在，合并与公式都在")
        outdir = tmpdir / "out"
        outdir.mkdir()
        proc = convert(src, "xlsx", outdir)
        check("转换成功", proc.returncode == 0, (proc.stdout + proc.stderr)[-300:])
        produced = sorted(outdir.glob("*.xlsx"))
        check("产出一个 xlsx", len(produced) == 1, str(produced))
        if produced:
            wb = load_workbook(str(produced[0]))
            check("两张工作表都保留", wb.sheetnames == ["报价", "名单"] or
                  sorted(wb.sheetnames) == ["名单", "报价"], str(wb.sheetnames))
            q = wb["报价"] if "报价" in wb.sheetnames else wb.worksheets[0]
            ranges = {str(r) for r in q.merged_cells.ranges}
            check("A2:A3 合并保住", "A2:A3" in ranges, str(ranges))
            check("A4:A5 合并保住", "A4:A5" in ranges, str(ranges))
            check("A6:D6 合并保住", "A6:D6" in ranges, str(ranges))
            check("公式 =C2*3 保住", q["D2"].value == "=C2*3", repr(q["D2"].value))
            check("金额格式保住", q["D2"].number_format == "#,##0.00",
                  q["D2"].number_format)
            check("表尾文字在左上角", q["A6"].value == "以上价格含税", repr(q["A6"].value))
            r = wb["名单"] if "名单" in wb.sheetnames else wb.worksheets[1]
            check("名单表合并保住", "B2:B3" in {str(x) for x in r.merged_cells.ranges},
                  str({str(x) for x in r.merged_cells.ranges}))
            wb.close()

        print("[4] 指定工作表重存：只剩那一张")
        only = tmpdir / "only"
        only.mkdir()
        proc = convert(src, "xlsx", only, ["--sheet", "名单"])
        check("转换成功", proc.returncode == 0, (proc.stdout + proc.stderr)[-300:])
        produced = sorted(only.glob("*.xlsx"))
        if produced:
            wb = load_workbook(str(produced[0]))
            check("只有一张表", len(wb.sheetnames) == 1, str(wb.sheetnames))
            check("表头是名单的", wb.worksheets[0]["A1"].value == "姓名",
                  repr(wb.worksheets[0]["A1"].value))
            wb.close()

        print("[5] xlsx → xls：合并也写进 BIFF8")
        xlsdir = tmpdir / "xls"
        xlsdir.mkdir()
        proc = convert(src, "xls", xlsdir)
        check("转换成功", proc.returncode == 0, (proc.stdout + proc.stderr)[-300:])
        produced = sorted(xlsdir.glob("*.xls"))
        if produced:
            import xlrd

            rb = xlrd.open_workbook(str(produced[0]), formatting_info=True)
            rs = rb.sheet_by_index(0)
            # xlrd 的 merged_cells 是 (rlo, rhi, clo, chi)，0-based、右开区间
            got = {(rlo, rhi, clo, chi) for rlo, rhi, clo, chi in rs.merged_cells}
            check("有合并区", bool(got), str(got))
            check("A2:A3（0,2,0,1）在", (1, 3, 0, 1) in got, str(got))
            check("表头仍在原位", rs.cell(0, 0).value == "分类",
                  repr(rs.cell(0, 0).value))

        print("[6] xlsx → csv：合并区降级成「值在左上角」，不假装有合并")
        csvdir = tmpdir / "csv"
        csvdir.mkdir()
        proc = convert(src, "csv", csvdir)
        check("转换成功", proc.returncode == 0, (proc.stdout + proc.stderr)[-300:])
        produced = sorted(csvdir.glob("*.csv"))
        if produced:
            text = produced[0].read_text(encoding="utf-8-sig")
            lines = [ln for ln in text.splitlines() if ln.strip()]
            check("第一行是表头", lines[0].startswith("分类,品名"), lines[0][:60])
            check("合并区第二行第一列是空的", lines[2].startswith(",橡皮"),
                  lines[2][:60])

        print("[7] 单表工作簿：工作表名沿用原表名")
        plain = tmpdir / "plain.xlsx"
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = "唯一"
        ws.append(["a", "b"])
        ws.append([1, 2])
        wb.save(plain)
        pdir = tmpdir / "plainout"
        pdir.mkdir()
        proc = convert(plain, "xlsx", pdir)
        check("转换成功", proc.returncode == 0, (proc.stdout + proc.stderr)[-200:])
        produced = sorted(pdir.glob("*.xlsx"))
        if produced:
            wb = load_workbook(str(produced[0]))
            check("工作表名沿用原表名", wb.sheetnames == ["唯一"], str(wb.sheetnames))
            wb.close()

    print(f"\n合计 {passed + failed} 项，失败 {failed} 项")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

