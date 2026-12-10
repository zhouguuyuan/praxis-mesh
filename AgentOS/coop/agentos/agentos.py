#!/usr/bin/env python3
"""⚠️ 已迁移：治理内核现在位于 `AgentOS/{core,missions,reality,verification,deliberation,governance,interfaces}/`。

本文件只是**转发壳**，保留旧调用点可用（2026-10-27 由 `AgentOS/coop/agentos/` 迁出）。
新调用请用：`venv/bin/python -m AgentOS <子命令>` 或 `venv/bin/python -m AgentOS.interfaces.cli.agentos`。
⛔ 不要在这里加逻辑——否则会长出第二个内核。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from AgentOS.interfaces.cli.agentos import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
