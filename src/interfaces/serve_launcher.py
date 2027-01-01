"""网页版启动器：挑一个真正空闲的端口，服务就绪后再开浏览器。

三个入口共用这一份实现：`omniform serve`、`scripts/serve.py`（`启动-网页版.bat`
调它）以及测试。原来只在 `scripts/serve.py` 里有，命令行想换个端口只能去调
`web_api.run()`——那条路写死端口，端口被占就直接退出，也不会开浏览器。

三个刻意的设计：

1. **端口用「连得上」判断，而不是试 bind。** Windows 的 SO_REUSEADDR 允许两个
   进程同时绑同一端口，后来的那个 bind 成功却收不到请求（踩坑 D.52）；试 bind
   会误判为可用。
2. **先 bind 成功再开浏览器。** 旧脚本先 `start http://…` 再起服务，浏览器抢在
   服务前面打开就是白页 + `Failed to fetch`（用户实际遇到过）。这里 bind 之后
   才开，且给浏览器 0.6 秒的缓冲。
3. **局域网只在显式 `--lan` 时开。** 默认只听本机，和设置页的开关是两回事：
   命令行给的是「这一次」的监听方式，不写配置。
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

LOOPBACK = "127.0.0.1"


def port_busy(host: str, port: int, timeout: float = 0.35) -> bool:
    """能连上就说明有人在听（而不是「bind 成功就算空闲」）。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def pick_port(host: str, start: int, tries: int = 50) -> int:
    """从 start 开始找第一个没人监听的端口。"""
    for port in range(start, start + tries):
        if not port_busy(host, port):
            return port
    raise SystemExit(
        f"{host} 上 {start}-{start + tries - 1} 都没有空闲端口，"
        f"请用 --port 指定别的起始端口")


def _lan_snapshot(port: int) -> dict | None:
    """问在跑的那个服务要一份 /api/lan；不是 OmniForm 或没响应就返回 None。"""
    try:
        with urllib.request.urlopen(f"http://{LOOPBACK}:{port}/api/lan",
                                    timeout=2.0) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None


def status_report(port: int) -> int:
    """`serve --status`：现在到底有没有在跑、手机还能不能连。

    以前只能靠「浏览器打开看看」回答这个问题，还得先记住上次用的是哪个端口。
    """
    url = f"http://{LOOPBACK}:{port}/"
    if not port_busy(LOOPBACK, port):
        print(f"{url} 上没有服务在跑。起一个：omniform serve --port {port}")
        return 1
    info = _lan_snapshot(port)
    if info is None:
        print(f"{url} 有程序在听，但它不是 OmniForm 网页版（拿不到 /api/lan）。")
        return 1
    print(f"正在运行：{url}")
    if info.get("active"):
        print(f"局域网：已开放（绑在 {info.get('bound_host') or '0.0.0.0'}），"
              f"口令 {info.get('code') or '-'}")
        if info.get("pair_url"):
            print(f"手机打开：{info['pair_url']}")
    else:
        print("局域网：未开放（只有本机能访问，想给手机连就加 --lan 重起一次）")
    if info.get("enabled") is False and info.get("active"):
        print("提示：本次是命令行或桌面壳开的，设置页里的开关还是关的；"
              "要长期开着，去设置页把「局域网访问」打开。")
    print(f"已连接手机数：{int(info.get('sessions') or 0)}")
    return 0


def _drop_lan_handoff(saved: Path | None, code: str) -> None:
    """服务停了就把口令交接文件删掉。

    留着它最误导：手机上打开还是「连不上」，但文件里写着口令，看着像还能用。
    只在内容里还是我们这串口令时才删——中途被另一个实例改写过的，不碰。
    """
    if not saved:
        return
    try:
        text = saved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    if not code or code not in text:
        return
    try:
        saved.unlink()
    except OSError:
        return
    print(f"已清掉这次的口令文件：{saved}", flush=True)


def _reuse_running(port: int, want_lan: bool, no_browser: bool) -> int | None:
    """这个端口上已经是自己的服务时，别悄悄再起一个。

    `pick_port()` 遇到占用会静默换下一个端口：双击两次 `启动-网页版.bat` 就有两个
    实例，各自往同一份 `lan-access.txt` 里写口令，后写的盖掉前面的——手机上拿着前
    一个口令还是连不上。所以先问一句「是不是自己」，是就报地址、开页面、收工。

    返回 None 表示该往下走正常启动流程。
    """
    if not port_busy(LOOPBACK, port):
        return None
    info = _lan_snapshot(port)
    if info is None:
        return None  # 端口上别的程序：照旧换端口
    url = f"http://{LOOPBACK}:{port}/"
    lan_active = bool(info.get("active"))
    if want_lan and not lan_active:
        # 这次要开局域网，可现有实例只听本机。监听方式改不了（得重起），
        # 硬起第二个又会让口令文件互相覆盖——把选择权交回用户。
        print(f"{url} 上已经有一个万象 OmniForm 在跑，但它只听本机。", flush=True)
        print("加 --lan 需要重起：关掉那个窗口（或 Ctrl+C）再来一次；"
              "想同时开两个就换 --port 另起。", flush=True)
        return 2
    print(f"万象 OmniForm 已经在跑了：{url}", flush=True)
    if lan_active:
        if info.get("pair_url"):
            print(f"手机打开：{info['pair_url']}", flush=True)
        print(f"口令 {info.get('code') or '-'}，已连接手机数 "
              f"{int(info.get('sessions') or 0)}", flush=True)
    else:
        print("局域网未开放（想给手机连就关掉它、加 --lan 重起一次）。", flush=True)
    if not no_browser:
        webbrowser.open(url)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="万象 OmniForm 网页版启动器")
    parser.add_argument("--host", default=LOOPBACK, help="监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=8766,
                        help="起始端口（默认 8766）；被别的程序占了自动 +1，"
                             "已经是自己在跑就直接打开那个实例")
    parser.add_argument("--lan", action="store_true",
                        help="同一局域网内的手机也能访问（随机口令 + 二维码）")
    parser.add_argument("--no-browser", action="store_true", help="只起服务，不开浏览器")
    parser.add_argument("--status", action="store_true",
                        help="只看这个端口上有没有在跑，不启动服务")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印将使用的地址后退出（给脚本自检用）")
    args = parser.parse_args(argv)

    if args.status:
        return status_report(args.port)

    # 端口判断走回环：bind 0.0.0.0 时若拿 0.0.0.0 去连，结果随系统而异。
    # 显式绑了别的地址（--host 192.168.x.x）时不按回环判断，免得把别人的服务认成自己。
    loopback_only = args.host.strip().lower() in ("", LOOPBACK, "localhost", "::1")
    if not args.dry_run and loopback_only:
        reuse = _reuse_running(args.port, args.lan, args.no_browser)
        if reuse is not None:
            return reuse
    port = pick_port(LOOPBACK, args.port)
    url = f"http://{LOOPBACK}:{port}/"
    if args.dry_run:
        print(url)
        return 0

    # 引擎探针与语言包检查都在 web_api 里，放到 dry-run 之后导入。
    import interfaces.web_api as web_api

    bind_host = "0.0.0.0" if args.lan else args.host
    try:
        server = web_api.create_server(bind_host, port)
    except OSError as exc:
        print(f"端口 {bind_host}:{port} 启动失败：{exc}", file=sys.stderr)
        return 3

    if port != args.port:
        print(f"端口 {args.port} 已被占用，改用 {port}。", flush=True)
    print(f"万象 OmniForm 网页版：{url}", flush=True)
    # 口令与手机地址由 web_api 统一报，别在这里另写一份格式。
    saved = web_api.announce_lan(server.server_address[1])
    print("关闭此窗口（或按 Ctrl+C）即可停止服务。", flush=True)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    # 预热（语言包检查 + 引擎探针）放后台：同步跑会让首屏白等十几秒。
    web_api.warmup_in_background()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。", flush=True)
    finally:
        server.shutdown()
        server.server_close()
        _drop_lan_handoff(saved, web_api.lan.code() if saved else "")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
