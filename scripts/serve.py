"""一键启动网页版：挑一个真正空闲的端口，服务就绪后再开浏览器。

启动脚本（`启动-网页版.bat` / `启动-网页版.sh`）只负责找到解释器并调用这里，
平台差异都收敛在这个文件里。

两个刻意的设计：

1. **端口用「连得上」判断，而不是试 bind。** Windows 的 SO_REUSEADDR 允许两个
   进程同时绑同一端口，后来的那个 bind 成功却收不到请求（踩坑 D.52）；试 bind
   会误判为可用。
2. **先 bind 成功再开浏览器。** 旧脚本先 `start http://…` 再起服务，浏览器抢在
   服务前面打开就是白页 + `Failed to fetch`（用户实际遇到过）。这里 bind 之后
   才开，且给浏览器 0.6 秒的缓冲。
"""
from __future__ import annotations

import argparse
import pathlib
import socket
import sys
import threading
import webbrowser

ROOT = pathlib.Path(__file__).resolve().parents[1]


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="万象 OmniForm 网页版启动器")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=8766,
                        help="起始端口；被占用自动 +1（默认 8766）")
    parser.add_argument("--no-browser", action="store_true", help="只起服务，不开浏览器")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印将使用的地址后退出（给脚本自检用）")
    args = parser.parse_args(argv)

    port = pick_port(args.host, args.port)
    url = f"http://{args.host}:{port}/"
    if args.dry_run:
        print(url)
        return 0

    # 引擎探针与语言包检查都在 web_api 里，放到 dry-run 之后导入。
    if str(ROOT / "src") not in sys.path:
        sys.path.insert(0, str(ROOT / "src"))
    import interfaces.web_api as web_api

    try:
        server = web_api.create_server(args.host, port)
    except OSError as exc:
        print(f"端口 {args.host}:{port} 启动失败：{exc}", file=sys.stderr)
        return 3

    if port != args.port:
        print(f"端口 {args.port} 已被占用，改用 {port}。", flush=True)
    print(f"万象 OmniForm 网页版：{url}", flush=True)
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
