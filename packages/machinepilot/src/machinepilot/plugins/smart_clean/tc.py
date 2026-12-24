#!/usr/bin/python3 -I
"""T-C 的受信任项目入口；支持 python -I，不依赖当前工作目录。"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / 'src'))
from tc.cli import main
if __name__ == '__main__':
    raise SystemExit(main())
