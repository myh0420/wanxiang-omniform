"""Web 接口异步任务验收：立即返回 job_id、进度轮询、取消、并发、临时文件清理。

不依赖常驻 8766 服务：在进程内用 create_server(port=0) 启一个临时端口，
测试结束自动关闭；只清理本测试自建的 `web_async_test*` 产物与临时目录。
"""
from __future__ import annotations

import http.client
import io
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import interfaces.web_api as wa  # noqa: E402
from infrastructure.engines.avro import read_avro, write_avro  # noqa: E402
from infrastructure.engines.columnar import available as columnar_available  # noqa: E402
from infrastructure.engines.columnar import read_parquet  # noqa: E402
from infrastructure.engines.jxl import available as jxl_available  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_web_async"
# 产物落在哪由「默认输出目录」决定，它可能已经不在仓库里（非系统盘优先，见
# paths.default_output_root）。写死 data/output 的话，一换默认目录这些断言就
# 全在找一个不存在的文件——按服务真实用的目录取。
OUT = Path(wa.get_service().storage.default_dir)
UPLOADS = ROOT / ".runtime" / "temp" / "uploads"
PREFIX = "web_async_test"
FFMPEG = ROOT / "tools" / "ffmpeg" / "ffmpeg.exe"
FFPROBE = ROOT / "tools" / "ffmpeg" / "ffprobe.exe"
TMP.mkdir(parents=True, exist_ok=True)
# 转换历史要落盘：测试跑出来的任务不能写进用户真实历史（data/history.jsonl）
os.environ["OMNIFORM_HISTORY"] = str(TMP / "history.jsonl")


def make_dsf_bytes(seconds: float = 0.03) -> bytes:
    """生成双声道 DSF 静音文件，用于 Web 上传用例。"""
    rate, channels, block = 2822400, 2, 4096
    samples = int(rate * seconds)
    blocks = ((samples + 7) // 8 + block - 1) // block
    payload = bytes([0x69]) * (blocks * block * channels)
    fmt_size = 52
    data_size = 12 + len(payload)
    file_size = 28 + fmt_size + data_size
    out = bytearray()
    out += b"DSD " + struct.pack("<QQQ", 28, file_size, 0)
    out += b"fmt " + struct.pack(
        "<QIIIIIIQII", fmt_size, 1, 0, 2, channels, rate, 1,
        samples, block, 0,
    )
    out += b"data" + struct.pack("<Q", data_size) + payload
    return bytes(out)

for p in TMP.glob("*"):
    if p.is_file():
        p.unlink()
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_file():
        p.unlink()
    elif p.is_dir():
        shutil.rmtree(p, ignore_errors=True)

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name} {detail}")


# ---------------------------------------------------------------- 测试服务
server = wa.create_server("127.0.0.1", 0)
PORT = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()


def _conn() -> http.client.HTTPConnection:
    return http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)


def get_json(path: str, lang: str | None = None):
    conn = _conn()
    try:
        headers = {"Accept-Language": lang} if lang else {}
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, json.loads(body)
    finally:
        conn.close()


def get_raw(path: str):
    conn = _conn()
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def post_json(path: str):
    conn = _conn()
    try:
        conn.request("POST", path, body=b"", headers={"Content-Length": "0"})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


def post_json_body(path: str, payload: dict, lang: str | None = None):
    conn = _conn()
    try:
        body = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
        }
        if lang:
            headers["Accept-Language"] = lang
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


def post_convert(filename: str, content: bytes, target: str, profile: str = "compat",
                 extra_fields: dict | None = None,
                 subtitle: tuple[str, bytes] | None = None,
                 extra_file: tuple[str, str, bytes] | None = None,
                 lang: str | None = None):
    boundary = "----wba" + uuid.uuid4().hex
    parts = []
    fields = [("target", target), ("quality", "85"), ("profile", profile)]
    if extra_fields:
        fields.extend(extra_fields.items())
    for k, v in fields:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        )
    parts.append(
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
         f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
        + content + b"\r\n"
    )
    if subtitle is not None:
        sub_name, sub_bytes = subtitle
        parts.append(
            (f"--{boundary}\r\nContent-Disposition: form-data; name=\"subtitle\"; "
             f"filename=\"{sub_name}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
            + sub_bytes + b"\r\n"
        )
    if extra_file is not None:
        field_name, file_name, file_bytes = extra_file
        parts.append(
            (f"--{boundary}\r\nContent-Disposition: form-data; "
             f"name=\"{field_name}\"; filename=\"{file_name}\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n").encode()
            + file_bytes + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    conn = _conn()
    try:
        t0 = time.perf_counter()
        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        }
        if lang:
            headers["Accept-Language"] = lang
        conn.request("POST", "/api/convert", body=body, headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read())
        return resp.status, data, time.perf_counter() - t0
    finally:
        conn.close()


def post_convert_files(files: list[tuple[str, bytes]], target: str,
                       extra_fields: dict | None = None):
    """多文件 multipart 提交：合并类目标（PDF 合并 / 多图合成 PDF）用。"""
    boundary = "----wba" + uuid.uuid4().hex
    parts = []
    fields = [("target", target), ("quality", "85"), ("profile", "compat")]
    if extra_fields:
        fields.extend(extra_fields.items())
    for k, v in fields:
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode()
        )
    for filename, content in files:
        parts.append(
            (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
             f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
            + content + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)
    conn = _conn()
    try:
        conn.request("POST", "/api/convert", body=body, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        })
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


def wait_job(jid: str, timeout: float = 60.0, interval: float = 0.12,
             lang: str | None = None):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        code, data = get_json(f"/api/job?id={jid}", lang=lang)
        if code == 200:
            last = data
            if data["status"] in ("done", "failed"):
                return data
        time.sleep(interval)
    return last


def upload_dirs() -> set[str]:
    return {p.name for p in UPLOADS.glob("batch-*")} if UPLOADS.exists() else set()


def wait_clean(before: set[str], timeout: float = 10.0) -> bool:
    """清理发生在任务结束事件里，与状态轮询有毫秒级先后，稍等收敛。

    断言的是“没有本次新增的残留”：上一轮遗留目录若被一并清掉也算通过，
    否则历史脏目录会让后续所有检查持续失败。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if upload_dirs() <= before:
            return True
        time.sleep(0.05)
    return upload_dirs() <= before


print("\n=== 1. 基础：静态资源与目标查询 ===")
code, body = get_raw("/")
check("首页可访问", code == 200 and "万象".encode() in body)
code, data = get_json("/api/targets?ext=csv&count=1")
check("targets 查询返回真实数据目标",
      code == 200 and {"xlsx", "json", "jsonl", "tsv", "md"} <= set(data["targets"]),
      str(data))
code, data = get_json("/api/targets?ext=dir&count=3")
check("文件夹（ext=dir）只返回压缩目标且含 7z",
      code == 200 and set(data["targets"]) == {
          "zip", "7z", "tar", "tar.gz", "tar.xz", "tar.bz2", "tar.zst",
          "gz", "xz", "bz2", "zst", "br", "lz4", "zip-split", "7z-split"},
      str(data))
code, data = get_json("/api/targets?ext=txt&count=2")
check("多文件首文件未知时仍可查询压缩目标",
      code == 200 and {
          "zip", "7z", "tar", "tar.gz", "tar.xz", "tar.bz2", "gz", "xz", "bz2"
      } <= set(data["targets"]), str(data))
code, data = get_json("/api/targets?ext=txt&count=1")
check("单文件 TXT 给出 PDF 与压缩目标",
      code == 200 and {"pdf", "zip", "7z", "tar.bz2", "gz", "xz", "bz2"} <= set(data["targets"])
      and data.get("category") == "document", str(data))
code, data = get_json("/api/targets?ext=heic&count=1")
check("HEIC 单文件返回图片目标（含 AVIF / PNG）",
      code == 200 and data.get("category") == "image"
      and {"png", "jpg", "avif"} <= set(data["targets"]), str(data))
code, data = get_json("/api/targets?ext=xyz&count=1")
check("未支持的单文件类型也只给压缩目标，不再返回空列表",
      code == 200 and set(data["targets"]) == {
          "zip", "7z", "tar", "tar.gz", "tar.xz", "tar.bz2", "tar.zst",
          "gz", "xz", "bz2", "zst", "br", "lz4", "zip-split", "7z-split"},
      str(data))
code, data = get_json("/api/targets?ext=7z&count=1")
check("7z 压缩包只返回 unzip 目标",
      code == 200 and data["targets"] == ["unzip"] and data.get("category") == "archive",
      str(data))

code, data = get_json("/api/targets?ext=psd&count=1")
check("PSD 目标查询含 psd-layers",
      code == 200 and "psd-layers" in data.get("targets", []), str(data))

code, data = get_json("/api/targets?ext=dbf&count=1")
check("DBF 目标查询含表格目标且类别为 data",
      code == 200 and data.get("category") == "data"
      and {"csv", "xlsx", "json", "md"} <= set(data.get("targets", [])), str(data))

code, data = get_json("/api/targets?ext=sqlite&count=1")
check("SQLite 目标查询含表格目标且类别为 data",
      code == 200 and data.get("category") == "data"
      and {"csv", "xlsx", "json", "md"} <= set(data.get("targets", [])), str(data))


def make_sqlite_bytes() -> bytes:
    """两张表的 SQLite 样本，用来验证默认第一张与 sheet 指定。"""
    import sqlite3

    path = TMP / f"{PREFIX}_sample.sqlite"
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE alpha (id INTEGER, name TEXT)")
        con.execute("CREATE TABLE beta (id INTEGER, name TEXT)")
        con.execute("INSERT INTO alpha VALUES (1, '甲')")
        con.execute("INSERT INTO beta VALUES (2, '乙')")
        con.commit()
    finally:
        con.close()
    raw = path.read_bytes()
    path.unlink(missing_ok=True)
    return raw


def make_dbf_bytes() -> bytes:
    """最小 DBF III：NAME/C、AGE/N 两个字段、一条记录。"""
    import struct

    def field(name: str, ftype: str, length: int) -> bytes:
        return (name.encode("ascii").ljust(11, b"\x00") + ftype.encode("ascii")
                + b"\x00" * 4 + bytes([length, 0]) + b"\x00" * 14)

    fields = [("NAME", "C", 8), ("AGE", "N", 3)]
    header_len = 32 + 32 * len(fields) + 1
    record_len = 1 + sum(f[2] for f in fields)
    head = bytearray(32)
    head[0] = 0x03
    head[1:4] = bytes([126, 12, 19])
    head[4:8] = struct.pack("<I", 1)
    head[8:10] = struct.pack("<H", header_len)
    head[10:12] = struct.pack("<H", record_len)
    head[29] = 0x7A
    body = b"".join(field(*f) for f in fields) + b"\x0D"
    row = b" " + "赵六".encode("gbk").ljust(8, b" ") + b" 31"
    return bytes(head) + body + row

print("\n=== 2. 异步提交：立即返回 job_id，轮询到完成 ===")
before_uploads = upload_dirs()
csv_name = f"{PREFIX}_table.csv"
code, data, elapsed = post_convert(
    csv_name, "姓名,分数\n甲,90\n乙,85.5\n".encode(), "xlsx"
)
jid = data.get("job_id")
check("/api/convert 返回 200 且带 job_id", code == 200 and bool(jid), str(data))
check("返回时尚未阻塞等待完成（pending/running/done 之一且耗时短）",
      data.get("status") in ("pending", "running", "done") and elapsed < 5,
      f"{data.get('status')} / {elapsed:.2f}s")
final = wait_job(jid, timeout=20)
check("轮询最终为 done", final is not None and final["status"] == "done", str(final))
check("完成时进度为 100", final is not None and final["progress"] == 100.0, str(final))
check("非音视频任务标记为不可取消",
      final is not None and final.get("cancelable") is False, str(final))
out_name = (final or {}).get("output")
check("返回产物名", out_name == f"{PREFIX}_table.xlsx", str(out_name))
dl_code, dl_body = get_raw(f"/api/download?name={out_name}")
check("产物可下载且非空", dl_code == 200 and len(dl_body) > 1000,
      f"{dl_code} / {len(dl_body)}B")
check("任务结束后上传临时目录已清理", wait_clean(before_uploads),
      f"前 {before_uploads} 后 {upload_dirs()}")

dbf_name = f"{PREFIX}_db.dbf"
before_dbf = upload_dirs()
code, data, _ = post_convert(dbf_name, make_dbf_bytes(), "json")
dbf_job = data.get("job_id")
dbf_final = wait_job(dbf_job, timeout=20) if dbf_job else None
check("Web 上传 DBF 转 JSON 完成",
      code == 200 and dbf_final is not None and dbf_final["status"] == "done",
      str(dbf_final or data))
if dbf_final and dbf_final.get("status") == "done":
    dbf_path = OUT / dbf_final["output"]
    check("DBF 产物名沿用源文件主名", dbf_final["output"] == f"{PREFIX}_db.json",
          dbf_final["output"])
    if dbf_path.is_file():
        payload = json.loads(dbf_path.read_text(encoding="utf-8"))
        check("DBF 中文与数字在 Web 链路保持",
              payload == [{"NAME": "赵六", "AGE": 31}], str(payload))
check("DBF 任务结束后上传目录已清理", wait_clean(before_dbf),
      f"前 {before_dbf} 后 {upload_dirs()}")

sqlite_blob = make_sqlite_bytes()
sqlite_name = f"{PREFIX}_db.sqlite"
before_sqlite = upload_dirs()
code, data, _ = post_convert(sqlite_name, sqlite_blob, "json")
sqlite_job = data.get("job_id")
sqlite_final = wait_job(sqlite_job, timeout=20) if sqlite_job else None
check("Web 上传 SQLite 转 JSON 完成",
      code == 200 and sqlite_final is not None and sqlite_final["status"] == "done",
      str(sqlite_final or data))
if sqlite_final and sqlite_final.get("status") == "done":
    sqlite_path = OUT / sqlite_final["output"]
    if sqlite_path.is_file():
        payload = json.loads(sqlite_path.read_text(encoding="utf-8"))
        check("SQLite 未指定表时读取 alpha",
              payload == [{"id": 1, "name": "甲"}], str(payload))

code, data, _ = post_convert(
    f"{PREFIX}_db-sheet.sqlite", sqlite_blob, "json",
    extra_fields={"sheet": "beta"},
)
sheet_job = data.get("job_id")
sheet_final = wait_job(sheet_job, timeout=20) if sheet_job else None
if sheet_final and sheet_final.get("status") == "done":
    sheet_path = OUT / sheet_final["output"]
    if sheet_path.is_file():
        payload = json.loads(sheet_path.read_text(encoding="utf-8"))
        check("Web 表单 sheet=beta 生效",
              payload == [{"id": 2, "name": "乙"}], str(payload))
else:
    check("Web 指定 SQLite 数据表完成", False, str(sheet_final or data))
check("SQLite 任务结束后上传目录已清理", wait_clean(before_sqlite),
      f"前 {before_sqlite} 后 {upload_dirs()}")

print("\n=== 1c. Avro 表格 ===")
code, data = get_json("/api/targets?ext=avro&count=1")
check("Avro 目标查询含表格目标且类别为 data",
      code == 200 and data.get("category") == "data"
      and {"json", "csv", "xlsx"} <= set(data.get("targets", [])),
      str(data)[:160])
code, data = get_json("/api/targets?ext=csv&count=1")
check("CSV 目标列表含 avro", "avro" in data.get("targets", []), str(data)[:160])

avro_src = TMP / f"{PREFIX}_sample.avro"
write_avro(["名称", "数量"], [["甲", 1], ["乙", 2]], avro_src)
before_avro = upload_dirs()
code, data, _ = post_convert(f"{PREFIX}_表.avro", avro_src.read_bytes(), "json")
avro_final = wait_job(data.get("job_id"), timeout=20) if data.get("job_id") else None
check("Web 上传 Avro 转 JSON 完成",
      code == 200 and bool(avro_final) and avro_final.get("status") == "done",
      str(avro_final or data)[:160])
if avro_final and avro_final.get("status") == "done":
    avro_json = OUT / avro_final["output"]
    check("Avro 产物名沿用主名", avro_final["output"] == f"{PREFIX}_表.json",
          avro_final["output"])
    if avro_json.is_file():
        payload = json.loads(avro_json.read_text(encoding="utf-8"))
        check("Web Avro 中文列名与值正确",
              payload == [{"名称": "甲", "数量": 1}, {"名称": "乙", "数量": 2}],
              str(payload))

code, data, _ = post_convert(
    f"{PREFIX}_转avro.csv", "名称,数量\n甲,1\n乙,2\n".encode("utf-8-sig"), "avro")
csv_avro = wait_job(data.get("job_id"), timeout=20) if data.get("job_id") else None
check("Web CSV 转 Avro 完成",
      code == 200 and bool(csv_avro) and csv_avro.get("status") == "done",
      str(csv_avro or data)[:160])
if csv_avro and csv_avro.get("status") == "done":
    out_avro = OUT / csv_avro["output"]
    if out_avro.is_file():
        check("Web 产物是 Avro 容器", out_avro.read_bytes().startswith(b"Obj\x01"))
        check("Web Avro 回读内容正确", read_avro(out_avro)[1]
              == [["甲", "1"], ["乙", "2"]], str(read_avro(out_avro)))
check("Avro 任务结束后上传目录已清理", wait_clean(before_avro),
      f"前 {before_avro} 后 {upload_dirs()}")

print("\n=== 1d. Parquet / ORC 列式表格（可选 PyArrow）===")
if columnar_available():
    code, data = get_json("/api/targets?ext=parquet&count=1")
    check("Parquet 目标查询含表格目标且类别为 data",
          code == 200 and "csv" in data.get("targets", [])
          and data.get("category") == "data", str(data)[:160])
    code, data = get_json("/api/targets?ext=csv&count=1")
    check("Web CSV 目标列表含 parquet / orc",
          code == 200 and {"parquet", "orc"} <= set(data.get("targets", [])),
          str(data)[:160])
    code, data = get_json("/api/targets?ext=parquet&count=1")
    check("Parquet 目标列表含 html",
          code == 200 and "html" in data.get("targets", []), str(data)[:160])

    typed = TMP / f"{PREFIX}_列式样本.json"
    typed.write_text(json.dumps([
        {"城市": "天津", "人口": 1364, "直辖市": True},
        {"城市": "北京", "人口": 2185, "直辖市": True},
    ], ensure_ascii=False), encoding="utf-8")
    before_pq = upload_dirs()
    code, data, _ = post_convert(f"{PREFIX}_列式.json", typed.read_bytes(), "parquet")
    pq_job = wait_job(data.get("job_id"), timeout=20) if data.get("job_id") else None
    check("Web 上传 JSON 转 Parquet 完成",
          code == 200 and bool(pq_job) and pq_job.get("status") == "done",
          str(pq_job or data)[:160])
    if pq_job and pq_job.get("status") == "done":
        pq_file = OUT / pq_job["output"]
        check("Web Parquet 产物带 PAR1 魔数",
              pq_file.is_file() and pq_file.read_bytes()[:4] == b"PAR1")
        check("Web Parquet 类型与中文正确",
              read_parquet(pq_file).rows[0] == ["天津", 1364, True],
              str(read_parquet(pq_file).rows[:1]))
        code, data, _ = post_convert(f"{PREFIX}_列式.parquet",
                                     pq_file.read_bytes(), "csv")
        pq_csv = wait_job(data.get("job_id"), timeout=20) if data.get("job_id") else None
        check("Web 上传 Parquet 转 CSV 完成",
              code == 200 and bool(pq_csv) and pq_csv.get("status") == "done",
              str(pq_csv or data)[:160])
    check("Parquet 任务结束后上传目录已清理", wait_clean(before_pq),
          f"前 {before_pq} 后 {upload_dirs()}")

    code, data, _ = post_convert(f"{PREFIX}_转orc.csv",
                                 "名称,数量\n甲,1\n乙,2\n".encode("utf-8-sig"), "orc")
    orc_job = wait_job(data.get("job_id"), timeout=20) if data.get("job_id") else None
    check("Web CSV 转 ORC 完成",
          code == 200 and bool(orc_job) and orc_job.get("status") == "done",
          str(orc_job or data)[:160])
    if orc_job and orc_job.get("status") == "done":
        orc_file = OUT / orc_job["output"]
        check("Web ORC 产物以 ORC 开头",
              orc_file.is_file() and orc_file.read_bytes()[:3] == b"ORC")
else:
    print("  [跳过] PyArrow 未安装，跳过 Parquet / ORC Web 用例")
code, fin = get_json(f"/api/job?id={jid}")
check("已完成任务可再次查询（状态保持）",
      code == 200 and fin["status"] == "done" and fin["progress"] == 100.0)
code, c = post_json(f"/api/cancel?id={jid}")
check("取消已完成任务被礼貌拒绝",
      code == 200 and c["canceled"] is False and "已结束" in c.get("reason", ""),
      str(c))

print("\n=== 2b. 下载文件名 / 上传字节完整性 / 单文件压缩 ===")
# 上游任务没产出时 out_name 是 None：只报这一项失败，不能让整脚本崩掉，
# 否则后面的几百项检查全被一次异常吞掉（这里就踩过：机器负载高、任务超时）
if out_name:
    conn = _conn()
    conn.request("GET", f"/api/download?name={out_name}")
    resp = conn.getresponse()
    dl_headers = {k.lower(): v for k, v in resp.getheaders()}
    resp.read()
    conn.close()
    check("下载响应带 Content-Disposition 且含文件名",
          out_name in dl_headers.get("content-disposition", ""),
          str(dl_headers.get("content-disposition")))
else:
    check("下载响应带 Content-Disposition 且含文件名", False,
          "上游任务没有产物名（检查前面的转换用例）")

payload = b"line1\nline2\n"
code, d, _ = post_convert(f"{PREFIX}_tail.txt", payload, "zip")
fin2 = wait_job(d.get("job_id"), timeout=30)
check("单文件 .txt 可直接压缩为 zip",
      fin2 is not None and fin2["status"] == "done", str(fin2))
zip_name = (fin2 or {}).get("output") or ""
zc, zbody = get_raw(f"/api/download?name={zip_name}")
inner_names, inner_bytes = [], b""
if zc == 200 and zbody:
    import io as _io
    import zipfile as _zipfile
    with _zipfile.ZipFile(_io.BytesIO(zbody)) as zf:
        inner_names = zf.namelist()
        inner_bytes = zf.read(inner_names[0]) if inner_names else b""
check("压缩包内保留原文件名",
      inner_names == [f"{PREFIX}_tail.txt"], str(inner_names))
check("上传内容的尾部换行完整保留（multipart 不吃内容字节）",
      inner_bytes == payload, repr(inner_bytes))

print("\n=== 3. 未知任务 / 不支持的格式 ===")
code, unk = get_json("/api/job?id=no-such-job")
check("未知 job_id 返回 404", code == 404, f"{code} {unk}")
code, unk2 = post_json("/api/cancel?id=no-such-job")
check("取消未知任务返回 404", code == 404, str(unk2))
code, bad, _ = post_convert(f"{PREFIX}_x.csv", b"a\n1\n", "xyz")
check("未知目标格式立即返回可读失败",
      code == 200 and bad.get("job_id") is None and bad.get("status") == "failed"
      and "暂不支持" in (bad.get("error") or ""), str(bad))
code, rej, _ = post_convert(f"{PREFIX}_y.csv", b"a\n1\n", "docx")
# 两跳（csv → 中间格式 → docx）要连着起两次 LibreOffice，冷启动加排队能压到
# 一分半以上；120 秒窗口在机器忙的时候会假红。给到 240 秒，失败时把最后状态
# 原样打出来，一眼能看出是超时还是真失败。
rej_final = wait_job(rej.get("job_id"), timeout=240) if rej.get("job_id") else rej
check("csv→docx 可通过多跳路由完成",
      rej_final is not None and rej_final["status"] == "done"
      and (rej_final.get("output") or "").endswith(".docx"), str(rej_final))
check("被拒绝的任务同样清理上传目录", wait_clean(before_uploads),
      str(upload_dirs()))

print("\n=== 4. 并发提交：多个任务各自独立完成 ===")
before_uploads = upload_dirs()
ids = []
for i in range(3):
    _, d, _ = post_convert(f"{PREFIX}_m{i}.csv",
                           f"编号,值\n{i},v{i}\n".encode(), "json")
    ids.append(d.get("job_id"))
check("3 个任务都拿到 job_id", all(ids) and len(set(ids)) == 3, str(ids))
results = [wait_job(j, timeout=30) for j in ids]
check("3 个任务全部 done",
      all(r is not None and r["status"] == "done" for r in results),
      str([(r or {}).get("status") for r in results]))
check("3 个产物都落盘且互不覆盖",
      len({(r or {}).get("output") for r in results}) == 3
      and all((OUT / r["output"]).exists() for r in results if r and r["output"]),
      str([(r or {}).get("output") for r in results]))
check("批量任务结束后上传目录已清理", wait_clean(before_uploads),
      str(upload_dirs()))

print("\n=== 5. 长任务：提交不阻塞、进度递增 ===")
src_video = TMP / "long_src.mp4"
if not src_video.exists():
    cmd = [
        str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100",
        "-t", "15", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k", str(src_video),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    check("测试视频生成成功", r.returncode == 0 and src_video.stat().st_size > 10000,
          r.stderr[-200:])

video_bytes = src_video.read_bytes()
before_uploads = upload_dirs()
code, d, elapsed = post_convert(f"{PREFIX}_long.mp4", video_bytes, "webm", "web")
long_jid = d.get("job_id")
check("视频提交立即返回（不等转码完成）",
      code == 200 and bool(long_jid) and d.get("status") in ("pending", "running")
      and elapsed < 5, f"{d.get('status')} {elapsed:.2f}s")
check("视频任务标记为可取消", d.get("cancelable") is True, str(d))
samples = []
deadline = time.time() + 120
final = None
while time.time() < deadline:
    c, jd = get_json(f"/api/job?id={long_jid}")
    if c == 200:
        if jd["status"] in ("done", "failed"):
            final = jd
            break
        samples.append(jd["progress"])
    time.sleep(0.08)
mid = [p for p in samples if 0 < p < 100]
check("轮询观察到 0 与 100 之间的中间进度", len(mid) >= 1,
      f"共 {len(samples)} 次采样，样例 {samples[:12]}")
check("进度单调不减", all(b >= a for a, b in zip(samples, samples[1:], strict=False)))
check("长任务转码完成", final is not None and final["status"] == "done", str(final))
check("视频任务结束后上传目录已清理", wait_clean(before_uploads),
      str(upload_dirs()))

print("\n=== 6. 取消运行中的长任务 ===")
before_uploads = upload_dirs()
code, d2, _ = post_convert(f"{PREFIX}_cancel.mp4", video_bytes, "webm", "web")
cj = d2.get("job_id")
check("提交第二个长任务", code == 200 and bool(cj), str(d2))
# 等它真正跑起来（观察到进度或进入 running）再取消
deadline = time.time() + 10
started = False
while time.time() < deadline:
    c, jd = get_json(f"/api/job?id={cj}")
    if c == 200 and (jd["status"] == "running" or jd["progress"] > 0):
        started = True
        break
    time.sleep(0.05)
check("任务进入运行态", started)
c, cancel_resp = post_json(f"/api/cancel?id={cj}")
check("取消接口返回已受理",
      c == 200 and cancel_resp.get("canceled") is True, str(cancel_resp))
canceled_final = wait_job(cj, timeout=20)
check("任务最终为 failed 且标记 canceled",
      canceled_final is not None and canceled_final["status"] == "failed"
      and canceled_final["canceled"] is True
      and canceled_final["error"] == "已取消", str(canceled_final))
check("取消后不产出/不残留半成品",
      canceled_final is not None and canceled_final["output"] is None
      and not (OUT / f"{PREFIX}_cancel.webm").exists(),
      str(canceled_final))
check("取消任务后上传目录已清理", wait_clean(before_uploads),
      str(upload_dirs()))

print("\n=== 7. 加密压缩包解压：password 表单字段 ===")
crypto_bytes = (ROOT / "tests" / "fixtures" / "archive" / "zipcrypto.zip").read_bytes()
before_uploads = upload_dirs()
code, d3, _ = post_convert(f"{PREFIX}_crypto.zip", crypto_bytes, "unzip")
cj = d3.get("job_id")
check("加密 ZIP 提交返回 job_id", code == 200 and bool(cj), str(d3))
no_pwd = wait_job(cj, timeout=20)
check("缺密码任务失败且提示含“加密”",
      no_pwd is not None and no_pwd["status"] == "failed"
      and "加密" in (no_pwd.get("error") or ""), str(no_pwd))
check("缺密码失败后上传目录已清理", wait_clean(before_uploads), str(upload_dirs()))
before_uploads = upload_dirs()
code, d4, _ = post_convert(f"{PREFIX}_crypto.zip", crypto_bytes, "unzip",
                           extra_fields={"password": "zip123"})
cj = d4.get("job_id")
pwd_ok = wait_job(cj, timeout=20)
check("带正确密码解压完成",
      code == 200 and bool(cj) and pwd_ok is not None
      and pwd_ok["status"] == "done" and pwd_ok.get("is_dir") is True, str(pwd_ok))
if pwd_ok and pwd_ok.get("output"):
    out_dir = OUT / pwd_ok["output"]
    check("解压目录名用包名且内容还原",
          out_dir.is_dir() and (out_dir / "secret.txt").is_file()
          and (out_dir / "secret.txt").read_text(encoding="utf-8") == "你好 ZipCrypto",
          str(out_dir))
check("带密码任务结束后上传目录已清理", wait_clean(before_uploads), str(upload_dirs()))

print("\n=== 8. 文档 docx → pdf：异步提交与目标查询 ===")
from docx import Document  # noqa: E402

code, data = get_json("/api/targets?ext=docx&count=1")
check("docx 目标查询含 pdf",
      code == 200 and "pdf" in data.get("targets", []), str(data))
code, data = get_json("/api/targets?ext=pdf&count=1")
check("pdf 目标查询仍含 docx",
      code == 200 and "docx" in data.get("targets", []), str(data))
buf = io.BytesIO()
_d = Document()
_d.add_heading("万象 OmniForm 异步测试", 0)
_d.add_paragraph("中文段落，验证 Web 异步 docx 转 PDF。")
_d.save(buf)
before_uploads = upload_dirs()
code, d5, elapsed = post_convert(f"{PREFIX}_doc2pdf.docx", buf.getvalue(), "pdf")
dj = d5.get("job_id")
check("docx→pdf 提交返回 job_id 且不阻塞",
      code == 200 and bool(dj) and elapsed < 5, str(d5))
pdf_final = wait_job(dj, timeout=180)
check("docx→pdf 异步任务完成",
      pdf_final is not None and pdf_final["status"] == "done", str(pdf_final))
pdf_name = (pdf_final or {}).get("output")
check("返回 PDF 产物名", pdf_name == f"{PREFIX}_doc2pdf.pdf", str(pdf_name))
if pdf_name:
    dl_code, dl_body = get_raw(f"/api/download?name={pdf_name}")
    check("PDF 可下载且为 %PDF- 开头",
          dl_code == 200 and dl_body[:5] == b"%PDF-",
          f"{dl_code} {dl_body[:5]!r}")
    check("PDF 体积合理", len(dl_body) > 5000, f"{len(dl_body)}B")
check("docx→pdf 结束后上传目录已清理",
      wait_clean(before_uploads), str(upload_dirs()))

# docx → Markdown
code, data = get_json("/api/targets?ext=docx&count=1")
check("docx 目标查询含 md",
      code == 200 and "md" in data.get("targets", []), str(data)[:120])
_md_buf = io.BytesIO()
_md_doc = Document()
_md_doc.add_heading("声纹档案", 0)
_md_doc.add_paragraph("转成 Markdown 的正文。")
_md_doc.save(_md_buf)
code, md_data, _ = post_convert(f"{PREFIX}_doc2md.docx", _md_buf.getvalue(), "md")
md_view = wait_job(md_data.get("job_id")) if md_data.get("job_id") else None
check("Web docx 转 Markdown 完成",
      code == 200 and bool(md_view) and md_view.get("status") == "done",
      str(md_view or md_data)[:160])
if md_view and md_view.get("status") == "done":
    md_path = OUT / md_view["output"]
    md_text = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
    check("Web Markdown 标题与正文正确",
          md_text.startswith("# 声纹档案") and "转成 Markdown 的正文。" in md_text,
          repr(md_text[:120]))

srv_code, _ = get_raw("/app.js")
check("前端脚本可正常获取", srv_code == 200)

print("\n=== 9. 跨站防护、上传体积上限、流式大文件 ===")
conn = _conn()
try:
    conn.request("GET", "/api/targets?ext=csv&count=1", headers={"Host": "evil.example"})
    code = conn.getresponse().status
finally:
    conn.close()
check("Host 非本机（DNS rebinding）返回 403", code == 403, str(code))

conn = _conn()
try:
    conn.request("POST", "/api/convert", body=b"", headers={
        "Content-Length": "0", "Origin": "http://evil.example",
    })
    code = conn.getresponse().status
finally:
    conn.close()
check("跨源 Origin 提交返回 403", code == 403, str(code))

conn = _conn()
try:
    conn.request("POST", "/api/convert", body=b"", headers={
        "Content-Length": "0", "Origin": f"http://127.0.0.1:{PORT}",
    })
    resp = conn.getresponse()
    code = resp.status
    resp.read()
finally:
    conn.close()
check("同源 Origin 放行（进入业务校验而非被拦）", code != 403, str(code))

import interfaces.web_api as web_api_mod  # noqa: E402

old_bytes = web_api_mod.MAX_UPLOAD_BYTES
web_api_mod.MAX_UPLOAD_BYTES = 512
try:
    code, data, _ = post_convert(f"{PREFIX}_big.bin", b"x" * 4096, "zip")
    check("上传超上限返回 413 且带可读提示",
          code == 413 and "上限" in str(data.get("error", "")), f"{code} {data}")
finally:
    web_api_mod.MAX_UPLOAD_BYTES = old_bytes

blob = os.urandom(3 * 1024 * 1024)
before_uploads = upload_dirs()
code, data, elapsed = post_convert(f"{PREFIX}_blob.bin", blob, "zip")
zj = data.get("job_id")
check("3MB 二进制流式上传被接受",
      code == 200 and bool(zj) and elapsed < 10, f"{code} {data} {elapsed:.2f}s")
zfinal = wait_job(zj, timeout=60)
zname = (zfinal or {}).get("output")
check("大文件压缩完成", zfinal is not None and zfinal["status"] == "done", str(zfinal))
if zname:
    dl_code, zip_body = get_raw(f"/api/download?name={zname}")
    check("压缩包可流式下载且体积合理",
          dl_code == 200 and len(zip_body) > 1000, f"{dl_code} {len(zip_body)}B")
    import io as _io
    import zipfile as _zipfile
    with _zipfile.ZipFile(_io.BytesIO(zip_body)) as zf:
        inner = zf.read(zf.namelist()[0])
    check("解包后内容与上传字节完全一致", inner == blob,
          f"{len(inner)} vs {len(blob)}")
check("大文件任务结束后上传目录已清理",
      wait_clean(before_uploads), str(upload_dirs()))

print("\n=== 10. 历史 / 预设 / 设置接口 ===")
code, hist = get_json("/api/history?limit=100")
items = (hist or {}).get("items", [])
check("历史接口返回已完成任务", code == 200 and any(
    it.get("source") == csv_name for it in items), str(hist)[:160])
check("历史项带目标与时间", bool(items) and items[0].get("target")
      and items[0].get("finished_at"), str(items[:1]))
check("历史默认只列已结束任务", all(
    it.get("status") in ("done", "failed") for it in items), str(items)[:120])

stats = (hist or {}).get("stats") or {}
check("历史接口给出成功/失败汇总",
      stats.get("total") == len(items)
      and stats.get("done", -1) + stats.get("failed", -1) == stats.get("total"),
      str(stats)[:200])
check("历史统计的类别分布加起来等于失败数",
      sum(k.get("count", 0) for k in stats.get("kinds", []))
      == stats.get("failed"), str(stats.get("kinds"))[:200])
check("历史统计的类别都带本地化标签",
      all(k.get("label") for k in stats.get("kinds", [])), str(stats.get("kinds"))[:200])
code_en, hist_en = get_json("/api/history?limit=100&lang=en")
stats_en = (hist_en or {}).get("stats") or {}
check("历史统计按请求语言渲染标签",
      all(k.get("label") and not k["label"].startswith("history.kind.")
          for k in stats_en.get("kinds", [])), str(stats_en.get("kinds"))[:200])

code, saved = post_json_body("/api/presets", {
    "name": "test-preset", "target": "webp", "quality": 90, "profile": "web",
})
check("预设保存后可读回", code == 200 and any(
    p["name"] == "test-preset" for p in saved.get("presets", [])), str(saved)[:160])
code, deleted = post_json_body("/api/presets/delete", {"name": "test-preset"})
check("预设删除生效", code == 200 and not any(
    p["name"] == "test-preset" for p in deleted.get("presets", [])), str(deleted)[:160])

code, settings = get_json("/api/settings")
# 引擎清单按 id 断言，不数个数：1.39.0 加了 ocr 附加包，之后再加引擎不该让这条挂掉
engine_ids = {e.get("id") for e in settings.get("engines", [])}
required_engines = {"ffmpeg", "unrar", "libreoffice", "ghostscript"}
optional_engines = {"pyarrow", "jxl", "ocr"}
check("设置接口给出输出目录与全部引擎",
      code == 200 and settings.get("output_dir")
      and required_engines <= engine_ids
      and optional_engines <= engine_ids, str(settings)[:200])
lo = next((e for e in settings.get("engines", []) if e.get("id") == "libreoffice"), {})
check("设置接口包含语言包目录与安装状态",
      settings.get("locale_catalog_url")
      and isinstance(settings.get("locale_packs"), list)
      and "locale_require_signature" in settings
      and "locale_auto_update" in settings, str(settings)[:300])
check("LibreOffice 状态含按需安装元数据",
      lo.get("version") and "installable" in lo and "download_mb" in lo
      and "progress" in lo, str(lo)[:200])
jxl = next((e for e in settings.get("engines", []) if e.get("id") == "jxl"), {})
check("JPEG XL 作为可选引擎展示",
      jxl.get("optional") is True and jxl.get("download_mb") == 5
      and "installable" in jxl, str(jxl)[:200])
code, install_state = get_json("/api/engines/install")
check("引擎安装状态接口可查询",
      code == 200 and install_state.get("id") == "libreoffice"
      and install_state.get("state") in ("idle", "done", "failed",
                                         "downloading", "verifying", "extracting"),
      str(install_state)[:200])
code, updated = post_json_body("/api/settings", {"language": "zh"})
check("设置可写回语言并按别名归一化",
      code == 200 and updated.get("language") == "zh-CN", str(updated)[:120])
code, invalid = post_json_body("/api/settings", {"language": "fr-CA"})
check("未注册语言被拒绝", code == 400, str(invalid)[:120])
code, auto = post_json_body("/api/settings", {"language": "auto"})
check("auto 可作为语言设置保存", code == 200 and auto.get("language") == "auto",
      str(auto)[:120])
post_json_body("/api/settings", {"language": "zh-CN"})
code, locales = get_json("/api/locales")
check("语言注册表接口可用",
      code == 200 and any(item.get("code") == "zh-CN" for item in locales.get("languages", [])),
      str(locales)[:200])
en_info = next((item for item in locales.get("languages", [])
                if item.get("code") == "en"), {})
check("语言注册表返回实际覆盖率与缺词数",
      en_info.get("completeness") == 1.0
      and en_info.get("coverage", {}).get("missing") == 0,
      str(en_info)[:200])

class _LocaleCatalogHandler(BaseHTTPRequestHandler):
    payload = b""

    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, fmt, *args) -> None:
        pass

catalog_payload = {
    "schema": 1,
    "name": "test-catalog",
    "locales": [{
        "code": "fr",
        "version": "1.0.0",
        "url": "fr.omniform-locale.zip",
        "sha256": "0" * 64,
        "size": 1024,
    }],
}
_LocaleCatalogHandler.payload = json.dumps(catalog_payload).encode("utf-8")
catalog_server = ThreadingHTTPServer(("127.0.0.1", 0), _LocaleCatalogHandler)
catalog_port = catalog_server.server_address[1]
threading.Thread(target=catalog_server.serve_forever, daemon=True).start()
try:
    code, saved_catalog = post_json_body("/api/settings", {
        "locale_catalog_url":
            f"http://127.0.0.1:{catalog_port}/catalog.json",
        "locale_require_signature": True,
    })
    check("语言包目录地址可保存", code == 200, str(saved_catalog)[:160])
    code, catalog = get_json("/api/locales/catalog")
    first = (catalog.get("locales") or [{}])[0]
    check("在线语言包目录可读取并标注状态",
          code == 200 and catalog.get("require_signature") is True
          and first.get("code") == "fr" and first.get("signed") is False
          and first.get("installed") is False,
          str(catalog)[:240])
    _LocaleCatalogHandler.payload = json.dumps({"schema": 2}).encode("utf-8")
    code, bad_catalog = get_json("/api/locales/catalog")
    check("不支持的目录版本返回本地化错误码",
          code == 400 and bad_catalog.get("error_code") == "locale.catalog_invalid",
          str(bad_catalog)[:160])
finally:
    post_json_body("/api/settings", {"locale_catalog_url": "",
                                     "locale_require_signature": False})
    catalog_server.shutdown()
    catalog_server.server_close()

code, ui_body = get_raw("/locales/en/ui.json")
check("语言包静态路由可读",
      code == 200 and json.loads(ui_body).get("meta.title"), str(ui_body[:120]))
code, alias_body = get_raw("/locales/zh/ui.json")
check("语言别名也能取到语言包",
      code == 200 and json.loads(alias_body).get("meta.title"), str(alias_body[:120]))
code, _ = get_raw("/locales/../src/paths.py")
check("语言包路由不接受路径穿越", code == 404, str(code))

print("\n=== 11. 合并类目标：多图合成 PDF / PDF 合并入口 ===")
code, data = get_json("/api/targets?ext=png&count=1")
check("图片源目标含 pdf（合成 PDF）", code == 200 and "pdf" in data.get("targets", []),
      str(data))
code, data = get_json("/api/targets?ext=pdf&count=1")
check("PDF 源目标含 pdf-merge", code == 200 and "pdf-merge" in data.get("targets", []),
      str(data))

import io as _io  # noqa: E402

from PIL import Image  # noqa: E402

bufs = []
for color in ((200, 30, 30), (30, 160, 80)):
    buf = _io.BytesIO()
    Image.new("RGB", (120, 80), color).save(buf, format="PNG")
    bufs.append(buf.getvalue())

before = upload_dirs()
code, data = post_convert_files(
    [(f"{PREFIX}_合并图1.png", bufs[0]), (f"{PREFIX}_合并图2.png", bufs[1])], "pdf")
jid = data.get("job_id")
check("多图合成 PDF 提交成功", code == 200 and bool(jid), str(data)[:160])
view = wait_job(jid) if jid else None
check("多图合成 PDF 完成", bool(view) and view.get("status") == "done",
      str(view)[:160])
if view and view.get("status") == "done":
    pdf_path = OUT / view["output"]
    check("产物为 PDF 文件", pdf_path.is_file() and pdf_path.suffix == ".pdf",
          str(pdf_path))
    if pdf_path.is_file():
        try:
            import pymupdf
            doc = pymupdf.open(str(pdf_path))
            pages = doc.page_count
            doc.close()
        except ImportError:
            pages = None
        check("合成 PDF 共 2 页", pages == 2, str(pages))
check("合并任务结束后上传临时目录已清理", wait_clean(before), str(upload_dirs()))

# PDF 合并：两个单页 PDF 上传后应得到一个 2 页 PDF
try:
    import pymupdf
    pdf_blobs = []
    for n in (1, 2):
        d = pymupdf.open()
        page = d.new_page()
        page.insert_text((72, 72), f"Web merge {n}", fontsize=18)
        pdf_blobs.append(d.tobytes())
        d.close()
except ImportError:
    pdf_blobs = []

if pdf_blobs:
    before = upload_dirs()
    code, data = post_convert_files(
        [(f"{PREFIX}_合并A.pdf", pdf_blobs[0]),
         (f"{PREFIX}_合并B.pdf", pdf_blobs[1])], "pdf-merge")
    jid = data.get("job_id")
    view = wait_job(jid) if jid else None
    check("Web PDF 合并完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        merged_path = OUT / view["output"]
        doc = pymupdf.open(str(merged_path))
        pages = doc.page_count
        doc.close()
        check("Web 合并 PDF 共 2 页", pages == 2, str(pages))
    check("合并 PDF 上传目录已清理", wait_clean(before), str(upload_dirs()))

# 文档提取文本：pdf 上传后目标选 txt
code, data = get_json("/api/targets?ext=pdf&count=1")
check("PDF 目标列表含 txt", code == 200 and "txt" in data.get("targets", []), str(data))
if pdf_blobs:
    before = upload_dirs()
    code, data, _ = post_convert(f"{PREFIX}_提文本.pdf", pdf_blobs[0], "txt")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 提取文本完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        txt_path = OUT / view["output"]
        text = txt_path.read_text(encoding="utf-8") if txt_path.is_file() else ""
        check("提取文本内容正确", "Web merge 1" in text, repr(text[:80]))
    check("提取文本后上传目录已清理", wait_clean(before), str(upload_dirs()))

# PDF → PPTX / XLSX / EPUB：目标应出现在 Web 目标列表，并能经异步接口真正产出
code, data = get_json("/api/targets?ext=pdf&count=1")
pdf_targets = set(data.get("targets", [])) if code == 200 else set()
check("PDF 目标列表含 pptx / xlsx / epub",
      {"pptx", "xlsx", "epub"} <= pdf_targets, str(pdf_targets))

if pdf_blobs:
    before = upload_dirs()
    code, data, _ = post_convert(f"{PREFIX}_转PPTX.pdf", pdf_blobs[0], "pptx")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 转 PPTX 完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        pptx_path = OUT / view["output"]
        slides = 0
        if pptx_path.is_file():
            from pptx import Presentation
            prs = Presentation(str(pptx_path))
            slides = len(prs.slides)
        check("Web PPTX 页数与 PDF 一致", slides == 1, str(slides))
    check("PDF 转 PPTX 后上传目录已清理", wait_clean(before), str(upload_dirs()))

    before = upload_dirs()
    code, data, _ = post_convert(f"{PREFIX}_转EPUB.pdf", pdf_blobs[0], "epub")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 转 EPUB 完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    epub_path = None
    if view and view.get("status") == "done":
        epub_path = OUT / view["output"]
        import zipfile
        names = []
        if epub_path.is_file():
            with zipfile.ZipFile(epub_path) as zf:
                names = zf.namelist()
        check("Web EPUB 结构完整",
              epub_path.is_file() and "mimetype" in names
              and "OEBPS/content.opf" in names,
              str(names[:6]))
    check("PDF 转 EPUB 后上传目录已清理", wait_clean(before), str(upload_dirs()))

    # EPUB 反向上传：目标列表与 EPUB → Markdown 都应走同一条 Web 路由
    code, data = get_json("/api/targets?ext=epub&count=1")
    epub_targets = set(data.get("targets", [])) if code == 200 else set()
    check("EPUB 目标列表含 html / md / txt / pdf / docx",
          {"html", "md", "txt", "pdf", "docx"} <= epub_targets,
          str(epub_targets))
    if epub_path and epub_path.is_file():
        before = upload_dirs()
        code, data, _ = post_convert(
            f"{PREFIX}_回读.epub", epub_path.read_bytes(), "md"
        )
        view = wait_job(data.get("job_id")) if data.get("job_id") else None
        check("Web EPUB 转 Markdown 完成",
              code == 200 and bool(view) and view.get("status") == "done",
              str(view or data)[:160])
        if view and view.get("status") == "done":
            md_path = OUT / view["output"]
            md = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
            check("Web EPUB 回读内容正确",
                  "Web" in md and "merge 1" in md, repr(md[:120]))
        check("EPUB 回读后上传目录已清理", wait_clean(before), str(upload_dirs()))

# 带边框表格的 PDF：PDF → XLSX 应识别表头和数据
try:
    import pymupdf as _mu
    table_pdf = TMP / f"{PREFIX}_表格.pdf"
    d = _mu.open()
    page = d.new_page()
    rows = [["Name", "Score"], ["Alice", "88"], ["Bob", "95"]]
    x0, y0, cw, rh = 72, 72, 110, 26
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            rect = _mu.Rect(x0 + c * cw, y0 + r * rh,
                            x0 + (c + 1) * cw, y0 + (r + 1) * rh)
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            page.insert_text((rect.x0 + 8, rect.y0 + 18), text,
                             fontsize=12, fontname="helv")
    table_bytes = d.tobytes()
    d.close()
    check("生成带表格的测试 PDF", bool(table_bytes), str(len(table_bytes)))

    before = upload_dirs()
    code, data, _ = post_convert(f"{PREFIX}_转XLSX.pdf", table_bytes, "xlsx")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 转 XLSX 完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        xlsx_path = OUT / view["output"]
        values = []
        if xlsx_path.is_file():
            from openpyxl import load_workbook
            wb = load_workbook(str(xlsx_path), read_only=True)
            ws = wb.worksheets[0]
            values = [list(row) for row in ws.iter_rows(values_only=True)]
            wb.close()
        check("Web XLSX 表头正确",
              values and values[0][:2] == ["Name", "Score"], str(values[:2]))
        check("Web XLSX 数据正确",
              len(values) >= 3 and values[1][0] == "Alice"
              and str(values[1][1]) == "88",
              str(values[:3]))
    check("PDF 转 XLSX 后上传目录已清理", wait_clean(before), str(upload_dirs()))
except ImportError:
    check("Web PDF 转 XLSX 环境可用（pymupdf/openpyxl）", False, "缺少依赖")

# 视频 → GIF：gif 默认是图片目标，源为视频时必须解析成 MEDIA 目标
gif_src = TMP / f"{PREFIX}_gif_src.mp4"
r = subprocess.run([
    str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
    "-f", "lavfi", "-i", "testsrc=duration=1.5:size=240x180:rate=15",
    "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-shortest", str(gif_src),
], capture_output=True, text=True, timeout=120,
   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
if r.returncode == 0:
    code, data, _ = post_convert(f"{PREFIX}_转gif.mp4", gif_src.read_bytes(), "gif")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 视频转 GIF 完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        gif_path = OUT / view["output"]
        check("产物为 .gif", gif_path.suffix == ".gif" and gif_path.is_file(),
              str(gif_path))
        with Image.open(gif_path) as im:
            frames, size = im.n_frames, im.size
        check("Web GIF 多帧且宽 480", frames >= 15 and size[0] == 480,
              f"{frames} {size}")
    code, data, _ = post_convert(
        f"{PREFIX}_转帧.mp4", gif_src.read_bytes(), "frame",
        extra_fields={"frame_at": "1"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 视频抽帧完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        frame_path = OUT / view["output"]
        check("Web 抽帧产物为 -帧.png",
              frame_path.suffix == ".png" and frame_path.name.endswith("-帧.png")
              and frame_path.is_file(), str(frame_path))
        with Image.open(frame_path) as im:
            check("Web 抽帧尺寸 240×180", im.size == (240, 180), str(im.size))

    code, data, _ = post_convert(
        f"{PREFIX}_序列.mp4", gif_src.read_bytes(), "frames",
        extra_fields={"frame_count": "4"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 均匀抽帧完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        seq_dir = OUT / view["output"]
        files = sorted(seq_dir.glob("frame-*.png")) if seq_dir.is_dir() else []
        check("Web 序列产物为 4 张 PNG",
              seq_dir.is_dir() and len(files) == 4, str(seq_dir))

    code, data, _ = post_convert(
        f"{PREFIX}_拼版.mp4", gif_src.read_bytes(), "storyboard",
        extra_fields={"frame_count": "4", "frame_columns": "2"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 缩略图拼版完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        sheet = OUT / view["output"]
        check("Web 拼版产物为 -缩略图.png",
              sheet.is_file() and sheet.name.endswith("-缩略图.png"), str(sheet))
        with Image.open(sheet) as im:
            check("Web 拼版 2 列宽 684", im.size[0] == 684, str(im.size))

    srt_bytes = "1\n00:00:00,000 --> 00:00:01,500\n网页烧录字幕\n".encode()
    before = upload_dirs()
    code, data, _ = post_convert(
        f"{PREFIX}_烧字幕.mp4", gif_src.read_bytes(), "mp4",
        subtitle=("网页字幕.srt", srt_bytes),
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 字幕烧录完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        check("烧录产物为 mp4 且存在",
              (OUT / view["output"]).suffix == ".mp4" and (OUT / view["output"]).is_file(),
              str(view["output"]))
    check("字幕上传目录被清理", wait_clean(before), str(upload_dirs() - before))

    code, data, _ = post_convert(
        f"{PREFIX}_坏字幕.mp4", gif_src.read_bytes(), "mp4",
        subtitle=("字幕.txt", b"not a subtitle"),
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 字幕扩展名不支持给中文原因",
          bool(view) and view.get("status") == "failed"
          and "仅支持" in view.get("error", ""), str(view)[:160])

print("\n=== 14. 音频响度标准化 ===")
code, page = 0, ""
try:
    conn = _conn()
    conn.request("GET", "/")
    resp = conn.getresponse()
    page = resp.read().decode("utf-8", "replace")
    code = resp.status
finally:
    conn.close()
check("设置区含音量标准化开关", code == 200 and 'id="loudnorm"' in page, str(code))
check("开关有中文标签", "音量标准化" in page, "")

quiet_mp3 = TMP / f"{PREFIX}_quiet.mp3"
r = subprocess.run([
    str(FFMPEG), "-hide_banner", "-loglevel", "error", "-y",
    "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
    "-af", "volume=0.08", "-c:a", "libmp3lame", str(quiet_mp3),
], capture_output=True, text=True, timeout=120,
   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
check("生成偏轻测试音频", r.returncode == 0 and quiet_mp3.is_file(), r.stderr[:120])

code, data, _ = post_convert(f"{PREFIX}_quiet.mp3", quiet_mp3.read_bytes(),
                             "m4a", extra_fields={"loudnorm": "1"})
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web 音频标准化完成",
      code == 200 and bool(view) and view.get("status") == "done",
      str(view or data)[:160])
if view and view.get("status") == "done":
    out = OUT / view["output"]
    r = subprocess.run([
        str(FFMPEG), "-hide_banner", "-nostdin", "-i", str(out),
        "-map", "0:a:0",
        "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
        "-f", "null", "-",
    ], capture_output=True, text=True, encoding="utf-8", errors="replace")
    blocks = [b for b in (r.stderr or "").split("{") if '"input_i"' in b]
    lufs = None
    if blocks:
        try:
            lufs = float(json.loads("{" + blocks[-1].split("}")[0] + "}")["input_i"])
        except (ValueError, KeyError):
            lufs = None
    check("Web 产物响度贴近 -16 LUFS",
          lufs is not None and abs(lufs + 16) <= 1.5, str(lufs))

print("\n=== 15. 音视频截取片段 ===")
code, page = 0, ""
try:
    conn = _conn()
    conn.request("GET", "/")
    resp = conn.getresponse()
    page = resp.read().decode("utf-8", "replace")
    code = resp.status
finally:
    conn.close()
check("界面含起止秒输入", code == 200 and 'id="trimStart"' in page
      and 'id="trimEnd"' in page, str(code))
check("输入框有中文说明", "截取片段" in page and "留空为整段" in page, "")

if gif_src.is_file():
    code, data, _ = post_convert(f"{PREFIX}_截取.mp4", gif_src.read_bytes(),
                                 "mkv", extra_fields={
                                     "trim_start": "0.5", "trim_end": "1.5",
                                 })
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 截取转换完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        out = OUT / view["output"]
        r = subprocess.run([
            str(FFPROBE), "-v", "error", "-show_entries", "format=duration",
            "-of", "json", str(out),
        ], capture_output=True, text=True, timeout=30,
           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        got = 0.0
        try:
            got = float(json.loads(r.stdout)["format"]["duration"])
        except (ValueError, KeyError):
            got = 0.0
        check("Web 片段时长约 1 秒", abs(got - 1.0) <= 0.2, f"{got:.2f}")

print("\n=== 16. 图片长边缩放 ===")
code, page = 0, ""
try:
    conn = _conn()
    conn.request("GET", "/")
    resp = conn.getresponse()
    page = resp.read().decode("utf-8", "replace")
    code = resp.status
finally:
    conn.close()
check("界面含长边像素输入", code == 200 and 'id="maxEdge"' in page, str(code))
check("输入框有中文说明", "长边像素" in page, "")

resize_src = TMP / f"{PREFIX}_big.png"
Image.new("RGB", (640, 480), (40, 110, 210)).save(resize_src)
code, data, _ = post_convert(f"{PREFIX}_big.png", resize_src.read_bytes(), "jpg",
                             extra_fields={"max_edge": "160"})
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web 缩放转换完成",
      code == 200 and bool(view) and view.get("status") == "done",
      str(view or data)[:160])
if view and view.get("status") == "done":
    with Image.open(OUT / view["output"]) as im:
        size = im.size
    check("Web 产物缩放到 160×120", size == (160, 120), str(size))

print("\n=== 17. 视频转动图 WebP ===")
code, data = get_json("/api/targets?ext=mp4&count=1")
check("视频目标列表含 webp", code == 200 and "webp" in data.get("targets", []),
      str(data)[:120])
check("视频目标列表含 frames/storyboard",
      code == 200 and {"frames", "storyboard"} <= set(data.get("targets", [])),
      str(data)[:160])

if gif_src.is_file():
    code, data, _ = post_convert(f"{PREFIX}_转webp.mp4", gif_src.read_bytes(), "webp")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 视频转 WebP 完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        with Image.open(OUT / view["output"]) as im:
            frames, size, fmt = im.n_frames, im.size, im.format
        check("Web 产物为多帧 WebP 且宽 480",
              fmt == "WEBP" and frames >= 15 and size[0] == 480,
              f"{fmt} {frames} {size}")

print("\n=== 18. PDF 页码范围提取 ===")
code, data = get_json("/api/targets?ext=pdf&count=1")
check("PDF 目标列表含 pdf-range",
      code == 200 and "pdf-range" in data.get("targets", []), str(data)[:160])

try:
    import pymupdf
    d = pymupdf.open()
    for n in (1, 2):
        page = d.new_page()
        page.insert_text((72, 72), f"Range {n}", fontsize=18)
    range_blob = d.tobytes()
    d.close()
except ImportError:
    range_blob = b""

if range_blob:
    before = upload_dirs()
    code, data, _ = post_convert(f"{PREFIX}_范围.pdf", range_blob, "pdf-range",
                                 extra_fields={"pages": "2"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 页码范围提取完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        out_path = OUT / view["output"]
        doc = pymupdf.open(str(out_path))
        pages, text = doc.page_count, "".join(p.get_text() for p in doc)
        doc.close()
        check("Web 提取产物为 1 页且只含第 2 页",
              pages == 1 and "Range 2" in text and "Range 1" not in text,
              f"{pages} {text[:40]}")
        check("Web 提取产物命名为 -提取.pdf",
              out_path.name == f"{PREFIX}_范围-提取.pdf", out_path.name)
    check("提取后上传目录已清理", wait_clean(before), str(upload_dirs()))

    code, data, _ = post_convert(f"{PREFIX}_越界.pdf", range_blob, "pdf-range",
                                 extra_fields={"pages": "9"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 越界页码返回可读错误",
          bool(view) and view.get("status") == "failed"
          and "超出范围" in view.get("error", ""), str(view)[:160])

print("\n=== 19. 图片转 ICO 图标 ===")
code, data = get_json("/api/targets?ext=png&count=1")
check("图片目标列表含 ico", code == 200 and "ico" in data.get("targets", []),
      str(data)[:160])

buf = _io.BytesIO()
Image.new("RGBA", (300, 200), (30, 120, 200, 180)).save(buf, format="PNG")
code, data, _ = post_convert(f"{PREFIX}_图标.png", buf.getvalue(), "ico")
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web PNG 转 ICO 完成",
      code == 200 and bool(view) and view.get("status") == "done",
      str(view or data)[:160])
if view and view.get("status") == "done":
    ico_path = OUT / view["output"]
    with Image.open(ico_path) as im:
        fmt, size, sizes = im.format, im.size, set(im.info.get("sizes", []))
    check("Web 产物为多尺寸 ICO",
          fmt == "ICO" and size == (256, 256)
          and {(16, 16), (32, 32), (48, 48), (256, 256)} <= sizes,
          f"{fmt} {size} {sorted(sizes)}")
    code, data = get_json("/api/targets?ext=ico&count=1")
    check("ICO 可作为源转其他图片",
          code == 200 and "png" in data.get("targets", [])
          and "ico" in data.get("targets", []), str(data)[:160])

print("\n=== 19b. JPEG XL（可选 pillow-jxl-plugin）===")
if jxl_available():
    code, data = get_json("/api/targets?ext=png&count=1")
    check("PNG 目标列表含 jxl",
          code == 200 and "jxl" in data.get("targets", []), str(data)[:160])
    buf = io.BytesIO()
    Image.new("RGBA", (40, 30), (30, 180, 120, 200)).save(buf, format="PNG")
    code, data, _ = post_convert(f"{PREFIX}_jxl.png", buf.getvalue(), "jxl")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PNG 转 JXL 完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:200])
    if view and view.get("status") == "done":
        out_path = OUT / view["output"]
        ok = out_path.is_file()
        head = out_path.read_bytes()[:12] if ok else b""
        check("Web JXL 产物与魔数",
              ok and (head[:2] == b"\xff\x0a"
                      or head == b"\x00\x00\x00\x0cJXL \r\n\x87\n"),
              f"{out_path} {head.hex()}")
        if ok:
            code, data, _ = post_convert(f"{PREFIX}_jxl_src.jxl",
                                         out_path.read_bytes(), "png")
            view2 = wait_job(data.get("job_id")) if data.get("job_id") else None
            check("Web JXL 作为源转 PNG 完成",
                  code == 200 and bool(view2) and view2.get("status") == "done",
                  str(view2 or data)[:200])
else:
    print("  [跳过] pillow-jxl-plugin 未安装，跳过 JPEG XL Web 用例")

print("\n=== 19c. HDR / EXR 高动态范围图片 ===")
code, data = get_json("/api/targets?ext=png&count=1")
check("PNG 目标列表含 exr / hdr",
      code == 200 and {"exr", "hdr"} <= set(data.get("targets", [])),
      str(data)[:160])

_buf = _io.BytesIO()
Image.new("RGB", (40, 30), (20, 100, 200)).save(_buf, format="PNG")
for _ext, _magic in (("exr", b"v/1\x01"), ("hdr", b"#?RADIANCE")):
    code, data, _ = post_convert(f"{PREFIX}_hdr.png", _buf.getvalue(), _ext)
    _view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check(f"Web PNG 转 {_ext.upper()} 完成",
          code == 200 and bool(_view) and _view.get("status") == "done",
          str(_view or data)[:200])
    if _view and _view.get("status") == "done":
        _path = OUT / _view["output"]
        _head = _path.read_bytes()[:12] if _path.is_file() else b""
        check(f"Web {_ext.upper()} 产物魔数",
              _path.is_file() and _head.startswith(_magic), f"{_path} {_head!r}")
        if _ext == "exr" and _path.is_file():
            code, data, _ = post_convert(f"{PREFIX}_exr_src.exr",
                                         _path.read_bytes(), "png")
            _view2 = wait_job(data.get("job_id")) if data.get("job_id") else None
            check("Web EXR 作为源转 PNG 完成",
                  code == 200 and bool(_view2) and _view2.get("status") == "done",
                  str(_view2 or data)[:200])

print("\n=== 19d. DSD (DSF) / APE 只读音频源 ===")
code, data = get_json("/api/targets?ext=dsf&count=1")
check("DSF 目标含 flac 且不含 dsf",
      code == 200 and "flac" in data.get("targets", [])
      and "dsf" not in data.get("targets", []), str(data)[:160])
code, data = get_json("/api/targets?ext=ape&count=1")
check("APE 目标含 flac 且不含 ape",
      code == 200 and "flac" in data.get("targets", [])
      and "ape" not in data.get("targets", []), str(data)[:160])
code, data, _ = post_convert(f"{PREFIX}_dsd.dsf", make_dsf_bytes(), "flac")
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web DSF 转 FLAC 完成",
      code == 200 and bool(view) and view.get("status") == "done",
      str(view or data)[:200])
if view and view.get("status") == "done":
    info = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=sample_rate", "-of", "default=nw=1:nk=1",
         str(OUT / view["output"])],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30,
    ).stdout.strip()
    check("Web DSF 产物采样率为 88.2kHz", info == "88200", info)

print("\n=== 19e. ALAC 无损音频输出 ===")
code, data = get_json("/api/targets?ext=mp3&count=1")
check("音频目标含 alac",
      code == 200 and "alac" in data.get("targets", []), str(data)[:160])
code, data, _ = post_convert(f"{PREFIX}_quiet.mp3", quiet_mp3.read_bytes(), "alac")
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web MP3 转 ALAC 完成",
      code == 200 and bool(view) and view.get("status") == "done"
      and str(view.get("output", "")).endswith(".m4a"),
      str(view or data)[:200])
if view and view.get("status") == "done":
    codec = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1",
         str(OUT / view["output"])],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30,
    ).stdout.strip()
    check("Web ALAC 产物编码为 alac", codec == "alac", codec)

print("\n=== 20. PDF 提取内嵌图片 ===")
code, data = get_json("/api/targets?ext=pdf&count=1")
check("PDF 目标列表含 pdf-images",
      code == 200 and "pdf-images" in data.get("targets", []), str(data)[:160])

pic_buf = _io.BytesIO()
Image.new("RGB", (140, 90), (220, 60, 60)).save(pic_buf, format="PNG")
try:
    import pymupdf
    d = pymupdf.open()
    page = d.new_page()
    page.insert_image(pymupdf.Rect(40, 40, 180, 130), stream=pic_buf.getvalue())
    pic_pdf_blob = d.tobytes()
    d.close()
except ImportError:
    pic_pdf_blob = b""

if pic_pdf_blob:
    before = upload_dirs()
    code, data, _ = post_convert(f"{PREFIX}_带图.pdf", pic_pdf_blob, "pdf-images")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 提取内嵌图片完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        out_dir = OUT / view["output"]
        files = sorted(out_dir.glob("*")) if out_dir.is_dir() else []
        check("Web 产物为含图片的目录", len(files) >= 1,
              str([p.name for p in files]))
        if files:
            with Image.open(files[0]) as im:
                check("Web 导出图片可读", im.size == (140, 90), str(im.size))
    check("提取图片后上传目录已清理", wait_clean(before), str(upload_dirs()))

print("\n=== 21. 表格导出 Markdown ===")
code, data = get_json("/api/targets?ext=csv&count=1")
check("CSV 目标列表含 md", code == 200 and "md" in data.get("targets", []),
      str(data)[:160])

csv_blob = "名称,数量\nA|B,3\n".encode()
code, data, _ = post_convert(f"{PREFIX}_表格.csv", csv_blob, "md")
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web CSV 转 Markdown 完成",
      code == 200 and bool(view) and view.get("status") == "done",
      str(view or data)[:160])
if view and view.get("status") == "done":
    md_path = OUT / view["output"]
    md_text = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
    check("Web Markdown 表头与转义正确",
          md_text.startswith("| 名称 | 数量 |") and "A\\|B" in md_text,
          repr(md_text[:100]))

code, data = get_json("/api/targets?ext=csv&count=1")
check("CSV 目标列表含 html", code == 200 and "html" in data.get("targets", []),
      str(data)[:160])
code, data, _ = post_convert(f"{PREFIX}_表格HTML.csv", csv_blob, "html")
html_view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web CSV 转 HTML 完成",
      code == 200 and bool(html_view) and html_view.get("status") == "done",
      str(html_view or data)[:160])
if html_view and html_view.get("status") == "done":
    html_text = (OUT / html_view["output"]).read_text(encoding="utf-8")
    check("Web HTML 表格是完整文档且已转义",
          html_text.startswith("<!doctype html>") and "<table>" in html_text
          and "<th>名称</th>" in html_text and "A|B" in html_text,
          html_text[:160])

print("\n=== 22. PDF 页面旋转 ===")
code, data = get_json("/api/targets?ext=pdf&count=1")
check("PDF 目标列表含 pdf-rotate",
      code == 200 and "pdf-rotate" in data.get("targets", []), str(data)[:160])

if pdf_blobs:
    code, data, _ = post_convert(f"{PREFIX}_旋转.pdf", pdf_blobs[0], "pdf-rotate",
                                 extra_fields={"rotate": "180"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 旋转完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        rot_path = OUT / view["output"]
        doc = pymupdf.open(str(rot_path))
        rotation = doc[0].rotation
        doc.close()
        check("Web 旋转产物为 180° 且命名 -旋转.pdf",
              rotation == 180 and rot_path.name == f"{PREFIX}_旋转-旋转.pdf",
              f"{rotation} {rot_path.name}")

    code, data, _ = post_convert(f"{PREFIX}_错角度.pdf", pdf_blobs[0], "pdf-rotate",
                                 extra_fields={"rotate": "45"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 非法旋转角度返回可读错误且带错误码与类别",
          bool(view) and view.get("status") == "failed"
          and "90、180 或 270" in view.get("error", "")
          and view.get("error_code") == "param.rotate_choices"
          and view.get("error_kind") == "input"
          and bool(view.get("error_kind_text")), str(view)[:200])
    check("失败任务给出耗时与可粘贴的诊断串",
          bool(view) and isinstance(view.get("duration"), (int, float))
          and view["duration"] >= 0
          and "code=param.rotate_choices" in (view.get("diagnostics") or "")
          and 'params={"value":"45"}' in (view.get("diagnostics") or ""),
          str({k: view.get(k) for k in ("status", "duration", "diagnostics")})[:300])

print("\n=== 23. PDF 无损压缩 ===")
code, data = get_json("/api/targets?ext=pdf&count=1")
check("PDF 目标列表含 pdf-compress",
      code == 200 and "pdf-compress" in data.get("targets", []), str(data)[:160])

if pdf_blobs:
    code, data, _ = post_convert(f"{PREFIX}_压缩.pdf", pdf_blobs[0], "pdf-compress")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 压缩完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        comp_path = OUT / view["output"]
        doc = pymupdf.open(str(comp_path))
        pages = doc.page_count
        doc.close()
        check("Web 压缩产物命名 -压缩.pdf 且页数不变",
              comp_path.name == f"{PREFIX}_压缩-压缩.pdf" and pages == 1,
              f"{comp_path.name} {pages}")

print("\n=== 23a. 产物命名跟随请求语言 ===")
if pdf_blobs:
    for lang, suffix in (("en", "-compressed.pdf"), ("ar", "-ضغط.pdf")):
        code, data, _ = post_convert(
            f"{PREFIX}_命名_{lang}.pdf", pdf_blobs[0], "pdf-compress", lang=lang)
        view = wait_job(data.get("job_id")) if data.get("job_id") else None
        check(f"Web {lang} 产物后缀为 {suffix}",
              code == 200 and bool(view) and view.get("status") == "done"
              and str(view.get("output", "")).endswith(suffix),
              str(view or data)[:180])

print("\n=== 23b. PDF 解密 / 裁剪 / 水印 ===")
code, data = get_json("/api/targets?ext=pdf&count=1")
check("PDF 目标列表含解密/裁剪/水印",
      code == 200 and {"pdf-decrypt", "pdf-crop", "pdf-watermark"}
      <= set(data.get("targets", [])), str(data)[:200])

if pdf_blobs:
    src_doc = pymupdf.open(stream=pdf_blobs[0], filetype="pdf")
    try:
        locked_blob = src_doc.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="owner", user_pw="web-secret",
        )
    finally:
        src_doc.close()

    code, data, _ = post_convert(f"{PREFIX}_网页加密.pdf", locked_blob,
                                 "pdf-decrypt",
                                 extra_fields={"password": "web-secret"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 解密完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        dec_path = OUT / view["output"]
        doc = pymupdf.open(str(dec_path))
        try:
            check("Web 解密产物命名 -解密.pdf 且无密码",
                  dec_path.name == f"{PREFIX}_网页加密-解密.pdf"
                  and not doc.needs_pass, f"{dec_path.name} {doc.needs_pass}")
        finally:
            doc.close()

    code, data, _ = post_convert(f"{PREFIX}_裁剪.pdf", pdf_blobs[0], "pdf-crop",
                                 extra_fields={"crop": "10"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 裁剪完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        crop_path = OUT / view["output"]
        doc = pymupdf.open(str(crop_path))
        try:
            rect = doc[0].rect
        finally:
            doc.close()
        check("Web 裁剪产物命名 -裁剪.pdf 且尺寸收窄",
              crop_path.name == f"{PREFIX}_裁剪-裁剪.pdf"
              and rect.width < 595 and rect.height < 842,
              f"{crop_path.name} {rect}")

    code, data, _ = post_convert(f"{PREFIX}_水印.pdf", pdf_blobs[0],
                                 "pdf-watermark",
                                 extra_fields={"watermark": "内部资料"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 水印完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        mark_path = OUT / view["output"]
        doc = pymupdf.open(str(mark_path))
        try:
            text = doc[0].get_text()
        finally:
            doc.close()
        check("Web 水印产物命名 -水印.pdf 且含文字",
              mark_path.name == f"{PREFIX}_水印-水印.pdf" and "内部资料" in text,
              mark_path.name)

print("\n=== 23c. PDF 插入其他 PDF 页面 ===")
code, data = get_json("/api/targets?ext=pdf&count=1")
check("PDF 目标列表含 pdf-insert",
      code == 200 and "pdf-insert" in data.get("targets", []), str(data)[:200])

if pdf_blobs:
    extra_doc = pymupdf.open()
    try:
        for i in (1, 2):
            page = extra_doc.new_page(width=300, height=200)
            page.insert_text((40, 80), f"WEB-INS-{i}", fontsize=20)
        extra_blob = extra_doc.tobytes()
    finally:
        extra_doc.close()

    code, data = post_convert_files(
        [(f"{PREFIX}_底稿.pdf", pdf_blobs[0]),
         (f"{PREFIX}_附页.pdf", extra_blob)],
        "pdf-insert", extra_fields={"at": "0"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 插入完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:160])
    if view and view.get("status") == "done":
        ins_path = OUT / view["output"]
        doc = pymupdf.open(str(ins_path))
        try:
            count = doc.page_count
            text = doc[0].get_text()
        finally:
            doc.close()
        check("Web 插入产物命名 -插入.pdf 且插到最前",
              ins_path.name == f"{PREFIX}_底稿-插入.pdf"
              and count == 3 and "WEB-INS-1" in text,
              f"{ins_path.name} {count}")

print("\n=== 24. 目标不可达的中文原因 ===")
if pdf_blobs:
    code, data, _ = post_convert(f"{PREFIX}_不可达.pdf", pdf_blobs[0], "ico")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 不可达目标返回可读失败",
          bool(view) and view.get("status") == "failed"
          and "没有可用转换路径" in view.get("error", ""),
          str(view or data)[:200])
    check("Web 原因带当前跳数上限",
          bool(view) and "已检查最多 3 跳" in view.get("error", ""),
          str(view or data)[:200])

print("\n=== 25. 后端错误本地化 ===")
code, en_unknown = get_json("/api/job?id=no-such-job", lang="en")
check("英文请求返回英文未知任务",
      code == 404
      and en_unknown.get("error") == "Task not found or already cleaned up"
      and en_unknown.get("error_code") == "http.unknown_job",
      str(en_unknown))
code, zh_unknown = get_json("/api/job?id=no-such-job&lang=zh")
check("查询参数可覆盖请求语言",
      code == 404
      and zh_unknown.get("error") == "任务不存在或已被清理"
      and zh_unknown.get("error_code") == "http.unknown_job",
      str(zh_unknown))
code, bad_lang = post_json_body("/api/settings", {"language": "fr-CA"},
                                lang="en")
check("设置接口英文返回不支持语言",
      code == 400
      and bad_lang.get("error") == "Unsupported language: fr-CA"
      and bad_lang.get("error_code") == "http.unsupported_language",
      str(bad_lang))
code, bad_target, _ = post_convert(
    f"{PREFIX}_en_bad.csv", b"a\n1\n", "xyz", lang="en")
check("上传接口英文返回不支持目标",
      code == 200
      and bad_target.get("error") == "Converting to XYZ is not supported yet"
      and bad_target.get("error_code") == "http.unsupported_target",
      str(bad_target)[:200])
if pdf_blobs:
    code, route_data, _ = post_convert(
        f"{PREFIX}_en_route.pdf", pdf_blobs[0], "ico", lang="en")
    route_view = (wait_job(route_data.get("job_id"), lang="en")
                  if route_data.get("job_id") else None)
    check("任务路由失败返回英文原因与错误码",
          bool(route_view) and route_view.get("status") == "failed"
          and route_view.get("error_code") == "route.no_path"
          and "no conversion path was found" in route_view.get("error", ""),
          str(route_view or route_data)[:220])

print("\n=== 26. Web 新建 PDF 表单 ===")
if pdf_blobs:
    web_spec = {
        "page": 1,
        "fields": [
            {"name": "姓名", "type": "text", "rect": [72, 120, 200, 24],
             "label": "姓名", "value": "张三", "font_size": 12},
            {"name": "性别", "type": "radio", "rect": [72, 200, 240, 20],
             "options": ["男", "女"], "value": "女"},
        ],
    }
    code, data, _ = post_convert(
        f"{PREFIX}_表单底稿.pdf", pdf_blobs[0], "pdf-form-create",
        extra_fields={"form_spec": json.dumps(web_spec, ensure_ascii=False)},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 新建表单完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    form_name = (view or {}).get("output")
    check("Web 新建表单产物命名带 -新建表单",
          bool(form_name) and form_name.endswith("-新建表单.pdf"), str(form_name))
    if form_name:
        from urllib.parse import quote

        dl_code, dl_body = get_raw(
            f"/api/download?name={quote(form_name)}"
        )
        check("Web 新建表单产物可下载且含 AcroForm",
              dl_code == 200 and b"/AcroForm" in dl_body,
              f"{dl_code} / {len(dl_body)}B")
    narrow_spec = {"page": 1, "fields": [
        {"name": "性别", "type": "radio", "rect": [72, 200, 16, 16],
         "options": ["男", "女"]}]}
    code, data, _ = post_convert(
        f"{PREFIX}_表单过窄.pdf", pdf_blobs[0], "pdf-form-create",
        extra_fields={"form_spec": json.dumps(narrow_spec, ensure_ascii=False)},
    )
    narrow_view = (wait_job(data.get("job_id"))
                   if data.get("job_id") else None)
    check("Web 表单规格过窄返回可读原因",
          bool(narrow_view) and narrow_view.get("status") == "failed"
          and "rect 太窄" in narrow_view.get("error", ""),
          str(narrow_view or data)[:220])

print("\n=== 27. Web PDF 信息 / 元数据 / 盖章 ===")
if pdf_blobs:
    from urllib.parse import quote

    import pymupdf

    def download_json(name: str):
        code, body = get_raw(f"/api/download?name={quote(name)}")
        return code, body

    code, data, _ = post_convert(f"{PREFIX}_信息.pdf", pdf_blobs[0], "pdf-info")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-info 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    info_name = (view or {}).get("output") or ""
    check("Web pdf-info 产物命名带 -PDF信息",
          info_name.endswith("-PDF信息.json"), info_name)
    if info_name:
        dl_code, dl_body = download_json(info_name)
        web_info = json.loads(dl_body.decode("utf-8")) if dl_code == 200 else {}
        check("Web pdf-info 内容可读回",
              web_info.get("pages") == 1 and web_info.get("has_text") is True,
              str(web_info)[:200])

    code, data, _ = post_convert(
        f"{PREFIX}_元数据.pdf", pdf_blobs[0], "pdf-metadata",
        extra_fields={"meta": "title=网页标题\nauthor=王五"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-metadata 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    meta_name = (view or {}).get("output") or ""
    check("Web pdf-metadata 产物命名带 -元数据",
          meta_name.endswith("-元数据.pdf"), meta_name)
    if meta_name:
        dl_code, dl_body = download_json(meta_name)
        pymupdf_meta = {}
        if dl_code == 200:
            tmp_pdf = TMP / f"{PREFIX}_meta_dl.pdf"
            tmp_pdf.write_bytes(dl_body)
            doc = pymupdf.open(tmp_pdf)
            pymupdf_meta = doc.metadata or {}
            doc.close()
        check("Web 元数据写入可读回",
              pymupdf_meta.get("title") == "网页标题"
              and pymupdf_meta.get("author") == "王五",
              f"{dl_code} {pymupdf_meta}")

    code, data, _ = post_convert(
        f"{PREFIX}_坏键.pdf", pdf_blobs[0], "pdf-metadata",
        extra_fields={"meta": "format=PDF 2.0"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 元数据未知键返回可读原因",
          bool(view) and view.get("status") == "failed"
          and "不支持的元数据键" in view.get("error", ""),
          str(view or data)[:220])

    code, data, _ = post_convert(
        f"{PREFIX}_盖章.pdf", pdf_blobs[0], "pdf-stamp",
        extra_fields={"stamp_text": "网页盖章", "stamp_at": "20,40"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-stamp 文字完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    stamp_name = (view or {}).get("output") or ""
    check("Web pdf-stamp 产物命名带 -盖章",
          stamp_name.endswith("-盖章.pdf"), stamp_name)
    if stamp_name:
        dl_code, dl_body = download_json(stamp_name)
        text_ok = False
        if dl_code == 200:
            tmp_pdf = TMP / f"{PREFIX}_stamp_dl.pdf"
            tmp_pdf.write_bytes(dl_body)
            doc = pymupdf.open(tmp_pdf)
            text_ok = "网页盖章" in doc[0].get_text()
            doc.close()
        check("Web 盖章文字已落到页面上", text_ok, f"{dl_code}")

    try:
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGBA", (300, 100), (200, 30, 40, 255)).save(buf, format="PNG")
        seal_bytes = buf.getvalue()
    except ImportError:
        seal_bytes = b""
    if seal_bytes:
        code, data, _ = post_convert(
            f"{PREFIX}_签名.pdf", pdf_blobs[0], "pdf-stamp",
            extra_fields={"stamp_width": "30", "stamp_opacity": "60"},
            extra_file=("stamp", "签名.png", seal_bytes),
        )
        view = wait_job(data.get("job_id")) if data.get("job_id") else None
        check("Web 上传签名图片可盖章",
              bool(view) and view.get("status") == "done", str(view or data)[:220])
        seal_name = (view or {}).get("output") or ""
        if seal_name:
            dl_code, dl_body = download_json(seal_name)
            pics = []
            if dl_code == 200:
                tmp_pdf = TMP / f"{PREFIX}_seal_dl.pdf"
                tmp_pdf.write_bytes(dl_body)
                doc = pymupdf.open(tmp_pdf)
                pics = doc[0].get_image_info()
                doc.close()
            check("Web 签名图片已插入页面", len(pics) == 1, f"{dl_code} {len(pics)}")

print("\n=== 28. Web 页码 / 书签 / 加密 / 拼版 ===")
if pdf_blobs:
    from urllib.parse import quote as _quote

    import pymupdf as _fitz

    def fetch_pdf(name: str):
        code, body = get_raw(f"/api/download?name={_quote(name)}")
        if code != 200:
            return None
        target = TMP / f"{PREFIX}_dl_{uuid.uuid4().hex}.pdf"
        target.write_bytes(body)
        return target

    code, data, _ = post_convert(
        f"{PREFIX}_页码.pdf", pdf_blobs[0], "pdf-pagenum",
        extra_fields={"pagenum_at": "top-right", "pagenum_start": "3",
                      "pagenum_format": "P{n}/{total}"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-pagenum 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    num_name = (view or {}).get("output") or ""
    check("Web 页码产物命名带 -页码", num_name.endswith("-页码.pdf"), num_name)
    if num_name:
        tmp = fetch_pdf(num_name)
        got = _fitz.open(tmp)[0].get_text() if tmp else ""
        check("Web 页码内容正确", "P3/1" in got, repr(got))

    code, data, _ = post_convert(
        f"{PREFIX}_书签.pdf", pdf_blobs[0], "pdf-toc",
        extra_fields={"toc": '[[1,"Web 第一章",1]]'},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-toc 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    toc_name = (view or {}).get("output") or ""
    check("Web 书签产物命名带 -书签", toc_name.endswith("-书签.pdf"), toc_name)
    if toc_name:
        tmp = fetch_pdf(toc_name)
        plan = _fitz.open(tmp).get_toc() if tmp else []
        check("Web 书签已写入", plan == [[1, "Web 第一章", 1]], str(plan))

    code, data, _ = post_convert(
        f"{PREFIX}_加密.pdf", pdf_blobs[0], "pdf-encrypt",
        extra_fields={"pdf_user_password": "web-pass",
                      "pdf_permissions": "print"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-encrypt 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    enc_name = (view or {}).get("output") or ""
    check("Web 加密产物命名带 -加密", enc_name.endswith("-加密.pdf"), enc_name)
    if enc_name:
        tmp = fetch_pdf(enc_name)
        doc = _fitz.open(tmp) if tmp else None
        check("Web 加密产物需要密码", bool(doc) and doc.needs_pass == 1,
              str(doc.needs_pass if doc else "no file"))
        if doc:
            doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_拼版.pdf", pdf_blobs[0], "pdf-nup",
        extra_fields={"nup": "2", "nup_gap": "4"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-nup 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    nup_name = (view or {}).get("output") or ""
    check("Web 拼版产物命名带 -拼版", nup_name.endswith("-拼版.pdf"), nup_name)
    if nup_name:
        tmp = fetch_pdf(nup_name)
        doc = _fitz.open(tmp) if tmp else None
        check("Web 拼版页数正确", bool(doc) and doc.page_count == 1,
              str(doc.page_count if doc else "no file"))
        if doc:
            doc.close()

print("\n=== 29. Web 小册子 / 按书签拆分 / 压平 / 瘦身 ===")
if pdf_blobs:
    from urllib.parse import quote as _quote2

    import pymupdf as _fitz2

    def fetch_file(name: str):
        code, body = get_raw(f"/api/download?name={_quote2(name)}")
        return body if code == 200 else None

    code, data, _ = post_convert(
        f"{PREFIX}_小册子.pdf", pdf_blobs[0], "pdf-booklet",
        extra_fields={"booklet_paper": "a4", "booklet_gap": "6"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-booklet 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    book_name = (view or {}).get("output") or ""
    check("Web 小册子产物命名带 -小册子",
          book_name.endswith("-小册子.pdf"), book_name)
    if book_name:
        tmp = TMP / f"{PREFIX}_dl_booklet.pdf"
        blob = fetch_file(book_name)
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz2.open(tmp) if tmp.is_file() else None
        check("Web 小册子 1 页排成 1 张纸 2 面",
              bool(doc) and doc.page_count == 2,
              str(doc.page_count if doc else "no file"))
        if doc:
            doc.close()

    toc_doc = _fitz2.open()
    for i in range(4):
        tp = toc_doc.new_page(width=300, height=400)
        tp.insert_text((30, 60), f"WEB-TOC-{i + 1}", fontsize=16)
    toc_doc.set_toc([[1, "网页第一章", 1], [1, "网页第二章", 3]])
    toc_blob = toc_doc.tobytes()
    toc_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_书签拆分.pdf", toc_blob, "pdf-split-toc",
        extra_fields={"split_level": "1"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-split-toc 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    split_dir = OUT / ((view or {}).get("output") or "")
    check("Web 书签拆分目录命名带 -书签拆分",
          split_dir.name.endswith("-书签拆分"), split_dir.name)
    parts = sorted(p.name for p in split_dir.glob("*.pdf")) if split_dir.is_dir() else []
    check("Web 按书签拆成两份",
          parts == ["01-网页第一章.pdf", "02-网页第二章.pdf"], str(parts))

    annot_doc = _fitz2.open()
    ap = annot_doc.new_page(width=300, height=400)
    ap.insert_text((30, 60), "WEB-ANNOT", fontsize=16)
    ap.add_highlight_annot(_fitz2.Rect(30, 45, 160, 70))
    annot_blob = annot_doc.tobytes()
    annot_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_压平.pdf", annot_blob, "pdf-flatten",
        extra_fields={"flatten_scope": "annots"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-flatten 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    flat_name = (view or {}).get("output") or ""
    check("Web 压平产物命名带 -压平",
          flat_name.endswith("-压平.pdf"), flat_name)
    if flat_name:
        blob = fetch_file(flat_name)
        tmp = TMP / f"{PREFIX}_dl_flat.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz2.open(tmp) if tmp.is_file() else None
        left = sum(1 for p in doc for _ in (p.annots() or [])) if doc else -1
        check("Web 批注已压平", left == 0, str(left))
        if doc:
            doc.close()

    try:
        from PIL import Image as _Image

        img = _Image.new("RGB", (600, 600), (30, 120, 200))
        img_path = TMP / f"{PREFIX}_web_big.png"
        img.save(img_path)
        shrink_doc = _fitz2.open()
        sp = shrink_doc.new_page(width=300, height=400)
        sp.insert_image(_fitz2.Rect(30, 40, 230, 240), filename=str(img_path))
        shrink_blob = shrink_doc.tobytes(deflate=True)
        shrink_doc.close()
    except ImportError:
        shrink_blob = b""

    if shrink_blob:
        code, data, _ = post_convert(
            f"{PREFIX}_瘦身.pdf", shrink_blob, "pdf-shrink",
            extra_fields={"shrink_dpi": "72", "shrink_quality": "60"},
        )
        view = wait_job(data.get("job_id")) if data.get("job_id") else None
        check("Web pdf-shrink 完成",
              bool(view) and view.get("status") == "done", str(view or data)[:200])
        shrink_name = (view or {}).get("output") or ""
        check("Web 瘦身产物命名带 -瘦身",
              shrink_name.endswith("-瘦身.pdf"), shrink_name)
        if shrink_name:
            blob = fetch_file(shrink_name)
            tmp = TMP / f"{PREFIX}_dl_shrink.pdf"
            if blob:
                tmp.write_bytes(blob)
            doc = _fitz2.open(tmp) if tmp.is_file() else None
            width = 0
            if doc:
                info = doc.extract_image(doc[0].get_images(full=True)[0][0])
                width = info["width"]
            check("Web 图片像素被降采样", 0 < width <= 220, str(width))
            if doc:
                doc.close()

print("\n=== 30. Web 分卷 / 改纸张 / 自动裁边 / 导出附件 ===")
if pdf_blobs:
    from urllib.parse import quote as _quote3

    import pymupdf as _fitz3

    def fetch_bin(name: str):
        code, body = get_raw(f"/api/download?name={_quote3(name)}")
        return body if code == 200 else None

    multi = _fitz3.open()
    for i in range(6):
        mp = multi.new_page(width=400, height=560)
        mp.insert_text((40, 70), f"WEB-PART-{i + 1}", fontsize=14)
    multi_blob = multi.tobytes()
    multi.close()

    code, data, _ = post_convert(
        f"{PREFIX}_分卷.pdf", multi_blob, "pdf-split-parts",
        extra_fields={"split_parts": "3"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-split-parts 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    parts_dir = OUT / ((view or {}).get("output") or "")
    check("Web 分卷目录命名带 -分卷",
          parts_dir.name.endswith("-分卷"), parts_dir.name)
    parts = sorted(p.name for p in parts_dir.glob("*.pdf")) if parts_dir.is_dir() else []
    check("Web 6 页按 3 份切分", len(parts) == 3, str(parts))

    code, data, _ = post_convert(
        f"{PREFIX}_改纸张.pdf", multi_blob, "pdf-resize",
        extra_fields={"resize_paper": "a5", "resize_mode": "fit"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-resize 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    resize_name = (view or {}).get("output") or ""
    check("Web 改纸张产物命名带 -改纸张",
          resize_name.endswith("-改纸张.pdf"), resize_name)
    if resize_name:
        blob = fetch_bin(resize_name)
        tmp = TMP / f"{PREFIX}_dl_resize.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz3.open(tmp) if tmp.is_file() else None
        sizes = {(round(p.rect.width), round(p.rect.height)) for p in doc} if doc else set()
        check("Web 改纸张后统一为 A5", sizes == {(420, 595)}, str(sizes))
        if doc:
            doc.close()

    crop_doc = _fitz3.open()
    cp = crop_doc.new_page(width=500, height=700)
    cp.draw_rect(_fitz3.Rect(180, 260, 320, 400), color=None, fill=(0, 0, 0))
    crop_blob = crop_doc.tobytes()
    crop_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_裁边.pdf", crop_blob, "pdf-autocrop",
        extra_fields={"autocrop_margin": "4"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-autocrop 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    crop_name = (view or {}).get("output") or ""
    check("Web 裁边产物命名带 -自动裁边",
          crop_name.endswith("-自动裁边.pdf"), crop_name)
    if crop_name:
        blob = fetch_bin(crop_name)
        tmp = TMP / f"{PREFIX}_dl_crop.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz3.open(tmp) if tmp.is_file() else None
        width = doc[0].rect.width if doc else 999
        check("Web 裁边后页面变窄", width < 220, f"{width:.0f}")
        if doc:
            doc.close()

    att_doc = _fitz3.open()
    att_doc.new_page(width=300, height=400)
    att_doc.embfile_add("web附件.txt", b"web-attachment")
    att_blob = att_doc.tobytes()
    att_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_附件.pdf", att_blob, "pdf-attachments")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-attachments 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    att_dir = OUT / ((view or {}).get("output") or "")
    names = sorted(p.name for p in att_dir.iterdir()) if att_dir.is_dir() else []
    check("Web 中文附件名已还原并导出",
          names == ["web附件.txt"], str(names))
    check("Web 附件内容正确",
          att_dir.joinpath("web附件.txt").is_file()
          and att_dir.joinpath("web附件.txt").read_bytes() == b"web-attachment",
          str(names))

print("\n=== 31. Web 还原裁边 / 页码标签 / 链接清单 ===")
if pdf_blobs:
    from urllib.parse import quote as _quote4

    import pymupdf as _fitz4

    def fetch_bytes(name: str):
        code, body = get_raw(f"/api/download?name={_quote4(name)}")
        return body if code == 200 else None

    crop_doc = _fitz4.open()
    for i in range(3):
        cp = crop_doc.new_page(width=500, height=700)
        cp.insert_text((60, 90), f"WEB-CROP-{i + 1}", fontsize=14)
        if i == 0:
            cp.set_cropbox(_fitz4.Rect(40, 40, 460, 660))
    crop_blob = crop_doc.tobytes()
    crop_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_还原裁边.pdf", crop_blob, "pdf-cropbox-reset")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-cropbox-reset 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    reset_name = (view or {}).get("output") or ""
    check("Web 还原裁边产物命名",
          reset_name.endswith("-还原裁边.pdf"), reset_name)
    if reset_name:
        blob = fetch_bytes(reset_name)
        tmp = TMP / f"{PREFIX}_dl_reset.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz4.open(tmp) if tmp.is_file() else None
        same = bool(doc) and all(
            abs(p.cropbox.x0 - p.mediabox.x0) < 0.01 for p in doc)
        size = (round(doc[0].rect.width), round(doc[0].rect.height)) if doc else ()
        if doc:
            doc.close()
        check("Web 还原后 CropBox 等于 MediaBox", same, str(size))
        check("Web 还原后页面尺寸回到 500×700", size == (500, 700), str(size))

    five = _fitz4.open()
    for i in range(5):
        fp = five.new_page(width=400, height=560)
        fp.insert_text((40, 70), f"WEB-LABEL-{i + 1}", fontsize=12)
    five_blob = five.tobytes()
    five.close()

    code, data, _ = post_convert(
        f"{PREFIX}_标签.pdf", five_blob, "pdf-page-labels",
        extra_fields={"label_starts_at": "3", "label_prefix": "B-"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-page-labels 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    label_name = (view or {}).get("output") or ""
    check("Web 页码标签产物命名",
          label_name.endswith("-页码标签.pdf"), label_name)
    if label_name:
        blob = fetch_bytes(label_name)
        tmp = TMP / f"{PREFIX}_dl_labels.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz4.open(tmp) if tmp.is_file() else None
        labels = [p.get_label() for p in doc] if doc else []
        if doc:
            doc.close()
        check("Web 前置页罗马、正文带前缀",
              labels[:2] == ["i", "ii"] and labels[2:] == ["B-1", "B-2", "B-3"],
              str(labels))

    link = _fitz4.open()
    for i in range(3):
        lp = link.new_page(width=400, height=560)
        lp.insert_text((40, 70), f"WEB-LINK-{i + 1}", fontsize=12)
    link[0].insert_link({"kind": _fitz4.LINK_URI,
                         "from": _fitz4.Rect(30, 100, 200, 130),
                         "uri": "https://example.com/web"})
    link.set_toc([[1, "Web 第一章", 2]])
    link_blob = link.tobytes()
    link.close()

    code, data, _ = post_convert(
        f"{PREFIX}_链接.pdf", link_blob, "pdf-link-report")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-link-report 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    report_name = (view or {}).get("output") or ""
    check("Web 链接清单为 CSV",
          report_name.endswith("-链接清单.csv"), report_name)
    if report_name:
        blob = fetch_bytes(report_name) or b""
        text = blob.decode("utf-8-sig")
        check("Web 清单含书签与外部网址",
              "书签" in text and "Web 第一章" in text
              and "https://example.com/web" in text, text[:120])

print("\n=== 32. Web 图片分页 / 书签校准 / 交付体检 ===")
if pdf_blobs:
    import json as _json2
    from urllib.parse import quote as _quote5

    import pymupdf as _fitz5

    def fetch_bytes2(name: str):
        code, body = get_raw(f"/api/download?name={_quote5(name)}")
        return body if code == 200 else None

    img_doc = _fitz5.open()
    ip = img_doc.new_page(width=400, height=560)
    ip.insert_text((30, 50), "WEB-IMG", fontsize=12)
    color = _fitz5.Pixmap(_fitz5.csRGB, _fitz5.IRect(0, 0, 40, 40), 0)
    for y in range(40):
        for x in range(40):
            color.set_pixel(x, y, (200, 40, 40))
    ip.insert_image(_fitz5.Rect(30, 70, 170, 210), pixmap=color)
    img_blob = img_doc.tobytes()
    img_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_取图.pdf", img_blob, "pdf-images",
        extra_fields={"image_per_page": "1", "image_min_size": "8"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-images 按页目录完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    images_dir = OUT / ((view or {}).get("output") or "")
    sub = sorted(p.name for p in images_dir.iterdir()) if images_dir.is_dir() else []
    check("Web 产物按页建子目录", sub == ["p01"], str(sub))

    toc_doc = _fitz5.open()
    for i in range(4):
        tp = toc_doc.new_page(width=400, height=560)
        tp.insert_text((40, 70), f"WEB-TOC-{i + 1}", fontsize=12)
    toc_doc.set_toc([[1, "Web 章一", 1], [2, "Web 节", 2]])
    toc_blob = toc_doc.tobytes()
    toc_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_书签校准.pdf", toc_blob, "pdf-outline-shift",
        extra_fields={"toc_shift": "1"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-outline-shift 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    shift_name = (view or {}).get("output") or ""
    check("Web 书签校准产物命名",
          shift_name.endswith("-书签校准.pdf"), shift_name)
    if shift_name:
        blob = fetch_bytes2(shift_name)
        tmp = TMP / f"{PREFIX}_dl_shift.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz5.open(tmp) if tmp.is_file() else None
        toc = doc.get_toc(simple=True) if doc else []
        if doc:
            doc.close()
        check("Web 书签页码整体后移 1 页",
              [row[2] for row in toc] == [2, 3], str(toc))

    code, data, _ = post_convert(
        f"{PREFIX}_体检.pdf", img_blob, "pdf-check",
        extra_fields={"check_dpi": "300"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-check 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    report_name = (view or {}).get("output") or ""
    check("Web 体检报告为 JSON",
          report_name.endswith("-体检报告.json"), report_name)
    if report_name:
        blob = fetch_bytes2(report_name) or b"{}"
        report = _json2.loads(blob.decode("utf-8"))
        codes = [item["code"] for item in report.get("issues", [])]
        check("Web 报告页数正确", report.get("pages") == 1, str(report)[:120])
        check("Web 高 DPI 阈值下报出低清图片",
              "image_low_dpi" in codes, str(codes))
        check("Web 报告结论为不通过", report.get("ok") is False,
              str(report.get("ok")))

print("\n=== 33. Web 涂黑 / 表单值导出 / 删空白页 / 清元数据 ===")
if pdf_blobs:
    from urllib.parse import quote as _quote6

    import pymupdf as _fitz6

    def fetch_bytes3(name: str):
        code, body = get_raw(f"/api/download?name={_quote6(name)}")
        return body if code == 200 else None

    sec_doc = _fitz6.open()
    sp = sec_doc.new_page(width=400, height=560)
    sp.insert_text((30, 60), "PUBLIC LINE", fontsize=12)
    sp.insert_text((30, 90), "SECRET-TOKEN", fontsize=12)
    sec_blob = sec_doc.tobytes()
    sec_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_涂黑.pdf", sec_blob, "pdf-redact",
        extra_fields={"redact_text": "SECRET-TOKEN", "redact_fill": "black"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-redact 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    redact_name = (view or {}).get("output") or ""
    check("Web 涂黑产物命名", redact_name.endswith("-涂黑.pdf"), redact_name)
    if redact_name:
        blob = fetch_bytes3(redact_name)
        tmp = TMP / f"{PREFIX}_dl_redact.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz6.open(tmp) if tmp.is_file() else None
        text = doc[0].get_text() if doc else ""
        drawings = len(doc[0].get_drawings()) if doc else 0
        if doc:
            doc.close()
        check("Web 关键词被真删除", "SECRET" not in text, text)
        check("Web 其他内容保留", "PUBLIC" in text, text)
        check("Web 涂黑块已绘制", drawings >= 1, str(drawings))

    form_doc = _fitz6.open()
    fp = form_doc.new_page(width=400, height=560)
    widget = _fitz6.Widget()
    widget.field_name = "公司"
    widget.field_type = _fitz6.PDF_WIDGET_TYPE_TEXT
    widget.field_value = "万象"
    widget.rect = _fitz6.Rect(30, 60, 250, 85)
    fp.add_widget(widget)
    form_blob = form_doc.tobytes()
    form_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_表单.pdf", form_blob, "pdf-forms-export")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-forms-export 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    values_name = (view or {}).get("output") or ""
    check("Web 表单值产物命名",
          values_name.endswith("-表单值.csv"), values_name)
    if values_name:
        text = (fetch_bytes3(values_name) or b"").decode("utf-8-sig")
        check("Web 表单值含字段与内容",
              "公司" in text and "万象" in text, text[:120])

    blank_doc = _fitz6.open()
    bp1 = blank_doc.new_page(width=400, height=560)
    bp1.insert_text((30, 60), "FIRST", fontsize=12)
    blank_doc.new_page(width=400, height=560)
    bp3 = blank_doc.new_page(width=400, height=560)
    bp3.insert_text((30, 60), "THIRD", fontsize=12)
    blank_blob = blank_doc.tobytes()
    blank_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_空白.pdf", blank_blob, "pdf-clean-blank")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-clean-blank 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    clean_name = (view or {}).get("output") or ""
    check("Web 去空白页产物命名",
          clean_name.endswith("-去空白页.pdf"), clean_name)
    if clean_name:
        blob = fetch_bytes3(clean_name)
        tmp = TMP / f"{PREFIX}_dl_clean.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz6.open(tmp) if tmp.is_file() else None
        count = doc.page_count if doc else 0
        texts = [p.get_text() for p in doc] if doc else []
        if doc:
            doc.close()
        check("Web 空白页被删掉", count == 2, str(count))
        check("Web 保留首末页正文",
              any("FIRST" in t for t in texts) and any("THIRD" in t for t in texts),
              str(texts)[:120])

    meta_doc = _fitz6.open()
    meta_doc.new_page(width=400, height=560).insert_text((30, 60), "META",
                                                        fontsize=12)
    meta_doc.set_metadata({"title": "内部", "author": "某人"})
    meta_blob = meta_doc.tobytes()
    meta_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_元数据.pdf", meta_blob, "pdf-metadata-strip")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-metadata-strip 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    strip_name = (view or {}).get("output") or ""
    check("Web 清元数据产物命名",
          strip_name.endswith("-清元数据.pdf"), strip_name)
    if strip_name:
        blob = fetch_bytes3(strip_name)
        tmp = TMP / f"{PREFIX}_dl_meta.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz6.open(tmp) if tmp.is_file() else None
        meta = {k: v for k, v in (doc.metadata or {}).items()
                if v and k not in ("format", "encryption")} if doc else {}
        if doc:
            doc.close()
        check("Web 元数据已清空", meta == {}, str(meta))

print("\n=== 34. Web 自动书签 / 平铺水印 / 批注导出 ===")
if pdf_blobs:
    from urllib.parse import quote as _quote7

    import pymupdf as _fitz7

    def fetch_bytes4(name: str):
        code, body = get_raw(f"/api/download?name={_quote7(name)}")
        return body if code == 200 else None

    outline_doc = _fitz7.open()
    op1 = outline_doc.new_page(width=420, height=600)
    op1.insert_text((30, 60), "Chapter One", fontsize=20)
    op1.insert_text((30, 130), "Body line for size baseline", fontsize=10)
    op2 = outline_doc.new_page(width=420, height=600)
    op2.insert_text((30, 130), "Body line for size baseline", fontsize=10)
    outline_blob = outline_doc.tobytes()
    outline_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_自动书签.pdf", outline_blob, "pdf-outline-generate",
        extra_fields={"outline_ratio": "1.2", "outline_max_level": "2"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-outline-generate 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    outline_name = (view or {}).get("output") or ""
    check("Web 自动书签产物命名",
          outline_name.endswith("-自动书签.pdf"), outline_name)
    if outline_name:
        blob = fetch_bytes4(outline_name)
        tmp = TMP / f"{PREFIX}_dl_outline.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz7.open(tmp) if tmp.is_file() else None
        toc = doc.get_toc() if doc else []
        if doc:
            doc.close()
        check("Web 书签已写入", len(toc) >= 1, str(toc))
        check("Web 书签指向第 1 页",
              bool(toc) and toc[0][2] == 1, str(toc))

    code, data, _ = post_convert(
        f"{PREFIX}_平铺.pdf", outline_blob, "pdf-watermark-tile",
        extra_fields={"tile_text": "CONFIDENTIAL", "tile_angle": "30",
                      "tile_size": "20", "tile_gap": "60",
                      "tile_opacity": "15"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-watermark-tile 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    tile_name = (view or {}).get("output") or ""
    check("Web 平铺水印产物命名",
          tile_name.endswith("-平铺水印.pdf"), tile_name)
    if tile_name:
        blob = fetch_bytes4(tile_name)
        tmp = TMP / f"{PREFIX}_dl_tile.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz7.open(tmp) if tmp.is_file() else None
        # 旋转后的英文短语会被拆成 CON / FIDENT 之类碎片，按碎片计数更稳
        text0 = doc[0].get_text() if doc else ""
        hits = text0.count("CON")
        pages = doc.page_count if doc else 0
        if doc:
            doc.close()
        check("Web 水印多次铺排", hits >= 6, f"{hits} / {text0[:80]!r}")
        check("Web 页数未改变", pages == 2, str(pages))

    annot_doc = _fitz7.open()
    ap = annot_doc.new_page(width=420, height=600)
    ap.insert_text((30, 60), "Review", fontsize=14)
    note = ap.add_text_annot((100, 90), "Please reword")
    note.set_info(title="Reviewer")
    annot_blob = annot_doc.tobytes()
    annot_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_批注导出.pdf", annot_blob, "pdf-annots-export",
        extra_fields={"annots_format": "json"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-annots-export 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    annot_name = (view or {}).get("output") or ""
    check("Web 批注产物命名",
          annot_name.endswith("-批注.json"), annot_name)
    if annot_name:
        import json as _json7
        payload = _json7.loads(
            (fetch_bytes4(annot_name) or b"{}").decode("utf-8"))
        check("Web 批注条数正确", payload.get("count") == 1,
              str(payload.get("count")))
        content = (payload.get("annotations") or [{}])[0].get("content", "")
        check("Web 批注内容正确", content == "Please reword", content)

print("\n=== 35. Web 批注统计 / 书签编号 / 关键词检索 ===")
if pdf_blobs:
    from urllib.parse import quote as _quote8

    import pymupdf as _fitz8

    def fetch_bytes5(name: str):
        code, body = get_raw(f"/api/download?name={_quote8(name)}")
        return body if code == 200 else None

    report_doc = _fitz8.open()
    rp1 = report_doc.new_page(width=420, height=600)
    rp1.insert_text((30, 60), "Review draft", fontsize=14)
    rnote = rp1.add_text_annot((90, 90), "Fix the heading")
    rnote.set_info(title="Reviewer")
    rmark = rp1.add_highlight_annot(_fitz8.Rect(30, 55, 150, 72))
    rmark.set_info(title="Reviewer")
    rp2 = report_doc.new_page(width=420, height=600)
    rp2.insert_text((30, 60), "Payment terms apply", fontsize=12)
    rnote2 = rp2.add_text_annot((90, 90), "Second note")
    rnote2.set_info(title="Editor")
    report_blob = report_doc.tobytes()
    report_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_统计.pdf", report_blob, "pdf-annot-summary")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-annot-summary 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    summary_name = (view or {}).get("output") or ""
    check("Web 批注统计产物命名",
          summary_name.endswith("-批注统计.json"), summary_name)
    if summary_name:
        import json as _json8
        payload = _json8.loads(
            (fetch_bytes5(summary_name) or b"{}").decode("utf-8"))
        check("Web 批注统计总数为 3", payload.get("total") == 3,
              str(payload.get("total")))
        authors = {item["author"] for item in payload.get("by_author", [])}
        check("Web 批注作者聚合",
              authors == {"Reviewer", "Editor"}, str(authors))

    outlined_doc = _fitz8.open()
    for _ in range(3):
        outlined_doc.new_page(width=420, height=600).insert_text(
            (30, 60), "Page", fontsize=12)
    outlined_doc.set_toc([[1, "Intro", 1], [2, "Scope", 2],
                          [1, "Duties", 3]])
    outlined_blob = outlined_doc.tobytes()
    outlined_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_编号.pdf", outlined_blob, "pdf-outline-number",
        extra_fields={"outline_number_sep": "."},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-outline-number 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    number_name = (view or {}).get("output") or ""
    check("Web 书签编号产物命名",
          number_name.endswith("-书签编号.pdf"), number_name)
    if number_name:
        blob = fetch_bytes5(number_name)
        tmp = TMP / f"{PREFIX}_dl_number.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz8.open(tmp) if tmp.is_file() else None
        titles = [item[1] for item in doc.get_toc()] if doc else []
        if doc:
            doc.close()
        check("Web 编号写入书签",
              titles == ["1 Intro", "1.1 Scope", "2 Duties"], str(titles))

    code, data, _ = post_convert(
        f"{PREFIX}_检索.pdf", report_blob, "pdf-text-find",
        extra_fields={"find_text": "Payment", "find_format": "json"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-text-find 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    find_name = (view or {}).get("output") or ""
    check("Web 检索产物命名", find_name.endswith("-检索.json"), find_name)
    if find_name:
        import json as _json8b
        payload = _json8b.loads(
            (fetch_bytes5(find_name) or b"{}").decode("utf-8"))
        check("Web 检索命中 1 处", payload.get("total") == 1,
              str(payload.get("total")))
        hit = (payload.get("hits") or [{}])[0]
        check("Web 命中页号为 2", hit.get("page") == 2, str(hit.get("page")))

print("\n=== 36. Web 两版对比 / CSV 回填表单 ===")
if pdf_blobs:
    import pymupdf as _fitz9

    code, tdata = get_json("/api/targets?ext=pdf&count=2")
    names = list(tdata.get("targets") or [])
    check("Web 源目标含两个双输入工具",
          code == 200 and "pdf-compare" in names and "pdf-forms-import" in names,
          str(names[-6:]))

    def build_blob(pages):
        doc = _fitz9.open()
        for text, at, size in pages:
            page = doc.new_page(width=500, height=700)
            page.insert_text(at, text, fontsize=size, fontname="china-s")
        blob = doc.tobytes()
        doc.close()
        return blob

    old_blob = build_blob([("总则", (50, 80), 14),
                           ("付款方式：电汇", (50, 80), 14),
                           ("附件说明", (50, 80), 40)])
    new_blob = build_blob([("总则", (50, 80), 14),
                           ("付款方式：月结", (50, 80), 14),
                           ("附件说明", (230, 210), 40),
                           ("新增条款", (50, 80), 14)])

    code, data = post_convert_files(
        [(f"{PREFIX}_原版.pdf", old_blob), (f"{PREFIX}_新版.pdf", new_blob)],
        "pdf-compare")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-compare 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    compare_name = (view or {}).get("output") or ""
    check("Web 对比产物命名",
          compare_name.endswith("-对比报告.json"), compare_name)
    if compare_name:
        compare_bytes = fetch_bytes5(compare_name)
        import json as _json9
        payload = _json9.loads((compare_bytes or b"{}").decode("utf-8"))
        statuses = {item["page"]: item["status"]
                    for item in payload.get("pages", [])}
        check("Web 对比逐页状态", statuses.get(1) == "same"
              and statuses.get(2) == "changed"
              and statuses.get(4) == "added", str(statuses))
        check("Web 对比页数记录", (payload.get("pages_old"),
                                  payload.get("pages_new")) == (3, 4),
              f"{payload.get('pages_old')}/{payload.get('pages_new')}")

    code, data = post_convert_files(
        [(f"{PREFIX}_单份.pdf", old_blob)], "pdf-compare")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 对比只给一份时报错",
          bool(view) and view.get("status") == "failed"
          and "正好 2 个" in (view.get("error") or ""),
          str((view or {}).get("error")))

    form_doc = _fitz9.open()
    form_page = form_doc.new_page(width=500, height=700)
    form_page.insert_text((50, 60), "报销单", fontsize=14, fontname="china-s")
    for fname, rect in (("姓名", (50, 100, 250, 122)),
                        ("部门", (50, 140, 250, 162))):
        widget = _fitz9.Widget()
        widget.field_name = fname
        widget.field_type = _fitz9.PDF_WIDGET_TYPE_TEXT
        widget.rect = _fitz9.Rect(*rect)
        widget.field_value = ""
        form_page.add_widget(widget)
    form_blob = form_doc.tobytes()
    form_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_报销单.pdf", form_blob, "pdf-forms-export")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 表单值导出完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    export_name = (view or {}).get("output") or ""
    check("Web 表单值导出命名", export_name.endswith("-表单值.csv"), export_name)

    values_csv = ("页码,字段名,类型,当前值,备选值,只读\n"
                  "1,姓名,Text,张三,,否\n"
                  "1,部门,Text,财务部,,否\n").encode("utf-8-sig")
    code, data = post_convert_files(
        [(f"{PREFIX}_报销单.pdf", form_blob),
         (f"{PREFIX}_表单值.csv", values_csv)],
        "pdf-forms-import")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-forms-import 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    filled_name = (view or {}).get("output") or ""
    check("Web 表单回填产物命名",
          filled_name.endswith("-表单回填.pdf"), filled_name)
    if filled_name:
        blob = fetch_bytes5(filled_name)
        tmp = TMP / f"{PREFIX}_dl_filled.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz9.open(tmp) if tmp.is_file() else None
        values = {w.field_name: w.field_value
                  for page in doc for w in (page.widgets() or [])} if doc else {}
        if doc:
            doc.close()
        check("Web 回填字段值正确",
              values.get("姓名") == "张三" and values.get("部门") == "财务部",
              str(values))

    code, data, _ = post_convert(
        f"{PREFIX}_报销单.pdf", form_blob, "pdf-forms-import")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 回填只给一份时报错",
          bool(view) and view.get("status") == "failed"
          and "2 个文件" in (view.get("error") or ""),
          str((view or {}).get("error")))

print("\n=== 37. Web 字体清单 / 添加附件 / 卷宗编号 ===")
if pdf_blobs:
    import pymupdf as _fitz10

    code, tdata = get_json("/api/targets?ext=pdf&count=1")
    names = list(tdata.get("targets") or [])
    check("Web 源目标含三个归档工具",
          code == 200 and all(ext in names for ext in (
              "pdf-font-report", "pdf-attach-add", "pdf-bates-number")),
          str(names[-5:]))

    archive_doc = _fitz10.open()
    for _ in range(2):
        archive_doc.new_page(width=500, height=700).insert_text(
            (50, 80), "Contract body", fontsize=14)
    archive_blob = archive_doc.tobytes()
    archive_doc.close()

    code, data, _ = post_convert(
        f"{PREFIX}_合同.pdf", archive_blob, "pdf-font-report")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-font-report 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    font_name = (view or {}).get("output") or ""
    check("Web 字体清单产物命名",
          font_name.endswith("-字体清单.csv"), font_name)
    if font_name:
        body = (fetch_bytes5(font_name) or b"").decode("utf-8-sig")
        lines = [line for line in body.splitlines() if line.strip()]
        check("Web 字体清单带表头", lines and "嵌入" in lines[0], str(lines[:1]))
        check("Web 字体清单有数据行", len(lines) >= 2, str(len(lines)))

    code, data, _ = post_convert(
        f"{PREFIX}_合同.pdf", archive_blob, "pdf-font-report",
        extra_fields={"font_format": "json"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    font_json = (view or {}).get("output") or ""
    check("Web 字体清单 JSON 命名",
          font_json.endswith("-字体清单.json"), font_json)
    if font_json:
        import json as _json10
        payload = _json10.loads(
            (fetch_bytes5(font_json) or b"{}").decode("utf-8"))
        check("Web 字体清单 JSON 结构",
              payload.get("page_count") == 2
              and payload.get("font_count", 0) >= 1, str(payload)[:160])

    attach_bytes = "附件正文".encode()
    code, data = post_convert_files(
        [(f"{PREFIX}_合同.pdf", archive_blob),
         (f"{PREFIX}_授权书.txt", attach_bytes)],
        "pdf-attach-add", extra_fields={"attach_desc": "授权材料"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-attach-add 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    attach_name = (view or {}).get("output") or ""
    check("Web 加附件产物命名",
          attach_name.endswith("-加附件.pdf"), attach_name)
    if attach_name:
        blob = fetch_bytes5(attach_name)
        tmp = TMP / f"{PREFIX}_dl_attach.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz10.open(tmp) if tmp.is_file() else None
        emb = list(doc.embfile_names() or []) if doc else []
        raw = doc.embfile_get(emb[0]) if emb and doc else b""
        if doc:
            doc.close()
        check("Web 附件写入且内容一致", len(emb) == 1 and raw == attach_bytes,
              f"{emb} {raw[:12]}")

    code, data, _ = post_convert(
        f"{PREFIX}_合同.pdf", archive_blob, "pdf-attach-add")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 只给 PDF 时提示需要附件",
          bool(view) and view.get("status") == "failed"
          and "attach-files" in (view.get("error") or ""),
          str((view or {}).get("error")))

    code, data, _ = post_convert(
        f"{PREFIX}_合同.pdf", archive_blob, "pdf-bates-number",
        extra_fields={"bates_prefix": "WX-", "bates_start": "7",
                      "bates_digits": "4", "bates_at": "bottom-right"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-bates-number 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    bates_name = (view or {}).get("output") or ""
    check("Web 卷宗编号产物命名",
          bates_name.endswith("-卷宗编号.pdf"), bates_name)
    if bates_name:
        blob = fetch_bytes5(bates_name)
        tmp = TMP / f"{PREFIX}_dl_bates.pdf"
        if blob:
            tmp.write_bytes(blob)
        doc = _fitz10.open(tmp) if tmp.is_file() else None
        texts = ["".join(page.get_text().split()) for page in doc] if doc else []
        if doc:
            doc.close()
        check("Web 编号按起始号递增",
              len(texts) == 2 and "0007" in texts[0] and "0008" in texts[1],
              str(texts))

    code, data, _ = post_convert(
        f"{PREFIX}_合同.pdf", archive_blob, "pdf-bates-number",
        extra_fields={"bates_digits": "2"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 编号位数非法时报错",
          bool(view) and view.get("status") == "failed"
          and "3-9" in (view.get("error") or ""),
          str((view or {}).get("error")))

print("\n=== 38. Web 书签导出 / 回填 / 移植 ===")
if pdf_blobs:
    import pymupdf as _fitz11

    def fetch55(name: str):
        code, body = get_raw(f"/api/download?name={quote(name)}")
        return body if code == 200 else None

    def toc_of55(name: str):
        blob = fetch55(name) if name else None
        if not blob:
            return []
        target = TMP / f"{PREFIX}_dl_{uuid.uuid4().hex}.pdf"
        target.write_bytes(blob)
        doc = _fitz11.open(target)
        toc = doc.get_toc(simple=True)
        doc.close()
        return toc

    code, tdata = get_json("/api/targets?ext=pdf&count=2")
    names = list(tdata.get("targets") or [])
    check("Web 源目标含三个书签工具",
          code == 200 and all(ext in names for ext in (
              "pdf-outline-export", "pdf-outline-import",
              "pdf-bookmark-copy")),
          str(names[-4:]))

    master = _fitz11.open()
    for _ in range(4):
        mp11 = master.new_page(width=500, height=700)
        mp11.insert_text((50, 80), "Chapter body", fontsize=14)
    master.set_toc([[1, "Chapter 1", 1], [2, "1.1 Scope", 2],
                    [1, "Chapter 2", 3]])
    master_blob = master.tobytes()
    master.close()

    plain4 = _fitz11.open()
    for _ in range(4):
        plain4.new_page(width=500, height=700).insert_text(
            (50, 80), "Plain body", fontsize=12)
    plain4_blob = plain4.tobytes()
    plain4.close()

    sheet2 = _fitz11.open()
    for _ in range(2):
        sheet2.new_page(width=500, height=700).insert_text(
            (50, 80), "Sheet body", fontsize=12)
    sheet2_blob = sheet2.tobytes()
    sheet2.close()

    code, data, _ = post_convert(
        f"{PREFIX}_书稿.pdf", master_blob, "pdf-outline-export")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-outline-export 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    outline_name = (view or {}).get("output") or ""
    check("Web 书签清单产物命名",
          outline_name.endswith("-书签清单.csv"), outline_name)
    export_lines = []
    if outline_name:
        export_body = fetch55(outline_name) or b""
        export_lines = [line for line in
                        export_body.decode("utf-8-sig").splitlines()
                        if line.strip()]
    check("Web 书签清单表头与三条记录",
          bool(export_lines) and export_lines[0] == "层级,标题,页码"
          and len(export_lines) == 4, str(export_lines[:2]))
    check("Web 书签清单保留层级与页码",
          len(export_lines) == 4
          and export_lines[2].startswith("2,1.1 Scope,2"),
          str(export_lines[2] if len(export_lines) > 2 else export_lines))

    code, data, _ = post_convert(
        f"{PREFIX}_书稿.pdf", master_blob, "pdf-outline-export",
        extra_fields={"outline_format": "json"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    json_name = (view or {}).get("output") or ""
    json_body = {}
    if json_name:
        raw = fetch55(json_name) or b"{}"
        json_body = json.loads(raw.decode("utf-8"))
    check("Web 书签清单 JSON 格式",
          json_name.endswith(".json") and json_body.get("outline_count") == 3,
          f"{json_name} / {list(json_body)[:4]}")

    table_bytes = ("层级,标题,页码\n1,项目背景,1\n2,1.1 立项依据,2\n"
                   "1,实施计划,4\n").encode("utf-8-sig")

    code, data = post_convert_files(
        [(f"{PREFIX}_书稿.pdf", master_blob),
         (f"{PREFIX}_书签表.csv", table_bytes)],
        "pdf-outline-import")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 已有书签默认拒绝回填",
          bool(view) and view.get("status") == "failed"
          and "条书签" in (view.get("error") or "")
          and "outline-overwrite" in (view.get("error") or ""),
          str((view or {}).get("error")))

    code, data = post_convert_files(
        [(f"{PREFIX}_书稿.pdf", master_blob),
         (f"{PREFIX}_书签表.csv", table_bytes)],
        "pdf-outline-import", extra_fields={"outline_overwrite": "1"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 勾选覆盖后回填完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    overwrite_name = (view or {}).get("output") or ""
    check("Web 书签回填产物命名",
          overwrite_name.endswith("-书签回填.pdf"), overwrite_name)
    check("Web 覆盖后书签已替换",
          [item[1] for item in toc_of55(overwrite_name)]
          == ["项目背景", "1.1 立项依据", "实施计划"],
          str(toc_of55(overwrite_name)))

    code, data = post_convert_files(
        [(f"{PREFIX}_空白书稿.pdf", plain4_blob),
         (f"{PREFIX}_书签表.csv", table_bytes)],
        "pdf-outline-import")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 空书签 PDF 回填完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    blank_toc = toc_of55((view or {}).get("output") or "")
    check("Web 回填层级正确",
          [item[0] for item in blank_toc] == [1, 2, 1], str(blank_toc))

    code, data = post_convert_files(
        [(f"{PREFIX}_两页分册.pdf", sheet2_blob),
         (f"{PREFIX}_书稿.pdf", master_blob)],
        "pdf-bookmark-copy")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web pdf-bookmark-copy 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    copy_name = (view or {}).get("output") or ""
    check("Web 书签移植产物命名",
          copy_name.endswith("-书签移植.pdf"), copy_name)
    copy_toc = toc_of55(copy_name)
    check("Web 移植三条书签并夹到末页",
          [item[2] for item in copy_toc] == [1, 2, 2],
          str(copy_toc))

    code, data, _ = post_convert(
        f"{PREFIX}_书稿.pdf", master_blob, "pdf-outline-import")
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 只给 PDF 时提示需要书签表",
          bool(view) and view.get("status") == "failed"
          and "2 个文件" in (view.get("error") or ""),
          str((view or {}).get("error")))

print("\n=== 39. Web 纯图 PDF / 长图 / 加白边 ===")
if pdf_blobs:
    code, tdata = get_json("/api/targets?ext=pdf&count=1")
    names39 = list(tdata.get("targets") or [])
    check("Web 目标含三个分发工具",
          code == 200 and all(ext in names39 for ext in (
              "pdf-rasterize", "pdf-longimage", "pdf-margin")),
          str(names39[-4:]))

    code, data, _ = post_convert(
        f"{PREFIX}_纯图.pdf", pdf_blobs[0], "pdf-rasterize",
        extra_fields={"raster_dpi": "96"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 纯图 PDF 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    raster_name = (view or {}).get("output") or ""
    check("Web 纯图产物命名",
          raster_name.endswith("-纯图.pdf"), raster_name)
    if raster_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(raster_name)}")
        tmp39 = TMP / f"{PREFIX}_dl_raster.pdf"
        if dl_code == 200:
            tmp39.write_bytes(dl_body)
        import pymupdf as _fitz12

        doc39 = _fitz12.open(tmp39) if tmp39.is_file() else None
        images39 = len(doc39[0].get_images()) if doc39 else 0
        text39 = doc39[0].get_text().strip() if doc39 else "x"
        if doc39:
            doc39.close()
        check("Web 纯图产物每页是图片且无文字层",
              images39 == 1 and text39 == "", f"{images39} / {text39[:20]!r}")

    code, data, _ = post_convert(
        f"{PREFIX}_长图.pdf", pdf_blobs[0], "pdf-longimage",
        extra_fields={"long_dpi": "72", "long_gap": "8"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 长图完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    long_name = (view or {}).get("output") or ""
    check("Web 长图产物命名",
          long_name.endswith("-长图.png"), long_name)
    if long_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(long_name)}")
        check("Web 长图可下载且是 PNG",
              dl_code == 200 and dl_body[:8] == b"\x89PNG\r\n\x1a\n",
              f"{dl_code} {dl_body[:8]!r}")

    code, data, _ = post_convert(
        f"{PREFIX}_加边.pdf", pdf_blobs[0], "pdf-margin",
        extra_fields={"margin_size": "10", "margin_gutter": "0"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 加边完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    margin_name = (view or {}).get("output") or ""
    check("Web 加边产物命名",
          margin_name.endswith("-加边.pdf"), margin_name)
    if margin_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(margin_name)}")
        tmp39b = TMP / f"{PREFIX}_dl_margin.pdf"
        if dl_code == 200:
            tmp39b.write_bytes(dl_body)
        import pymupdf as _fitz13

        doc39b = _fitz13.open(tmp39b) if tmp39b.is_file() else None
        grown = doc39b[0].rect.width if doc39b else 0
        if doc39b:
            doc39b.close()
        check("Web 加边后页面变宽", grown > 560, f"{grown:.1f}")

    code, data, _ = post_convert(
        f"{PREFIX}_越界.pdf", pdf_blobs[0], "pdf-rasterize",
        extra_fields={"raster_dpi": "20"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 精度越界给出可读失败",
          bool(view) and view.get("status") == "failed"
          and "72-600" in (view.get("error") or ""),
          str((view or {}).get("error")))

print("\n=== 40. Web 多页 TIFF / 缩略图总览 / 裁切标记 ===")
if pdf_blobs:
    code, tdata = get_json("/api/targets?ext=pdf&count=1")
    names40 = list(tdata.get("targets") or [])
    check("Web 目标含三个印厂交付工具",
          code == 200 and all(ext in names40 for ext in (
              "pdf-to-tiff", "pdf-thumbnails", "pdf-crop-marks")),
          str(names40[-4:]))

    code, data, _ = post_convert(
        f"{PREFIX}_多页.pdf", pdf_blobs[0], "pdf-to-tiff",
        extra_fields={"tiff_dpi": "150", "tiff_color": "gray"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 多页 TIFF 完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    tiff_name = (view or {}).get("output") or ""
    check("Web TIFF 产物命名",
          tiff_name.endswith("-多页.tiff"), tiff_name)
    if tiff_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(tiff_name)}")
        check("Web TIFF 可下载且是 TIFF",
              dl_code == 200 and dl_body[:4] in (b"II*\x00", b"MM\x00*"),
              f"{dl_code} {dl_body[:4]!r}")

    code, data, _ = post_convert(
        f"{PREFIX}_缩略.pdf", pdf_blobs[0], "pdf-thumbnails",
        extra_fields={"thumb_cols": "2", "thumb_width": "160",
                      "thumb_gap": "10"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 缩略图总览完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    thumb_name = (view or {}).get("output") or ""
    check("Web 缩略图产物命名",
          thumb_name.endswith("-缩略图.png"), thumb_name)
    if thumb_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(thumb_name)}")
        check("Web 缩略图可下载且是 PNG",
              dl_code == 200 and dl_body[:8] == b"\x89PNG\r\n\x1a\n",
              f"{dl_code} {dl_body[:8]!r}")

    code, data, _ = post_convert(
        f"{PREFIX}_裁切.pdf", pdf_blobs[0], "pdf-crop-marks",
        extra_fields={"marks_bleed": "3", "marks_length": "5",
                      "marks_offset": "3"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 裁切标记完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    marks_name = (view or {}).get("output") or ""
    check("Web 裁切标记产物命名",
          marks_name.endswith("-裁切标记.pdf"), marks_name)
    if marks_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(marks_name)}")
        tmp40 = TMP / f"{PREFIX}_dl_marks.pdf"
        if dl_code == 200:
            tmp40.write_bytes(dl_body)
        import pymupdf as _fitz14

        doc40 = _fitz14.open(tmp40) if tmp40.is_file() else None
        grown40 = doc40[0].rect.width if doc40 else 0
        lines40 = len(doc40[0].get_drawings()) if doc40 else 0
        if doc40:
            doc40.close()
        check("Web 裁切标记把纸面撑开", grown40 > 520, f"{grown40:.1f}")
        check("Web 裁切标记画在页面上", lines40 >= 8, str(lines40))

    code, data, _ = post_convert(
        f"{PREFIX}_压缩越界.pdf", pdf_blobs[0], "pdf-to-tiff",
        extra_fields={"tiff_dpi": "150", "tiff_color": "rgb",
                      "tiff_compress": "group4"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web rgb 配 group4 给出可读失败",
          bool(view) and view.get("status") == "failed"
          and "group4" in (view.get("error") or ""),
          str((view or {}).get("error")))

print("\n=== 41. Web 按印张拆分 / 加出血 / 折页标记 ===")
if pdf_blobs:
    code, tdata = get_json("/api/targets?ext=pdf&count=1")
    names41 = list(tdata.get("targets") or [])
    check("Web 目标含三个印前工具",
          code == 200 and all(ext in names41 for ext in (
              "pdf-signature", "pdf-bleed-add", "pdf-fold-marks")),
          str(names41[-4:]))

    code, data, _ = post_convert(
        f"{PREFIX}_折手.pdf", pdf_blobs[0], "pdf-signature",
        extra_fields={"signature_size": "4"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 按印张拆分完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    sig_out = (view or {}).get("output") or ""
    check("Web 折手产物命名", "-折手" in sig_out, sig_out)
    sig_dir = OUT / Path(sig_out).name if sig_out else None
    sig_parts = sorted(p.name for p in sig_dir.glob("*.pdf")) if (
        sig_dir and sig_dir.is_dir()) else []
    check("Web 折手按帖产出", bool(sig_parts) and all(
        name.endswith(".pdf") for name in sig_parts), str(sig_parts))

    code, data, _ = post_convert(
        f"{PREFIX}_出血.pdf", pdf_blobs[0], "pdf-bleed-add",
        extra_fields={"bleed_size": "3"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 加出血完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    bleed_name = (view or {}).get("output") or ""
    check("Web 出血产物命名", bleed_name.endswith("-出血.pdf"), bleed_name)
    if bleed_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(bleed_name)}")
        tmp41 = TMP / f"{PREFIX}_dl_bleed.pdf"
        if dl_code == 200:
            tmp41.write_bytes(dl_body)
        import pymupdf as _fitz15

        doc41 = _fitz15.open(tmp41) if tmp41.is_file() else None
        grown41 = doc41[0].rect.width if doc41 else 0
        trim41 = doc41.xref_get_key(doc41[0].xref, "TrimBox") if doc41 else None
        if doc41:
            doc41.close()
        check("Web 出血把纸面撑开", grown41 > 508, f"{grown41:.1f}")
        trim_width = 0.0
        if trim41 and trim41[0] == "array":
            trim_width = float(trim41[1].strip("[] ").split()[2])
        check("Web 出血写入 TrimBox（成品线小于纸面）",
              trim41 is not None and trim41[0] == "array"
              and 0 < trim_width < grown41, f"{trim41} / {grown41:.1f}")

    code, data, _ = post_convert(
        f"{PREFIX}_折页.pdf", pdf_blobs[0], "pdf-fold-marks",
        extra_fields={"fold_cols": "2", "fold_rows": "1"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 折页标记完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    fold_name = (view or {}).get("output") or ""
    check("Web 折页产物命名",
          fold_name.endswith("-折页标记.pdf"), fold_name)

    code, data, _ = post_convert(
        f"{PREFIX}_折数越界.pdf", pdf_blobs[0], "pdf-fold-marks",
        extra_fields={"fold_cols": "0", "fold_rows": "0"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 折数全 0 给出可读失败",
          bool(view) and view.get("status") == "failed"
          and "折页线" in (view.get("error") or ""),
          str((view or {}).get("error")))

print("\n=== 42. Web 套准色标 / 印前体检 / 颜色清单 ===")
if pdf_blobs:
    code, tdata = get_json("/api/targets?ext=pdf&count=1")
    names42 = list(tdata.get("targets") or [])
    check("Web 目标含三个印前验收工具",
          code == 200 and all(ext in names42 for ext in (
              "pdf-registration-marks", "pdf-print-check",
              "pdf-color-report")),
          str(names42[-4:]))

    code, data, _ = post_convert(
        f"{PREFIX}_套准.pdf", pdf_blobs[0], "pdf-registration-marks",
        extra_fields={"reg_offset": "5", "reg_length": "6",
                      "reg_bars": "cmyk"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 套准标记完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    reg_name = (view or {}).get("output") or ""
    check("Web 套准产物命名",
          reg_name.endswith("-套准标记.pdf"), reg_name)
    if reg_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(reg_name)}")
        tmp42 = TMP / f"{PREFIX}_dl_reg.pdf"
        if dl_code == 200:
            tmp42.write_bytes(dl_body)
        import pymupdf as _fitz16

        doc42 = _fitz16.open(tmp42) if tmp42.is_file() else None
        grown42 = doc42[0].rect.width if doc42 else 0
        drawn42 = len(doc42[0].get_drawings()) if doc42 else 0
        if doc42:
            doc42.close()
        check("Web 套准把纸面撑开", grown42 > 640, f"{grown42:.1f}")
        check("Web 套准画出标记与色标", drawn42 >= 12, str(drawn42))

    code, data, _ = post_convert(
        f"{PREFIX}_体检.pdf", pdf_blobs[0], "pdf-print-check",
        extra_fields={"pc_dpi": "300", "pc_bleed": "3"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 印前体检完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    check_name = (view or {}).get("output") or ""
    check("Web 体检产物命名",
          check_name.endswith("-印前体检.json"), check_name)
    if check_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(check_name)}")
        payload42 = None
        if dl_code == 200:
            try:
                payload42 = json.loads(dl_body.decode("utf-8"))
            except ValueError:
                payload42 = None
        check("Web 体检报告可下载并解析",
              dl_code == 200 and isinstance(payload42, dict),
              f"{dl_code} {dl_body[:40]!r}")
        check("Web 体检报告带页数与结论",
              bool(payload42) and payload42.get("page_count") == 1
              and "ok" in payload42,
              str((payload42 or {}).get("page_count")))

    code, data, _ = post_convert(
        f"{PREFIX}_颜色.pdf", pdf_blobs[0], "pdf-color-report",
        extra_fields={"color_format": "json"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 颜色清单完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    color_name = (view or {}).get("output") or ""
    check("Web 颜色产物命名（json 后缀随格式切换）",
          color_name.endswith("-颜色清单.json"), color_name)
    if color_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(color_name)}")
        colors42 = None
        if dl_code == 200:
            try:
                colors42 = json.loads(dl_body.decode("utf-8"))
            except ValueError:
                colors42 = None
        check("Web 颜色清单带统计字段",
              isinstance(colors42, dict)
              and isinstance(colors42.get("color_count"), int),
              str((colors42 or {}).get("color_count")))

    code, data, _ = post_convert(
        f"{PREFIX}_套准越界.pdf", pdf_blobs[0], "pdf-registration-marks",
        extra_fields={"reg_offset": "0"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 套准距离越界给出可读失败",
          bool(view) and view.get("status") == "failed"
          and "0.1-30" in (view.get("error") or ""),
          str((view or {}).get("error")))

print("\n=== 43. Web 分块打印 / 拼贴示意 / 镜像出血 ===")
if pdf_blobs:
    code, tdata = get_json("/api/targets?ext=pdf&count=1")
    names43 = list(tdata.get("targets") or [])
    check("Web 目标含三个大幅面工具",
          code == 200 and all(ext in names43 for ext in (
              "pdf-tile-poster", "pdf-tile-guide", "pdf-bleed-mirror")),
          str(names43[-4:]))

    code, data, _ = post_convert(
        f"{PREFIX}_分块.pdf", pdf_blobs[0], "pdf-tile-poster",
        extra_fields={"tile_paper": "a4", "tile_overlap": "5",
                      "tile_marks": "number"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 分块打印完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    tile_name = (view or {}).get("output") or ""
    check("Web 分块产物命名", tile_name.endswith("-分块打印.pdf"), tile_name)
    if tile_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(tile_name)}")
        tmp43 = TMP / f"{PREFIX}_dl_tile.pdf"
        if dl_code == 200:
            tmp43.write_bytes(dl_body)
        import pymupdf as _fitz17

        doc43 = _fitz17.open(tmp43) if tmp43.is_file() else None
        tiles43 = doc43.page_count if doc43 else 0
        marks43 = len(doc43[0].get_drawings()) if doc43 else 0
        text43 = doc43[0].get_text() if doc43 else ""
        if doc43:
            doc43.close()
        check("Web 分块 A4 只需 1 块", tiles43 == 1, str(tiles43))
        check("Web 分块画了对位十字", marks43 >= 8, str(marks43))
        check("Web 分块写入行列号", "R1C1" in text43, repr(text43[:30]))

    code, data, _ = post_convert(
        f"{PREFIX}_示意.pdf", pdf_blobs[0], "pdf-tile-guide",
        extra_fields={"guide_paper": "a4", "guide_width": "220"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 拼贴示意完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    guide_name = (view or {}).get("output") or ""
    check("Web 示意产物命名", guide_name.endswith("-拼贴示意.png"), guide_name)
    if guide_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(guide_name)}")
        check("Web 示意见图可下载且是 PNG",
              dl_code == 200 and dl_body[:8] == b"\x89PNG\r\n\x1a\n",
              f"{dl_code} {dl_body[:8]!r}")

    code, data, _ = post_convert(
        f"{PREFIX}_镜像.pdf", pdf_blobs[0], "pdf-bleed-mirror",
        extra_fields={"mirror_size": "3"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 镜像出血完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    mirror_name = (view or {}).get("output") or ""
    check("Web 镜像产物命名",
          mirror_name.endswith("-镜像出血.pdf"), mirror_name)
    if mirror_name:
        dl_code, dl_body = get_raw(f"/api/download?name={quote(mirror_name)}")
        tmp43b = TMP / f"{PREFIX}_dl_mirror.pdf"
        if dl_code == 200:
            tmp43b.write_bytes(dl_body)
        import pymupdf as _fitz18

        doc43b = _fitz18.open(tmp43b) if tmp43b.is_file() else None
        grown43 = doc43b[0].rect.width if doc43b else 0
        trim43 = (doc43b.xref_get_key(doc43b[0].xref, "TrimBox")
                  if doc43b else None)
        if doc43b:
            doc43b.close()
        check("Web 镜像把纸面撑开", grown43 > 605, f"{grown43:.1f}")
        check("Web 镜像写入 TrimBox", trim43 is not None
              and trim43[0] == "array", str(trim43))

    code, data, _ = post_convert(
        f"{PREFIX}_分块越界.pdf", pdf_blobs[0], "pdf-tile-poster",
        extra_fields={"tile_overlap": "-5"})
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 重叠为负给出可读失败",
          bool(view) and view.get("status") == "failed"
          and "0-20" in (view.get("error") or ""),
          str((view or {}).get("error")))

# ------------------------------------------------------------ 44. 媒体重编码参数
print("\n=== 44. Web 媒体重编码参数 ===")
if gif_src.is_file():
    def _media_probe(path: Path) -> dict:
        out = subprocess.run([
            str(FFPROBE), "-v", "error", "-show_entries",
            "stream=codec_type,width,height,sample_rate,channels",
            "-of", "json", str(path),
        ], capture_output=True, text=True, timeout=60,
           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = {}
        for s in json.loads(out.stdout or "{}").get("streams", []):
            result.setdefault(s.get("codec_type", "?"), s)
        return result

    code, data, _ = post_convert(
        f"{PREFIX}_参数.mp4", gif_src.read_bytes(), "mp4",
        extra_fields={"media_size": "320x240", "media_fps": "24"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 分辨率与帧率完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    if view and view.get("status") == "done":
        info = _media_probe(OUT / view["output"])
        v = info.get("video") or {}
        check("Web 输出 320x240",
              (v.get("width"), v.get("height")) == (320, 240),
              f"{v.get('width')}x{v.get('height')}")

    code, data, _ = post_convert(
        f"{PREFIX}_音频参数.mp4", gif_src.read_bytes(), "mp3",
        extra_fields={"media_arate": "22050", "media_channels": "1"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 采样率与声道完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    if view and view.get("status") == "done":
        a = (_media_probe(OUT / view["output"]).get("audio") or {})
        check("Web 输出 22050Hz 单声道",
              int(a.get("sample_rate") or 0) == 22050
              and int(a.get("channels") or 0) == 1,
              f"{a.get('sample_rate')}/{a.get('channels')}")

    code, data, _ = post_convert(
        f"{PREFIX}_去音轨.mp4", gif_src.read_bytes(), "mp4",
        extra_fields={"media_no_audio": "1"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 去音轨完成",
          bool(view) and view.get("status") == "done", str(view or data)[:200])
    if view and view.get("status") == "done":
        info = _media_probe(OUT / view["output"])
        check("Web 产物无音频流",
              "audio" not in info and "video" in info, str(list(info)))

    code, data, _ = post_convert(
        f"{PREFIX}_快转.mp4", gif_src.read_bytes(), "mkv", "fastcopy",
        extra_fields={"media_size": "640x480"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    err = (view or {}).get("error") or ""
    check("Web 极速换容器拒绝改尺寸",
          bool(view) and view.get("status") == "failed" and "极速换容器" in err,
          err[:160])

    code, data, _ = post_convert(
        f"{PREFIX}_音量.mp4", gif_src.read_bytes(), "mp4",
        extra_fields={"media_volume": "99"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    err = (view or {}).get("error") or ""
    check("Web 音量超范围被拒绝",
          bool(view) and view.get("status") == "failed" and "30" in err,
          err[:160])

# ------------------------------------------------------------ 45. 装订后道参数
print("\n=== 45. Web 装订后道（装订标记 / 加订口 / 书脊） ===")
try:
    import pymupdf as _fitz45
except ImportError:  # pragma: no cover
    import fitz as _fitz45

_book = _fitz45.open()
for _i in range(2):
    _pg = _book.new_page(width=420, height=595)
    _pg.insert_text((60, 80), f"WEB BOOK {_i + 1}", fontsize=18)
book_bytes = _book.tobytes()
_book.close()
check("生成装订测试 PDF", len(book_bytes) > 500, str(len(book_bytes)))

code, data, _ = post_convert(
    f"{PREFIX}_装订.pdf", book_bytes, "pdf-binding-marks",
    extra_fields={"bind_holes": "3", "bind_margin": "12"},
)
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web 装订标记完成",
      code == 200 and bool(view) and view.get("status") == "done",
      str(view or data)[:200])
if view and view.get("status") == "done":
    _doc = _fitz45.open(str(OUT / view["output"]))
    _circles = [d for d in _doc[0].get_drawings()
                if len(d["items"]) == 4 and d["items"][0][0] == "c"]
    check("Web 装订标记产物三个钻孔", len(_circles) == 3, str(len(_circles)))
    check("Web 装订标记文件名带 -装订标记",
          "装订标记" in view["output"], view["output"])
    _doc.close()

code, data, _ = post_convert(
    f"{PREFIX}_订口.pdf", book_bytes, "pdf-gutter-add",
    extra_fields={"gutter_side": "left", "gutter_size": "4"},
)
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web 加订口完成",
      code == 200 and bool(view) and view.get("status") == "done",
      str(view or data)[:200])
if view and view.get("status") == "done":
    _doc = _fitz45.open(str(OUT / view["output"]))
    check("Web 加订口后纸面变宽",
          _doc[0].rect.width > 420 + 8, f"{_doc[0].rect.width:.1f}")
    _doc.close()

code, data, _ = post_convert(
    f"{PREFIX}_书脊.pdf", book_bytes, "pdf-spine",
    extra_fields={"spine_pages": "200", "spine_text": "万象"},
)
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web 书脊条完成",
      code == 200 and bool(view) and view.get("status") == "done",
      str(view or data)[:200])
if view and view.get("status") == "done":
    _doc = _fitz45.open(str(OUT / view["output"]))
    check("Web 书脊只有一页", _doc.page_count == 1, str(_doc.page_count))
    check("Web 书脊文字落位", "万" in _doc[0].get_text(),
          repr(_doc[0].get_text()[:20]))
    _doc.close()

code, data, _ = post_convert(
    f"{PREFIX}_装订越界.pdf", book_bytes, "pdf-binding-marks",
    extra_fields={"bind_margin": "60"},
)
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web 装订距边越界被拒绝",
      bool(view) and view.get("status") == "failed"
      and "2-50" in (view.get("error") or ""),
      (view or {}).get("error", "")[:160])

code, data, _ = post_convert(
    f"{PREFIX}_书脊越界.pdf", book_bytes, "pdf-spine",
    extra_fields={"spine_pages": "1"},
)
view = wait_job(data.get("job_id")) if data.get("job_id") else None
check("Web 书脊页数过小被拒绝",
      bool(view) and view.get("status") == "failed"
      and "2-4000" in (view.get("error") or ""),
      (view or {}).get("error", "")[:160])

# ------------------------------------------------------------ 46. 图片目标体积
print("\n=== 46. Web 图片目标体积（target_kb） ===")
try:
    from PIL import Image as _PILImage46
except ImportError:  # pragma: no cover
    _PILImage46 = None

if _PILImage46 is not None:
    _photo = _PILImage46.new("RGB", (1600, 1200))
    _px = _photo.load()
    for _y in range(0, 1200, 2):
        for _x in range(0, 1600, 2):
            _px[_x, _y] = ((_x * 255) // 1600, (_y * 255) // 1200,
                           120 + (40 if (_x // 7 + _y // 11) % 2 else -40))
    _buf46 = io.BytesIO()
    _photo.save(_buf46, format="JPEG", quality=96)
    _photo.close()
    photo_bytes = _buf46.getvalue()
    check("生成目标体积测试照片", len(photo_bytes) > 100 * 1024,
          f"{len(photo_bytes) / 1024:.0f} KB")

    code, data, _ = post_convert(
        f"{PREFIX}_压体积.jpg", photo_bytes, "jpg",
        extra_fields={"target_kb": "60"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 压到 60 KB 完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:200])
    if view and view.get("status") == "done":
        _size = (OUT / view["output"]).stat().st_size
        check("Web 产物不超过 60 KB", _size <= 60 * 1024,
              f"{_size / 1024:.1f} KB")

    code, data, _ = post_convert(
        f"{PREFIX}_压体积PNG.png", photo_bytes, "png",
        extra_fields={"target_kb": "80"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PNG 目标体积完成",
          code == 200 and bool(view) and view.get("status") == "done",
          str(view or data)[:200])
    if view and view.get("status") == "done":
        _size = (OUT / view["output"]).stat().st_size
        check("Web PNG 产物不超过 80 KB", _size <= 80 * 1024,
              f"{_size / 1024:.1f} KB")

    code, data, _ = post_convert(
        f"{PREFIX}_压体积越界.jpg", photo_bytes, "jpg",
        extra_fields={"target_kb": "3"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web 目标体积越界被拒绝",
          bool(view) and view.get("status") == "failed"
          and "6-204800" in (view.get("error") or ""),
          (view or {}).get("error", "")[:160])

    code, data, _ = post_convert(
        f"{PREFIX}_压体积PDF.pdf", book_bytes, "pdf-compress",
        extra_fields={"target_kb": "50"},
    )
    view = wait_job(data.get("job_id")) if data.get("job_id") else None
    check("Web PDF 目标体积被明确拒绝",
          bool(view) and view.get("status") == "failed"
          and "只对" in (view.get("error") or ""),
          (view or {}).get("error", "")[:160])

print(f"\n结果：{passed} 通过，{failed} 失败")

# ---------------------------------------------------------------- 收尾清理
server.shutdown()
server.server_close()
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_file():
        p.unlink()
    elif p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
def _unlink_quiet(path, tries: int = 5) -> None:
    """临时文件可能被杀毒或预览进程短暂占用：重试几次，仍失败就留着。

    清理失败不影响「用例是否通过」的结论，不该让退出码变成 1——
    那会让 CI 永远红，还会盖住真正的失败。
    """
    for _ in range(tries):
        try:
            path.unlink()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            time.sleep(0.1)


for p in TMP.glob("*"):
    if p.is_file():
        _unlink_quiet(p)

# 产物目录可能是用户真实的默认目录（非系统盘那边），跑完把自己造的东西收干净
for p in OUT.glob(f"{PREFIX}*") if OUT.is_dir() else []:
    try:
        if p.is_file():
            _unlink_quiet(p)
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass

if failed:
    sys.exit(1)
