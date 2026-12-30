"""Avro Object Container File 读写验收测试（纯标准库）。"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _suite_paths  # noqa: E402,F401  产物落 .runtime/temp/suite_out，不写用户目录

from application.events import Events  # noqa: E402
from bootstrap import build_service  # noqa: E402
from domain.model import DATA, Format  # noqa: E402
from infrastructure.engines.avro import (  # noqa: E402
    MAGIC,
    AvroError,
    _encode,
    _Writer,
    read_avro,
    write_avro,
)

TMP = ROOT / ".runtime" / "temp" / "avrotest"

passed = 0
failed = 0
_errors: dict[str, str] = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


def container(schema: dict, records: list[dict], codec: str = "null") -> bytes:
    meta = {
        "avro.schema": json.dumps(schema, ensure_ascii=False).encode(),
        "avro.codec": codec.encode(),
    }
    sync = b"0123456789abcdef"
    header = _Writer()
    header.write(MAGIC)
    header.long(len(meta))
    for key, value in meta.items():
        header.string(key)
        header.bytes(value)
    header.long(0)
    header.write(sync)
    body = _Writer()
    if records:
        payload = _Writer()
        for record in records:
            _encode(schema, record, payload, {})
        raw = bytes(payload.buf)
        body.long(len(records))
        body.long(len(raw))
        body.write(raw)
        body.write(sync)
    return bytes(header.buf) + bytes(body.buf)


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
    svc = build_service()
    _errors.clear()
    svc.subscribe(Events.DONE, lambda job_id, job, result: None)
    svc.subscribe(Events.FAILED,
                  lambda job_id, job, error: _errors.__setitem__(job_id, error))

    print("=== 1. 探测与目标 ===")
    src = TMP / "basic.avro"
    write_avro(["姓名", "年龄", "在职", "评分"], [
        ["张三", 30, True, 1.5],
        ["李四", None, False, 2.0],
    ], src)
    check("生成 Avro 带 Obj\\x01 魔数", src.read_bytes().startswith(MAGIC))
    f = svc.detector.detect(src)
    check("扩展名识别为 avro", f.ext == "avro" and f.category == DATA, str(f))
    renamed = TMP / "改名的数据.bin"
    renamed.write_bytes(src.read_bytes())
    check("改扩展名仍按魔数识别", svc.detector.detect(renamed).ext == "avro")
    targets = {t.ext for t in svc.targets_for(src)}
    check("Avro 源可转其他表格",
          {"xlsx", "xls", "ods", "csv", "tsv", "json", "jsonl", "md"} <= targets,
          str(targets))
    csv_src = TMP / "源.csv"
    csv_src.write_text("名称,数量\n甲,1\n乙,2\n", encoding="utf-8-sig")
    check("CSV 源目标含 avro",
          "avro" in {t.ext for t in svc.targets_for(csv_src)})

    print("=== 2. 读写往返 ===")
    headers, rows = read_avro(src)
    check("中文列名通过 label 保留", headers == ["姓名", "年龄", "在职", "评分"],
          str(headers))
    check("行数与值正确", rows == [["张三", 30, True, 1.5],
                                   ["李四", None, False, 2.0]], str(rows))
    empty = TMP / "empty.avro"
    write_avro(["a", "b"], [], empty)
    h2, r2 = read_avro(empty)
    check("空表保留表头且无行", h2 == ["a", "b"] and r2 == [], f"{h2} {r2}")
    check("空表带 deflate 元数据", b"deflate" in empty.read_bytes())

    deflate = TMP / "deflate.avro"
    write_avro(["n"], [[i] for i in range(50)], deflate, codec="deflate")
    check("deflate 50 行往返", read_avro(deflate)[1] == [[i] for i in range(50)])
    plain = TMP / "null.avro"
    write_avro(["n"], [[1], [2]], plain, codec="null")
    check("null 压缩往返", read_avro(plain)[1] == [[1], [2]])

    print("=== 3. 方言与边界 ===")
    special = TMP / "special.avro"
    write_avro(["1 数字开头", "带-横线", "a b", "重复", "重复"], [[1, 2, 3, 4, 5]],
               special)
    h3, r3 = read_avro(special)
    check("非法字段名合法化但 label 保留原名",
          h3 == ["1 数字开头", "带-横线", "a b", "重复", "重复"], str(h3))
    check("重复列名不互相覆盖", r3 == [[1, 2, 3, 4, 5]], str(r3))
    # 直接从文件元数据里看字段名是否已合法化
    from infrastructure.engines.avro import _decode_blocks, _Reader
    data = special.read_bytes()
    rd = _Reader(data[4:])
    meta = _decode_blocks(rd, lambda r: (r.string(), r.bytes()), is_map=True)
    schema = json.loads(meta["avro.schema"])
    names = [f["name"] for f in schema["fields"]]
    check("写出字段名为 Avro 合法标识符",
          all(n[0].isalpha() or n[0] == "_" for n in names), str(names))

    nested_schema = {
        "type": "record", "name": "Nested", "fields": [
            {"name": "id", "type": "long"},
            {"name": "tags", "type": {"type": "array", "items": "string"}},
            {"name": "attrs", "type": {"type": "map", "values": "long"}},
            {"name": "info", "type": {"type": "record", "name": "Info", "fields": [
                {"name": "ok", "type": "boolean"}]}},
            {"name": "maybe", "type": ["null", "string"], "default": None},
        ],
    }
    nested = TMP / "nested.avro"
    nested.write_bytes(container(nested_schema, [{
        "id": 7, "tags": ["a", "b"], "attrs": {"x": 1}, "info": {"ok": True},
        "maybe": None,
    }]))
    h4, r4 = read_avro(nested)
    check("嵌套数组/映射/记录/union 可读",
          h4 == ["id", "tags", "attrs", "info", "maybe"]
          and r4[0][0] == 7
          and json.loads(r4[0][1]) == ["a", "b"]
          and json.loads(r4[0][2]) == {"x": 1}
          and json.loads(r4[0][3]) == {"ok": True}
          and r4[0][4] is None, str(r4))

    snappy = TMP / "snappy.avro"
    snappy.write_bytes(container(
        {"type": "record", "name": "T", "fields": [{"name": "a", "type": "long"}]},
        [{"a": 1}], codec="snappy"))
    try:
        read_avro(snappy)
        check("snappy 明确拒绝", False, "未抛错")
    except AvroError as exc:
        check("snappy 明确拒绝", "snappy" in str(exc), str(exc))

    broken = TMP / "broken.avro"
    broken.write_bytes(src.read_bytes()[:-7])
    try:
        read_avro(broken)
        check("截断文件给中文原因", False, "未抛错")
    except AvroError as exc:
        check("截断文件给中文原因", "截断" in str(exc) or "同步" in str(exc), str(exc))

    not_avro = TMP / "fake.avro"
    not_avro.write_bytes(b"not avro at all")
    try:
        read_avro(not_avro)
        check("坏魔数给中文原因", False, "未抛错")
    except AvroError as exc:
        check("坏魔数给中文原因", "魔数" in str(exc), str(exc))

    print("=== 4. 服务链路 ===")
    status, out, err = run_convert(svc, csv_src, "avro")
    check("CSV → Avro 成功", status == "done", err or status)
    if out and out.is_file():
        h5, r5 = read_avro(out)
        check("CSV → Avro 内容正确", h5 == ["名称", "数量"]
              and r5 == [["甲", "1"], ["乙", "2"]], f"{h5} {r5}")
    status, out2, err = run_convert(svc, src, "json")
    check("Avro → JSON 成功", status == "done", err or status)
    if out2 and out2.is_file():
        data = json.loads(out2.read_text(encoding="utf-8"))
        check("Avro → JSON 内容正确",
              data[0]["姓名"] == "张三" and data[1]["年龄"] is None, str(data)[:160])
    status, out3, err = run_convert(svc, src, "xlsx")
    check("Avro → XLSX 成功", status == "done", err or status)

    status, _, err = run_convert(svc, not_avro, "json")
    check("坏 Avro 转表格返回中文失败",
          status == "failed" and ("Avro" in err), err)

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
