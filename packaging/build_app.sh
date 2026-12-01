#!/bin/bash
set -euo pipefail
trap 'echo "打包失败：请查看上一条错误，修复后重新运行。" >&2' ERR
cd "$(dirname "$0")/.."
PYTHON="${BUILD_PYTHON:-.venv/bin/python}"
[ -x "$PYTHON" ] || { echo '请先准备开发用 Python 环境。' >&2; exit 1; }
exec "$PYTHON" packaging/build_app.py
