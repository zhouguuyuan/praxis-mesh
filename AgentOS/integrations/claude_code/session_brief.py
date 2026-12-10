"""SessionStart 的 Mission 摘要：**新会话先知道自己接手了什么**。

⛔ 只读、极短、失败即静默：
- 不跑 `finalize`（那是昂贵门禁，且会派生任务），只读 Mission 记录里的现成字段；
- 输出上限 8 行；读不出就什么都不说，⛔ 不能因摘要失败挡住会话启动。

为什么要它：Mission 是持久责任记录，但「新会话不知道有 Mission 在飞」时，
责任照样会消失——本模块把在飞 Mission 及其阻塞项在启动那一刻摆到台面上。
"""
from __future__ import annotations

from AgentOS.core import persistence
from AgentOS.integrations.coop import sessions as coop_sessions
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.core.state import TERMINAL
from AgentOS.observability import ownership as ownership_view

MAX_LINES = 8


def _live_sessions() -> tuple[set[str], bool, str]:
    """活会话集合；拿不到能力时 `available=False`（⛔ 不把「不知道」印成「人已不在」）。"""
    try:
        ids, note = coop_sessions.live_session_ids()
    except Exception:                                    # noqa: BLE001 — Hook 边界
        return set(), False, "coop 判活能力不可用"
    return ids, not note, note


def _row(mission, liveness=None) -> dict:
    data = mission.data
    tasks = data.get("tasks") or ()
    return {
        "mission_id": mission.mission_id,
        "status": mission.status,
        "owner": (data.get("owner") or {}).get("agent", ""),
        "goal": data.get("goal", ""),
        "tasks_open": sum(1 for row in tasks if row.get("status") != "DONE"),
        "dissents_blocking": sum(1 for row in data.get("dissents") or ()
                                 if row.get("status") == "OPEN"
                                 and row.get("severity") == "blocking"),
        "dependencies": [row.get("on") for row in data.get("mission_dependencies") or ()],
        "owner_state": (liveness or {}).get("status", ""),
        "owner_next": (liveness or {}).get("next", ""),
    }


def session_context(root: str = "", *, requester: str = "") -> dict:
    """仅装配当前任务片的非终态 Mission；未知归属不注入全局进度。"""
    from pathlib import Path
    from AgentOS.coop.task_slices import SliceRegistry, TaskSliceError
    from AgentOS.integrations.claude_code import adapter

    store = persistence.store_root(root)
    requester = requester or adapter.current_agent()
    requester = requester.removeprefix("claude-code:")
    registry = SliceRegistry(Path(store) / "coop" / "task_slices.json")
    empty = {"root": store, "active_total": 0, "returned": 0,
             "truncated": False, "missions": [], "scope": "unknown"}
    try:
        binding = registry.resolve(requester)
    except TaskSliceError:
        return empty
    rows = []
    for mission_id in persistence.list_missions(store):
        mission = Mission.load(store, mission_id)
        if mission.status in TERMINAL:
            continue
        owner = (mission.data.get("owner") or {}).get("agent", "")
        if not isinstance(owner, str):
            continue
        try:
            owner_binding = registry.resolve(owner.removeprefix("claude-code:"))
        except TaskSliceError:
            continue
        if owner_binding["task_slice_id"] != binding["task_slice_id"]:
            continue
        # 身份登记不是存活证明；不枚举其他会话，也不把登记当 ALIVE。
        rows.append(_row(mission))
    rows.sort(key=lambda row: row["mission_id"])
    return {"root": store, "active_total": len(rows),
            "returned": min(len(rows), MAX_LINES), "truncated": len(rows) > MAX_LINES,
            "missions": rows[:MAX_LINES], "scope": "task-slice",
            "task_slice_id": binding["task_slice_id"]}


def render(context: dict) -> str:
    """人类与 agent 都读得懂的行文本；空集返回空串（⛔ 不输出「全部完成」这种断言）。"""
    if not context.get("missions"):
        return ""
    lines = ["AgentOS 在飞 Mission（持久责任记录；详情 `python -m AgentOS show <ID>`）："]
    for row in context["missions"]:
        extra = []
        if row["tasks_open"]:
            extra.append(f"未完成 Task {row['tasks_open']}")
        if row["dissents_blocking"]:
            extra.append(f"阻断异议 {row['dissents_blocking']}")
        if row["dependencies"]:
            extra.append(f"依赖 {','.join(row['dependencies'])}")
        # 只在**确证主人已不在**时说；UNKNOWN/ALIVE 一律不加字（⛔ 不猜、不刷屏）。
        if row.get("owner_state") == ownership_view.ORPHAN:
            extra.append(f"⚠ owner 会话已不在，接手需 `{row['owner_next']}`")
        suffix = f"（{'；'.join(extra)}）" if extra else ""
        lines.append(f"- {row['mission_id']} [{row['status']}] owner={row['owner'] or '未认领'} "
                     f"{row['goal']}{suffix}")
    if context.get("truncated"):
        lines.append(f"- …另有 {context['active_total'] - context['returned']} 个未列出")
    return "\n".join(lines)
