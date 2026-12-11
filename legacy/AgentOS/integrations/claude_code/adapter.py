"""Claude Code 适配层：AgentOS 与具体客户端之间唯一允许的耦合点。

⛔ 业务模块（missions / verification / …）不得直接读 Claude Code 的环境变量或 hook 格式；
需要「当前是谁在干活」就问本模块。换客户端时只改这里。

第一版只提供两件事（够用即止，⛔ 不预建能力协商/超时/幂等那一套）：
- `current_agent()`：本次执行的 agent 标识（`claim` / `--by` 的缺省值）；
- `checkpoint_hint()`：本仓 coop 检查点根，交接件指向它而不是另存一份状态。
"""
from __future__ import annotations

import os

from AgentOS.core import persistence


def current_agent() -> str:
    """`AGENTOS_AGENT` 优先；其次 Claude Code 的 session id；再退回 `unattributed`。

    ⚠️ 现读（2026-10-27）：本机 Claude Code 在 Bash 子进程里设的是 **`CLAUDE_CODE_SESSION_ID`**
    （完整 uuid），`CLAUDE_SESSION_ID` **不存在** ⇒ 旧实现一律返回 `unattributed`，
    凡不显式传 `--agent` 的写入与钩子过滤都会静默失效。故把实测键名放在前面，
    旧键保留为兼容（别的客户端/旧版本可能仍用它）。
    """
    for key in ("AGENTOS_AGENT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID"):
        value = os.environ.get(key, "").strip()
        if value:
            return value if key == "AGENTOS_AGENT" else f"claude-code:{value}"
    return "unattributed"


def checkpoint_hint(root: str = "") -> str:
    """交接快照的宿主目录（状态权威仍在 `.agentos/`，这里只放快照路径）。"""
    return os.path.join(persistence.store_root(root), "state", "handoff")
