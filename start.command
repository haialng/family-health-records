#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
if ! command -v python3 >/dev/null 2>&1; then
  echo '请先安装 Python 3.10 或更高版本。'
  exit 1
fi
if ! command -v swiftc >/dev/null 2>&1; then
  echo '请先运行 xcode-select --install 安装 Apple 命令行工具，然后重新启动。'
  exit 1
fi
python3 -c 'import sys; assert sys.version_info >= (3, 10), "需要 Python 3.10 或更高版本"'
if [[ ! -x .venv/bin/python ]]; then python3 -m venv .venv; fi
.venv/bin/python -m pip install -r requirements.txt
mkdir -p .build
if [[ ! -x .build/health-ocr || ocr.swift -nt .build/health-ocr ]]; then
  swiftc ocr.swift -o .build/health-ocr
fi
DATA_DIR="${FAMILY_HEALTH_DATA_DIR:-$(.venv/bin/python -c 'import desktop_runtime; print(desktop_runtime.data_path())')}"
PORT="${FAMILY_HEALTH_PORT:-8787}"
echo "请在本机浏览器打开 http://127.0.0.1:$PORT"
exec .venv/bin/python app.py --data-dir "$DATA_DIR" serve --host 127.0.0.1 --port "$PORT"
