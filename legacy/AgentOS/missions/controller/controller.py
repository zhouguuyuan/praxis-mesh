"""Mission 推进控制器：把「状态机 + 验收缺口」合成一个可执行视图。

职责（用户设计 §3.2 controller）：整体推进、重规划、状态转换。
⭐ 关键边界：**完成判据的唯一实现仍是 `verification/acceptance/`**。本模块只是调用它，
⛔ 不复制一份判据——否则 CLI / Hook / CI 迟早给出三个答案。

因此控制器只能做两件事：
1. `view`：只读地说「当前状态、合法转换、缺口按 owner 怎么分」；
2. `advance`：非 `DONE` 走状态机；目标为 `DONE` 时**必须**先过验收缺口，通过后直接终结。
"""
from __future__ import annotations

from collections import Counter

from AgentOS.core import persistence, state
from AgentOS.governance.autonomy.scope import DOER_DIRECTIVE
from AgentOS.verification.acceptance import acceptance


def _repo_root(repo_root) -> str:
    return repo_root or persistence.REPO_ROOT


def view(mission, *, root: str = "", repo_root: str | None = None) -> dict:
    """只读视图；⛔ 不改任何状态，也不派生任务。"""
    gaps = acceptance.finalize_gaps(mission, _repo_root(repo_root), runtime_root=root)
    by_owner: dict[str, list[str]] = {}
    for gap in gaps:
        owner = str(gap.get("owner") or "(unassigned)")
        by_owner.setdefault(owner, []).append(str(gap.get("kind") or "gap"))
    allowed = list(state.FORWARD.get(mission.status, ()))
    if mission.status in state.TERMINAL:
        recommended, why = "", "终态：需开新 Mission"
    elif not gaps:
        if "DONE" not in allowed:
            allowed.append("DONE")
        recommended, why = "DONE", "全部验收缺口已清零"
    elif mission.status == "VERIFIED":
        recommended, why = "", "验收缺口未清零 ⇒ 不允许 DONE"
    else:
        recommended, why = (allowed[0] if allowed else ""), (
            "按状态机下一跳" if allowed else "终态：需开新 Mission")
    next_actions = [{"owner": owner, "gaps": sorted(set(kinds))}
                    for owner, kinds in sorted(by_owner.items())]
    return {
        "schema": "agentos.mission-controller/1",
        "mission_id": mission.mission_id,
        "status": mission.status,
        "allowed_transitions": allowed,
        "recommended_transition": recommended,
        "recommendation_basis": why,
        "gap_counts": dict(sorted(Counter(str(g.get("kind")) for g in gaps).items())),
        "blocking_owners": next_actions,
        "gaps": gaps,
        "doer_directive": DOER_DIRECTIVE,
        "boundary": "视图只读；完成判据在 verification/acceptance，⛔ 本模块不另判一套",
    }


def advance(mission, target: str, *, root: str = "", repo_root: str | None = None,
            by: str = "") -> dict:
    """走一步状态机。`DONE` 先过验收：缺口非空 ⇒ 不改状态、返回结构化拒绝。"""
    previous = mission.status
    if target == "DONE":
        gaps = acceptance.finalize_gaps(mission, _repo_root(repo_root), runtime_root=root)
        if gaps:
            return {"ok": False, "blocked": True, "mission_id": mission.mission_id,
                    "status": previous, "target": target, "gaps": gaps,
                    "reason": "验收缺口未清零 ⇒ 拒绝 DONE（⛔ 不让控制器成为绕过验收的后门）",
                    "action_required": "主动排查并攻坚清零上述验收缺口，形成可复验代码、测试与消费证据后再推进 DONE"}
        if previous == "DONE":
            return {"ok": True, "blocked": False, "mission_id": mission.mission_id,
                    "previous": previous, "status": target}
        mission.data["status"] = "DONE"
        mission.log("status -> DONE", by)
        return {"ok": True, "blocked": False, "mission_id": mission.mission_id,
                "previous": previous, "status": target}
    state.check(previous, target)          # 非法转换 ⇒ AgentOSError（用法错误）
    mission.set_status(target, by)
    return {"ok": True, "blocked": False, "mission_id": mission.mission_id,
            "previous": previous, "status": target}
