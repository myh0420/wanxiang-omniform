#!/usr/bin/env bash
# 万象 OmniForm - 网页版启动（macOS / Linux）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
export TMPDIR="$ROOT/.runtime/temp"
export TEMP="$ROOT/.runtime/temp"
export TMP="$ROOT/.runtime/temp"
mkdir -p "$TMPDIR"

VPY="$ROOT/.venv/bin/python"
if [ ! -x "$VPY" ]; then
  echo "[错误] 尚未安装依赖，请先运行: bash install.sh" >&2
  exit 2
fi

# 端口探测、就绪后再开浏览器、退出码都由 scripts/serve.py 负责
exec "$VPY" "$ROOT/scripts/serve.py" --port 8766
