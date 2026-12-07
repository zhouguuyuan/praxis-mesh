#!/usr/bin/env python3
"""从受控目录显式加载固定版本 Baton，不把下载根目录加入 sys.path。"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "vendor" / "baton"


def load_baton():
    if "baton" in sys.modules:
        return sys.modules["baton"]
    package = VENDOR / "baton"
    spec = importlib.util.spec_from_file_location(
        "baton", package / "__init__.py", submodule_search_locations=[str(package)]
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("固定版本 Baton 不存在，请检查 vendor/baton")
    module = importlib.util.module_from_spec(spec)
    sys.modules["baton"] = module
    spec.loader.exec_module(module)
    return module


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    load_baton()
    if argv[:1] == ["--pytest"]:
        files = argv[1:]
        if not 1 <= len(files) <= 3 or any(not Path(p).is_file() for p in files):
            raise SystemExit("每批必须指定 1 至 3 个真实测试文件")
        os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
        import pytest
        return pytest.main(["-c", "/dev/null", "--rootdir", str(ROOT), "-o", "addopts=", "--import-mode=importlib", "-q", *files])
    if argv[:1] == ["--module"]:
        if len(argv) < 2 or not argv[1].startswith("baton."):
            raise SystemExit("--module 只能执行 baton 的明确子模块")
        sys.argv = [argv[1], *argv[2:]]
        runpy.run_module(argv[1], run_name="__main__")
        return 0
    from baton.bootstrap import main as upstream_main
    return upstream_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
