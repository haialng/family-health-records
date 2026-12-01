#!/usr/bin/env python3
"""核对链接表的所有教程和稳定显式锚点，无需启动应用或联网。"""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tutorials import check_links, load_links

if __name__ == '__main__':
    errors = check_links()
    for error in errors:
        print(error)
    print(f'已检查 {len(load_links())} 个教程入口，问题 {len(errors)} 个。')
    raise SystemExit(bool(errors))
