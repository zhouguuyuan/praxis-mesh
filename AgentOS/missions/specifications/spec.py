"""Mission 的**不可变定义**：目标、验收、范围、约束。

⭐ 定义（Spec）与运行状态（State）分开：
`MissionSpec` 一旦创建就不该被反复覆盖，状态变化只写进记录里的 `status` / `history`。
这样「目标被悄悄改掉」和「目标没做完」就永远不会长得一样。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import check_id, now, require_text

SCHEMA = "agentos.mission/1"


@dataclass(frozen=True)
class MissionSpec:
    mission_id: str
    goal: str
    acceptance: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    scope: tuple[str, ...] = field(default_factory=tuple)
    constraints: tuple[str, ...] = field(default_factory=tuple)
    coop_tasks: tuple[str, ...] = field(default_factory=tuple)
    owner_role: str = "mission-owner"


def parse_acceptance(items) -> tuple[tuple[str, str], ...]:
    """`"AC-1: 一句话验收"` → `("AC-1", "一句话验收")`；⛔ 重复 id 直接拒。"""
    out, seen = [], set()
    for item in items or ():
        ident, _, statement = str(item).partition(":")
        ident = ident.strip()
        if not ident:
            raise AgentOSError(f"验收项缺 id：{item!r}（形如 `AC-1: 一句话验收`）")
        if ident in seen:
            raise AgentOSError(f"验收项 id 重复：{ident}")
        seen.add(ident)
        out.append((ident, statement.strip() or ident))
    return tuple(out)


def build(spec: MissionSpec, *, by: str = "") -> dict:
    """Spec → 初始记录（PROPOSED）。"""
    check_id("MIS", spec.mission_id)
    return {
        "schema": SCHEMA,
        "mission_id": spec.mission_id,
        "goal": require_text(spec.goal, "goal"),
        "acceptance": [{"id": i, "statement": s} for i, s in spec.acceptance],
        "scope": list(spec.scope),
        "constraints": list(spec.constraints),
        "coop_tasks": list(spec.coop_tasks),
        "tasks": [],
        "owner": {"role": require_text(spec.owner_role, "owner"), "agent": ""},
        "status": "PROPOSED",
        "edges": [], "evidence": [], "dissents": [],
        "history": [{"at": now(), "event": "created", "by": str(by or "")}],
    }
