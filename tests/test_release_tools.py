"""脚本 scripts/rerun_release.py 的分支判定：抢 runner 才重跑，真失败不重跑。

这个脚本是发版工具，坏了不会有人立刻发现（下一次发版才会）。所以把它的判定
逻辑用假的 API 响应钉住：不联网、不真的触发重跑。
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "src", ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import rerun_release as rr  # noqa: E402

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  通过  {name}")
    else:
        failed += 1
        print(f"  失败  {name}" + (f"（{detail}）" if detail else ""))


def fake_api(run: dict, jobs: list[dict], notes: dict[int, list[str]],
             reruns: list[int]) -> types.SimpleNamespace:
    """按路径返回预设响应；rerun 请求只记一笔，不动网络。"""
    calls: list[str] = []

    def _request(method: str, path: str, token: str, payload=None):
        calls.append(f"{method} {path}")
        if path.endswith("/jobs?per_page=50"):
            return {"jobs": jobs}
        if path.endswith(f"/actions/runs/{run.get('id')}"):
            return run
        if "/check-runs/" in path and path.endswith("/annotations"):
            job_id = int(path.split("/check-runs/")[1].split("/")[0])
            return [{"message": text} for text in notes.get(job_id, [])]
        if path.endswith("/rerun-failed-jobs"):
            reruns.append(1)
            run.update({"status": "completed", "conclusion": "success"})
            return {}
        if path.endswith("/actions/runs?per_page=20&event=workflow_dispatch"):
            return {"workflow_runs": [run]}
        raise AssertionError(f"未预设的路径：{path}")

    return types.SimpleNamespace(_request=_request, calls=calls)


def run_main(api, argv: list[str]) -> int:
    original_request, original_token, original_sleep = rr._request, rr._token, rr.time.sleep
    rr._request = api._request
    rr._token = lambda: "fake"
    rr.time.sleep = lambda _seconds: None
    argv_backup = sys.argv
    sys.argv = ["rerun_release.py", *argv]
    try:
        return rr.main()
    finally:
        rr._request, rr._token, rr.time.sleep = original_request, original_token, original_sleep
        sys.argv = argv_backup


def main() -> int:
    starved_note = ("The job was not acquired by Runner of type hosted even after "
                    "multiple attempts")

    print("[1] 成功的运行：不重跑")
    run = {"id": 1, "status": "completed", "conclusion": "success", "run_attempt": 2,
           "name": "Release"}
    jobs = [{"id": 11, "name": "Windows x64", "status": "completed",
             "conclusion": "success"},
            {"id": 12, "name": "macOS arm64", "status": "completed",
             "conclusion": "success"}]
    api = fake_api(run, jobs, {}, [])
    code = run_main(api, ["--run-id", "1"])
    check("退出码 0", code == 0, str(code))
    check("没有发重跑", not api.calls or not any("rerun" in c for c in api.calls),
          str(api.calls))

    print("[2] 因抢不到 runner 被取消：自动重跑一次")
    run2 = {"id": 2, "status": "completed", "conclusion": "failure", "run_attempt": 1,
            "name": "Release"}
    jobs2 = [{"id": 21, "name": "Windows x64", "status": "completed",
              "conclusion": "success"},
             {"id": 22, "name": "macOS arm64", "status": "completed",
              "conclusion": "cancelled"}]
    reruns: list[int] = []
    api2 = fake_api(run2, jobs2, {22: [starved_note]}, reruns)
    code2 = run_main(api2, ["--run-id", "2", "--max-retries", "1"])
    check("重跑了一次", len(reruns) == 1, str(len(reruns)))
    check("重跑后判定成功", code2 == 0, str(code2))

    print("[3] 真的构建失败：不重跑，交给人工")
    run3 = {"id": 3, "status": "completed", "conclusion": "failure", "run_attempt": 1,
            "name": "Release"}
    jobs3 = [{"id": 31, "name": "Windows x64", "status": "completed",
              "conclusion": "failure"}]
    reruns3: list[int] = []
    api3 = fake_api(run3, jobs3, {31: []}, reruns3)
    code3 = run_main(api3, ["--run-id", "3"])
    check("不发重跑", not reruns3, str(reruns3))
    check("退出码 2（有真失败）", code3 == 2, str(code3))

    print("[4] 只是取消但没有抢占标注：不重跑")
    run4 = {"id": 4, "status": "completed", "conclusion": "cancelled", "run_attempt": 1,
            "name": "Release"}
    jobs4 = [{"id": 41, "name": "Linux x64", "status": "completed",
              "conclusion": "cancelled"}]
    reruns4: list[int] = []
    api4 = fake_api(run4, jobs4, {41: ["Canceled by user"]}, reruns4)
    code4 = run_main(api4, ["--run-id", "4"])
    check("不发重跑", not reruns4, str(reruns4))
    check("退出码 1（没成功也不该重跑）", code4 == 1, str(code4))

    print("[5] 一直抢不到：用满重试次数后交人工")
    run5 = {"id": 5, "status": "completed", "conclusion": "cancelled", "run_attempt": 1,
            "name": "Release"}
    jobs5 = [{"id": 51, "name": "macOS arm64", "status": "completed",
              "conclusion": "cancelled"}]
    reruns5: list[int] = []
    api5 = fake_api(run5, jobs5, {51: [starved_note]}, reruns5)

    def stuck_request(method, path, token, payload=None):
        if "/check-runs/" in path:
            return [{"message": starved_note}]
        if path.endswith("/jobs?per_page=50"):
            return {"jobs": [{"id": 51, "name": "macOS arm64", "status": "completed",
                              "conclusion": "cancelled"}]}
        if path.endswith("/rerun-failed-jobs"):
            reruns5.append(1)
            return {}
        if path.endswith("/actions/runs/5"):
            return {"id": 5, "status": "in_progress", "conclusion": None}
        raise AssertionError(path)

    api5._request = stuck_request
    code5 = run_main(api5, ["--run-id", "5", "--max-retries", "2", "--interval", "0",
                            "--timeout-minutes", "0"])
    check("重跑到上限就停", len(reruns5) == 2, str(len(reruns5)))
    check("退出码 3（仍需人工）", code5 == 3, str(code5))

    print("[6] 轮询时读超时：脚本不能自己崩，下一轮再看")
    run6 = {"id": 6, "status": "completed", "conclusion": "failure", "run_attempt": 1,
            "name": "Release"}
    jobs6 = [{"id": 61, "name": "Windows x64", "status": "completed",
              "conclusion": "success"},
             {"id": 62, "name": "macOS arm64", "status": "completed",
              "conclusion": "cancelled"}]
    reruns6: list[int] = []
    polls = {"count": 0}

    def flaky_request(method, path, token, payload=None):
        if "/check-runs/" in path:
            return [{"message": starved_note}]
        if path.endswith("/jobs?per_page=50"):
            return {"jobs": jobs6}
        if path.endswith("/rerun-failed-jobs"):
            reruns6.append(1)
            return {}
        if path.endswith("/actions/runs/6"):
            polls["count"] += 1
            if polls["count"] == 2:      # 重跑后的第一次轮询就超时
                raise TimeoutError("The read operation timed out")
            return {"id": 6, "status": "completed", "conclusion": "success"}
        raise AssertionError(path)

    api6 = fake_api(run6, jobs6, {62: [starved_note]}, reruns6)
    api6._request = flaky_request
    code6 = run_main(api6, ["--run-id", "6", "--max-retries", "1", "--interval", "0"])
    check("超时前已经发了重跑", len(reruns6) == 1, str(len(reruns6)))
    check("超时没让脚本崩（退出码 0）", code6 == 0, str(code6))

    print(f"\n合计 {passed + failed} 项，失败 {failed} 项")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
