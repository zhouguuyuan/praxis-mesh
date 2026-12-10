"""Mission/Task 生命周期状态机。

⭐ 本模块只回答「什么状态可以变成什么状态」。**它不判完成**——判完成在
`verification/acceptance/`（那是另一件事，见 `AgentOS/README.md::§3`）。
"""
from __future__ import annotations

from AgentOS.core.errors import AgentOSError

STATES = ("PROPOSED", "ACCEPTED", "OWNED", "IN_PROGRESS", "IMPLEMENTED",
          "INTEGRATED", "VERIFIED", "DONE", "BLOCKED", "REJECTED", "SUPERSEDED")

#: ⛔ `IMPLEMENTED` 不得直接跳到 `DONE`：2026-10-26 事故的直接形态就是
#: 「每个模块 IMPLEMENTED，于是宣布整体完成」。认领（claim）= PROPOSED/ACCEPTED → OWNED。
FORWARD = {
    "PROPOSED": ("OWNED", "ACCEPTED", "REJECTED", "SUPERSEDED"),
    "ACCEPTED": ("OWNED", "REJECTED", "SUPERSEDED"),
    "OWNED": ("IN_PROGRESS", "BLOCKED", "SUPERSEDED"),
    "IN_PROGRESS": ("IMPLEMENTED", "BLOCKED", "SUPERSEDED"),
    "IMPLEMENTED": ("INTEGRATED", "BLOCKED", "SUPERSEDED"),
    "INTEGRATED": ("VERIFIED", "BLOCKED", "SUPERSEDED"),
    "VERIFIED": ("DONE", "BLOCKED"),
    "BLOCKED": ("IN_PROGRESS", "REJECTED", "SUPERSEDED"),
    "DONE": (), "REJECTED": (), "SUPERSEDED": (),
}

#: 已经是终态的集合：任何写入都必须先开新 Mission，⛔ 不复活。
TERMINAL = ("DONE", "REJECTED", "SUPERSEDED")


def check(current: str, target: str) -> None:
    if target not in STATES:
        raise AgentOSError(f"状态 {target!r} 不在闭集 {STATES}")
    allowed = FORWARD.get(current, ())
    if target not in allowed:
        raise AgentOSError(
            f"状态推进不允许：{current} → {target}（允许：{allowed or '无'}）"
            "；⛔ IMPLEMENTED 不得直接跳到 DONE")
