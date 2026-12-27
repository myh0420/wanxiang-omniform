"""PyInstaller 打包入口。

- 无参数 / 双击：桌面窗口模式
- `OmniForm.exe --web [--port 8766] [--host 127.0.0.1]`：只跑 Web 服务
- `OmniForm.exe --check-engines`：检查外部引擎是否就位

打包后 data/、.runtime/、tools/ 都在 exe 同级目录，前端资源在 _internal/web。
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

_CLI_COMMANDS = {"convert", "targets", "watch"}


def is_cli_command(args: list[str]) -> bool:
    """打包入口也接受 CLI 子命令；真正的控制台版是 OmniForm-cli.exe。"""
    return bool(args) and args[0] in _CLI_COMMANDS


def _run_web(args: list[str]) -> None:
    import argparse

    from interfaces.web_api import run

    parser = argparse.ArgumentParser(prog="OmniForm")
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--lan", action="store_true",
                        help="允许同一局域网内的手机访问（随机口令 + 二维码）")
    parsed, _ = parser.parse_known_args(args)
    run(parsed.host, parsed.port, lan_access=parsed.lan)


def _run_desktop() -> None:
    import webview

    from interfaces import lan
    from interfaces.web_api import (create_server, get_config, output_root,
                                    start_locale_auto_update)

    # 与 interfaces/desktop.py 同一条判断：设置里开着手机访问就绑 0.0.0.0，
    # 两个桌面入口不能一个能开、一个开不了。
    try:
        want_lan = get_config().get("lan_access") is True
    except Exception:
        want_lan = False
    host = "0.0.0.0" if want_lan else "127.0.0.1"
    server = create_server(host, 0)     # 端口 0：系统分配，避免 8766 被占时静默错配
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    start_locale_auto_update()
    if lan.bound_lan():
        lan.write_access_file(port, output_root() / "lan-access.txt")
        lan.write_qr_png(port, output_root() / "lan-access.png")
    try:
        webview.create_window("万象 OmniForm", f"http://127.0.0.1:{port}",
                              width=1180, height=780, min_size=(900, 600))
        # 与 desktop.py 同一条启动路径：图标 + 固定用户数据目录，别各写一套
        from interfaces.desktop import start_ui, window_icon
        start_ui(webview, window_icon())
    finally:
        server.shutdown()
        server.server_close()


def _configure_stdio() -> None:
    """Windows 控制台默认不是 UTF-8，中文版本号/引擎名会变乱码。"""
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass


def main() -> None:
    args = sys.argv[1:]
    _configure_stdio()
    if "--version" in args or "-V" in args:
        from version import __version__

        print(f"万象 OmniForm {__version__}")
        return
    if "--help" in args or "-h" in args:
        print(
            "万象 OmniForm\n\n"
            "用法：\n"
            "  OmniForm                         打开桌面窗口\n"
            "  OmniForm --web [--host H] [--port P]  只启动 Web 服务\n"
            "  OmniForm --check-engines [--json] [--strict]\n"
            "                                   检查 FFmpeg / UnRAR / LibreOffice\n"
            "                                   --json 输出机器可读结果；"
            "--strict 有缺失时退出码 2\n"
            "  OmniForm targets <文件>           查看可转换目标\n"
            "  OmniForm convert <文件...> <格式> 命令行转换\n"
            "  OmniForm --version               显示版本\n"
        )
        return
    if is_cli_command(args):
        from interfaces.cli import main as cli_main
        cli_main()
        return
    if "--check-engines" in args:
        from interfaces.web_api import engine_status

        items = engine_status()
        missing = [item for item in items if not item["ready"]]
        if "--json" in args:
            # 给服务器 / CI 用的稳定结构：字段只增不改，脚本可直读。
            from version import __version__

            payload = {
                "app": "OmniForm",
                "version": __version__,
                "platform": sys.platform,
                "ok": not missing,
                "missing": [item.get("id") or "" for item in missing],
                "engines": [
                    {
                        "id": item.get("id") or "",
                        "name": item.get("name") or "",
                        "ready": bool(item.get("ready")),
                        "path": item.get("path") or "",
                        "source": item.get("source") or "missing",
                    }
                    for item in items
                ],
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            for item in items:
                flag = "OK" if item["ready"] else "MISSING"
                print(f"[{flag}] {item['name']}: {item['path'] or '未找到'}")
            if missing:
                # 默认不改变退出码，老脚本照旧；要判死请加 --strict。
                names = ", ".join(str(item.get("id") or item.get("name"))
                                  for item in missing)
                print(f"缺失 {len(missing)} 项：{names}")
        if "--strict" in args and missing:
            raise SystemExit(2)
        return
    if "--web" in args:
        _run_web(args)
    else:
        _run_desktop()


if __name__ == "__main__":
    main()
