"""批量失败项的重跑命令，以及长转换的心跳行。

两件事都在解决同一种体验：一批几十个文件转了十几分钟，终端里没信号或
失败后无从下手。重跑命令是「别让我重新回忆刚才那些参数」，心跳是
「别让我以为卡死了」。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "src" / "interfaces"))

import cli  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("files", nargs="+")
    parser.add_argument("target", nargs="?")
    parser.add_argument("-q", "--quality", type=int, default=None)
    parser.add_argument("--profile", default=None)
    parser.add_argument("--option", action="append", default=[])
    parser.add_argument("--flatten", action="store_true")
    parser.add_argument("--no-verify", action="store_true")
    parser.add_argument("--report", default=None)
    parser.add_argument("--json", action="store_true")
    return parser


def test_replay_flags_only_explicit_values():
    parser = _parser()
    ns = parser.parse_args(["a.png", "b.jpg", "webp", "-q", "90",
                            "--flatten", "--option", "max_edge=800"])
    ns.convert_parser = parser
    flags = cli.replay_flags(ns)
    assert flags == ["-q", "90", "--option", "max_edge=800", "--flatten"], flags
    # 源文件、目标、报告、--json 都不该被复现（重跑时另算）
    assert "webp" not in flags and "a.png" not in flags
    assert "--no-verify" not in flags       # 默认值不写进命令


def test_retry_command_is_pasteable():
    parser = _parser()
    ns = parser.parse_args(["a.png", "webp", "-q", "88"])
    ns.convert_parser = parser
    command = cli.retry_command(ns, ["C:\\带 空格\\坏图.png"], "webp", "网页压缩")
    assert command.startswith("cli.py convert ")
    assert '"C:\\带 空格\\坏图.png"' in command      # 空格必须加引号
    assert "--preset 网页压缩" in command
    assert "-q 88" in command
    assert "--report 重跑.md" in command


def test_heartbeat_stays_quiet_for_short_jobs(capsys):
    hb = cli._Heartbeat("zh-CN")
    hb.note("j1", "a.mp4", now=0.0)
    hb.tick(now=5.0)
    hb.tick(now=19.9)
    assert capsys.readouterr().out == ""


def test_heartbeat_prints_then_backs_off(capsys):
    hb = cli._Heartbeat("zh-CN")
    hb.note("j1", "a.mp4", now=0.0)
    hb.tick(now=20.0)
    first = capsys.readouterr().out
    assert "[等待] a.mp4" in first and "20 秒" in first
    hb.tick(now=30.0)          # 第一次之后 15 秒内不重复
    assert capsys.readouterr().out == ""
    hb.tick(now=36.0)
    assert "36 秒" in capsys.readouterr().out


def test_heartbeat_stops_after_finished(capsys):
    hb = cli._Heartbeat("zh-CN")
    hb.note("j1", "a.mp4", now=0.0)
    hb.tick(now=25.0)
    capsys.readouterr()
    hb.finished("j1")
    hb.tick(now=200.0)
    assert capsys.readouterr().out == ""


def test_human_wait_formats():
    assert cli._human_wait(9, "zh-CN") == "9 秒"
    assert cli._human_wait(65, "zh-CN") == "1 分 5 秒"
    assert cli._human_wait(3725, "zh-CN") == "1 小时 2 分"
    assert cli._human_wait(65, "en") == "1m 5s"


def test_heartbeat_only_reports_running_jobs(capsys):
    """排队中的任务不能报「还在转」：24 个一起提交时会把屏幕刷满。"""
    state = {"j1": "pending", "j2": "pending"}
    hb = cli._Heartbeat("zh-CN", status_of=lambda jid: state[jid])
    hb.note("j1", "a.mp4", now=0.0)
    hb.note("j2", "b.mp4", now=0.0)
    hb.tick(now=100.0)              # 排队 100 秒也不该出声
    assert capsys.readouterr().out == ""
    state["j2"] = "running"         # 此刻才真正开始转，从此刻起算
    hb.tick(now=105.0)
    assert capsys.readouterr().out == ""
    hb.tick(now=126.0)
    out = capsys.readouterr().out
    assert "[等待] b.mp4 已 21 秒" in out, out
    assert "a.mp4" not in out
