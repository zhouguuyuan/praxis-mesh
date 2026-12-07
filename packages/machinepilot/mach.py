#!/usr/bin/env python3
"""源码树统一入口；使用 -I 启动。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from machinepilot.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
