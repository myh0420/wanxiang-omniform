"""检查外部引擎（FFmpeg / UnRAR / LibreOffice / PyArrow / JPEG XL）是否就位。

用法：
    python scripts/check_engines.py            # 表格输出
    python scripts/check_engines.py --json     # 给安装脚本/CI 用
    python scripts/check_engines.py --strict   # 必需引擎缺失时退出码为 1

五类引擎都是可选的：缺 FFmpeg 只影响音视频，缺 LibreOffice 只影响 docx→PDF，
缺 UnRAR 只影响 RAR 解压，缺 PyArrow 只影响 Parquet / ORC，缺 JPEG XL 插件
只影响 .jxl 读写。源码运行时从 tools/ 找，也可用环境变量指定；--strict 不把
可选引擎算作失败。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from interfaces.web_api import engine_status  # noqa: E402

VERSION_ARGS = {
    "FFmpeg": ["-version"],
    "UnRAR": [],
    "LibreOffice": ["--version"],
}


def probe_version(name: str, path: str) -> str:
    """取版本号；失败就返回空串，不把检查脚本本身搞崩。"""
    args = VERSION_ARGS.get(name, ["--version"])
    try:
        proc = subprocess.run([path, *args], capture_output=True, text=True,
                              timeout=8, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return ""
    text = (proc.stdout or proc.stderr or "").strip().splitlines()
    return text[0].strip() if text else ""


def main() -> int:
    parser = argparse.ArgumentParser(description="检查万象 OmniForm 的外部引擎")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--strict", action="store_true", help="有缺失时退出码为 1")
    parser.add_argument("--versions", action="store_true", help="顺带打印引擎版本")
    args = parser.parse_args()

    items = engine_status()
    if args.versions:
        for item in items:
            # PyArrow 是 Python 包，路径是 .py，不能当可执行文件跑 --version
            if item["ready"] and not item.get("optional"):
                item["version"] = probe_version(item["name"], item["path"])

    if args.json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
    else:
        for item in items:
            if item["ready"]:
                flag = "OK      "
            elif item.get("optional"):
                flag = "OPTIONAL"
            else:
                flag = "MISSING "
            extra = f"  [{item.get('version', '')}]" if item.get("version") else ""
            print(f"[{flag}] {item['name']:<12} {item['path'] or '未找到'}{extra}")
        required = [i["name"] for i in items
                    if not i["ready"] and not i.get("optional")]
        optional = [i["name"] for i in items
                    if not i["ready"] and i.get("optional")]
        if required:
            print(f"\n缺失：{', '.join(required)}")
            print("Windows 版可在网页/桌面版「设置 → 引擎状态」按需下载 LibreOffice；"
                  "FFmpeg / UnRAR 也可放到 tools/ 下，其它平台见 README「外部引擎」。")
        if optional:
            print(f"可选未装：{', '.join(optional)}（不影响其他格式）")
        if not required and not optional:
            print("\n全部就位。")

    if args.strict and any(
            not i["ready"] and not i.get("optional") for i in items):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
