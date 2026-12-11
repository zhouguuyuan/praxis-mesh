#!/usr/bin/env python3
"""只准备显式构建候选的 Web 资源；不安装依赖、不运行 Node 或模型。"""
from pathlib import Path
import argparse
import json
import sys

# 固定本脚本所属源码，不从输入 dist 或调用方工作目录加载 Python。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agentos.web_assets import prepare_web_bundle


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", required=True, type=Path, help="已完成构建的独立 Web dist")
    parser.add_argument("--package-root", required=True, type=Path, help="目标候选的 src/agentos 目录")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(prepare_web_bundle(args.dist, args.package_root), ensure_ascii=False))
    except (ValueError, OSError, UnicodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
