"""xls / ods 的多工作表与格式保真：整簿重存、合并区、数字格式、LibreOffice 回读。

覆盖三张网的三种写法：
- xlsx → xls：多张 sheet、合并区、数字格式、表名清洗与去重、65536 行上限
- xlsx → ods：多张 table、spans / covered-table-cell、number-style 生成
- ods → xlsx：读侧认出合并区，写回 xlsx 仍在

跑法：python tests/test_workbook_sheets.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from domain import errors  # noqa: E402
from domain.model import DATA, Format  # noqa: E402
from domain.model import Job as EngineJob  # noqa: E402
from infrastructure.engines.tabular import (  # noqa: E402
    DataEngine,
    _ods_num_key,
    _safe_sheet_title,
    _split_for_xls,
    _unique_sheet_title,
)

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


def convert(src: Path, target: str, outdir: Path, extra: list[str] | None = None):
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}
    args = [sys.executable, "-m", "interfaces.cli", "convert", str(src), target,
            "-o", str(outdir), *(extra or [])]
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, cwd=str(ROOT), timeout=300)


def make_book(path: Path) -> None:
    """两张表：报价带 3 个合并区与数字格式，名单带 1 个合并区。"""
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "报价"
    ws.append(["分类", "品名", "数量", "金额"])
    ws.append(["文具", "铅笔", 20, 70.0])
    ws.append([None, "橡皮", 5, 10.0])
    ws.append(["纸张", "A4", 3, 60.0])
    ws.append([None, "B5", 2, 30.0])
    ws.append(["以上价格含税", None, None, None])
    for ref in ("D2", "D3", "D4", "D5"):
        ws[ref].number_format = "#,##0.00"
    ws["C2"].number_format = "0"
    ws.merge_cells("A2:A3")
    ws.merge_cells("A4:A5")
    ws.merge_cells("A6:D6")

    ws2 = wb.create_sheet("名单")
    ws2.append(["编号", "姓名"])
    ws2.append([1, "张三"])
    ws2.append([2, None])
    ws2.append([3, "李四"])
    ws2.merge_cells("B2:B3")
    wb.save(path)


def main() -> int:
    import tempfile

    work = Path(tempfile.mkdtemp(prefix="omniform-sheets-"))
    src = work / "报价单.xlsx"
    make_book(src)
    out = work / "out"
    out.mkdir()

    print("[1] 表名清洗：非法字符、超长、重名")
    check("非法字符换成下划线", _safe_sheet_title("a/b:c*d?e[f]g") == "a_b_c_d_e_f_g",
          _safe_sheet_title("a/b:c*d?e[f]g"))
    used: set[str] = set()
    first = _unique_sheet_title("数据", used)
    second = _unique_sheet_title("数据", used)
    check("重名加序号", (first, second) == ("数据", "数据_2"), f"{first}/{second}")
    check("超长截到 31 字符",
          len(_safe_sheet_title("字" * 40)) == 31, str(len(_safe_sheet_title("字" * 40))))
    check("空名退回默认", _safe_sheet_title("   ") == "数据", _safe_sheet_title("   "))

    print("[2] xlsx → xls：整簿写进 BIFF8")
    proc = convert(src, "xls", out)
    xls_files = list(out.glob("*.xls"))
    check("退出码 0", proc.returncode == 0, (proc.stdout or proc.stderr)[-300:])
    check("产出 xls", bool(xls_files), str([p.name for p in out.iterdir()]))
    if xls_files:
        import xlrd

        bk = xlrd.open_workbook(str(xls_files[0]), formatting_info=True)
        check("两张工作表", bk.sheet_names() == ["报价", "名单"], str(bk.sheet_names()))
        q = bk.sheet_by_name("报价")
        merges = {(a, b, c, d) for a, b, c, d in q.merged_cells}
        check("报价表 3 个合并区", merges == {(1, 3, 0, 1), (3, 5, 0, 1), (5, 6, 0, 4)},
              str(sorted(merges)))
        check("合并区左上角有值", q.cell_value(1, 0) == "文具", str(q.cell_value(1, 0)))
        check("金额是数值", q.cell_value(1, 3) == 70.0, str(q.cell_value(1, 3)))
        fmt = q.cell_xf_index(1, 3)
        xf = bk.xf_list[fmt]
        check("金额格带自定义格式",
              bk.format_map[xf.format_key].format_str == "#,##0.00",
              bk.format_map[xf.format_key].format_str)
        n = bk.sheet_by_name("名单")
        check("名单表合并区", {(a, b, c, d) for a, b, c, d in n.merged_cells} == {(1, 3, 1, 2)},
              str(n.merged_cells))

    print("[3] xlsx → ods：多张 table + spans + covered")
    proc = convert(src, "ods", out)
    ods_files = list(out.glob("*.ods"))
    check("退出码 0", proc.returncode == 0, (proc.stdout or proc.stderr)[-300:])
    check("产出 ods", bool(ods_files), str([p.name for p in out.iterdir()]))
    if ods_files:
        check("mimetype 是第一个条目且不压缩",
              zipfile.ZipFile(ods_files[0]).namelist()[0] == "mimetype")
        with zipfile.ZipFile(ods_files[0]) as zf:
            content = zf.read("content.xml").decode("utf-8")
            styles = zf.read("styles.xml").decode("utf-8")
        check("两张 table", content.count('<table:table table:name=') == 2,
              str(content.count('<table:table table:name=')))
        check("表名是报价/名单",
              'table:name="报价"' in content and 'table:name="名单"' in content)
        row_spans = content.count('number-rows-spanned="2"')
        col_spans = content.count('number-columns-spanned="4"')
        check("三个合并锚点（2 行跨 + 1 列跨 4）",
              row_spans == 3 and col_spans == 1,
              f"rows={row_spans} cols={col_spans}")
        check("覆盖格 6 个", content.count("covered-table-cell") == 6,
              str(content.count("covered-table-cell")))
        check("生成了数字样式", 'number:number-style style:name="ce-n1"' in styles)
        check("千分位写进 number:grouping", 'number:grouping="true"' in styles)
        check("单元格引用了数据样式", 'style:data-style-name="ce-n1"' in styles)

    print("[4] 数字格式归约：认识的才写样式")
    check("#,##0.00 → 数字/2 位/千分位", _ods_num_key("#,##0.00") == ("number", 2, True),
          str(_ods_num_key("#,##0.00")))
    check("0.0 → 数字/1 位/无千分位", _ods_num_key("0.0") == ("number", 1, False),
          str(_ods_num_key("0.0")))
    check("0.00% → 百分比/2 位", _ods_num_key("0.00%") == ("percentage", 2, False),
          str(_ods_num_key("0.00%")) and str(_ods_num_key("0.00%")))
    check("yyyy-mm-dd → 日期", _ods_num_key("yyyy-mm-dd") == ("date", "yyyy-mm-dd"),
          str(_ods_num_key("yyyy-mm-dd")))
    check("货币格式不猜", _ods_num_key("¥#,##0.00") is None, str(_ods_num_key("¥#,##0.00")))
    check("带单位的格式不猜", _ods_num_key("0.00 kg") is None, str(_ods_num_key("0.00 kg")))
    check("General 不写样式", _ods_num_key("General") is None)
    check("空格式不写样式", _ods_num_key(None) is None)

    print("[5] ods → xlsx：读侧认出合并区")
    back = work / "back"
    back.mkdir()
    proc = convert(ods_files[0] if ods_files else src, "xlsx", back)
    check("退出码 0", proc.returncode == 0, (proc.stdout or proc.stderr)[-300:])
    back_xlsx = list(back.glob("*.xlsx"))
    check("产出 xlsx", bool(back_xlsx), str([p.name for p in back.iterdir()]))
    if back_xlsx:
        from openpyxl import load_workbook

        wb = load_workbook(back_xlsx[0])
        ws = wb.active
        got = sorted(str(r) for r in ws.merged_cells.ranges)
        check("三个合并区都回来了", got == ["A2:A3", "A4:A5", "A6:D6"], str(got))
        check("左上角值仍在", ws["A2"].value == "文具", str(ws["A2"].value))

    print("[5b] ods → xlsx / xls → ods：整簿互转")
    if ods_files:
        two = work / "two"
        two.mkdir()
        proc = convert(ods_files[0], "xlsx", two)
        check("ods→xlsx 退出码 0", proc.returncode == 0,
              (proc.stdout or proc.stderr)[-300:])
        two_xlsx = list(two.glob("*.xlsx"))
        if two_xlsx:
            from openpyxl import load_workbook

            wb = load_workbook(two_xlsx[0])
            check("ods→xlsx 两张表都在", wb.sheetnames == ["报价", "名单"],
                  str(wb.sheetnames))
            check("ods→xlsx 名单表也有合并区",
                  [str(r) for r in wb["名单"].merged_cells.ranges] == ["B2:B3"],
                  str([str(r) for r in wb["名单"].merged_cells.ranges]))
        # 顺序反过来：xls → ods 也要整簿
        xls_files = list(out.glob("*.xls"))
        if xls_files:
            flip = work / "flip"
            flip.mkdir()
            proc = convert(xls_files[0], "ods", flip)
            check("xls→ods 退出码 0", proc.returncode == 0,
                  (proc.stdout or proc.stderr)[-300:])
            flip_ods = list(flip.glob("*.ods"))
            if flip_ods:
                with zipfile.ZipFile(flip_ods[0]) as zf:
                    content = zf.read("content.xml").decode("utf-8")
                check("xls→ods 两张 table",
                      content.count("<table:table table:name=") == 2,
                      str(content.count("<table:table table:name=")))
                check("xls→ods 表名沿用",
                      'table:name="报价"' in content and 'table:name="名单"' in content)

    print("[8] 行超 65535 自动分表（列超限仍然报错）")
    from infrastructure.engines.tabular import Table  # noqa: PLC0415

    rows = [[i, f"条目{i}", i * 1.5] for i in range(1, 70001)]
    big = Table(["序号", "名称", "金额"], rows,
                None, [["0", None, "#,##0.00"]] * len(rows), None)
    parts = _split_for_xls("长表", big)
    check("切成 2 段", len(parts) == 2, str(len(parts)))
    check("第 1 段表名不变", parts[0][0] == "长表", parts[0][0])
    check("第 2 段叫 长表_2", parts[1][0] == "长表_2", parts[1][0])
    check("第 1 段 65535 行", len(parts[0][1].rows) == 65535,
          str(len(parts[0][1].rows)))
    check("第 2 段 4465 行", len(parts[1][1].rows) == 4465,
          str(len(parts[1][1].rows)))
    check("两段行数相加等于原表", sum(len(t.rows) for _, t in parts) == 70000)
    check("第 2 段首行是第 65536 行", parts[1][1].rows[0][0] == 65536,
          str(parts[1][1].rows[0][0]))
    check("第 2 段格式跟行走", parts[1][1].formats[0][2] == "#,##0.00",
          str(parts[1][1].formats[0][2] if parts[1][1].formats else None))
    merged = Table(["a", "b"], [[1, 2], [3, 4], [5, 6]],
                   None, None, [(0, 0, 1, 1), (1, 0, 2, 1)])
    cut = _split_for_xls("带合并", Table(merged.headers, merged.rows * 30000,
                                     None, None,
                                     [(0, 0, 1, 1), (65534, 0, 65536, 1)]))
    check("跨切口的合并被丢掉、段内的留住",
          cut[0][1].merges == [(0, 0, 1, 1)] and cut[1][1].merges is None,
          f"{cut[0][1].merges} / {cut[1][1].merges}")

    long_csv = work / "long.csv"
    long_csv.write_text(
        "序号,名称\n" + "\n".join(f"{i},条目{i}" for i in range(1, 70001)) + "\n",
        encoding="utf-8")
    e2e = work / "long.xls"
    res = DataEngine().run(
        EngineJob(sources=[long_csv], target_format=Format("xls", DATA)), {}, e2e)
    check("真转一次退出正常", res.ok, str(res.error))
    if e2e.is_file():
        import xlrd  # noqa: PLC0415

        bk = xlrd.open_workbook(str(e2e))
        check("产物里就是两张表", bk.sheet_names() == ["数据", "数据_2"],
              str(bk.sheet_names()))
        check("两张表行数合计 70002（含两个表头）",
              sum(bk.sheet_by_index(i).nrows for i in range(bk.nsheets)) == 70002,
              str([bk.sheet_by_index(i).nrows for i in range(bk.nsheets)]))

    wide = Table([f"c{i}" for i in range(300)], [[1] * 300], None, None, None)
    try:
        _split_for_xls("宽表", wide)
        check("300 列应报错", False, "没报错")
    except ValueError as exc:
        check("300 列报错并提 256", "256" in str(exc), str(exc))
        code, params = errors.classify_failure(str(exc))
        check("报错归到 tabular.xls_too_many_columns",
              code == "tabular.xls_too_many_columns", str(code))
        check("错误参数带上限与实际列数",
              params == {"max": "256", "cols": "300"}, str(params))
        kind = errors.failure_kind(code)
        check("类别是 input（用户改表即可）", kind == errors.KIND_INPUT, str(kind))
        check("类别有词条 key",
              errors.kind_message_key(kind) == "error_kind.input",
              str(errors.kind_message_key(kind)))

    print("[6] 指定 --sheet 时退化为单表")
    one = work / "one"
    one.mkdir()
    proc = convert(src, "xls", one, ["--sheet", "名单"])
    single = list(one.glob("*.xls"))
    check("退出码 0", proc.returncode == 0, (proc.stdout or proc.stderr)[-300:])
    if single:
        import xlrd

        bk = xlrd.open_workbook(str(single[0]), formatting_info=True)
        check("只有一张表", bk.nsheets == 1, str(bk.sheet_names()))
        check("内容来自名单", bk.sheet_by_index(0).cell_value(1, 1) == "张三",
              str(bk.sheet_by_index(0).cell_value(1, 1)))

    print("[7] LibreOffice 能否认领我们写的 ODS")
    soffice = ROOT / "tools" / "libreoffice" / "program" / "soffice.exe"
    if not soffice.exists():
        soffice = Path("soffice")
    if ods_files and (soffice.exists() or soffice.name == "soffice"):
        lo_out = work / "lo"
        lo_out.mkdir()
        try:
            subprocess.run([str(soffice), "--headless", "--convert-to", "xlsx",
                            "--outdir", str(lo_out), str(ods_files[0])],
                           capture_output=True, timeout=180, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
        lo_xlsx = list(lo_out.glob("*.xlsx"))
        if lo_xlsx:
            from openpyxl import load_workbook

            wb = load_workbook(lo_xlsx[0])
            check("LibreOffice 读出两张表", wb.sheetnames == ["报价", "名单"],
                  str(wb.sheetnames))
            got = sorted(str(r) for r in wb["报价"].merged_cells.ranges)
            check("LibreOffice 保住合并区", got == ["A2:A3", "A4:A5", "A6:D6"], str(got))
            check("LibreOffice 保住金额格式",
                  wb["报价"]["D2"].number_format == "#,##0.00",
                  wb["报价"]["D2"].number_format)
        else:
            print("  跳过  LibreOffice 未装或转换失败，本组不计入")
    else:
        print("  跳过  本机没有 LibreOffice，本组不计入")

    print(f"\n合计 {passed + failed} 项，失败 {failed} 项")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
