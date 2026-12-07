#!/usr/bin/env python3
"""源码树入口；可用 python -I 启动，不依赖当前工作目录。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from machinepilot.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
