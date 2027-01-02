"""把已签名安装器和 update.json 发布到 GitHub Releases。

发布仓库必须公开，否则更新器无法匿名下载。源码仓库可以保持私有。

用法：
    set GITHUB_TOKEN=...
    python scripts/publish_release.py --repo myh0420/wanxiang-omniform-releases

默认读取 dist/OmniForm-Setup-<版本>.exe，生成并上传 update.json。
未通过 Authenticode 校验的安装包会被拒绝；清单默认用 Ed25519 私钥签名，
私钥取 --signing-key、OMNIFORM_UPDATE_SIGNING_KEY 或 .secrets/update-signing-key.pem。
仅在没有代码签名证书时加 --allow-unsigned 发布手动安装版；自动更新默认仍拒绝未签名包。
macOS / Linux 等附件用 --extra-asset 重复指定，会和安装器、update.json 一起上传。
要让某个附件进入清单的平台条目，用 --platform-asset PLATFORM=PATH 指定，
例如 --platform-asset linux-x64=dist/OmniForm-1.42.0-linux-x86_64.AppImage；
同一平台可以给多个文件，第一个即该平台的主下载（旧客户端只认这一项）。
update.json 由本脚本自己生成，不需要再通过 --extra-asset 传一遍；真传了同名的也只会保留一份。
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.signature import (  # noqa: E402
    SignatureError,
    inspect_signer,
    verify_authenticode,
)
from infrastructure.update_signing import (  # noqa: E402
    UpdateSignatureError,
    verify_manifest,
)
from infrastructure.updater import UpdateError, build_manifest  # noqa: E402
from version import __version__  # noqa: E402

API = "https://api.github.com"
UA = "OmniForm-Release/1.0"

# 三平台是「完整一版」的定义，用来在说明里标出缺了什么。缺平台照样发（既有策略：
# 别让一次 runner 抢占白等一整轮），但发布页必须一眼看出这不是完整版本。
REQUIRED_PLATFORMS = ("windows-x64", "linux-x64", "macos-arm64")


class ReleaseError(RuntimeError):
    pass


def _request(method: str, url: str, token: str, data: bytes | None = None,
             content_type: str = "application/json") -> dict:
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": UA,
    }
    if data is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:500]
        raise ReleaseError(f"GitHub API {exc.code}：{body}") from exc
    except Exception as exc:
        raise ReleaseError(f"请求 GitHub 失败：{exc}") from exc
    return json.loads(raw) if raw else {}


def _upload(url: str, token: str, path: Path,
            content_type: str = "application/octet-stream",
            attempts: int = 3, timeout: int = 300) -> dict:
    """上传资产，失败重试。

    uploads.github.com 偶尔会在 POST 完成后不返回响应，一直卡到超时
    （1.41.1 就卡在 update.json 这一小步上）。单次超时给足，但失败要重来，
    否则只能手动补传。
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ReleaseError(f"上传地址必须是 HTTPS：{url}")
    target = parts.path + (f"?{parts.query}" if parts.query else "")
    size = path.stat().st_size
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return _upload_once(parts, target, token, path, size,
                                content_type, timeout)
        except (OSError, http.client.HTTPException) as exc:
            last = exc
            print(f"上传 {path.name} 第 {attempt}/{attempts} 次失败：{exc}")
            if attempt < attempts:
                time.sleep(2 * attempt)
    raise ReleaseError(f"上传 {path.name} 失败：{last}")


def _upload_once(parts, target: str, token: str, path: Path, size: int,
                 content_type: str, timeout: int) -> dict:
    conn = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.putrequest("POST", target)
        for key, value in {
            "Authorization": f"token {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": UA,
            "Content-Type": content_type,
            "Content-Length": str(size),
        }.items():
            conn.putheader(key, value)
        conn.endheaders()
        with path.open("rb") as src:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                conn.send(chunk)
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status >= 400:
            raise ReleaseError(
                f"上传 {path.name} 失败（{resp.status}）："
                f"{raw.decode('utf-8', 'replace')[:500]}")
        return json.loads(raw or b"{}")
    finally:
        conn.close()


def _release_by_tag(repo: str, tag: str, token: str) -> dict | None:
    try:
        return _request("GET", f"{API}/repos/{repo}/releases/tags/{tag}", token)
    except ReleaseError:
        return None


def _ensure_readme(repo: str, token: str) -> None:
    """空仓库没有默认分支，Release 会创建失败；先写一个 README 建初始提交。"""
    try:
        _request("GET", f"{API}/repos/{repo}/contents/README.md", token)
        return
    except ReleaseError:
        pass
    text = "# 万象 OmniForm 发布仓库\n\n这里只存放安装包与 update.json，源码在私有仓库。\n"
    payload = json.dumps({
        "message": "chore: 初始化发布仓库",
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
    }).encode("utf-8")
    _request("PUT", f"{API}/repos/{repo}/contents/README.md", token, payload)
    print("已初始化发布仓库 README")


def _delete_asset(repo: str, release: dict, name: str, token: str) -> None:
    for asset in release.get("assets", []):
        if asset.get("name") == name:
            _request("DELETE", f"{API}/repos/{repo}/releases/assets/{asset['id']}", token)


def missing_platforms(platform_files: dict[str, list[Path]],
                      required: tuple[str, ...] = REQUIRED_PLATFORMS) -> list[str]:
    """清单里缺哪些必需平台，按 REQUIRED_PLATFORMS 的顺序给出。"""
    return [name for name in required if not platform_files.get(name)]


def incomplete_note(notes: str, missing: list[str]) -> str:
    """缺平台时在说明最前面加一句：发布页上先看到「这不是完整版本」。"""
    if not missing:
        return notes
    head = (f"**本版暂缺 {'、'.join(missing)} 的包**：该平台构建失败或缺资产，"
            "补齐后会重传同一版本，其余平台可正常下载。")
    return f"{head}\n\n{notes}".strip() if notes else head


def readme_links(text: str, tag: str) -> list[str]:
    """README 里指向该 tag 的下载链接（去重排序），发版后逐个核对别留死链。"""
    pattern = re.compile(
        r"https://github\.com/[\w.-]+/[\w.-]+/releases/download/"
        + re.escape(tag) + r"/[^\s)\"'<>]+")
    return sorted(set(pattern.findall(text)))


def _json_get(url: str, token: str = "") -> dict:
    """匿名或带 token 的 GET；公开仓库的 latest 清单不需要 token。"""
    headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"token {token}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read() or b"{}")
    except Exception as exc:
        raise ReleaseError(f"取 {url} 失败：{exc}") from exc


def _head_status(url: str, timeout: int = 40) -> tuple[bool, str]:
    """HEAD 探一个下载链接：跟随重定向后 2xx 才算活。"""
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, str(resp.status)
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except Exception as exc:
        return False, f"请求失败：{exc}"


def verify_published(repo: str, tag: str, manifest: dict, token: str,
                     readme: Path | None = None) -> tuple[list[str], list[str]]:
    """发版后自检：资产齐不齐、latest 上的清单是不是本版、README 链接活不活。

    返回 (需要处理, 提示)。需要处理的是「发了但东西不对」：清单登记的主下载没上传、
    Release 里缺 update.json、Release 根本没建起来。缺平台造成的死链只进提示——
    既有策略允许缺平台先发，那种情况不算发布失败，但必须被看见。
    """
    serious: list[str] = []
    hints: list[str] = []
    release = None
    for _ in range(2):
        try:
            release = _release_by_tag(repo, tag, token)
        except ReleaseError as exc:
            return [f"查 Release 失败：{exc}"], hints
        if release is not None:
            break
        time.sleep(2)
    if release is None:
        return [f"发布仓库里找不到 {tag}"], hints

    names = {asset.get("name") for asset in release.get("assets", [])}
    for platform, entry in manifest.get("platforms", {}).items():
        assets = entry.get("assets") or [{}]
        main = assets[0].get("name")
        if main and main not in names:
            serious.append(f"{platform} 的主下载没在 Release 资产里：{main}")
    if "update.json" not in names:
        serious.append("Release 里没有 update.json（客户端拿不到更新清单）")

    latest_url = (f"https://github.com/{repo}/releases/latest/download/"
                  "update.json")
    try:
        latest = _json_get(latest_url, token)
        version = latest.get("version")
        if version != manifest.get("version"):
            hints.append(f"latest 上的清单是 {version}，不是本次的 "
                         f"{manifest.get('version')}")
        latest_platforms = set(latest.get("platforms", {}))
        for platform in manifest.get("platforms", {}):
            if platform not in latest_platforms:
                hints.append(f"latest 清单里没有 {platform} 这一格")
    except ReleaseError as exc:
        hints.append(str(exc))

    if readme is not None and readme.is_file():
        links = readme_links(readme.read_text(encoding="utf-8"), tag)
        if not links:
            hints.append(f"README 里没有 {tag} 的下载链接（发版前记得更新下载表）")
        for url in links:
            ok, detail = _head_status(url)
            if not ok:
                hints.append(f"README 链接不可达（{detail}）：{url}")
    return serious, hints


def publish(repo: str, tag: str, installer: Path | None, manifest: Path,
            notes: str, token: str,
            extras: list[Path] | None = None) -> dict:
    _ensure_readme(repo, token)
    release = _release_by_tag(repo, tag, token)
    if release is None:
        payload = json.dumps({
            "tag_name": tag,
            "name": f"万象 OmniForm {tag.lstrip('v')}",
            "body": notes,
            "draft": False,
            "prerelease": False,
        }).encode("utf-8")
        release = _request("POST", f"{API}/repos/{repo}/releases", token, payload)
    else:
        print(f"复用已有 Release：{tag}")

    upload_url = release["upload_url"].split("{", 1)[0]
    assets: list[tuple[Path, str]] = []
    if installer is not None:
        assets.append((installer, "application/octet-stream"))
    assets.append((manifest, "application/json"))
    for path in extras or []:
        assets.append((path, "application/octet-stream"))
        checksum = Path(f"{path}.sha256")
        if checksum.is_file():
            assets.append((checksum, "text/plain"))
    # 清单由本脚本自己生成，调用方再用 --extra-asset 传一份同名的 update.json
    # 属于常见误用：保留先出现的那份，不再直接报错，否则一次发布会卡在最后一步。
    seen: set[str] = set()
    unique: list[tuple[Path, str]] = []
    for path, ctype in assets:
        if path.name in seen:
            print(f"跳过重复资产：{path.name}（同名已在待上传列表里）")
            continue
        seen.add(path.name)
        unique.append((path, ctype))
    for path, ctype in unique:
        _delete_asset(repo, release, path.name, token)
        _upload(f"{upload_url}?name={urllib.parse.quote(path.name)}",
                token, path, ctype)
        print(f"已上传：{path.name}")

    time.sleep(0.5)
    return release


def main() -> int:
    parser = argparse.ArgumentParser(description="发布到 GitHub Releases")
    parser.add_argument("--repo", default="myh0420/wanxiang-omniform-releases")
    parser.add_argument("--version", default=__version__)
    parser.add_argument("--tag", default="")
    parser.add_argument("--installer", type=Path, default=None)
    parser.add_argument("--notes", default="")
    parser.add_argument("--notes-file", type=Path, default=None,
                        help="从文件读取 Release 说明（优先于 --notes）")
    parser.add_argument("--extra-asset", type=Path, action="append", default=[],
                        help="额外上传的附件，可重复指定（同名 .sha256 会自动带上）")
    parser.add_argument("--platform-asset", action="append", default=[],
                        metavar="PLATFORM=PATH",
                        help="把附件登记进 update.json 的平台条目，如 "
                             "linux-x64=dist/OmniForm-1.42.0-linux-x86_64.AppImage；"
                             "可重复，同一平台内第一个文件是该平台主下载。"
                             "登记的文件会自动加入上传列表")
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "update.json")
    parser.add_argument("--signing-key", default=os.environ.get(
        "OMNIFORM_UPDATE_SIGNING_KEY", ""))
    parser.add_argument("--publisher", default="",
                        help="安装包证书主体中必须包含的文本；默认取实际证书 Subject")
    parser.add_argument("--allow-unsigned", action="store_true")
    parser.add_argument("--no-verify", action="store_true",
                        help="发布后不做自检（资产 / latest 清单 / README 链接）；默认会做")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    version = args.version
    tag = args.tag or f"v{version}"
    installer = args.installer or (ROOT / "dist" / f"OmniForm-Setup-{version}.exe")
    if not installer.is_file():
        # Windows 那一格挂了不该让整单作废：另外两个平台的包 + 清单照发，
        # 清单里不写 windows-x64，老客户端检查更新时会看到「当前平台暂未
        # 提供自动更新包，请到发布页手动下载」——比整版发布失败清楚得多。
        print(f"安装包不存在：{installer}；本次不登记 windows-x64，只发其余平台")
        installer = None
    extras = [path.resolve() for path in args.extra_asset]
    for path in extras:
        if not path.is_file():
            print(f"额外附件不存在：{path}")
            return 2

    platform_files: dict[str, list[Path]] = {}
    if installer is not None:
        platform_files["windows-x64"] = [installer.resolve()]
    for raw in args.platform_asset:
        name, sep, value = raw.partition("=")
        name, value = name.strip(), value.strip()
        if not sep or not name or not value:
            print(f"--platform-asset 需要 PLATFORM=PATH 形式：{raw}")
            return 2
        path = Path(value).resolve()
        if not path.is_file():
            print(f"平台附件不存在：{path}")
            return 2
        bucket = platform_files.setdefault(name, [])
        if path not in bucket:
            bucket.append(path)
        if path not in extras:
            extras.append(path)
    if not platform_files:
        print("没有任何平台资产（既没有 Windows 安装包，也没有 --platform-asset），"
              "拒绝生成空清单。")
        return 2
    if args.notes_file:
        if not args.notes_file.is_file():
            print(f"说明文件不存在：{args.notes_file}")
            return 2
        notes = args.notes_file.read_text(encoding="utf-8")
    else:
        notes = args.notes

    missing = missing_platforms(platform_files)
    if missing:
        notes = incomplete_note(notes, missing)
        print(f"本次缺平台：{'、'.join(missing)}；Release 说明里会标注，"
              "补齐后重跑同一版本即可")

    sig = None
    if installer is not None:
        try:
            sig = verify_authenticode(installer)
        except SignatureError as exc:
            print(f"签名校验失败：{exc}")
            return 3
        if not sig.valid and not args.allow_unsigned:
            print(f"安装包未通过签名校验（{sig.status}），拒绝发布。")
            print("先运行 scripts/sign_windows.py；没有证书时可加 --allow-unsigned 发布手动安装版。")
            return 4
        if not sig.valid:
            print(f"警告：安装包未签名（{sig.status}）；发布后只能手动安装，"
                  "自动更新默认会被拒绝。")

    publisher = args.publisher.strip()
    thumbprint = ""
    if sig is not None and sig.valid:
        try:
            identity = inspect_signer(installer)
            thumbprint = identity.thumbprint
            if not publisher:
                publisher = identity.subject
        except SignatureError as exc:
            print(f"警告：无法读取签名证书主体：{exc}")
            if publisher:
                print("已显式指定 --publisher，继续发布。")

    signing_key = args.signing_key.strip()
    if not signing_key:
        default_key = ROOT / ".secrets" / "update-signing-key.pem"
        if default_key.is_file():
            signing_key = str(default_key)
    if not signing_key and not args.allow_unsigned:
        print("缺少更新清单签名私钥。")
        print("先运行 scripts/generate_update_key.py，或设置 "
              "OMNIFORM_UPDATE_SIGNING_KEY。")
        print("仅发布手动安装版时可加 --allow-unsigned。")
        return 4

    base_url = f"https://github.com/{args.repo}/releases/download/{tag}/"
    try:
        manifest = build_manifest(
            version, base_url, platform_files, notes=notes,
            signer_thumbprint=thumbprint, publisher=publisher,
            signing_key=signing_key or None,
        )
        key_id = verify_manifest(manifest, required=bool(signing_key))
    except (UpdateError, UpdateSignatureError, OSError) as exc:
        print(f"生成/校验更新清单失败：{exc}")
        return 4
    for name, entry in manifest["platforms"].items():
        print(f"清单平台 {name}：{len(entry['assets'])} 个包，"
              f"主下载 {entry['assets'][0]['name']}")
    if key_id:
        print(f"清单已签名，key_id={key_id}")
    else:
        print("警告：清单未签名，只能用于本地演练。")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                           encoding="utf-8")
    print(f"清单已生成：{args.output}")
    print(f"清单地址：https://github.com/{args.repo}/releases/latest/download/update.json")

    if args.dry_run:
        print("dry-run：不创建 Release，不上传文件。")
        return 0

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        print("缺少 GITHUB_TOKEN；需要 release 仓库的 Contents: Read and write 权限。")
        return 2
    try:
        release = publish(args.repo, tag, installer, args.output,
                          notes or f"万象 OmniForm {version}", token,
                          extras=extras)
    except ReleaseError as exc:
        print(str(exc))
        return 5
    print(f"发布完成：{release.get('html_url', '')}")
    if not args.no_verify:
        # 发了却缺资产、latest 清单还指着旧版本、README 链接是死的——这些都只有
        # 发布之后才看得见。1.66.5 那次就是人工 curl 才发现的，这里固化成一步。
        serious, hints = verify_published(args.repo, tag, manifest, token,
                                          readme=ROOT / "README.md")
        for item in serious:
            print(f"自检失败：{item}")
        for item in hints:
            print(f"提示：{item}")
        if serious:
            return 6
        if hints:
            print(f"发版自检：可用，但有 {len(hints)} 条提示")
        else:
            print("发版自检：Release 资产、latest 清单与 README 链接都对得上")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
