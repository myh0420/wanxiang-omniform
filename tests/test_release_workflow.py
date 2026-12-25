"""发版工作流结构校验。

release.yml 是「一条命令发三平台」的唯一入口，改坏它不会让任何单测变红，
只会在真发版时炸。这里把结构钉死：三个构建 job、汇总 job 的依赖、必须注入
的两个 Secret、未签名放行开关、以及清单平台键。

只做静态检查，不联网、不触发 Actions。
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"

failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def steps_text(job: dict) -> str:
    return "\n".join(str(step) for step in job.get("steps", []))


def main() -> int:
    check("release.yml 存在", WORKFLOW.is_file(), str(WORKFLOW))
    if not WORKFLOW.is_file():
        print(f"\n{len(failures)} 项失败")
        return 1
    raw = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    jobs = data.get("jobs", {})
    check("四个 job 齐全", set(jobs) == {"windows", "linux", "macos", "publish"},
          str(sorted(jobs)))

    # 触发方式：手动，且能只出包不发布
    trigger = data.get(True, data.get("on", {}))
    dispatch = (trigger or {}).get("workflow_dispatch") or {}
    inputs = dispatch.get("inputs", {})
    check("workflow_dispatch 可手动触发", bool(dispatch))
    check("提供 version / publish 输入", {"version", "publish"} <= set(inputs),
          str(sorted(inputs)))
    check("publish 是布尔开关", inputs.get("publish", {}).get("type") == "boolean")

    # 三个构建 job 的产物与关键步骤
    check("windows 装 Inno Setup 并构建安装包",
          "innosetup" in steps_text(jobs["windows"]).lower()
          and "build_installer.py" in steps_text(jobs["windows"]))
    check("windows 生成安装包 .sha256",
          "<sha256>" in steps_text(jobs["windows"]).lower()
          or ".sha256" in steps_text(jobs["windows"]))
    check("linux 构建 AppImage（带 runtime）",
          "--appimage-tool" in steps_text(jobs["linux"])
          and "--appimage-runtime" in steps_text(jobs["linux"]))
    check("macos 跑 package_portable", "package_portable.py" in steps_text(jobs["macos"]))
    for job in ("windows", "linux", "macos"):
        check(f"{job} 上传 artifact", "upload-artifact" in steps_text(jobs[job]))

    # 汇总 job
    publish = jobs["publish"]
    check("publish 依赖三个构建 job",
          set(publish.get("needs", [])) == {"windows", "linux", "macos"},
          str(publish.get("needs")))
    check("publish 可被 publish=false 跳过", "inputs.publish" in str(publish.get("if", "")))
    body = steps_text(publish)
    check("publish 合并下载全部 artifact", "merge-multiple" in body)
    check("publish 调用 publish_release.py", "publish_release.py" in body)
    check("未签名安装包走 --allow-unsigned", "--allow-unsigned" in body)
    check("注入发布 token", "secrets.RELEASE_TOKEN" in body)
    check("注入清单签名私钥", "secrets.UPDATE_SIGNING_KEY_PEM" in body)
    check("私钥落到临时目录而不是仓库", 'RUNNER_TEMP' in body)

    # 清单平台键必须与 updater.platform_key() 的命名一致
    sys.path.insert(0, str(ROOT / "src"))
    from infrastructure.updater import platform_key  # noqa: PLC0415

    for machine, system, expect in [
        ("AMD64", "win32", "windows-x64"),
        ("x86_64", "linux", "linux-x64"),
        ("arm64", "darwin", "macos-arm64"),
    ]:
        check(f"平台键 {expect} 与 updater 一致",
              platform_key(machine, system) == expect, platform_key(machine, system))
        check(f"release.yml 使用 {expect}", expect in raw)

    total = len(failures)
    print(f"\n{'发版工作流测试全部通过' if total == 0 else f'{total} 项失败'}")
    return 1 if total else 0


if __name__ == "__main__":
    raise SystemExit(main())
