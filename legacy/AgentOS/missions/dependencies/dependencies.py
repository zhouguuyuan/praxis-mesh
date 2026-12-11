"""Mission 之间的依赖：**A 的交付依赖 B 的交付**。

⭐ 与 `decomposition/tasks.py` 的分工：
- Task DAG 在**同一个 Mission 内部**排序；
- 这里登记的是**跨 Mission** 的阻塞：B 没到 DONE，A 不得 finalize。

为什么要有它：责任最容易在「两个 Mission 之间」掉地上——A 说自己做完了，
B 说自己还没开始，没人对「A 要等 B」这件事负责。依赖项自带 owner，
且缺口永远点名阻挡它的那个 Mission。

⛔ 不做传递闭包推断：只报**直接**登记的那一条，避免把未登记的关系算成已登记。
"""
from __future__ import annotations

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import check_id, now, require_text

DONE = "DONE"


def rows(mission) -> list[dict]:
    return mission.data.setdefault("mission_dependencies", [])


def add(mission, *, on: str, why: str, owner: str, by: str = "") -> dict:
    """登记「本 Mission 依赖哪个 Mission」；⛔ 自依赖与重复登记直接拒。"""
    mission.require_mutable()
    on = check_id("MIS", on)
    if on == mission.mission_id:
        raise AgentOSError("Mission 不能依赖自己")
    why = require_text(why, "--why")
    owner = require_text(owner, "--owner")
    if any(row.get("on") == on for row in rows(mission)):
        raise AgentOSError(f"已登记对 {on} 的依赖（⛔ 同一依赖不重复登记；变更先移除）")
    row = {"on": on, "why": why, "owner": owner, "added_at": now()}
    rows(mission).append(row)
    mission.log(f"mission dependency -> {on}", by or owner)
    return row


def remove(mission, *, on: str, by: str = "") -> dict:
    """移除依赖：原始登记行逐字返回，调用方负责把它写进留痕。"""
    mission.require_mutable()
    for index, row in enumerate(rows(mission)):
        if row.get("on") == on:
            rows(mission).pop(index)
            mission.log(f"mission dependency -> {on} removed", by)
            return row
    raise AgentOSError(f"没有登记对 {on} 的依赖")


def gaps(mission, root: str) -> list[dict]:
    """依赖未完成 / 目标不存在 ⇒ 结构化缺口；⛔ 目标缺失不得读作「已完成」。"""
    out = []
    for row in rows(mission):
        on = row.get("on", "")
        try:
            other = persistence.read_json(persistence.mission_path(root, on))
        except (AgentOSError, OSError, ValueError):
            out.append({"kind": "mission-dependency-missing", "on": on,
                        "owner": row.get("owner", ""),
                        "detail": f"依赖的 Mission {on} 不存在或不可读；⛔ 不按已满足处理"})
            continue
        status = other.get("status", "")
        if status != DONE:
            out.append({"kind": "mission-dependency-open", "on": on, "status": status,
                        "owner": row.get("owner", ""),
                        "detail": f"依赖的 Mission {on} 状态 {status!r} ≠ DONE"
                                  f"（{row.get('why', '')}）"})
    return out
