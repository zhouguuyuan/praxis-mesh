"""可执行治理规则：每条都必须自付成本——防什么故障、怎么验、何时可移除。

⭐ 反官僚的机器化：`failure_prevented` / `verification` / `exit_condition` 三者缺一，
`audit` 就点名，且该规则不得进入 `ACTIVE`。
⛔ 本模块不代替权限执行：它只保证规则**说得清**，不保证规则**被遵守**（后者归 `verification/`）。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import events, identity, persistence
from AgentOS.core.errors import AgentOSError

STATUSES = ("PROPOSED", "ACTIVE", "RETIRED")
_REQUIRED = ("statement", "failure_prevented", "verification", "exit_condition", "owner")
_ID = re.compile(r"^POL-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "policies")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, policy_id: str) -> str:
    if not isinstance(policy_id, str) or not _ID.fullmatch(policy_id):
        raise AgentOSError(f"政策 id 形如 POL-0001，收到 {policy_id!r}")
    return os.path.join(_directory(root), f"{policy_id}.json")


def _lock(path: str):
    handle = open(path + ".lock", "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def gaps(row: dict) -> list[str]:
    """一条政策答不出的账；空列表 = 允许 ACTIVE。"""
    return [f"缺 {field}（它防什么故障 / 怎么验 / 何时可移除）" for field in _REQUIRED
            if not str(row.get(field) or "").strip()]


def create(*, statement: str, failure_prevented: str, verification: str,
           exit_condition: str, owner: str, root: str = "", by: str = "") -> dict:
    directory = _directory(root)
    with _lock(os.path.join(directory, ".ids")):
        serials = [int(name[4:8]) for name in os.listdir(directory)
                   if re.fullmatch(r"POL-[0-9]{4}\.json", name)]
        # ⛔ ID 永不复用：删掉最后一条记录也不得让编号回退（高水位单调）。
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("POL 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        policy_id = f"POL-{serial:04d}"
        row = {"policy_id": policy_id,
               "statement": identity.require_text(statement, "statement"),
               "failure_prevented": identity.require_text(failure_prevented, "failure_prevented"),
               "verification": identity.require_text(verification, "verification"),
               "exit_condition": identity.require_text(exit_condition, "exit_condition"),
               "owner": identity.require_text(owner, "owner"),
               "status": "PROPOSED", "history": []}
        events.append(row, "created", by)
        persistence.atomic_write_json(_path(root, policy_id), row)
        return row


def activate(policy_id: str, root: str = "", by: str = "") -> dict:
    path = _path(root, policy_id)
    with _lock(path):
        row = persistence.read_json(path)
        problems = gaps(row)
        if problems:
            raise AgentOSError(f"{policy_id} 不能 ACTIVE：" + "；".join(problems))
        if row["status"] != "PROPOSED":
            raise AgentOSError(f"{policy_id} 当前 {row['status']}，只有 PROPOSED 可激活")
        row["status"] = "ACTIVE"
        events.append(row, "status -> ACTIVE", by)
        persistence.atomic_write_json(path, row)
        return row


def retire(policy_id: str, *, reason: str, evidence: str, root: str = "", by: str = "") -> dict:
    """退役也必须留账：为什么可以撤、撤掉后风险由谁接。"""
    path = _path(root, policy_id)
    with _lock(path):
        row = persistence.read_json(path)
        reason = identity.require_text(reason, "reason")
        evidence = identity.require_text(evidence, "evidence")
        if row["status"] != "ACTIVE":
            raise AgentOSError(f"{policy_id} 当前 {row['status']}，只有 ACTIVE 可退役")
        row["status"] = "RETIRED"
        row["retired"] = {"reason": reason, "evidence": evidence, "by": by}
        events.append(row, f"status -> RETIRED: {reason}（证据：{evidence}）", by)
        persistence.atomic_write_json(path, row)
        return row


def get(policy_id: str, root: str = "") -> dict:
    return persistence.read_json(_path(root, policy_id))


def list_policies(root: str = "") -> list[dict]:
    directory = os.path.join(persistence.store_root(root), "policies")
    if not os.path.isdir(directory):
        return []
    return [persistence.read_json(os.path.join(directory, name))
            for name in sorted(os.listdir(directory)) if _ID.fullmatch(name[:-5] or "")]


def audit(root: str = "") -> list[dict]:
    """点名答不出账的 ACTIVE/PROPOSED 规则；RETIRED 只留痕、不再计入。"""
    rows = []
    for row in list_policies(root):
        status = row.get("status")
        if status == "RETIRED":
            continue
        problems = gaps(row)
        if status not in STATUSES:
            problems.insert(0, f"状态 {status!r} 不在闭集 {STATUSES}；修正记录后重新审计")
        if problems:
            rows.append({"policy_id": row.get("policy_id"), "status": status,
                         "problems": problems})
    return rows
