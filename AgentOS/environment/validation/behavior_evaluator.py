"""行为评估：**跑夹具**，而不是读文档。⛔ 仍不代表客户端已加载。

⭐ 用户设计 §5.2 的正/负夹具门禁落在 `skills/skill_evaluator.py`；
本模块只负责把一次评估**绑定到源码版本**并给出总量视图，
供 `capability_inventory` 把能力推进到 `VERIFIED`（当前版本 PASS 才算）。

⛔ 行为评估结果不进 Mission evidence；它证明的是「这台机器上这些命令的行为」。
"""
from __future__ import annotations

import os

from AgentOS.environment.skills import skill_evaluator
from AgentOS.environment.validation import runtime_attestation
from AgentOS.reality import workspace

SCHEMA = "agentos.environment-behavior-evaluation/1"


def evaluate(project_root: str, store_root: str = "", *, timeout: int | None = None) -> dict:
    project_root = os.path.abspath(project_root)
    kwargs = {"timeout": timeout} if timeout else {}
    batch = skill_evaluator.evaluate_all(project_root, store_root, **kwargs)
    return {"schema": SCHEMA, "source_revision": workspace.revision(project_root),
            "source_clean": workspace.is_clean(project_root),
            "status": batch["status"], "counts": batch["counts"],
            "results": batch["results"],
            # 命令行为 ≠ 客户端已加载该能力；后者只认真实会话取证
            "runtime_validation": runtime_attestation.current(project_root, store_root),
            "boundary": "负例必须真的失败，否则该能力评估判 FAIL。"}


def latest(store_root: str) -> dict:
    """最近一次评估的汇总（按各能力验证文件的 mtime 取最新时间，不伪造版本）。"""
    directory = os.path.join(os.path.abspath(store_root), "environment", "validation")
    if not os.path.isdir(directory):
        return {"status": "NONE", "counts": {}, "reason": "还没有任何评估记录"}
    rows = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        try:
            import json

            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                rows.append(json.load(handle))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
    passed = sum(1 for row in rows if row.get("status") == "PASS")
    return {"status": "ALL_PASS" if rows and passed == len(rows) else (
        "GAPS" if rows else "NONE"),
        "counts": {"capabilities": len(rows), "passed": passed,
                   "failed": len(rows) - passed}}
