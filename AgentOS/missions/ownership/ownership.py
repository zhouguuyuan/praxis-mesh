"""责任归属：认领与交接。

⭐ 事故的结构性根因之一是「没有人对端到端目标负责」。所以 owner 必须是一条**持久记录**：
它随 Mission 落盘，⛔ 不随会话结束消失；交接只换 `owner.agent`，⛔ 不把责任变成空白。
"""
from __future__ import annotations

from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now, require_text


def claim(mission, agent: str, *, by: str = "") -> None:
    mission.require_mutable()
    agent = require_text(agent, "--agent")
    current = (mission.data.get("owner") or {}).get("agent", "")
    if current and current != agent:
        raise AgentOSError(
            f"Mission {mission.mission_id} 已由 {current} 持有；"
            "请使用 handoff 显式交接，不能静默抢占")
    previous = mission.status
    if previous in ("PROPOSED", "ACCEPTED"):
        mission.set_status("OWNED", by or agent)
    if not current:
        mission.log(f"owner -> {agent}", by or agent)
    mission.data["owner"]["agent"] = agent


def handoff(mission, to: str, *, checkpoint: str = "", by: str = "") -> None:
    mission.require_mutable()
    to = require_text(to, "--to")
    previous = (mission.data.get("owner") or {}).get("agent", "")
    if not previous:
        raise AgentOSError("Mission 尚无 owner ⇒ 先 claim，再谈交接（⛔ 不把无主任务交接出去）")
    if previous == to:
        raise AgentOSError(f"交接对象与当前 owner 相同：{to}")
    mission.data["owner"]["agent"] = to
    extra = f"（checkpoint: {checkpoint}）" if checkpoint else ""
    mission.log(f"owner {previous} -> {to}{extra}", by or to)
    for task in mission.data.get("tasks") or ():
        owner = task.get("owner") or {}
        if task.get("gap_key") and owner.get("agent") == previous:
            owner["agent"] = to
            task.setdefault("history", []).append(
                {"at": now(), "event": f"owner {previous} -> {to}", "by": by or to})
            mission.log(f"task {task.get('task_id')} owner {previous} -> {to}", by or to)
