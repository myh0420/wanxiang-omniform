"""创建公开发布仓库（GitHub Releases 资产仓库）。

源码仓库可以保持私有，但 Release 资产必须放在公开仓库，
更新器才能匿名读取 update.json 和安装包。

用法：
    set GITHUB_TOKEN=...        （需要有 repo 权限）
    python scripts/create_release_repo.py
    python scripts/create_release_repo.py --repo myh0420/wanxiang-omniform-releases
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request

API = "https://api.github.com"
DEFAULT_NAME = "wanxiang-omniform-releases"


class RepoError(RuntimeError):
    pass


def _request(method: str, path: str, token: str, payload: dict | None = None):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "OmniForm-release-repo",
            **({"Content-Type": "application/json"} if data else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:400]
        if exc.code == 404 and method == "GET":
            return None
        raise RepoError(f"GitHub API {method} {path} 返回 {exc.code}: {detail}") from exc


def ensure_repo(token: str, owner: str, name: str) -> dict:
    existing = _request("GET", f"/repos/{owner}/{name}", token)
    if existing:
        if existing.get("private"):
            raise RepoError(
                f"{owner}/{name} 已存在但仍是私有仓库；私有仓库的 Release 资产无法匿名下载。")
        print(f"发布仓库已存在：{existing['html_url']}")
        return existing
    created = _request("POST", "/user/repos", token, {
        "name": name,
        "description": "万象 OmniForm 安装包与更新清单（公开只读）",
        "private": False,
        "has_issues": False,
        "has_wiki": False,
        "has_projects": False,
        "auto_init": False,
    })
    print(f"已创建公开仓库：{created['html_url']}")
    return created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get(
        "OMNIFORM_RELEASE_REPO", f"myh0420/{DEFAULT_NAME}"),
        help="owner/name，默认 %(default)s")
    args = parser.parse_args(argv)
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        print("缺少 GITHUB_TOKEN（需要 repo 权限）。")
        return 2
    owner, _, name = args.repo.partition("/")
    if not owner or not name:
        print("--repo 必须是 owner/name。")
        return 2
    try:
        ensure_repo(token, owner, name)
    except RepoError as exc:
        print(f"失败：{exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
