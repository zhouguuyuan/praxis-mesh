"""决策索引：**只读索引**，正式权威仍在 `deliberation/decisions/`。

⭐ 用户设计 §3.6：`knowledge/decisions/` 只能提供检索索引，⛔ 不复制第二份决策记录。
本模块把正式决策投影成「可检索 + 可回原文」的轻量行，供上下文装配与检索引用；
每条都带 `authority_path`，指回权威所在。
"""
from __future__ import annotations

from AgentOS.deliberation.decisions import decisions

SCHEMA = "agentos.decision-index/1"


def index(root: str = "", *, status: str = "") -> dict:
    rows = []
    for row in decisions.list_decisions(root):
        if status and row.get("status") != status:
            continue
        rows.append({
            "decision_id": row.get("decision_id"),
            "question": row.get("question", ""),
            "target": row.get("target", ""),
            "change_level": row.get("change_level", ""),
            "status": row.get("status", ""),
            "superseded_by": row.get("superseded_by", ""),
            "authoritative": row.get("status") == "ACCEPTED",
            "authority_path": f"deliberation/decisions/{row.get('decision_id')}.json",
        })
    return {"schema": SCHEMA, "decisions": rows,
            "counts": {"decisions": len(rows),
                       "accepted": sum(1 for row in rows if row["authoritative"])},
            "boundary": "索引不是权威；被 SUPERSEDED 的决策仍然保留，⛔ 不得只读索引做结论。"}
