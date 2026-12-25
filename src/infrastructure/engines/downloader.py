"""引擎安装包的下载：断点续传 + 统一进度回报。

三个附加包管理器（LibreOffice / wheel 引擎 / OCR 附加包）原来各写一份
`urlopen` 循环，行为是「每次从 0 开始写 `.part`」。LibreOffice 的 MSI 有
359MB，校园网或酒店 Wi-Fi 断一次就得从头再下，用户看到的就是「装了半小时
还是失败」。这里把下载收敛成一份实现，供三个管理器共用：

- 半成品固定叫 `<目标文件>.part`，续传前先看它已经有多少字节；
- 服务器认 `Range` 时从断点往后接（206），并核对 `Content-Range` 的总长；
- 服务器不认 `Range`（回 200）就从 0 重写，绝不把陌生字节拼在旧半成品后面；
- 半成品的身份记在 `<目标文件>.part.json`（url / etag / last-modified /
  total）：换 URL 或换版本时先丢掉旧半成品，否则会把两个版本拼成一个必然
  校验失败的怪文件；
- 服务器回 416（范围越界）说明半成品已经不可信，删掉重下一次；
- 失败时**保留**半成品与它的身份文件，下次点安装接着下（这是续传的意义）；
  只有内容校验失败才该删。

进度按 `report(percent, message)` 回报，percent 是**本次文件**的 0–100，
区间换算（比如 5%–70%）由调用方负责，避免这个模块耦合 UI 的进度模型。
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

USER_AGENT = "OmniForm/1.0 (+https://github.com/)"
_CHUNK = 1 << 20


class DownloadError(RuntimeError):
    """下载失败；`.part` 会保留，下次调用可以接着续。"""


@dataclass
class DownloadResult:
    path: Path
    bytes_written: int      # 本次写入的字节数
    resumed_from: int       # 续传起点；0 表示从头下
    total: int | None       # 服务器给的总长（未知时 None）


def _meta_path(part: Path) -> Path:
    return Path(str(part) + ".json")


def _load_meta(part: Path) -> dict:
    path = _meta_path(part)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_meta(part: Path, meta: dict) -> None:
    try:
        _meta_path(part).write_text(
            json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _drop(part: Path) -> None:
    part.unlink(missing_ok=True)
    _meta_path(part).unlink(missing_ok=True)


def _parse_content_range(value: str | None) -> tuple[int, int | None]:
    """`bytes 100-999/1000` → (起点, 总长)；总长写成 `*` 时为 None。"""
    if not value:
        return -1, None
    try:
        unit, _, spec = value.partition(" ")
        if unit.strip().lower() != "bytes":
            return -1, None
        span, _, total_text = spec.strip().partition("/")
        start_text = span.split("-", 1)[0]
        total = None if total_text.strip() == "*" else int(total_text)
        return int(start_text), total
    except (ValueError, AttributeError):
        return -1, None


def download(url: str,
             dest: Path,
             *,
             part: Path | None = None,
             report: Callable[[int, str], None] | None = None,
             timeout: int = 60,
             resume: bool = True,
             user_agent: str = USER_AGENT) -> DownloadResult:
    """把 `url` 下到 `dest`，支持断点续传。

    `part` 可以显式给（管理器习惯自己拼 `.part`），默认同名加后缀。
    `report(percent, message)` 里 percent 是本次文件的 0–100 整数。
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = Path(part) if part is not None else dest.with_suffix(
        dest.suffix + ".part")

    # 半成品身份对不上（换了 URL/版本）就先丢掉，否则会拼出必坏的文件
    meta = _load_meta(part)
    if part.is_file() and meta.get("url") not in (None, url):
        _drop(part)
        meta = {}
    if not part.is_file():
        meta = {"url": url}

    have = part.stat().st_size if part.is_file() else 0
    if not resume:
        have = 0
        _drop(part)

    headers = {"User-Agent": user_agent, "Accept": "application/octet-stream"}
    if have:
        headers["Range"] = f"bytes={have}-"
        validator = meta.get("etag") or meta.get("last_modified")
        if validator:
            headers["If-Range"] = validator

    if report:
        report(0, f"已下载 {have / (1 << 20):.0f}MB，正在续传" if have
               else "正在连接下载站")

    req = Request(url, headers=headers)
    try:
        resp = urlopen(req, timeout=timeout)
    except HTTPError as exc:
        if exc.code == 416 and have:
            # 半成品比服务器上的文件还长（或范围已失效）：删了重下一次
            _drop(part)
            return download(url, dest, part=part, report=report,
                            timeout=timeout, resume=False, user_agent=user_agent)
        raise DownloadError(f"下载站返回 HTTP {exc.code}") from exc
    except URLError as exc:
        raise DownloadError(f"连接下载站失败：{exc.reason}") from exc

    with resp:
        status = getattr(resp, "status", None) or 200
        start = 0
        total: int | None = None
        if status == 206 and have:
            start, total = _parse_content_range(resp.headers.get("Content-Range"))
            if start != have:
                # 服务器给的不是我们要的断点，不能拼
                _drop(part)
                return download(url, dest, part=part, report=report,
                                timeout=timeout, resume=False,
                                user_agent=user_agent)
        else:
            start = 0
            try:
                total = int(resp.headers.get("Content-Length") or 0) or None
            except (TypeError, ValueError):
                total = None

        if total is None:
            cr_total = meta.get("total")
            total = cr_total if isinstance(cr_total, int) else None
        meta = {"url": url,
                "etag": resp.headers.get("ETag") or meta.get("etag"),
                "last_modified": (resp.headers.get("Last-Modified")
                                  or meta.get("last_modified")),
                "total": total}
        _save_meta(part, meta)

        written = 0
        done = start
        last_report = 0.0
        mode = "ab" if start else "wb"
        try:
            with open(part, mode) as out:
                while True:
                    chunk = resp.read(_CHUNK)
                    if not chunk:
                        break
                    out.write(chunk)
                    written += len(chunk)
                    done += len(chunk)
                    now = time.time()
                    if report and now - last_report >= 0.5:
                        last_report = now
                        pct = int(100 * done / total) if total else 0
                        got = f"{done / (1 << 20):.0f}MB"
                        size = f"/{total / (1 << 20):.0f}MB" if total else ""
                        report(min(99, pct), f"正在下载 {got}{size}")
        except OSError as exc:
            raise DownloadError(f"写入安装包失败：{exc}") from exc

    if total and done < total:
        raise DownloadError(
            f"下载不完整（{done / (1 << 20):.0f}MB / {total / (1 << 20):.0f}MB），"
            "已保留半成品，下次接着下")

    if dest.exists():
        dest.unlink()
    part.replace(dest)
    _meta_path(part).unlink(missing_ok=True)
    if report:
        report(100, "下载完成")
    return DownloadResult(path=dest, bytes_written=written,
                          resumed_from=start, total=total)


def partial_path(dest: Path) -> Path:
    """管理器与 UI 共用的半成品路径约定。"""
    dest = Path(dest)
    return dest.with_suffix(dest.suffix + ".part")


def describe_partial(dest: Path) -> str:
    """给失败提示用的「还剩多少没下」文案；没有半成品时返回空串。"""
    part = partial_path(dest)
    if not part.is_file():
        return ""
    have = part.stat().st_size
    if have <= 0:
        return ""
    meta = _load_meta(part)
    total = meta.get("total")
    if isinstance(total, int) and total > have:
        left = (total - have) / (1 << 20)
        return f"已下 {have / (1 << 20):.0f}MB，还差 {left:.0f}MB"
    return f"已下 {have / (1 << 20):.0f}MB"
