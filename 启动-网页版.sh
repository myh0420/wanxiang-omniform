#!/usr/bin/env bash
# 万象 OmniForm - 网页版启动（macOS / Linux）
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

echo "万象 OmniForm 正在启动..."
echo "服务地址: http://127.0.0.1:8766"
echo "按 Ctrl+C 停止服务"
echo ""

# 自动打开浏览器（失败不影响服务本身）
(
  sleep 1
  if command -v open >/dev/null 2>&1; then
    open "http://127.0.0.1:8766"
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "http://127.0.0.1:8766"
  fi
) >/dev/null 2>&1 &

exec "$VPY" "$ROOT/src/interfaces/web_api.py"
