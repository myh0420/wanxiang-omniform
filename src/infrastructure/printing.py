"""把文件送到打印机：Windows 走 GDI（.NET PrintDocument），不额外装打印器。

为什么不用 Ghostscript / SumatraPDF：这两者都要额外下载、维护版本，而且
SumatraPDF 的静默打印只能打到默认打印机，选打印机还得靠命令行参数拼。
GDI 这条路只用系统自带的 .NET：把 PDF 每页渲染成位图，交给打印驱动画到纸上，
任何能装的打印机都能用（HP、兄弟、佳能、虚拟 PDF 打印机都一样）。

代价是文字变成位图（200 dpi 激光够用，需要更细调 print_dpi 到 300）。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
from pathlib import Path

# 打印机列表 60 秒缓存：设置页、格式墙都会问，别每次都起一个 PowerShell
_PRINTERS: dict = {"at": 0.0, "items": []}
_PRINTERS_TTL = 60.0
_PRINTERS_LOCK = threading.Lock()

# 单次打印的超时：几百页 + 慢打印机时要留足时间
PRINT_TIMEOUT = 600.0


class PrintEngine:
    """打印引擎适配器：只满足 Converter 的「引擎在位」接口。

    真正的动作在 print_pages 里，``run`` 永远不会被调到——打印不是「产出文件」，
    所以不存在 do_convert 之外的第二条路径。
    """

    def available(self) -> bool:
        # 恒为 True：打印通道缺失时要在 do_convert 里给出「没有打印机/没有
        # PowerShell」这种可操作的原因，而不是统一改写成「请先安装转换引擎」
        return True

    def run(self, job, preset, output):    # pragma: no cover - 不会被调用
        raise NotImplementedError("打印由 PrintConverter.do_convert 直接执行")


def _resource_dir() -> Path:
    """随包的 print/ 目录：源码运行时在 src/resources，打包后在 _MEIPASS/resources。

    与 update_signing 找公钥、web_api 找品牌图同一套「两处都查」的做法。
    """
    here = Path(__file__).resolve().parents[1] / "resources" / "print"
    if here.is_dir():
        return here
    try:
        import sys

        base = Path(getattr(sys, "_MEIPASS", ""))
        if base:
            return base / "resources" / "print"
    except Exception:                      # noqa: BLE001 - 定位失败时按空目录处理
        pass
    return here


def script_path() -> Path:
    return _resource_dir() / "pages.ps1"


def shell() -> str | None:
    """找可用的 PowerShell：pwsh 优先，回退 Windows PowerShell 5.1。"""
    for name in ("pwsh", "powershell"):
        found = shutil.which(name)
        if found:
            return found
    return None


def available() -> bool:
    """打印能力是否就位：Windows + PowerShell + 随包脚本。"""
    return (Path("C:/").exists() and shell() is not None
            and script_path().is_file())


def list_printers(refresh: bool = False) -> list[dict]:
    """枚举本机打印机：[{name, default, status, driver}]。

    拿不到时返回空列表（界面显示「没有可用打印机」），不抛异常——打印机
    服务被停掉、远程桌面会话里没重定向打印机，都会走这条路。
    """
    now = time.time()
    if not refresh:
        with _PRINTERS_LOCK:
            if now - float(_PRINTERS["at"] or 0) < _PRINTERS_TTL:
                return list(_PRINTERS["items"])
    exe = shell()
    if exe is None:
        return []
    cmd = (
        # 中文打印机名（「发送至 OneNote 2010」）必须按 UTF-8 输出，
        # 否则 Windows PowerShell 会按 ANSI 代码页回，读进来就是一串问号。
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
        "$d = (Get-CimInstance Win32_Printer -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Default } | Select-Object -First 1).Name; "
        "$rows = @(Get-Printer -ErrorAction SilentlyContinue | "
        "Select-Object Name, PrinterStatus, DriverName); "
        "ConvertTo-Json -Compress -InputObject ([pscustomobject]@{ "
        "default = $d; printers = $rows })"
    )
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, text=True, timeout=40,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return []
    items = _parse_printers(proc.stdout)
    with _PRINTERS_LOCK:
        _PRINTERS["at"] = now
        _PRINTERS["items"] = items
    return list(items)


def _parse_printers(raw: str) -> list[dict]:
    """把 PowerShell 的 JSON 收拾成统一形状；解不出就是没有打印机。"""
    text = (raw or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if isinstance(data, list):
        data = data[0] if data else {}
    if not isinstance(data, dict):
        return []
    default = str(data.get("default") or "")
    rows = data.get("printers")
    if isinstance(rows, dict):
        rows = [rows]
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("Name") or "").strip()
        if not name:
            continue
        out.append({
            "name": name,
            "default": name == default,
            "status": str(row.get("PrinterStatus") or ""),
            "driver": str(row.get("DriverName") or ""),
        })
    # 默认打印机排第一位：用户十次里有九次打的就是它
    out.sort(key=lambda item: (not item["default"], item["name"].lower()))
    return out


def default_printer(printers: list[dict] | None = None) -> str:
    rows = printers if printers is not None else list_printers()
    for row in rows:
        if row.get("default"):
            return row["name"]
    return rows[0]["name"] if rows else ""


def render_pages(pdf_path: Path, out_dir: Path, dpi: int = 200,
                 on_progress=None) -> list[Path]:
    """把 PDF 每页渲染成 PNG，交给打印脚本逐页画。

    dpi 200 在 A4 上是 1654×2339，激光打出来字口干净；再高只会让临时文件
    和打印队列变大，肉眼分辨不出来。

    on_progress(done, total) 每渲完一页回调一次：几百页的 PDF 光渲染就要半分钟，
    界面得知道「13/240 页」而不是停在 55% 不动（回调抛异常不影响渲染本身）。
    """
    import pymupdf as fitz

    out_dir.mkdir(parents=True, exist_ok=True)
    pages: list[Path] = []
    with fitz.open(str(pdf_path)) as doc:
        if doc.page_count == 0:
            return []
        total = doc.page_count
        for index, page in enumerate(doc):
            pix = page.get_pixmap(dpi=max(72, min(600, int(dpi))))
            target = out_dir / f"page{index + 1:04d}.png"
            pix.save(str(target))
            pages.append(target)
            if on_progress is not None:
                try:
                    on_progress(len(pages), total)
                except Exception:          # noqa: BLE001 - 进度回调坏了不能拖垮打印
                    pass
    return pages


def print_pages(pages: list[Path], printer: str = "", copies: int = 1,
                duplex: str = "default", paper: str = "",
                to_file: str = "", timeout: float = PRINT_TIMEOUT) -> dict:
    """把页图逐页打到打印机。返回 {ok, printed, error, detail}。

    to_file 只给「Microsoft Print to PDF」这类虚拟打印机用（无纸验证、
    或者用户想把结果存成 PDF）；给了它就把输出写进这个文件，不弹另存为。
    """
    if not pages:
        return {"ok": False, "printed": 0, "error": "没有可打印的页面"}
    if not available():
        return {"ok": False, "printed": 0,
                "error": "这台机器上没有可用的打印通道（需要 Windows 与 PowerShell）"}
    exe = shell()
    config = {
        "printer": printer,
        "pages": [str(Path(p)) for p in pages],
        "outFile": to_file or "",
        "copies": max(1, min(99, int(copies or 1))),
        "duplex": duplex if duplex in ("default", "simplex", "long", "short")
        else "default",
        "paper": paper or "",
    }
    config_path = Path(pages[0]).with_name("print_job.json")
    config_path.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-File", str(script_path()),
             "-Config", str(config_path)],
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "printed": 0,
                "error": f"打印超时（超过 {int(timeout)} 秒），检查打印机是否脱机"}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "printed": 0, "error": f"打印失败：{exc}"}
    return _parse_print_result(proc, config)


def _parse_print_result(proc, config: dict) -> dict:
    """读脚本回的那一行 OK|printed|N 或 ERROR|code|detail。"""
    text = f"{proc.stdout or ''}\n{proc.stderr or ''}"
    printed = 0
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("OK|printed|"):
            try:
                printed = int(line.rsplit("|", 1)[1])
            except ValueError:
                printed = 0
            return {"ok": True, "printed": printed, "error": None,
                    "printer": config["printer"]}
        if line.startswith("ERROR|"):
            parts = line.split("|")
            code = parts[1] if len(parts) > 1 else "print_failed"
            detail = parts[2] if len(parts) > 2 else ""
            if code == "printer_not_found":
                return {"ok": False, "printed": 0,
                        "error": f"找不到打印机「{detail}」，可能已离线或被删除"}
            return {"ok": False, "printed": 0, "error": f"打印失败：{detail or code}"}
    detail = (proc.stderr or proc.stdout or "").strip().splitlines()
    tail = detail[-1] if detail else f"退出码 {proc.returncode}"
    return {"ok": False, "printed": 0, "error": f"打印失败：{tail}"}
