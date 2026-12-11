"""项目画像：把扫描读数压成一张**有分母的**结构画像。

⭐ 用户设计 §4.2：画像里的能力必须带状态（DECLARED/OBSERVED/VERIFIED/UNMANAGED/UNKNOWN），
不能把 README 声明当已验证。
本模块只做投影：结构来自 `project_scanner`，能力状态来自 `capability_inventory`，
⛔ 不在这里追加「我觉得这个项目需要什么」（那是 planner 的职责）。
"""
from __future__ import annotations

import os
from collections import Counter

from AgentOS.environment.discovery import project_scanner
from AgentOS.environment.profiling import capability_inventory
from AgentOS.environment.validation import runtime_attestation

SCHEMA = "agentos.project-profile/2"


def _modules(scan_result: dict) -> list[dict]:
    """按顶层目录归组 Python 模块；只给计数与路径，⛔ 不猜模块职责。"""
    grouped: Counter = Counter()
    tests: Counter = Counter()
    for row in scan_result.get("source", {}).get("python_modules_detail") or ():
        top = row["path"].split("/")[0] if "/" in row["path"] else "(root)"
        grouped[top] += 1
        if row.get("test"):
            tests[top] += 1
    return [{"area": area, "python_modules": count, "test_modules": tests.get(area, 0)}
            for area, count in sorted(grouped.items())]


def build(project_root: str, store_root: str = "", declared: dict | None = None) -> dict:
    project_root = os.path.abspath(project_root)
    scan_result = project_scanner.scan(project_root, include_modules=True)
    inventory = capability_inventory.build(project_root, store_root, declared)
    features = project_scanner.feature_flags(scan_result)
    return {
        "schema": SCHEMA,
        "project_id": config_project_id(),
        "project_root": project_root,
        "source_revision": scan_result["git"]["head"],
        "git": scan_result["git"],
        "languages": scan_result["source"]["languages"],
        "source_files": scan_result["source"]["source_files"],
        "test_modules": scan_result["source"]["test_modules"],
        "entry_points": scan_result["source"]["entry_points"],
        "areas": _modules(scan_result),
        "instruction_files": scan_result["instruction_files"],
        "surfaces": scan_result["surfaces"],
        "features": features,
        "capabilities": inventory["capabilities"],
        "capability_counts": inventory["counts"],
        "runtime_validation": runtime_attestation.current(project_root, store_root),
        "boundary": "画像 = 观测投影；DECLARED ≠ OBSERVED ≠ VERIFIED。",
    }


def config_project_id() -> str:
    """项目标识取自 canonical 配置；缺失时如实报 `unconfigured`（⛔ 不猜）。"""
    try:
        from AgentOS.environment import config

        return str(config.project().get("project_id") or "unconfigured")
    except Exception:                       # noqa: BLE001 — 画像不应因配置缺失而崩
        return "unconfigured"


def save(profile: dict, store_root: str) -> str:
    from AgentOS.core import persistence

    directory = os.path.join(persistence.store_root(store_root), "environment", "profiles")
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"PROFILE-{profile['source_revision'][:12]}.json")
    persistence.atomic_write_json(path, profile)
    return path
