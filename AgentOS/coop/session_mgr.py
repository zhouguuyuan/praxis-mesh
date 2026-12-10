"""Agent 会话与任务执行实例管理模块。

实现参考内容 §3.5 sessions：
跟踪和管理所有活跃的 Agent 运行实例（Sessions），支持会话心跳、健康检查、
正常结束与异常排查，记录各会话关联的 Mission 与 Agent 身份。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.session_instance/1"
_ID = re.compile(r"^AGOS-SES-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "coop", "session_instances")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, ses_id: str) -> str:
    if not isinstance(ses_id, str) or not _ID.fullmatch(ses_id):
        raise AgentOSError(f"Session instance id 形如 AGOS-SES-0001，收到 {ses_id!r}")
    return os.path.join(_directory(root), f"{ses_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def register_session(*, session_id: str, agent_id: str, mission_id: str = "",
                     client_type: str = "claude_code", root: str = "") -> dict:
    """登记一个新的 Agent 会话运行实例。"""
    session_id = identity.require_text(session_id, "session_id")
    agent_id = identity.require_text(agent_id, "agent_id")

    directory = _directory(root)
    with _lock(directory):
        # 查找是否已有记录
        for name in os.listdir(directory):
            if re.fullmatch(r"AGOS-SES-[0-9]{4}\.json", name):
                rec = persistence.read_json(os.path.join(directory, name))
                if rec.get("session_id") == session_id:
                    rec["last_heartbeat"] = identity.now()
                    rec["status"] = "ACTIVE"
                    persistence.atomic_write_json(os.path.join(directory, name), rec)
                    return rec

        serials = [int(n[-9:-5]) for n in os.listdir(directory)
                   if re.fullmatch(r"AGOS-SES-[0-9]{4}\.json", n)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-SES 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        ses_instance_id = identity.make_id("SES", serial)

        row = {
            "schema": SCHEMA,
            "ses_instance_id": ses_instance_id,
            "session_id": session_id,
            "agent_id": agent_id,
            "mission_id": mission_id,
            "client_type": client_type,
            "status": "ACTIVE",
            "started_at": identity.now(),
            "last_heartbeat": identity.now(),
            "ended_at": None,
            "exit_status": None,
        }
        persistence.atomic_write_json(_path(root, ses_instance_id), row)
        return row


def heartbeat(session_id: str, *, root: str = "") -> dict:
    directory = _directory(root)
    with _lock(directory):
        for name in os.listdir(directory):
            if re.fullmatch(r"AGOS-SES-[0-9]{4}\.json", name):
                rec = persistence.read_json(os.path.join(directory, name))
                if rec.get("session_id") == session_id:
                    rec["last_heartbeat"] = identity.now()
                    persistence.atomic_write_json(os.path.join(directory, name), rec)
                    return rec
        raise AgentOSError(f"未找到 session_id 为 {session_id!r} 的会话实例")


def end_session(session_id: str, *, exit_status: str = "COMPLETED",
                reason: str = "", root: str = "") -> dict:
    directory = _directory(root)
    with _lock(directory):
        for name in os.listdir(directory):
            if re.fullmatch(r"AGOS-SES-[0-9]{4}\.json", name):
                rec = persistence.read_json(os.path.join(directory, name))
                if rec.get("session_id") == session_id:
                    rec["status"] = "TERMINATED"
                    rec["ended_at"] = identity.now()
                    rec["exit_status"] = exit_status
                    rec["exit_reason"] = str(reason or "").strip()
                    persistence.atomic_write_json(os.path.join(directory, name), rec)
                    return rec
        raise AgentOSError(f"未找到 session_id 为 {session_id!r} 的会话实例")


def get_session(ses_instance_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, ses_instance_id))


def list_sessions(*, active_only: bool = False, root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-SES-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if active_only and rec.get("status") != "ACTIVE":
                continue
            records.append(rec)
    return records
