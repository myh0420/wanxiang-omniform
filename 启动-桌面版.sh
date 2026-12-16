#!/usr/bin/env bash
# 万象 OmniForm - 桌面版启动（macOS / Linux）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export TMPDIR="$ROOT/.runtime/temp"
export TEMP="$ROOT/.runtime/temp"
export TMP="$ROOT/.runtime/temp"
mkdir -p "$TMPDIR"

VPY="$ROOT/.venv/bin/python"
if [ ! -x "$VPY" ]; then
  echo "尚未安装依赖，请先运行: bash install.sh"
  exit 1
fi

echo "万象 OmniForm 桌面版正在启动..."
exec "$VPY" "$ROOT/src/interfaces/desktop.py"
