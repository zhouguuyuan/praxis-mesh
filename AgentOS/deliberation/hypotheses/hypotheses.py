"""检验假设（Hypotheses）系统。

实现参考内容 §3.4 hypotheses：
将质疑（Challenge/Dissent）转化为可以被实验、数据或代码检验的正式假设，
明确给出可证伪判据（Falsifiable Criterion），并追踪其检验终态（SUPPORTED / FALSIFIED）。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.hypothesis/1"
STATUSES = ("PROPOSED", "TESTING", "SUPPORTED", "FALSIFIED", "SUPERSEDED")
_ID = re.compile(r"^AGOS-HYP-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "deliberation", "hypotheses")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, hypothesis_id: str) -> str:
    if not isinstance(hypothesis_id, str) or not _ID.fullmatch(hypothesis_id):
        raise AgentOSError(f"假设 id 形如 AGOS-HYP-0001，收到 {hypothesis_id!r}")
    return os.path.join(_directory(root), f"{hypothesis_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def create_hypothesis(*, statement: str, falsifiable_criterion: str,
                      challenge_id: str = "", test_method: str = "",
                      by: str = "", root: str = "") -> dict:
    """创建正式检验假设。必须具备明确的可证伪判据。"""
    statement = identity.require_text(statement, "statement")
    falsifiable_criterion = identity.require_text(falsifiable_criterion, "falsifiable_criterion")
    test_method = str(test_method or "").strip()

    directory = _directory(root)
    with _lock(directory):
        serials = [int(name[-9:-5]) for name in os.listdir(directory)
                   if re.fullmatch(r"AGOS-HYP-[0-9]{4}\.json", name)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-HYP 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        hyp_id = identity.make_id("HYP", serial)

        row = {
            "schema": SCHEMA,
            "hypothesis_id": hyp_id,
            "challenge_id": challenge_id,
            "statement": statement,
            "falsifiable_criterion": falsifiable_criterion,
            "test_method": test_method,
            "status": "PROPOSED",
            "created_by": by,
            "created_at": identity.now(),
            "tested_at": None,
            "outcome_evidence": "",
            "notes": ""
        }
        persistence.atomic_write_json(_path(root, hyp_id), row)
        return row


def update_status(hypothesis_id: str, *, status: str, outcome_evidence: str = "",
                  notes: str = "", by: str = "", root: str = "") -> dict:
    """更新假设的检验状态（SUPPORTED / FALSIFIED / TESTING / SUPERSEDED）。"""
    status = identity.require_text(status, "status").upper()
    if status not in STATUSES:
        raise AgentOSError(f"假设状态须在 {STATUSES} 中，收到 {status!r}")

    path = _path(root, hypothesis_id)
    if not os.path.exists(path):
        raise AgentOSError(f"假设不存在: {hypothesis_id}")

    record = persistence.read_json(path)
    if record["status"] in ("SUPPORTED", "FALSIFIED") and status != "SUPERSEDED":
        raise AgentOSError(f"假设已进入终态 {record['status']}，不可反向修改（如需废弃请使用 SUPERSEDED）")

    record["status"] = status
    if status in ("SUPPORTED", "FALSIFIED"):
        if not outcome_evidence.strip():
            raise AgentOSError("将假设判定为 SUPPORTED 或 FALSIFIED 必须提供确凿的 outcome_evidence")
        record["tested_at"] = identity.now()
        record["outcome_evidence"] = outcome_evidence.strip()

    if notes:
        record["notes"] = notes.strip()

    persistence.atomic_write_json(path, record)
    return record


def get_hypothesis(hypothesis_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, hypothesis_id))


def list_hypotheses(*, status: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-HYP-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if not status or rec.get("status") == status:
                records.append(rec)
    return records
