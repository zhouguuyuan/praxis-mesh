"""能力演进提案：把**已有判据**的读数聚合成「该改哪项能力、走哪道门」。

⭐ 参考内容 §八：`agentos environment evolve` 应该根据项目变化提出**可审查的变更提案**，
经门禁后再部署——⛔ 不默认自动修改配置。§十：依赖变化只标 `REVALIDATION_REQUIRED`。

本模块的边界：
- ⛔ 不新增判据：能力状态来自 `capability_inventory`，缺口来自 `gap_analyzer`，部署漂移来自
  `drift_detector`；本模块只决定「每条读数对应哪个提案」并按固定门禁排序。
- ⛔ 不写盘：`plan()` 全程只读；真正落地仍走 `environment validate → build → deploy`。
- 没有 producer 的输入保持 `UNRESOLVED`（如事故 → 能力更新的映射），⛔ 不编造关联。
"""
from __future__ import annotations

from AgentOS.environment.deployment import drift_detector
from AgentOS.environment.planning import gap_analyzer
from AgentOS.environment.profiling import capability_inventory

SCHEMA = "agentos.capability-evolution/1"
#: 每条提案都指向同一道门：先重验，再编译到 staging，最后由人决定部署。
GATE = ("agentos environment validate",
        "agentos environment build --target claude_code",
        "agentos environment deploy <build_id>")


def _proposal(kind: str, target: str, *, trigger: str, detail: str, action: str,
              owner: str = "", capability_kind: str = "", owner_hint: str = "") -> dict:
    fallback = owner_hint or "canonical 未声明 owner ⇒ 需在 capabilities.yaml 补 owner 后重跑"
    return {"kind": kind, "target": target, "capability_kind": capability_kind,
            "trigger": trigger, "detail": detail,
            "action": action, "gate": list(GATE),
            "owner": owner or "UNKNOWN",
            # 归属说清楚从哪来：canonical 没写 owner 时补的是 UNKNOWN，⛔ 不按模块猜人。
            "owner_basis": "canonical capabilities.yaml::owner" if owner else fallback}


def plan(project_root: str, store_root: str = "", declared: dict | None = None) -> dict:
    inventory = capability_inventory.build(project_root, store_root, declared)
    owners = {}
    if declared:
        for kind in ("skills", "agents", "rules", "hooks"):
            for item in declared.get(kind) or ():
                name = item.get("name") or item.get("hook_id")
                if name:
                    owners[str(name)] = str(item.get("owner") or "")
    proposals = []
    for gap in gap_analyzer.analyze(inventory):
        name = str(gap.get("capability") or "")
        proposals.append(_proposal(
            gap["kind"], name, trigger="capability_inventory+gap_analyzer",
            detail=gap.get("detail", ""), action=gap.get("next", ""),
            owner=owners.get(name, ""), capability_kind=gap.get("capability_kind", "")))

    drift = drift_detector.detect(project_root, store_root)
    for row in drift.get("drifted") or ():
        proposals.append(_proposal(
            "deployment-drift", row["path"], trigger="deployment.drift_detector",
            detail=f"部署清单期望 {str(row.get('expected_sha256'))[:12]}，"
                   f"盘上为 {str(row.get('actual_sha256'))[:12] or '缺失'}",
            action="确认改动归属；要恢复就用 rollback，要保留就重新 build/deploy 覆盖基线"))

    sources = {
        "capability_inventory": {"counts": inventory.get("counts", {})},
        "deployment_drift": {"status": drift.get("status"),
                             "reason": drift.get("reason", "")},
    }
    unresolved = []
    # 事故 → 能力更新的映射没有 producer：`incidents.improvements` 指向治理对象
    # （POL-/AGOS-DEC-/REG-），不是能力名。⛔ 不按主题猜关联。
    unresolved.append({"source": "evolution.incidents", "status": "UNRESOLVED",
                       "reason": "事故改进项指向治理对象，尚无到能力的映射 producer"})
    return {"schema": SCHEMA,
            "status": "PROPOSALS" if proposals else "CURRENT",
            "proposals": proposals,
            "sources": sources,
            "unresolved": unresolved,
            "boundary": ("提案只依据已有判据的读数；⛔ 不改配置、不判能力失效、"
                         "也不把事故复盘自动翻译成能力变更。")}
