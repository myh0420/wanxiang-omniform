"""手机访问：局域网监听、一次配对、二维码。

三条入口共用这一份逻辑，任何一条都不许缺能力：

1. 桌面壳（pywebview 窗口）—— 开启后窗口内可直接看链接与二维码；
2. 命令行 `--web --lan` —— 终端打印链接与口令；
3. 手机浏览器 —— 扫码带上口令，配对一次种 cookie，之后按 cookie 放行。

安全边界（宁紧不松）：手机侧只放行「看目标、传文件、转换、看进度、取件」，
改设置、挑目录、装引擎、装语言包、装更新一律只认本机。口令 6 位数字，配对时
换成 32 位随机 session 存 cookie；同一 IP 失败 5 次锁 60 秒，避免被穷举。
"""

from __future__ import annotations

import base64
import hmac
import io
import secrets
import socket
import threading
import time
from pathlib import Path

CODE_LEN = 6
COOKIE_NAME = "omniform_lan"
LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}
FAIL_LIMIT = 5
FAIL_WINDOW = 60.0

_lock = threading.Lock()
_state = {
    "enabled": False,          # 用户设置里是否开着
    "bound_host": "127.0.0.1",  # 本次进程实际监听的地址
    "code": "",               # 一次性口令，进程内随机
    "sessions": {},           # session -> {"ip": str, "ts": float}
    "fails": {},              # ip -> [时间戳]
}

# 手机侧允许的接口。没列进来的一律 403——宁可手机少个按钮，不让它改设置。
MOBILE_GET = {
    "/api/targets", "/api/job", "/api/jobs", "/api/history", "/api/download",
    "/api/share", "/api/settings", "/api/presets", "/api/fonts",
    "/api/fonts/install/progress", "/api/lan", "/api/lan/qr.png",
    "/api/locales",
    # 打印机列表是只读查询：手机当遥控器时也要能选「打哪台」，否则只能默默
    # 落到电脑的系统默认机上（那台可能是 Microsoft Print to PDF）
    "/api/printers",
    # 产物预览：手机上直接翻页看稿、听音频、看视频（只读，且只认任务号反查）
    "/api/preview", "/api/preview/meta", "/api/preview/page",
    "/api/preview/pages",
}
MOBILE_POST = {
    "/api/convert", "/api/cancel", "/api/retry",
    "/api/fonts/preflight", "/api/fonts/decision",
}


def _new_code() -> str:
    return f"{secrets.randbelow(900000) + 100000}"


def code() -> str:
    """当前口令。首次取用时生成，进程内不变。"""
    with _lock:
        if not _state["code"]:
            _state["code"] = _new_code()
        return _state["code"]


def rotate_code() -> str:
    """换一个口令（老 session 一并作废）。"""
    with _lock:
        _state["code"] = _new_code()
        _state["sessions"].clear()
        _state["fails"].clear()
        return _state["code"]


def set_enabled(flag: bool) -> None:
    with _lock:
        _state["enabled"] = bool(flag)


def is_enabled() -> bool:
    with _lock:
        return bool(_state["enabled"])


def note_bind(host: str) -> None:
    """记下本次实际监听地址：设置里改了开关也要重启才生效，界面据此说实话。"""
    with _lock:
        _state["bound_host"] = str(host or "127.0.0.1")


def bound_host() -> str:
    with _lock:
        return _state["bound_host"]


def bound_lan() -> bool:
    """进程当前是否真的对局域网开着（而不是设置里写着开）。"""
    return bound_host() not in ("127.0.0.1", "::1")


def is_loopback(hostname: str) -> bool:
    return (hostname or "").strip().lower() in LOOPBACK


def lan_ipv4() -> list[str]:
    """本机对外的 IPv4 列表（不含回环与 169.254 链路本地）。"""
    found: list[str] = []
    # 默认出口地址：连一个文档保留地址（192.0.2.0/24）只为让系统选路，不发包
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.settimeout(0.2)
            probe.connect(("192.0.2.1", 9))
            found.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.append(info[4][0])
    except OSError:
        pass
    out: list[str] = []
    for ip in found:
        if not ip or ip.startswith("127.") or ip.startswith("169.254."):
            continue
        if ip not in out:
            out.append(ip)
    return out


def urls(port: int) -> list[str]:
    """手机能打开的地址列表（第一项给二维码用）。"""
    return [f"http://{ip}:{port}" for ip in lan_ipv4()]


def pair_url(port: int) -> str:
    """二维码内容：把口令带上，扫完一次就种 cookie。"""
    ips = lan_ipv4()
    base = f"http://{ips[0]}:{port}" if ips else f"http://127.0.0.1:{port}"
    return f"{base}/?t={code()}"


def _qr_matrix(text: str):
    try:
        import segno
    except ImportError:
        return None
    return segno.make(text, error="m")


def qr_png(text: str, scale: int = 6) -> bytes | None:
    """二维码 PNG。没装 segno 就返回 None，调用方退化成「手输链接 + 口令」。"""
    qr = _qr_matrix(text)
    if qr is None:
        return None
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=scale, border=2)
    return buf.getvalue()


def qr_data_uri(text: str) -> str:
    png = qr_png(text)
    if not png:
        return ""
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _client_ip(handler) -> str:
    try:
        return str(handler.client_address[0])
    except Exception:
        return ""


def _fails_for(ip: str) -> list[float]:
    now = time.time()
    hits = [t for t in _state["fails"].get(ip, []) if now - t < FAIL_WINDOW]
    _state["fails"][ip] = hits
    return hits


def locked_out(ip: str) -> bool:
    with _lock:
        return len(_fails_for(ip)) >= FAIL_LIMIT


def try_pair(ip: str, given: str) -> str:
    """核对口令，成功返回 session；失败记一次并返回空串。

    注意：本函数全程持 `_lock`，内部不能再调 `code()`——那是同一把非可重入
    锁，会把自己锁死（第一次配对就整站卡住）。这里直接读 `_state["code"]`。
    """
    with _lock:
        if len(_fails_for(ip)) >= FAIL_LIMIT:
            return ""
        current = _state["code"] or _new_code()
        _state["code"] = current
        if hmac.compare_digest(str(given or ""), current):
            token = secrets.token_hex(16)
            _state["sessions"][token] = {"ip": ip, "ts": time.time()}
            _state["fails"][ip] = []
            return token
        _state["fails"].setdefault(ip, []).append(time.time())
        return ""


def session_ok(ip: str, token: str) -> bool:
    with _lock:
        row = _state["sessions"].get(str(token or ""))
        return bool(row and row["ip"] == ip)


def drop_session(token: str) -> None:
    with _lock:
        _state["sessions"].pop(str(token or ""), None)


def sessions_count() -> int:
    with _lock:
        return len(_state["sessions"])


def cookie_value(handler) -> str:
    raw = handler.headers.get("Cookie") or ""
    for chunk in raw.split(";"):
        name, _, value = chunk.strip().partition("=")
        if name == COOKIE_NAME:
            return value.strip()
    return ""


def allow_method(route: str, method: str) -> bool:
    """手机侧的白名单：路由级，不看参数。"""
    if method == "GET":
        if route == "/" or route in ("/app.css", "/skins.css", "/app.js", "/i18n.js",
                                     "/favicon.ico", "/brand/logo.ico"):
            return True
        if route.startswith("/brand/") or route.startswith("/locales/"):
            return True
        return route in MOBILE_GET
    if method == "POST":
        return route in MOBILE_POST
    return False


PAIR_PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>万象 OmniForm · 配对</title>
<style>
 body{margin:0;font:15px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
      background:#f6f7f5;color:#1f242b;display:flex;min-height:100vh;align-items:center;
      justify-content:center;padding:24px}
 .card{background:#fff;border:1px solid #e3e6e0;border-radius:14px;padding:26px 22px;
       max-width:360px;width:100%;box-shadow:0 6px 24px rgba(0,0,0,.05)}
 h1{font-size:18px;margin:0 0 6px}
 p{color:#6b7268;margin:0 0 16px;font-size:13px}
 input{width:100%;box-sizing:border-box;padding:12px 14px;border:1px solid #d8dcd4;
       border-radius:10px;font-size:20px;letter-spacing:6px;text-align:center;
       font-variant-numeric:tabular-nums}
 button{margin-top:14px;width:100%;padding:12px;border:0;border-radius:10px;
        background:#12796b;color:#fff;font-size:15px;font-weight:600}
 .err{color:#b3261e;font-size:13px;margin:10px 0 0}
 .hint{margin-top:16px;font-size:12px;color:#8a9086}
</style></head><body>
<div class="card">
  <h1>用手机访问电脑上的万象</h1>
  <p>在电脑的「设置 → 手机访问」里看 6 位口令，输进来即可。只在同一局域网内有效。</p>
  <form method="get" action="/">
    <input name="t" inputmode="numeric" maxlength="6" placeholder="口令" autofocus>
    <button type="submit">配对并进入</button>
  </form>
  __ERR__
  <div class="hint">手机侧只能选格式、传文件、转换与取件；改设置、装引擎仍需在电脑上操作。</div>
</div>
</body></html>"""

ERR_LOCKED = '<p class="err">尝试次数过多，请 1 分钟后再试。</p>'
ERR_WRONG = '<p class="err">口令不对，再看一眼电脑上的 6 位数字。</p>'


def pair_page(error: str = ""):
    body = PAIR_PAGE
    body = body.replace("__ERR__", {"locked": ERR_LOCKED, "wrong": ERR_WRONG}.get(error, ""))
    return body.encode("utf-8")


def access_file_text(port: int) -> str:
    lines = [
        "万象 OmniForm · 手机访问",
        "",
        f"口令：{code()}",
    ]
    for url in urls(port):
        lines.append(f"地址：{url}")
    lines += [
        "",
        "用法：手机连同一个 Wi-Fi，浏览器打开上面任一地址，输入口令；或直接扫二维码。",
        "手机侧可做的事：选格式、传文件、转换、看进度、下载产物。",
        "改设置、装引擎、装语言包请在电脑上操作。",
        "关闭方式：设置 → 手机访问 → 关闭，然后重启程序。",
    ]
    return "\n".join(lines) + "\n"


def write_access_file(port: int, path: Path) -> Path | None:
    """把链接与口令落盘：桌面模式没有控制台，用户还能从文件里找到。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(access_file_text(port), encoding="utf-8")
    except OSError:
        return None
    return path


def write_qr_png(port: int, path: Path) -> Path | None:
    png = qr_png(pair_url(port), scale=8)
    if not png:
        return None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png)
    except OSError:
        return None
    return path


def snapshot(port: int) -> dict:
    """给设置页与 /api/lan 的状态。"""
    return {
        "enabled": is_enabled(),
        "bound_host": bound_host(),
        "active": bound_lan(),
        "requires_restart": is_enabled() != bound_lan(),
        "code": code(),
        "urls": urls(port) if bound_lan() else [],
        "pair_url": pair_url(port) if bound_lan() else "",
        "qr": qr_data_uri(pair_url(port)) if bound_lan() else "",
        "sessions": sessions_count(),
        "qr_available": _qr_matrix("x") is not None,
    }
