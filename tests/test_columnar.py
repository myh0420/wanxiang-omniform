"""Parquet / ORC 读写验收（可选引擎 PyArrow）。"""
from __future__ import annotations

import importlib
import json
import shutil
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from application.events import Events  # noqa: E402
from bootstrap import build_service  # noqa: E402
from domain.model import DATA, Format  # noqa: E402
from infrastructure.engines.columnar import (  # noqa: E402
    available,
    read_orc,
    read_parquet,
    write_parquet,
)

TMP = ROOT / ".runtime" / "temp" / "columnartest"

PREFIX = "columnar-test-"

passed = 0
failed = 0
_errors: dict[str, str] = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name}  {detail}")


def run_convert(svc, src: Path, target: str):
    jid = svc.convert([src], Format(target, DATA), preset={})
    svc.wait_all()
    job = svc.status(jid)
    if job is None:
        return "?", None, "任务不存在"
    return job.status, job.output, _errors.get(jid, "")


def main() -> int:
    global passed, failed
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)
    for p in OUT.glob(f"{PREFIX}*"):
        if p.is_file():
            p.unlink()

    if not available():
        print("SKIP  PyArrow 未安装，跳过 Parquet / ORC 实体测试")
        return 0

    svc = build_service()
    _errors.clear()
    svc.subscribe(Events.DONE, lambda job_id, job, result: None)
    svc.subscribe(Events.FAILED,
                  lambda job_id, job, error: _errors.__setitem__(job_id, error))

    print("=== 1. 探测与目标 ===")
    typed = TMP / f"{PREFIX}typed.json"
    typed.write_text(json.dumps([
        {"城市": "天津", "人口": 1364, "面积": 11966.5, "直辖市": True,
         "成立": "1928-07-01"},
        {"城市": "北京", "人口": 2185, "面积": 16410.54, "直辖市": True,
         "成立": "1949-10-01"},
        {"城市": "未知", "人口": None, "面积": None, "直辖市": False,
         "成立": None},
    ], ensure_ascii=False), encoding="utf-8")

    status, pq_out, err = run_convert(svc, typed, "parquet")
    check("JSON → Parquet 成功", status == "done" and pq_out and pq_out.is_file(),
          err or status)
    check("Parquet 产物带 PAR1 魔数",
          bool(pq_out and pq_out.read_bytes()[:4] == b"PAR1"))
    f = svc.detector.detect(pq_out)
    check("Parquet 按魔数识别", f.ext == "parquet" and f.category == DATA, str(f))
    renamed = TMP / f"{PREFIX}改名的列式数据.bin"
    renamed.write_bytes(pq_out.read_bytes())
    check("Parquet 改扩展名仍按魔数识别",
          svc.detector.detect(renamed).ext == "parquet")
    targets = {t.ext for t in svc.targets_for(pq_out)}
    check("Parquet 源可转常规表格",
          {"xlsx", "xls", "ods", "csv", "tsv", "json", "jsonl", "avro", "md"} <= targets,
          str(targets))
    csv_src = TMP / f"{PREFIX}源.csv"
    csv_src.write_text("名称,数量\n甲,1\n乙,2\n", encoding="utf-8-sig")
    csv_targets = {t.ext for t in svc.targets_for(csv_src)}
    check("CSV 源目标含 parquet / orc",
          {"parquet", "orc"} <= csv_targets, str(csv_targets))

    print("=== 2. Parquet 类型与双向 ===")
    table = read_parquet(pq_out)
    check("列名正确", table.headers == ["城市", "人口", "面积", "直辖市", "成立"],
          str(table.headers))
    check("整数列保持 int", isinstance(table.rows[0][1], int), str(table.rows[0]))
    check("浮点列保持 float", isinstance(table.rows[0][2], float), str(table.rows[0]))
    check("布尔列保持 bool", table.rows[2][3] is False, str(table.rows[2]))
    check("空值保持 None", table.rows[2][1] is None and table.rows[2][4] is None,
          str(table.rows[2]))

    status, json_out, err = run_convert(svc, pq_out, "json")
    check("Parquet → JSON 成功", status == "done", err or status)
    if json_out and json_out.is_file():
        data = json.loads(json_out.read_text(encoding="utf-8"))
        check("Parquet → JSON 内容与类型正确",
              data[0]["人口"] == 1364 and data[0]["直辖市"] is True
              and data[1]["面积"] == 16410.54 and data[2]["人口"] is None,
              str(data)[:200])

    status, xlsx_out, err = run_convert(svc, pq_out, "xlsx")
    check("Parquet → XLSX 成功", status == "done", err or status)

    status, csv_out, err = run_convert(svc, csv_src, "parquet")
    check("CSV → Parquet 成功", status == "done", err or status)
    if csv_out and csv_out.is_file():
        back = read_parquet(csv_out)
        check("CSV → Parquet 中文与行数正确",
              back.headers == ["名称", "数量"] and back.rows[0][0] == "甲",
              f"{back.headers} {back.rows}")

    print("=== 3. ORC 读写 ===")
    status, orc_out, err = run_convert(svc, typed, "orc")
    check("JSON → ORC 成功", status == "done" and orc_out and orc_out.is_file(),
          err or status)
    check("ORC 产物以 ORC 开头",
          bool(orc_out and orc_out.read_bytes()[:3] == b"ORC"))
    check("ORC 按扩展名 + 魔数识别",
          svc.detector.detect(orc_out).ext == "orc")
    ot = read_orc(orc_out)
    check("ORC 列与类型正确",
          ot.headers == table.headers and ot.rows[0][1] == 1364
          and ot.rows[0][3] is True, str(ot))
    status, orc_csv, err = run_convert(svc, orc_out, "csv")
    check("ORC → CSV 成功", status == "done", err or status)

    print("=== 4. 复杂值、日期、Decimal ===")
    nested = TMP / f"{PREFIX}nested.json"
    nested.write_text(json.dumps([
        {"名称": "甲", "标签": ["重点", "复核"], "元数据": {"来源": "人工"}},
        {"名称": "乙", "标签": [], "元数据": None},
    ], ensure_ascii=False), encoding="utf-8")
    status, nested_out, err = run_convert(svc, nested, "parquet")
    check("嵌套 JSON → Parquet 成功", status == "done", err or status)
    if nested_out and nested_out.is_file():
        nt = read_parquet(nested_out)
        check("嵌套 list/map 转 JSON 文本",
              nt.rows[0][1] == '["重点", "复核"]'
              and json.loads(nt.rows[0][2]) == {"来源": "人工"},
              str(nt.rows[0]))

    special = TMP / f"{PREFIX}special.parquet"
    write_parquet(["日期", "时间", "金额"],
                  [[date(2025, 1, 2), datetime(2025, 1, 2, 3, 4, 5),
                    Decimal("12.34")],
                   [None, None, None]], special)
    st = read_parquet(special)
    check("date 往返保持 date", st.rows[0][0] == date(2025, 1, 2), str(st.rows[0]))
    check("datetime 往返保持 datetime",
          st.rows[0][1] == datetime(2025, 1, 2, 3, 4, 5), str(st.rows[0]))
    check("Decimal 往返保持 decimal",
          st.rows[0][2] == Decimal("12.34"), str(st.rows[0]))

    print("=== 5. 错误与可选引擎缺失 ===")
    bad = TMP / f"{PREFIX}坏文件.parquet"
    bad.write_text("这不是 parquet", encoding="utf-8")
    status, _, err = run_convert(svc, bad, "csv")
    check("坏 Parquet 返回中文失败", status == "failed" and "Parquet" in err, err)

    bad_orc = TMP / f"{PREFIX}坏文件.orc"
    bad_orc.write_text("这不是 orc", encoding="utf-8")
    status, _, err = run_convert(svc, bad_orc, "csv")
    check("坏 ORC 返回中文失败", status == "failed" and "ORC" in err, err)

    def missing(name: str, *args, **kwargs):
        if name == "pyarrow" or name.startswith("pyarrow."):
            raise ImportError("simulated missing pyarrow")
        return original(name, *args, **kwargs)

    original = importlib.import_module
    with mock.patch.object(importlib, "import_module", missing):
        try:
            read_parquet(pq_out)
        except RuntimeError as exc:
            check("缺 PyArrow 时提示安装方式",
                  "PyArrow" in str(exc) and "pip install" in str(exc), str(exc))
        else:
            check("缺 PyArrow 时提示安装方式", False, "没有抛出错误")

    empty = TMP / f"{PREFIX}空表.parquet"
    write_parquet(["a", "b"], [], empty)
    et = read_parquet(empty)
    check("空表保留列名且无行", et.headers == ["a", "b"] and et.rows == [], str(et))

    print(f"\n结果：{passed} 通过，{failed} 失败")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
