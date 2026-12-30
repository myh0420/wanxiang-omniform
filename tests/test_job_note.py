"""1.57.0 任务备注（note）与通用高级参数（options）验收。

覆盖四条线：
1. Result.success 的 note_params 只留标量（Path 等被强转成字符串，能进 JSON）
2. xls 行超上限：引擎给出 note，队列落到 job，job_view / 历史项都渲染出本地化文本
3. 未拆表时 note 为空（不给成功任务加噪音）
4. Web「高级参数」：合法合并、非法 JSON、内部键、非标量值的行为

跑法：python tests/test_job_note.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _suite_paths  # noqa: E402,F401  产物落 .runtime/temp/suite_out，不写用户目录

TMP = ROOT / ".runtime" / "temp" / "notetest"
os.environ["OMNIFORM_HISTORY"] = str(TMP / "history.jsonl")   # 别污染真实历史

from application.events import Events  # noqa: E402
from bootstrap import build_service  # noqa: E402
from domain.model import (  # noqa: E402
    DATA,
    Format,
    Result,  # noqa: E402
)
from infrastructure.job_history import job_from_record  # noqa: E402
from interfaces.web_api import (  # noqa: E402
    _apply_options,
    _note_text,
    _OptionsError,
    job_view,
)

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


def expect_options_error(raw: str, code: str) -> tuple[bool, str]:
    preset: dict = {}
    try:
        _apply_options(preset, raw)
    except _OptionsError as exc:
        return exc.code == code, f"{exc.code} {exc.params}"
    return False, "没有抛错"


def main() -> int:
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)

    print("① Result.success 的备注参数字段")
    res = Result.success(Path("out.xls"), note_code="job.note_split_sheets",
                         note_params={"sheets": 2, "names": "a, b",
                                      "path": Path("x/y.xls"), "flag": True})
    check("note_code 落住", res.note_code == "job.note_split_sheets", repr(res.note_code))
    check("Path 被转成字符串", res.note_params["path"] == os.path.join("x", "y.xls"),
          repr(res.note_params.get("path")))
    json.dumps(res.note_params)      # 不抛异常即可（能序列化）
    check("note_params 可 JSON 序列化", True)
    plain = Result.success(Path("a.png"))
    check("不传 note 时为空", plain.note_code is None and plain.note_params == {},
          f"{plain.note_code} {plain.note_params}")

    print("② 高级参数（options）")
    preset: dict = {"quality": 85}
    _apply_options(preset, "")
    check("空串不改 preset", preset == {"quality": 85}, str(preset))
    _apply_options(preset, '{"quality": 70, "image_max_side": 1600, "lossless": true}')
    check("合法 JSON 合并进去",
          preset["quality"] == 70 and preset["image_max_side"] == 1600
          and preset["lossless"] is True, str(preset))
    preset["quality"] = 85            # 模拟后面显式控件覆盖
    check("显式字段可覆盖同名键", preset["quality"] == 85, str(preset["quality"]))
    ok, detail = expect_options_error("[1, 2]", "http.options_invalid")
    check("数组被拒（不是对象）", ok, detail)
    ok, detail = expect_options_error("{oops", "http.options_invalid")
    check("坏 JSON 被拒", ok, detail)
    ok, detail = expect_options_error('{"upload_dir": "/tmp"}',
                                      "http.options_key_forbidden")
    check("内部键 upload_dir 被拒", ok, detail)
    ok, detail = expect_options_error('{"relative_paths": {}, "output_name": "x"}',
                                      "http.options_key_forbidden")
    check("内部键一次报全", ok and "output_name" in detail, detail)
    preset2: dict = {}
    _apply_options(preset2, '{"nested": {"a": 1}, "list": [1], "none": null, "n": 3}')
    check("非标量被忽略、null 保留",
          "nested" not in preset2 and "list" not in preset2
          and preset2.get("none", "missing") is None and preset2["n"] == 3,
          str(preset2))
    preset3: dict = {}
    _apply_options(preset3, '{"font_subset": "Arial"}')
    check("font_subset 可经高级参数传入", preset3.get("font_subset") == "Arial",
          str(preset3))

    print("③ 历史记录还原备注")
    rec = {"job_id": "job-9", "sources": ["/tmp/a.csv"], "target": "xls",
           "category": "data", "status": "done", "output": "/tmp/a.xls",
           "note_code": "job.note_split_sheets",
           "note_params": {"sheets": 2, "names": "数据, 数据_2"}}
    job = job_from_record(rec)
    check("落盘记录能还原 note",
          job is not None and job.note_code == "job.note_split_sheets"
          and job.note_params.get("sheets") == 2, repr(getattr(job, "note_code", None)))
    check("未记录的旧历史保持 None",
          job_from_record({"job_id": "job-8", "sources": ["/tmp/b.csv"],
                           "target": "xlsx"}).note_code is None)

    print("④ xls 分表：引擎 → 队列 → 视图")
    svc = build_service()
    _errors.clear()
    svc.subscribe(Events.FAILED,
                  lambda job_id, job, error: _errors.__setitem__(job_id, error))

    small = TMP / "notetest-small.csv"
    small.write_text("序号,名称\n1,甲\n2,乙\n", encoding="utf-8")
    big = TMP / "notetest-70000.csv"
    with big.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("序号,名称\n")
        for i in range(1, 70001):
            fh.write(f"{i},第{i}行\n")

    outputs: list[Path] = []

    def convert(src: Path) -> tuple[str, object]:
        jid = svc.convert([src], Format("xls", DATA), preset={})
        svc.wait_all()
        job = svc.status(jid)
        if job is not None and job.output is not None:
            outputs.append(Path(job.output))
        return jid, job

    jid1, job = convert(small)
    check("小表转 xls 成功", job is not None and job.status == "done",
          _errors.get(jid1, "?"))
    check("小表没有备注（没拆表就别加噪音）",
          job is not None and job.note_code is None, repr(getattr(job, "note_code", None)))
    view = job_view(svc, jid1, "zh-CN") if job is not None else None
    check("小表视图 note 为 null", view is not None and view.get("note") is None,
          json.dumps(view.get("note") if view else None, ensure_ascii=False))

    jid2, job2 = convert(big)
    check("7 万行转 xls 成功", job2 is not None and job2.status == "done",
          _errors.get(jid2, "?"))
    if job2 is not None and job2.status == "done":
        check("引擎给出了拆表备注", job2.note_code == "job.note_split_sheets",
              repr(job2.note_code))
        params = dict(job2.note_params or {})
        check("备注参数里有表数 2", params.get("sheets") == 2, str(params))
        check("备注参数里有两张表名",
              params.get("names") == "数据, 数据_2", str(params.get("names")))
        zh = job_view(svc, jid2, "zh-CN")
        en = job_view(svc, jid2, "en")
        ar = job_view(svc, jid2, "ar")
        check("中文视图渲染成一句中文",
              zh and zh["note"] and "2 张工作表" in zh["note"]["text"]
              and "数据_2" in zh["note"]["text"],
              json.dumps(zh["note"] if zh else None, ensure_ascii=False))
        check("英文视图渲染成英文",
              en and en["note"] and "2 worksheets" in en["note"]["text"],
              json.dumps(en["note"] if en else None, ensure_ascii=False))
        check("阿语视图非空且不是中文",
              ar and ar["note"] and ar["note"]["text"]
              and "工作表" not in ar["note"]["text"],
              json.dumps(ar["note"] if ar else None, ensure_ascii=False))
        check("视图备注带 code 与参数",
              zh and zh["note"]["code"] == "job.note_split_sheets"
              and zh["note"]["params"]["sheets"] == 2)
        hist = dict(svc.history(20))
        hjob = hist.get(jid2)
        check("历史里同一任务也带备注",
              hjob is not None and hjob.note_code == "job.note_split_sheets",
              repr(getattr(hjob, "note_code", None)))
        check("失败任务不给备注字段内容",
              _note_text(type("J", (), {"note_code": None, "note_params": {}})(),
                         "zh-CN") is None)

    for path in outputs:
        try:
            if path.is_file():
                path.unlink()
        except OSError:
            pass
    svc.wait_all()

    print(f"\n{passed} 通过，{failed} 失败")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
