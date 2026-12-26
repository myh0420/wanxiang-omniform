"""表格公式与数字格式：xlsx 读入记录公式/格式，xlsx→xlsx 保住公式，xlsx→xls 保住格式。

跑法：python tests/test_table_style.py
"""
from __future__ import annotations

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


def make_xlsx(path: Path) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "报价"
    ws.append(["品名", "单价", "数量", "小计", "折扣"])
    ws.append(["铅笔", 3.5, 20, "=B2*C2", 0.15])
    ws.append(["橡皮", 2.0, 5, "=B3*C3", 0.05])
    ws.append(["合计", None, None, "=SUM(D2:D3)", None])
    ws["B2"].number_format = "#,##0.00"
    ws["B3"].number_format = "#,##0.00"
    ws["D2"].number_format = "#,##0.00"
    ws["D3"].number_format = "#,##0.00"
    ws["D4"].number_format = "#,##0.00"
    ws["E2"].number_format = "0.0%"
    ws["E3"].number_format = "0.0%"
    wb.save(path)


class Job:
    def __init__(self, path: Path | None = None) -> None:
        self.progress = 0.0
        self.preset: dict[str, object] = {}
        self.primary_source = path or Path("x.csv")


def read_table(path: Path):
    """走引擎的读入口，preset 里明确给源格式，避免按后缀猜。"""
    ext = path.suffix.lstrip(".").lower()
    return DataEngine()._read(Job(path), ext, {"src_ext": ext})  # noqa: SLF001


def convert_cli(src: Path, target: str, outdir: Path) -> subprocess.CompletedProcess:
    import os

    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-m", "interfaces.cli", "convert", str(src), target,
         "-o", str(outdir)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env=env, cwd=str(ROOT), timeout=300,
    )


def main() -> int:
    from openpyxl import load_workbook

    with tempfile.TemporaryDirectory(prefix="omni-tbl-") as tmp:
        tmpdir = Path(tmp)
        src = tmpdir / "报价.xlsx"
        make_xlsx(src)

        print("[1] xlsx 读入：公式与数字格式进旁路字段")
        table = read_table(src)
        check("表头 5 列", table.headers == ["品名", "单价", "数量", "小计", "折扣"],
              repr(table.headers))
        check("3 行数据", len(table.rows) == 3, str(len(table.rows)))
        check("formulas 有记录", bool(table.formulas), "None")
        if table.formulas:
            check("D2 的公式原文", table.formulas[0][3] == "=B2*C2",
                  repr(table.formulas[0][3]))
            check("D4 的汇总公式", table.formulas[2][3] == "=SUM(D2:D3)",
                  repr(table.formulas[2][3]))
            check("非公式格是 None", table.formulas[0][0] is None,
                  repr(table.formulas[0][0]))
        check("formats 有记录", bool(table.formats), "None")
        if table.formats:
            check("B2 金额格式", table.formats[0][1] == "#,##0.00",
                  repr(table.formats[0][1]))
            check("E2 百分比格式", table.formats[0][4] == "0.0%",
                  repr(table.formats[0][4]))
            check("A2 常规格式记 None", table.formats[0][0] is None,
                  repr(table.formats[0][0]))
        # openpyxl 写出的文件没有缓存结算结果，读不回来就该是 None，不能伪造成 0
        check("无缓存结果时是 None 不是 0", table.rows[0][3] is None,
              repr(table.rows[0][3]))

        print("[2] xlsx → xlsx：公式与格式原样带回")
        outdir = tmpdir / "out"
        outdir.mkdir()
        proc = convert_cli(src, "xlsx", outdir)
        produced = sorted(outdir.glob("*.xlsx"))
        check("CLI 成功", proc.returncode == 0, (proc.stdout + proc.stderr)[-300:])
        check("产出一个 xlsx", len(produced) == 1, str(produced))
        if produced:
            wb = load_workbook(str(produced[0]), data_only=False)
            ws = wb["数据"] if "数据" in wb.sheetnames else wb.active
            check("公式 D2 保留", ws["D2"].value == "=B2*C2", repr(ws["D2"].value))
            check("公式 D4 保留", ws["D4"].value == "=SUM(D2:D3)", repr(ws["D4"].value))
            check("B2 金额格式保留", ws["B2"].number_format == "#,##0.00",
                  ws["B2"].number_format)
            check("E2 百分比格式保留", ws["E2"].number_format == "0.0%",
                  ws["E2"].number_format)
            check("数值没被写成文本", isinstance(ws["B2"].value, float), repr(ws["B2"].value))
            check("表头加粗", bool(ws["A1"].font and ws["A1"].font.bold),
                  repr(ws["A1"].font))
            wb.close()
        check("源文件没被覆盖", src.exists() and load_workbook(str(src)).sheetnames == ["报价"])

        print("[3] xlsx → xls：数字格式跟着走，公式落成结果值")
        xlsdir = tmpdir / "xls"
        xlsdir.mkdir()
        proc = convert_cli(src, "xls", xlsdir)
        produced = sorted(xlsdir.glob("*.xls"))
        check("CLI 成功", proc.returncode == 0, (proc.stdout + proc.stderr)[-300:])
        check("产出一个 xls", len(produced) == 1, str(produced))
        if produced:
            import xlrd

            rb = xlrd.open_workbook(str(produced[0]), formatting_info=True)
            rs = rb.sheet_by_index(0)
            fmt_b2 = rb.format_map[rb.xf_list[rs.cell(1, 1).xf_index].format_key].format_str
            fmt_e2 = rb.format_map[rb.xf_list[rs.cell(1, 4).xf_index].format_key].format_str
            check("B2 金额格式进 xls", fmt_b2 == "#,##0.00", repr(fmt_b2))
            check("E2 百分比格式进 xls", fmt_e2 == "0.0%", repr(fmt_e2))
            check("B2 值仍是数字", rs.cell(1, 1).ctype in (2, 3), str(rs.cell(1, 1).ctype))

        print("[4] xlsx → csv：不把公式原文漏进纯数据格式")
        csvdir = tmpdir / "csv"
        csvdir.mkdir()
        proc = convert_cli(src, "csv", csvdir)
        produced = sorted(csvdir.glob("*.csv"))
        check("CLI 成功", proc.returncode == 0, (proc.stdout + proc.stderr)[-300:])
        if produced:
            text = produced[0].read_text(encoding="utf-8-sig")
            check("没有 =B2*C2 字面量", "=B2*C2" not in text, text[:200])
            check("没有 =SUM 字面量", "=SUM" not in text, text[:200])

        print("[5] 没有公式的表不挂空旁路字段")
        plain = tmpdir / "plain.xlsx"
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["a", "b"])
        ws.append([1, 2])
        wb.save(plain)
        table = read_table(plain)
        check("formulas 是 None", table.formulas is None, repr(table.formulas))
        check("formats 是 None", table.formats is None, repr(table.formats))

    print(f"\n合计 {passed + failed} 项，失败 {failed} 项")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
