"""能力缺口分析：**声明了却没落地**、**落地了却没登记**，分开说。

⭐ 用户设计 §4.3：规划的先决条件是 `ExistingCapabilities`。
⛔ 不把「缺能力」与「没部署」混成一类——前者要新增，后者只要部署/对齐。
"""
from __future__ import annotations

DECLARED, OBSERVED, VERIFIED, UNKNOWN = "DECLARED", "OBSERVED", "VERIFIED", "UNKNOWN"
UNMANAGED = "UNMANAGED"
REVALIDATION = "REVALIDATION_REQUIRED"


def analyze(profile: dict) -> list[dict]:
    gaps = []
    for row in profile.get("capabilities") or ():
        state = row.get("state")
        if state == DECLARED:
            gaps.append({"kind": "capability-not-deployed", "capability": row["name"],
                         "capability_kind": row["kind"],
                         "next": "environment build → deploy（或撤销该登记）",
                         "detail": "canonical 已声明，但客户端配置里没有产物"})
        elif state == UNMANAGED:
            gaps.append({"kind": "capability-unmanaged", "capability": row["name"],
                         "capability_kind": row["kind"],
                         "next": "补 canonical 登记（configs/capabilities.yaml）或撤销该产物",
                         "detail": "客户端配置里有产物，但 canonical 未登记 ⇒ 无人负责它的变更"})
        elif state == REVALIDATION:
            gaps.append({"kind": "capability-revalidation-required",
                         "capability": row["name"], "capability_kind": row["kind"],
                         "next": "environment validate（重新行为评估）",
                         "detail": row.get("detail", "")})
        elif state == UNKNOWN:
            gaps.append({"kind": "capability-observation-unknown", "capability": row["name"],
                         "capability_kind": row["kind"],
                         "next": "修好读取面（settings/配置）后重跑 audit",
                         "detail": row.get("detail", "")})
    return gaps


def unmanaged(deployed_names: set[str], declared_names: set[str]) -> list[str]:
    """部署侧存在但 canonical 未登记的能力（⛔ 不静默保留为「历史遗留」）。"""
    return sorted(deployed_names - declared_names)
