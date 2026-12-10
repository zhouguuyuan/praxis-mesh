"""失效能力检测：依赖变了 ⇒ **要求重新验证**，而不是直接判失效。

⭐ 用户设计 §10：不能仅因为某个依赖文件的哈希改变就认定 Skill 失效，
先标 `REVALIDATION_REQUIRED`，再通过契约差异分析与行为测试确认。
本模块聚合 `skills/skill_registry.staleness` 的逐条判词。
"""
from __future__ import annotations

from AgentOS.environment.skills import skill_registry

SCHEMA = "agentos.stale-capability-report/1"


def detect(project_root: str, store_root: str = "") -> dict:
    rows = []
    for item in skill_registry.specs():
        state = skill_registry.staleness(item, project_root, store_root)
        rows.append({"skill": item.get("name"), **state})
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    stale = [row for row in rows if row["state"] == "REVALIDATION_REQUIRED"]
    return {"schema": SCHEMA, "skills": rows, "counts": dict(sorted(counts.items())),
            "status": "REVALIDATION_REQUIRED" if stale else (
                "NEVER_VALIDATED" if counts.get("NEVER_VALIDATED") else "OK"),
            "store_root": store_root,
            "next": ("environment validate（重跑行为评估）" if stale else
                     "无需动作（版本与工作区都与评估时一致）"),
            "boundary": "依赖变化只是触发重新验证；⛔ 不等于能力已失效。"}
