"""跨会话结构化交接（Handoff）凭单模块。

实现参考内容 §3.5 handoff 与 §7.2 跨会话连续性：
规范结构化交接凭单（AGOS-HND-xxxx），记录 Mission、Task、当前 Commit、
已完成工作项、遗留任务项（remaining）、验收证据链（evidence_ids）及确定性下一步动作（next_action）。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.handoff/1"
_ID = re.compile(r"^AGOS-HND-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "coop", "handoffs")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, handoff_id: str) -> str:
    if not isinstance(handoff_id, str) or not _ID.fullmatch(handoff_id):
        raise AgentOSError(f"Handoff id 形如 AGOS-HND-0001，收到 {handoff_id!r}")
    return os.path.join(_directory(root), f"{handoff_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def create_handoff(*, mission_id: str, from_session: str,
                   completed: list[str], remaining: list[str],
                   next_action: str, task_id: str = "",
                   to_session: str = "", source_commit: str = "",
                   evidence_ids: list[str] | None = None, root: str = "") -> dict:
    """创建并固化一份跨会话交接凭单。"""
    mission_id = identity.check_id("MIS", mission_id)
    if task_id:
        task_id = identity.check_id("TSK", task_id)
    from_session = identity.require_text(from_session, "from_session")
    next_action = identity.require_text(next_action, "next_action")

    cleaned_completed = [str(c).strip() for c in completed if str(c).strip()]
    cleaned_remaining = [str(r).strip() for r in remaining if str(r).strip()]
    cleaned_evidence = [str(e).strip() for e in (evidence_ids or []) if str(e).strip()]

    directory = _directory(root)
    with _lock(directory):
        serials = [int(n[-9:-5]) for n in os.listdir(directory)
                   if re.fullmatch(r"AGOS-HND-[0-9]{4}\.json", n)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-HND 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        hnd_id = identity.make_id("HND", serial)

        row = {
            "schema": SCHEMA,
            "handoff_id": hnd_id,
            "mission_id": mission_id,
            "task_id": task_id,
            "from_session": from_session,
            "to_session": to_session,
            "source_commit": source_commit,
            "completed": cleaned_completed,
            "remaining": cleaned_remaining,
            "evidence_ids": cleaned_evidence,
            "next_action": next_action,
            "status": "PENDING",
            "created_at": identity.now(),
            "resumed_at": None,
        }
        persistence.atomic_write_json(_path(root, hnd_id), row)
        return row


def get_handoff(handoff_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, handoff_id))


def list_handoffs(*, mission_id: str = "", status: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-HND-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if mission_id and rec.get("mission_id") != mission_id:
                continue
            if status and rec.get("status") != status:
                continue
            records.append(rec)
    return records


def resume_handoff(handoff_id: str, *, receiving_session: str, root: str = "") -> dict:
    """接收并恢复一份交接凭单，记录接手会话。"""
    receiving_session = identity.require_text(receiving_session, "receiving_session")
    directory = _directory(root)
    with _lock(directory):
        hnd = get_handoff(handoff_id, root=root)
        hnd["to_session"] = receiving_session
        hnd["status"] = "RESUMED"
        hnd["resumed_at"] = identity.now()
        persistence.atomic_write_json(_path(root, handoff_id), hnd)
        return hnd
