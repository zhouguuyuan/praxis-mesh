"""人类授权（Human Approval）管理模块。

为 L3 高危/核心动作（花钱、真钱上线、改红线、生产部署等）提供持久化授权凭证（Approval Token）。
严禁无凭证执行 L3 动作，严禁 Agent 伪造自批。
"""
from __future__ import annotations

import fcntl
import os
import re
import time

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.governance.autonomy import scope

SCHEMA = "agentos.approval/1"
_ID = re.compile(r"^AGOS-APP-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "governance", "approvals")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, approval_id: str) -> str:
    if not isinstance(approval_id, str) or not _ID.fullmatch(approval_id):
        raise AgentOSError(f"授权 id 形如 AGOS-APP-0001，收到 {approval_id!r}")
    return os.path.join(_directory(root), f"{approval_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def record_approval(*, action: str, approver: str, reason: str,
                    scope_spec: str = "*", expires_seconds: int = 86400,
                    root: str = "") -> dict:
    """由人类显式颁发授权凭证。"""
    action = identity.require_text(action, "action")
    approver = identity.require_text(approver, "approver")
    reason = identity.require_text(reason, "reason")

    # 规整化 action
    canonical_action = scope._key(action)
    directory = _directory(root)

    with _lock(directory):
        serials = [int(name[-9:-5]) for name in os.listdir(directory)
                   if re.fullmatch(r"AGOS-APP-[0-9]{4}\.json", name)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-APP 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        app_id = identity.make_id("APP", serial)

        now_ts = int(time.time())
        exp_ts = now_ts + expires_seconds if expires_seconds > 0 else 0

        row = {
            "schema": SCHEMA,
            "approval_id": app_id,
            "action": canonical_action,
            "original_action": action,
            "approver": approver,
            "reason": reason,
            "scope_spec": scope_spec,
            "created_at": now_ts,
            "expires_at": exp_ts,
            "status": "ACTIVE",
            "revoked_at": None,
            "revocation_reason": ""
        }
        persistence.atomic_write_json(_path(root, app_id), row)
        return row


def verify_approval(action: str, *, root: str = "") -> dict:
    """核查针对指定动作是否存在处于有效期的 ACTIVE 授权。"""
    canonical_action = scope._key(action)
    directory = _directory(root)
    if not os.path.exists(directory):
        return {"valid": False, "reason": "无任何授权记录目录"}

    now_ts = int(time.time())
    active_matches = []

    for name in sorted(os.listdir(directory)):
        if not re.fullmatch(r"AGOS-APP-[0-9]{4}\.json", name):
            continue
        record = persistence.read_json(os.path.join(directory, name))
        if record.get("status") != "ACTIVE":
            continue
        if record.get("action") not in (canonical_action, "*"):
            continue
        exp = record.get("expires_at", 0)
        if exp > 0 and now_ts > exp:
            continue
        active_matches.append(record)

    if not active_matches:
        return {"valid": False, "reason": f"未找到针对动作 {action!r} 的有效 ACTIVE 授权凭证"}

    # 返回最新的一条
    latest = active_matches[-1]
    return {
        "valid": True,
        "approval_id": latest["approval_id"],
        "approver": latest["approver"],
        "reason": latest["reason"],
        "expires_at": latest["expires_at"]
    }


def revoke_approval(approval_id: str, *, reason: str, root: str = "") -> dict:
    """撤销已颁发的授权。"""
    path = _path(root, approval_id)
    if not os.path.exists(path):
        raise AgentOSError(f"授权凭证不存在: {approval_id}")

    record = persistence.read_json(path)
    if record.get("status") == "REVOKED":
        return record

    record["status"] = "REVOKED"
    record["revoked_at"] = int(time.time())
    record["revocation_reason"] = identity.require_text(reason, "revocation_reason")
    persistence.atomic_write_json(path, record)
    return record


def list_approvals(*, status: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-APP-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if not status or rec.get("status") == status:
                records.append(rec)
    return records
