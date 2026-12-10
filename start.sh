#!/usr/bin/env bash
# 企业合同智能审核系统 · 一键启动（Linux / macOS）
# 用法：bash start.sh   或   ./start.sh（需先 chmod +x start.sh）
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then PY="$candidate"; break; fi
  done
fi
if [ -z "$PY" ]; then
  echo "[错误] 未检测到 Python。请安装 Python 3.9+ 后重试。" >&2
  exit 1
fi

echo "============================================================"
echo "  企业合同智能审核系统 · 一键启动"
echo "============================================================"
echo "[1/2] 正在启动本地服务（无需联网、无需密钥）……"
echo "[2/2] 启动成功后浏览器会自动打开；否则请手动访问窗口中显示的地址。"
echo
echo "      按 Ctrl+C 停止服务。"
echo

exec "$PY" -m webapp.server --port 8000 --open
