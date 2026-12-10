"""告警：**只报事实，不动状态**。

⭐ 用户设计 §3.9 `alerts/` 的价值在于把「安静地不对劲」变成可读的一条。
每条告警都必须带 `next`（下一步动作）；没有下一步的不是告警，是情绪。

⛔ 本模块不改任何状态、不自动修复、不把告警当验收结论。
"""
from __future__ import annotations

import os

from AgentOS.core import persistence, state
from AgentOS.evolution import incidents as incident_mod
from AgentOS.governance.policies import policies
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.observability import ownership as ownership_view
from AgentOS.verification.acceptance import acceptance

HIGH = "HIGH"
MEDIUM = "MEDIUM"
LOW = "LOW"


def _alert(kind: str, severity: str, detail: str, next_action: str, **extra) -> dict:
    return {"kind": kind, "severity": severity, "detail": detail,
            "next": next_action, **extra}


def collect(root: str = "", repo_root: str = "", *, live_ids=None,
            live_note: str = "") -> dict:
    """扫描 Mission / 事故 / 政策；`live_ids` 为空但 `live_note` 非空 ⇒ 存活未知，不报 ORPHAN。"""
    alerts: list[dict] = []
    missions = []
    for mission_id in persistence.list_missions(root):
        mission = Mission.load(root, mission_id)
        missions.append(mission)
        # ⭐ 终态（DONE/REJECTED/SUPERSEDED）生命周期已闭环归档，不再产生日常维护/认领告警
        if mission.status in state.TERMINAL:
            continue
        status = ownership_view.owner_liveness(
            mission.data, live_ids or set(), available=not live_note, note=live_note)
        if status["status"] == "ORPHAN":
            alerts.append(_alert("mission-owner-orphan", HIGH,
                                 f"{mission_id} 的 owner {status['agent']} 已无活会话",
                                 status["next"], mission=mission_id))
        elif status["status"] == "UNOWNED":
            alerts.append(_alert("mission-unowned", HIGH,
                                 f"{mission_id} 没有 accountable owner",
                                 "agentos claim " + mission_id, mission=mission_id))
        if mission.status == "VERIFIED":
            # ⭐ 与 finalize / hook 用同一口径：削减口径会让「hook 拦住、alerts 绿灯」。
            gaps = acceptance.finalize_gaps(mission, repo_root or persistence.REPO_ROOT,
                                            runtime_root=root)
            if gaps:
                alerts.append(_alert(
                    "verified-but-gapped", HIGH,
                    f"{mission_id} 处于 VERIFIED 但仍有 {len(gaps)} 个验收缺口",
                    f"agentos controller {mission_id}", mission=mission_id,
                    gap_kinds=sorted({gap.get("kind", "") for gap in gaps})))
        missing_owner = [task.get("task_id") for task in mission.data.get("tasks") or ()
                         if not (task.get("owner") or {}).get("agent")]
        if missing_owner:
            alerts.append(_alert("tasks-unowned", MEDIUM,
                                 f"{mission_id} 有 {len(missing_owner)} 个任务无 owner",
                                 f"agentos task claim {mission_id} --id <TASK>",
                                 mission=mission_id, tasks=missing_owner[:10]))

    for incident in incident_mod.list_incidents(root):
        if incident.get("status") != "CLOSED" and not incident.get("owner"):
            alerts.append(_alert("incident-unowned", MEDIUM,
                                 f"{incident['incident_id']} 已登记但无人负责",
                                 f"agentos incident assign {incident['incident_id']} --owner <name>",
                                 incident=incident["incident_id"]))

    for row in policies.audit(root):
        alerts.append(_alert("policy-unaccountable", MEDIUM,
                             f"{row['policy_id']} 答不出账：" + "；".join(row["problems"]),
                             f"agentos policy show/edit {row['policy_id']}",
                             policy=row["policy_id"]))

    if live_note and any(m.status != "DONE" for m in missions):
        alerts.append(_alert("session-liveness-unknown", LOW, live_note,
                             "在有 coop 会话池的环境重跑，或人工核对 owner"))
    severity_order = {HIGH: 0, MEDIUM: 1, LOW: 2}
    alerts.sort(key=lambda row: (severity_order.get(row["severity"], 9), row["kind"]))
    return {"schema": "agentos.alerts/1", "alerts": alerts,
            "counts": {level: sum(1 for row in alerts if row["severity"] == level)
                       for level in (HIGH, MEDIUM, LOW)},
            "boundary": "告警不是验收判决；⛔ 不改状态、不自动修复。"}
