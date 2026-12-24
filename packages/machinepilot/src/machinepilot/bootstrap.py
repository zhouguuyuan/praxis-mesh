"""独立解释器复用当前安装树，不要求 Git 运行时重复安装整个包。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from machinepilot.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
