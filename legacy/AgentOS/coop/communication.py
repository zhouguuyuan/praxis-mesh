"""跨 Agent 协作消息与任务片内授权。

消息仍按原有文件格式持久化；任务片身份只从调度器维护的
``coop/task_slices.json`` 解析，绝不从 mission 或消息正文推断。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.coop.task_slices import SliceRegistry
from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.message/1"
KINDS = ("NOTIFICATION", "REQUEST", "RESPONSE", "ALERT", "HANDOFF_NOTICE")
_ID = re.compile(r"^AGOS-MSG-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "coop", "messages")
    os.makedirs(path, exist_ok=True)
    return path


def _slice_registry(root: str) -> SliceRegistry:
    path = os.path.join(persistence.store_root(root), "coop", "task_slices.json")
    return SliceRegistry(path)


def _path(root: str, message_id: str) -> str:
    if not isinstance(message_id, str) or not _ID.fullmatch(message_id):
        raise AgentOSError(f"Message id 形如 AGOS-MSG-0001，收到 {message_id!r}")
    return os.path.join(_directory(root), f"{message_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def _authorize_pair(snapshot: dict, sender_id: str, recipient_id: str) -> str:
    """在一次受限快照内鉴权，避免每条消息反复读全局身份文件。"""
    sender_id = identity.require_text(sender_id, "sender_id")
    recipient_id = identity.require_text(recipient_id, "recipient_id")
    sender, recipient = snapshot.get(sender_id), snapshot.get(recipient_id)
    if sender_id == recipient_id or sender is None or recipient is None:
        raise AgentOSError("task-slice communication denied: unknown or foreign participants")
    if sender["task_slice_id"] != recipient["task_slice_id"]:
        raise AgentOSError("task-slice registry returned inconsistent membership")
    return sender["task_slice_id"]


def _authorize_record(snapshot: dict, record: dict, requester: str) -> str:
    """已存消息的声明不授予权限；历史缺少片绑定也不继承 PASS。"""
    if not isinstance(record, dict):
        raise AgentOSError("message is not a bound record")
    requester_binding = snapshot.get(requester)
    slice_id = _authorize_pair(snapshot, record.get("from_agent"), record.get("to_agent"))
    if requester_binding is None or requester_binding["task_slice_id"] != slice_id:
        raise AgentOSError(f"task-slice message access denied for requester {requester!r}")
    if record.get("task_slice_id") != slice_id:
        raise AgentOSError("message task-slice binding does not match its participants")
    return slice_id


def _read_authorized(message_id: str, *, requester: str, root: str) -> dict:
    snapshot = _slice_registry(root).snapshot_for(requester)
    record = persistence.read_json(_path(root, message_id))
    _authorize_record(snapshot, record, requester)
    return record


def send_message(*, from_agent: str, to_agent: str, subject: str,
                 body: dict | str, kind: str = "NOTIFICATION",
                 mission_id: str = "", root: str = "") -> dict:
    """发送一条仅限同任务片的结构化协作消息。"""
    from_agent = identity.require_text(from_agent, "from_agent")
    to_agent = identity.require_text(to_agent, "to_agent")
    subject = identity.require_text(subject, "subject")
    kind = identity.require_text(kind, "kind").upper()
    if kind not in KINDS:
        raise AgentOSError(f"消息类型必须在 {KINDS} 中，收到 {kind!r}")

    payload = body if isinstance(body, dict) else {"content": str(body)}
    snapshot = _slice_registry(root).snapshot_for(from_agent)
    task_slice_id = _authorize_pair(snapshot, from_agent, to_agent)

    directory = _directory(root)
    with _lock(directory):
        serials = [int(n[-9:-5]) for n in os.listdir(directory)
                   if re.fullmatch(r"AGOS-MSG-[0-9]{4}\.json", n)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-MSG 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        msg_id = identity.make_id("MSG", serial)

        row = {
            "schema": SCHEMA,
            "message_id": msg_id,
            "kind": kind,
            "from_agent": from_agent,
            "to_agent": to_agent,
            "subject": subject,
            "body": payload,
            "mission_id": mission_id,
            "task_slice_id": task_slice_id,
            "read": False,
            "sent_at": identity.now(),
            "read_at": None,
        }
        persistence.atomic_write_json(_path(root, msg_id), row)
        return row


def get_message(message_id: str, *, requester: str | None = None,
                root: str = "") -> dict:
    """Read one message only after requester and participants resolve to one slice."""
    if requester is None:
        raise AgentOSError("requester 必须提供任务片身份")
    requester = identity.require_text(requester, "requester")
    return _read_authorized(message_id, requester=requester, root=root)


def list_messages(*, requester: str | None = None, to_agent: str = "",
                  from_agent: str = "", unread_only: bool = False,
                  root: str = "") -> list[dict]:
    """List only records authorized for requester; filters never grant access."""
    if requester is None:
        raise AgentOSError("requester 必须提供任务片身份")
    requester = identity.require_text(requester, "requester")
    snapshot = _slice_registry(root).snapshot_for(requester)
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if not re.fullmatch(r"AGOS-MSG-[0-9]{4}\.json", name):
            continue
        rec = persistence.read_json(os.path.join(directory, name))
        try:
            _authorize_record(snapshot, rec, requester)
        except AgentOSError:
            continue
        if to_agent and rec.get("to_agent") != to_agent:
            continue
        if from_agent and rec.get("from_agent") != from_agent:
            continue
        if unread_only and rec.get("read") is True:
            continue
        records.append(rec)
    return records


def mark_as_read(message_id: str, *, requester: str | None = None,
                 root: str = "") -> dict:
    """Mark a message read only when requester belongs to its task slice."""
    if requester is None:
        raise AgentOSError("requester 必须提供任务片身份")
    requester = identity.require_text(requester, "requester")
    directory = _directory(root)
    with _lock(directory):
        msg = _read_authorized(message_id, requester=requester, root=root)
        if not msg.get("read"):
            msg["read"] = True
            msg["read_at"] = identity.now()
            persistence.atomic_write_json(_path(root, message_id), msg)
        return msg
