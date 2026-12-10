"""能力规划：**项目特征 → 需要什么能力**，且必须先看已有能力。

⭐ 用户设计 §4.3：
`CapabilityPlan = f(ProjectProfile, TaskPatterns, ExistingCapabilities, KnownFailures, MaintenanceCost)`
本模块把这五项显式写在输出里（⛔ 不用 `if rust_exists: create_rust_skill()` 这类硬编码）：

- 规则来自 `configs/project.yaml::planning_rules`（数据驱动）；
- 已有能力（canonical 登记）优先复用，`REUSE` 而不是重复造；
- 已知失败来自事故台账：同一类事故重复出现才建议 `incident-review`；
- 维护成本用 Skill 的上下文成本代理，> 阈值时标 `COST_REVIEW`。

⛔ 规划不是实现：`PROPOSE` 只说明「建议新增」，落地仍要写 canonical 登记并编译。
"""
from __future__ import annotations

from AgentOS.environment import config
from AgentOS.environment.planning import gap_analyzer
from AgentOS.environment.profiling import project_profile

SCHEMA = "agentos.capability-plan/1"
COST_REVIEW_BYTES = 8 * 1024
REPEAT_INCIDENTS = 2
# 「已有能力」= 客户端配置里真有产物；仅 canonical 声明过 ⇒ 还没落地，⛔ 不叫 REUSE。
DEPLOYED_STATES = ("OBSERVED", "VERIFIED", "REVALIDATION_REQUIRED", "UNMANAGED")


def _declared_names(caps: dict) -> set[str]:
    names = set()
    for key in ("skills", "agents", "rules", "hooks"):
        for row in caps.get(key) or ():
            name = row.get("name") or row.get("hook_id")
            if name:
                names.add(str(name))
    return names


def _known_failures(store_root: str) -> dict:
    from AgentOS.evolution import incidents

    rows = incidents.list_incidents(store_root)
    titles: dict[str, int] = {}
    for row in rows:
        titles[str(row.get("title") or "")] = titles.get(str(row.get("title") or ""), 0) + 1
    repeated = sorted(title for title, count in titles.items() if count >= REPEAT_INCIDENTS)
    return {"incidents": len(rows), "repeated_titles": repeated,
            "repeated": bool(repeated)}


def plan(project_root: str, store_root: str = "") -> dict:
    caps = config.capabilities()
    rules = config.project().get("planning_rules") or []
    profile = project_profile.build(project_root, store_root, declared=caps)
    failures = _known_failures(store_root) if store_root else {"incidents": 0,
                                                              "repeated_titles": [],
                                                              "repeated": False}
    features = dict(profile.get("features") or {})
    features["repeated_incidents"] = failures["repeated"]
    existing = _declared_names(caps)
    state_by_name = {row["name"]: row["state"] for row in profile.get("capabilities") or ()}

    recommendations = []
    for rule in rules:
        feature = str(rule.get("feature") or "")
        capability = str(rule.get("capability") or "")
        if not feature or not capability or not features.get(feature):
            continue
        if capability in existing:
            existing_state = state_by_name.get(capability, "UNKNOWN")
            if existing_state in DEPLOYED_STATES:
                recommendations.append({
                    "capability": capability, "status": "REUSE",
                    "why": rule.get("why", ""),
                    "existing_state": existing_state,
                    "next": "保持现状并定期复核"})
            else:
                # 声明了但没落地：这不是「复用」，是一笔欠的部署（或该撤销的登记）。
                recommendations.append({
                    "capability": capability, "status": "DEPLOY",
                    "why": rule.get("why", ""),
                    "existing_state": existing_state,
                    "next": "environment build → deploy（或撤销该登记）"})
        else:
            recommendations.append({
                "capability": capability, "status": "PROPOSE",
                "why": rule.get("why", ""),
                "next": "写 canonical 登记（configs/capabilities.yaml）后 environment build"})

    cost_review = []
    for skill in caps.get("skills") or ():
        cost = len((str(skill.get("purpose") or "") + "\n"
                    + "\n".join(skill.get("procedure") or ())).encode("utf-8"))
        if cost > COST_REVIEW_BYTES:
            cost_review.append({"skill": skill.get("name"), "context_cost_bytes": cost,
                                "next": "拆分或移入 references（⛔ 不靠加长正文解决）"})

    gaps = gap_analyzer.analyze(profile)
    return {
        "schema": SCHEMA,
        "project_id": profile.get("project_id"),
        "source_revision": profile.get("source_revision"),
        "inputs": {"features": features,
                   "declared_capabilities": sorted(existing),
                   "known_failures": failures,
                   "capability_counts": profile.get("capability_counts")},
        "recommendations": recommendations,
        "gaps": gaps,
        "cost_review": cost_review,
        "planned_mutations": [],
        "boundary": ("规划只给建议与复用判断；⛔ 不生成代码、不改配置。"
                     "`PROPOSE` 必须先在 canonical 登记里落一笔才谈得上实现。"),
    }
