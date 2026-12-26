"""发布流水线的兜底重跑：GitHub 拿不到 runner 时自动点「重跑失败的作业」。

起因很具体：1.55.0 发版时 macOS 作业在 queued 卡了 15 分钟后被 GitHub 直接取消，
annotations 写的是「The job was not acquired by Runner of type hosted even after
multiple attempts」——不是我们的代码错，而是托管机器池没空位。这一类取消只能等，
人肉盯着再点一次重跑，一次要四十来分钟。

本脚本把这一步自动化：找到最近一次 Release 运行的、因「抢不到 runner」被取消的
作业，调用 rerun-failed-jobs，然后轮询到这一轮跑完；仍被抢就再等再重跑，直到
用完 --max-retries。真的因为构建失败而红掉的作业不会被它重跑——那种要修代码。

用法：
    python scripts/rerun_release.py --dry-run          # 只看会做什么
    python scripts/rerun_release.py                    # 自动兜底，最多 3 轮
    python scripts/rerun_release.py --run-id 51933259168 --interval 60

令牌从环境变量 GITHUB_TOKEN（或 OMNIFORM_PAT）读，不接受命令行传参，
避免令牌留在 shell 历史里。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com"
DEFAULT_REPO = "myh0420/wanxiang-omniform"
# 托管机器池没空位的取消，文案固定（实测原文：
# "The job was not acquired by Runner of type hosted even after multiple attempts"）；
# 只有命中它才自动重跑，别的取消原因（人工取消、超时）不碰。
RUNNER_STARVED = "not acquired by Runner"


def _token() -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("OMNIFORM_PAT")
    if not token:
        raise SystemExit("缺少令牌：请设置环境变量 GITHUB_TOKEN 或 OMNIFORM_PAT")
    return token


def _request(method: str, path: str, token: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{API}{path}" if path.startswith("/") else path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "wanxiang-rerun",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        body = resp.read()
    return json.loads(body) if body.strip() else {}


def _latest_release_run(repo: str, token: str) -> dict:
    runs = _request("GET", f"/repos/{repo}/actions/runs?per_page=20&event=workflow_dispatch",
                    token)
    for run in runs.get("workflow_runs", []):
        if run.get("name", "").lower().startswith("release"):
            return run
    raise SystemExit("没找到 workflow_dispatch 触发的 Release 运行")


def _jobs(repo: str, run_id: int, token: str) -> list[dict]:
    return _request("GET", f"/repos/{repo}/actions/runs/{run_id}/jobs?per_page=50",
                    token).get("jobs", [])


def _starved(job: dict, repo: str, token: str) -> bool:
    """这个被取消的作业，是不是因为抢不到 runner。"""
    if job.get("conclusion") != "cancelled":
        return False
    check_run_id = job.get("id")
    if not check_run_id:
        return False
    try:
        notes = _request("GET", f"/repos/{repo}/check-runs/{check_run_id}/annotations",
                         token)
    except urllib.error.HTTPError:
        return False
    return any(RUNNER_STARVED in (note.get("message") or "") for note in notes or [])


def _wait(repo: str, run_id: int, token: str, interval: int, limit: int) -> dict:
    """轮询到这一轮跑完。读超时只当「这一轮没拿到状态」，下一轮再看——
    实测 1.56.0 发版时重跑本身成功了，脚本却因为一次 read timeout 崩栈退出，
    退出码变成 1，看上去像失败。网络抖一下不该让兜底脚本自己先倒下。"""
    last: dict = {}
    for _ in range(limit):
        try:
            run = _request("GET", f"/repos/{repo}/actions/runs/{run_id}", token)
        except urllib.error.HTTPError:
            raise
        except (TimeoutError, OSError) as exc:
            print(f"  取状态时网络抖了一下（{exc.__class__.__name__}），"
                  f"{interval} 秒后再看")
            time.sleep(interval)
            continue
        last = run
        if run.get("status") == "completed":
            return run
        time.sleep(interval)
    print("  等太久了还没跑完，先按当前状态判")
    return last or _request("GET", f"/repos/{repo}/actions/runs/{run_id}", token)


def main() -> int:
    parser = argparse.ArgumentParser(description="发布流水线的 runner 抢占兜底重跑")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--run-id", type=int, default=0)
    parser.add_argument("--max-retries", type=int, default=3)
    parser.add_argument("--interval", type=int, default=60, help="轮询间隔（秒）")
    parser.add_argument("--timeout-minutes", type=int, default=90, help="单轮最多等多久")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    token = _token()
    run = (_request("GET", f"/repos/{args.repo}/actions/runs/{args.run_id}", token)
           if args.run_id else _latest_release_run(args.repo, token))
    run_id = run["id"]
    print(f"运行 {run_id}：{run.get('status')}/{run.get('conclusion')} "
          f"（第 {run.get('run_attempt', 1)} 次尝试）")

    for attempt in range(args.max_retries + 1):
        jobs = _jobs(args.repo, run_id, token)
        starved = [job["name"] for job in jobs if _starved(job, args.repo, token)]
        failed = [job["name"] for job in jobs
                  if job.get("status") == "completed" and job.get("conclusion") == "failure"]
        print("  作业：" + "，".join(
            f"{job['name']}={job.get('status')}/{job.get('conclusion')}" for job in jobs))
        if failed:
            print(f"  真的失败了：{', '.join(failed)}——这类要修代码，脚本不重跑")
            return 2
        if not starved:
            print("  没有被 runner 抢占的作业，收工")
            return 0 if run.get("conclusion") == "success" else 1
        print(f"  被 runner 抢占取消：{', '.join(starved)}")
        if attempt >= args.max_retries:
            print(f"  已经重跑 {args.max_retries} 次仍被抢占，交给人工处理")
            return 3
        if args.dry_run:
            print("  --dry-run：只报告，不发重跑请求")
            return 0
        _request("POST", f"/repos/{args.repo}/actions/runs/{run_id}/rerun-failed-jobs",
                 token, {})
        print(f"  已触发第 {attempt + 1} 次重跑，等待完成…")
        run = _wait(args.repo, run_id, token, args.interval,
                    max(1, args.timeout_minutes * 60 // max(args.interval, 1)))
        print(f"  本轮结束：{run.get('status')}/{run.get('conclusion')}")
        if run.get("conclusion") == "success":
            return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
