"""升级上抛（Escalation）机制。

当动作超出 Agent 自主范围（L3 权限、花钱、真钱实盘、改红线本体等）或遭遇外部物理凭据阻塞时，
生成结构化升级记录并持久化，提供明确的决策选项与人类确认接口，杜绝静默挂起或口头汇报后停滞。
"""
from __future__ import annotations

import fcntl
import os
import re
import time

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.governance.autonomy import scope

SCHEMA = "agentos.escalation/1"
_ID = re.compile(r"^AGOS-ESC-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "governance", "escalations")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, escalation_id: str) -> str:
    if not isinstance(escalation_id, str) or not _ID.fullmatch(escalation_id):
        raise AgentOSError(f"升级记录 id 形如 AGOS-ESC-0001，收到 {escalation_id!r}")
    return os.path.join(_directory(root), f"{escalation_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def create_escalation(*, action: str, reason: str, proposed_decision: str,
                      human_prompt: str, mission_id: str = "", task_id: str = "",
                      blockers: list[str] | None = None, alternatives: list[str] | None = None,
                      by: str = "", root: str = "") -> dict:
    """创建结构化升级上抛记录。"""
    action = identity.require_text(action, "action")
    reason = identity.require_text(reason, "reason")
    proposed_decision = identity.require_text(proposed_decision, "proposed_decision")
    human_prompt = identity.require_text(human_prompt, "human_prompt")

    directory = _directory(root)
    with _lock(directory):
        serials = [int(name[-9:-5]) for name in os.listdir(directory)
                   if re.fullmatch(r"AGOS-ESC-[0-9]{4}\.json", name)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-ESC 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        esc_id = identity.make_id("ESC", serial)

        row = {
            "schema": SCHEMA,
            "escalation_id": esc_id,
            "mission_id": mission_id,
            "task_id": task_id,
            "action": scope._key(action),
            "original_action": action,
            "reason": reason,
            "proposed_decision": proposed_decision,
            "human_prompt": human_prompt,
            "blockers": list(blockers or []),
            "alternatives": list(alternatives or []),
            "created_by": by,
            "created_at": int(time.time()),
            "status": "OPEN",
            "resolution": "",
            "resolved_by": "",
            "resolved_at": None,
            "notes": ""
        }
        persistence.atomic_write_json(_path(root, esc_id), row)
        return row


def resolve_escalation(escalation_id: str, *, resolution: str, resolved_by: str,
                       notes: str = "", root: str = "") -> dict:
    """解决或关闭升级上抛（APPROVED / REJECTED / DISMISSED）。"""
    resolution = identity.require_text(resolution, "resolution").upper()
    if resolution not in ("APPROVED", "REJECTED", "DISMISSED"):
        raise AgentOSError("升级处置决议必须是 APPROVED / REJECTED / DISMISSED")
    resolved_by = identity.require_text(resolved_by, "resolved_by")

    path = _path(root, escalation_id)
    if not os.path.exists(path):
        raise AgentOSError(f"升级记录不存在: {escalation_id}")

    record = persistence.read_json(path)
    if record.get("status") == "RESOLVED":
        return record

    record["status"] = "RESOLVED"
    record["resolution"] = resolution
    record["resolved_by"] = resolved_by
    record["resolved_at"] = int(time.time())
    record["notes"] = str(notes or "").strip()

    # 如果经人类 APPROVED，自动为对应动作颁发 Human Approval Token
    if resolution == "APPROVED":
        from AgentOS.governance.authority import approval
        approval.record_approval(
            action=record["action"],
            approver=resolved_by,
            reason=f"通过升级审查 {escalation_id} 批准: {record['reason']}",
            scope_spec=record.get("mission_id") or "*",
            root=root
        )

    persistence.atomic_write_json(path, record)
    return record


def get_escalation(escalation_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, escalation_id))


def list_escalations(*, status: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-ESC-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if not status or rec.get("status") == status:
                records.append(rec)
    return records
