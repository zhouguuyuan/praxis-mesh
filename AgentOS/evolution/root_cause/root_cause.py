"""根因链与系统缺陷分析（Root Cause Analysis）系统。

实现参考内容 §3.8 root_cause：
事故复盘不能只记录经过，必须深挖因果链（5-Whys）和制度/工程层面的系统缺陷。
表象（如“单测未跑”）不能作为最终根因，必须定位到机制或所有权缺失。
"""
from __future__ import annotations

import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.root_cause/1"
SYSTEMIC_DEFECT_CATEGORIES = (
    "MISSING_EDGE_OWNERSHIP",
    "UNVERIFIED_ASSUMPTION",
    "FALSE_GREEN_ASSERTION",
    "MISSING_CONSUMER_EVIDENCE",
    "CIRCULAR_DEPENDENCY",
    "UNAUTHORIZED_BYPASS",
    "CONCURRENT_WRITER_COLLISION",
    "INSUFFICIENT_NEGATIVE_TEST",
    "STALE_RECORD_DRIFT"
)


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "evolution", "root_cause")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, incident_id: str) -> str:
    incident_id = identity.check_id("INC", incident_id)
    return os.path.join(_directory(root), f"{incident_id}.json")


def analyze_root_cause(*, incident_id: str, why_chain: list[str],
                       primary_defect_category: str,
                       barrier_failures: list[str] | None = None,
                       root: str = "", by: str = "") -> dict:
    """记录事故的系统根因分析。why_chain 至少要有 2 步深挖，缺陷分类须在标准闭集内。"""
    incident_id = identity.check_id("INC", incident_id)
    causes = [identity.require_text(c, "why_chain") for c in why_chain or ()]
    if len(causes) < 2:
        raise AgentOSError("根因分析必须至少包含 2 层因果推演（5-Whys）；单一表象不得作为根因")

    category = identity.require_text(primary_defect_category, "primary_defect_category").upper()
    if category not in SYSTEMIC_DEFECT_CATEGORIES:
        raise AgentOSError(f"系统缺陷分类须在 {SYSTEMIC_DEFECT_CATEGORIES} 中，收到 {category!r}")

    barriers = [str(b).strip() for b in barrier_failures or [] if str(b).strip()]

    row = {
        "schema": SCHEMA,
        "incident_id": incident_id,
        "primary_defect_category": category,
        "why_chain": causes,
        "barrier_failures": barriers,
        "analyzed_by": by,
        "analyzed_at": identity.now()
    }
    persistence.atomic_write_json(_path(root, incident_id), row)
    return row


def get_root_cause(incident_id: str, *, root: str = "") -> dict:
    path = _path(root, incident_id)
    if not os.path.exists(path):
        raise AgentOSError(f"未找到事故根因分析: {incident_id}")
    return persistence.read_json(path)


def list_root_causes(*, root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if name.endswith(".json"):
            records.append(persistence.read_json(os.path.join(directory, name)))
    return records
