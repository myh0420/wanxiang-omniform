"""升级回执（status.json → 一次性 banner）单元测试（批次 102）。

覆盖：无回执、进行中不算回执、成功/失败回执字段、ack 后消失、
stamp 过期拒绝、ack 文件损坏、status 无 updated_at 的保守行为。
"""
from __future__ import annotations

import json
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.updater import (  # noqa: E402
    UpdateError,
    ack_path,
    acknowledge_update_receipt,
    read_update_receipt,
    status_path,
    updates_dir,
)

FAILED: list[str] = []


def check(name: str, ok: object, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{detail}]"))
    if not ok:
        FAILED.append(name)


def write_status(app: Path, payload: dict) -> None:
    path = status_path(app)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def expect_error(app: Path, stamp: str) -> str:
    """返回 UpdateError 的文本；不是 UpdateError 就返回空串。"""
    try:
        acknowledge_update_receipt(stamp, app)
    except UpdateError as exc:
        return f"raised {exc}"
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        print(f"unexpected {type(exc).__name__}: {exc}")
        return ""
    return ""


with tempfile.TemporaryDirectory() as tmp:
    app = Path(tmp)

    check("没有 status.json 时不产生回执", read_update_receipt(app) == {},
          str(read_update_receipt(app)))
    check("updates_dir 落在 data/updates 下",
          updates_dir(app) == app / "data" / "updates",
          str(updates_dir(app)))

    write_status(app, {"state": "installing", "version": "1.43.0",
                       "updated_at": "2026-12-23T10:00:00+08:00"})
    check("installing 是中间态，不算回执", read_update_receipt(app) == {},
          str(read_update_receipt(app)))

    write_status(app, {"state": "installed", "version": "1.43.0",
                       "message": "安装完成，已重启",
                       "installer": r"E:\dl\OmniForm-Setup-1.43.0.exe",
                       "exit_code": 0,
                       "updated_at": "2026-12-23T10:05:00+08:00"})
    receipt = read_update_receipt(app)
    log_file = Path(receipt.get("log", ""))
    check("成功回执带 version / updated_at",
          receipt.get("state") == "installed"
          and receipt.get("version") == "1.43.0"
          and receipt.get("updated_at") == "2026-12-23T10:05:00+08:00",
          str(receipt))
    check("回执附带 update.log 绝对路径",
          log_file == app / "data" / "logs" / "update.log",
          str(log_file))
    check("回执保留安装包路径", receipt.get("installer", "").endswith(".exe"),
          str(receipt.get("installer")))

    missing = expect_error(app, "   ")
    check("缺少 updated_at 时拒绝确认", bool(missing), missing)

    stale = expect_error(app, "2020-01-01T00:00:00+08:00")
    check("stamp 不匹配时拒绝确认并保持回执",
          bool(stale) and read_update_receipt(app).get("state") == "installed",
          f"{stale} / {read_update_receipt(app)}")

    ack = acknowledge_update_receipt("2026-12-23T10:05:00+08:00", app)
    check("确认成功后返回记录的时间戳",
          ack == {"updated_at": "2026-12-23T10:05:00+08:00"}, str(ack))
    saved = (ack_path(app).read_text(encoding="utf-8")
             if ack_path(app).is_file() else "missing")
    check("ack.json 落在 data/updates 下并写入时间戳",
          ack_path(app).is_file()
          and json.loads(saved).get("updated_at") == "2026-12-23T10:05:00+08:00",
          saved)
    check("确认后回执消失", read_update_receipt(app) == {},
          str(read_update_receipt(app)))

    write_status(app, {"state": "failed", "version": "1.43.0",
                       "message": "安装器 120 秒内没有退出",
                       "exit_code": 1,
                       "updated_at": "2026-12-23T11:00:00+08:00"})
    failed_receipt = read_update_receipt(app)
    check("新一次升级失败会重新弹回执",
          failed_receipt.get("state") == "failed"
          and failed_receipt.get("exit_code") == 1
          and "120" in failed_receipt.get("message", ""),
          str(failed_receipt))

    ack_path(app).write_text("{not json", encoding="utf-8")
    check("ack.json 损坏时按「未确认」处理",
          read_update_receipt(app).get("state") == "failed",
          str(read_update_receipt(app)))

    write_status(app, {"state": "installed", "version": "1.43.0"})
    no_stamp = read_update_receipt(app)
    check("status 无 updated_at 时仍然给回执",
          no_stamp.get("state") == "installed", str(no_stamp))
    check("无 updated_at 时也接受任意非空 stamp",
          acknowledge_update_receipt("manual", app) == {"updated_at": "manual"},
          str(ack_path(app)))


print(f"\n{len(FAILED)} 项失败" if FAILED else "\n全部通过")
sys.exit(1 if FAILED else 0)
