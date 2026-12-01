#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ ! -x .venv/bin/python ]]; then
  echo '请先运行启动脚本创建虚拟环境，再安装 requirements-dev.txt。'
  exit 1
fi
mkdir -p .build
if [[ ! -x .build/health-ocr || ocr.swift -nt .build/health-ocr ]]; then
  swiftc ocr.swift -o .build/health-ocr
fi
.venv/bin/python -m pytest -q test_document_attachments.py tests/test_*.py
for test in tests/*-regression.py tests/audit-review-races.py; do
  .venv/bin/python "$test"
done
