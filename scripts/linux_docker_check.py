"""在 Docker 里跑 Linux 端验证：依赖 → 静态检查 → 核心测试 → PyInstaller 打包 → 冒烟。

为什么单独做这个脚本：私有仓库的 GitHub Actions 配额用尽后，job 会在 2 秒内
被判失败且不分配 runner（日志、step 都是空的），看起来像代码挂了。本机有
Docker 时，Linux 侧的一切都能在本地复现，不必等配额。

用法（Windows / macOS / Linux 都一样）：

    python scripts/linux_docker_check.py             # 全流程
    python scripts/linux_docker_check.py --quick     # 跳过 PyInstaller 打包
    python scripts/linux_docker_check.py --shell     # 只进容器，手动排查

容器里把仓库复制到 /work 再干活，不动宿主机的 dist/、.venv/、.runtime/。

实测（2026-12-22，开发机 docker 跑在 WSL 里、镜像存 E 盘）：apt 约 10 分钟，
`pip install -e ".[dev]"` 在 aliyun 源上 20 分钟仍无进展，`docker kill/rm`
也会卡住，因此全流程没有在本机跑绿。脚本按「可选工具」提供，建议在 Docker
存储为本地的 Linux 机器上用；国内网络可加 `--pip-index` 指定更快的源。
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 默认用官方 python 镜像：容器自带 3.12 与 pip，apt 只剩 libGL/glib 几个小包，
# 比 ubuntu:24.04 再装整套 python3 快得多（那套在本机 WSL 存储上 dpkg 解包要十几分钟）。
DEFAULT_IMAGE = "python:3.12-slim"

# 官方源在国内容器里会 connect timeout，先切镜像源；基础镜像没装 ca-certificates，
# 走 http 源，省掉 TLS 校验问题。Debian / Ubuntu 两种源文件都处理。
APT_SCRIPT = r"""
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
. /etc/os-release
if [ "${ID:-}" = "debian" ]; then
  MIRROR="${DEBIAN_MIRROR:-http://mirrors.aliyun.com/debian}"
  PAT="s#https?://(deb|security)\.debian\.org/debian#${MIRROR}#g"
else
  MIRROR="${APT_MIRROR:-http://mirrors.aliyun.com/ubuntu}"
  PAT="s#https?://(archive|security)\.ubuntu\.com/ubuntu#${MIRROR}#g"
fi
for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.sources /etc/apt/sources.list.d/*.list; do
  [ -f "$f" ] || continue
  sed -i -E "$PAT" "$f"
done
apt-get update -qq
PKGS="libgl1 libglib2.0-0 unzip xz-utils"
command -v python3 >/dev/null || PKGS="$PKGS python3 python3-venv python3-pip"
if [ "${WITH_GTK:-0}" = "1" ]; then
  PKGS="$PKGS python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1"
fi
apt-get install -y -qq --no-install-recommends $PKGS >/dev/null
if [ "${WITH_GTK:-0}" = "1" ]; then
  apt-get install -y -qq --no-install-recommends libgtk-3-0t64 libwebkit2gtk-4.1-0 >/dev/null 2>&1 \
    || apt-get install -y -qq --no-install-recommends libgtk-3-0 libwebkit2gtk-4.1-0 >/dev/null
  python3 -c "import gi, sys; print('PyGObject', gi.__version__, 'python', sys.version.split()[0])"
else
  echo "未装 GTK/WebKit：本次只验证 CLI/Web 包（加 --with-gtk 才打包桌面窗口后端）"
fi
"""

SETUP_SCRIPT = r"""
set -euo pipefail
mkdir -p /work
# 只搬源码：data/（几百 MB 运行产物）、tools/、.tools/、缓存、密钥都不进容器。
# 不排除的话，从 /mnt/e 经 9p 读几百 MB 会卡上十几分钟。
tar -C /src \
    --exclude=.git --exclude=.venv --exclude=dist --exclude=build \
    --exclude=.runtime --exclude=tools --exclude=.tools --exclude=data \
    --exclude=.secrets --exclude=.pytest_cache --exclude=.ruff_cache \
    --exclude=__pycache__ -cf - . | tar -C /work -xf -
cd /work
if [ "${WITH_GTK:-0}" = "1" ]; then
  # 系统 python3-gi 是 apt 装的，venv 必须 --system-site-packages 才看得见
  python3 -m venv --system-site-packages .venv
else
  python3 -m venv .venv
fi
.venv/bin/python -m pip -q install --upgrade pip
.venv/bin/python -m pip -q install ${PIP_INDEX:+-i "$PIP_INDEX"} -e ".[dev]"
if [ "${WITH_GTK:-0}" = "1" ]; then
  .venv/bin/python -c "import gi; print('venv 里能 import gi：GTK 后端会被打进包')"
fi
"""

CHECK_SCRIPT = r"""
set -euo pipefail
cd /work
.venv/bin/python -m ruff check src scripts tests
.venv/bin/python -m pytest -q tests/test_smoke.py tests/test_ocr_pack.py \
    tests/test_updater.py tests/test_signature.py
.venv/bin/python -m compileall -q src scripts
"""

BUILD_SCRIPT = r"""
set -euo pipefail
cd /work
.venv/bin/python scripts/build_exe.py
test -x dist/OmniForm/OmniForm || { echo "缺少 dist/OmniForm/OmniForm"; exit 1; }
test -x dist/OmniForm/OmniForm-cli || { echo "缺少 dist/OmniForm/OmniForm-cli"; exit 1; }
./dist/OmniForm/OmniForm --check-engines
./dist/OmniForm/OmniForm --version
"""


def _mount_source(path: Path) -> str:
    """把宿主路径换成守护进程能认的写法。

    这台机器的 docker 守护进程跑在 WSL 里（`docker info` 报 Ubuntu、socket 是
    `unix:///var/run/docker.sock`），Windows 盘符路径会被判成
    `invalid volume specification`，必须换成 `/mnt/e/...`。
    """
    posix = path.as_posix()
    if sys.platform.startswith("win") and len(posix) > 1 and posix[1] == ":":
        return f"/mnt/{posix[0].lower()}{posix[2:]}"
    return posix


def run_docker(image: str, script: str, env: dict[str, str] | None = None,
               interactive: bool = False) -> int:
    """把脚本写成 .sh 再挂进容器执行。

    Windows 下把多行脚本直接塞进 `docker run … bash -lc "…"` 会被 cmd.exe 的
    引号规则打断（unexpected EOF while looking for matching `"'），落盘最稳。
    """
    docker = shutil.which("docker")
    if not docker:
        print("没找到 docker，请先安装 Docker Desktop / Docker Engine。", file=sys.stderr)
        return 2
    script_dir = ROOT / ".runtime"
    script_dir.mkdir(parents=True, exist_ok=True)
    script_path = script_dir / "linux_check.sh"
    script_path.write_text(script.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
    rel = script_path.relative_to(ROOT).as_posix()
    cmd = [docker, "run", "--rm"]
    if interactive:
        cmd.append("-it")
    for key, value in (env or {}).items():
        cmd += ["-e", f"{key}={value}"]
    cmd += [
        "-v", f"{_mount_source(ROOT)}:/src:ro",
        "-w", "/src",
        image, "bash", f"/src/{rel}",
    ]
    print(f"→ 镜像 {image}，脚本 /src/{rel}", flush=True)
    print(f"  仓库挂载源：{_mount_source(ROOT)}", flush=True)
    return subprocess.call(cmd)


def main() -> int:
    parser = argparse.ArgumentParser(description="Docker 里的 Linux 端验证")
    parser.add_argument("--image", default=DEFAULT_IMAGE, help=f"基础镜像（默认 {DEFAULT_IMAGE}）")
    parser.add_argument("--quick", action="store_true", help="只跑依赖+检查+测试，不打包")
    parser.add_argument("--shell", action="store_true", help="只装依赖后进容器 bash，手动排查")
    parser.add_argument("--with-gtk", action="store_true",
                        help="额外装 GTK/WebKit 并打包桌面窗口后端（慢，约多下 100MB）")
    parser.add_argument("--apt-mirror", default="http://mirrors.aliyun.com/ubuntu")
    parser.add_argument("--pip-index", default="https://mirrors.aliyun.com/pypi/simple/",
                        help="pip 镜像源，留空用官方源")
    args = parser.parse_args()

    env = {
        "APT_MIRROR": args.apt_mirror,
        "PIP_INDEX": args.pip_index,
        "WITH_GTK": "1" if args.with_gtk else "0",
    }
    if args.shell:
        return run_docker(args.image, APT_SCRIPT + SETUP_SCRIPT + "\ncd /work\nexec bash",
                          env, interactive=True)

    stages = ["装依赖", "准备环境（venv + pip install -e）", "静态检查与核心测试"]
    if not args.quick:
        stages.append("PyInstaller 打包与 --check-engines 冒烟")
    print("容器内依次执行：", flush=True)
    for label in stages:
        print(f"  - {label}")
    if not args.with_gtk:
        print("  （未开 --with-gtk：只验证 CLI/Web 包，不验证桌面窗口）")
    script = "\n".join([APT_SCRIPT, SETUP_SCRIPT, CHECK_SCRIPT] + ([] if args.quick else [BUILD_SCRIPT]))
    return run_docker(args.image, script, env)


if __name__ == "__main__":
    sys.exit(main())
