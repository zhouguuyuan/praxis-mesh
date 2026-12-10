"""Persistent task-slice membership and same-slice communication checks.

This module stores only immutable identity bindings.  It deliberately does not
store task progress, messages, mailboxes, or a second task scheduler.  ``bind``
is a scheduler-facing operation; agents get no API for choosing or changing
membership after a binding exists.

The registry is a single JSON document protected by the shared
``transactions.update`` flock + atomic-write primitive.  The lock is a
single-host filesystem boundary, matching the documented scope of that
primitive; this is not an authentication boundary against a process that can
write the registry file directly.
"""
from __future__ import annotations

import copy
import os
import re
from typing import Any

from AgentOS.core import transactions
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.task_slice_membership/1"
_RECORD_KEY = "members"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,255}$")


class TaskSliceError(AgentOSError):
    """Base error for task-slice identity and authorization failures."""


class InvalidIdentityError(TaskSliceError):
    """An identity value is missing, malformed, or not a stable string."""


class UnknownSessionError(TaskSliceError):
    """The requested session has no scheduler-owned binding."""


class BindingConflictError(TaskSliceError):
    """An existing immutable binding is being changed or duplicated elsewhere."""


class UnknownParentError(TaskSliceError):
    """A child binding names a parent that is not registered."""


class ParentSliceMismatchError(TaskSliceError):
    """A child binding does not inherit its registered parent's slice."""


class RegistryCorruptError(TaskSliceError):
    """The persisted registry is not a valid scheduler-owned identity record."""


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise InvalidIdentityError(
            f"{field} must be a stable non-empty identifier string, got {value!r}"
        )
    return value


def _optional_parent(value: object) -> str | None:
    if value is None:
        return None
    return _text(value, "parent_session_id")


def _empty_record() -> dict[str, Any]:
    return {"schema": SCHEMA, _RECORD_KEY: {}}


def _check_record(record: object) -> dict[str, Any]:
    if not isinstance(record, dict) or record.get("schema") != SCHEMA:
        raise RegistryCorruptError("task-slice registry has an unknown schema")
    members = record.get(_RECORD_KEY)
    if not isinstance(members, dict):
        raise RegistryCorruptError("task-slice registry members must be an object")
    for key, member in members.items():
        if not isinstance(key, str) or not isinstance(member, dict):
            raise RegistryCorruptError("task-slice registry contains an invalid member")
        expected = {"session_id", "task_slice_id", "parent_session_id", "coordinator"}
        if set(member) != expected:
            raise RegistryCorruptError(
                f"task-slice member {key!r} does not contain identity fields only"
            )
        if member["session_id"] != key:
            raise RegistryCorruptError(f"task-slice member key mismatch for {key!r}")
        _text(member["session_id"], "session_id")
        _text(member["task_slice_id"], "task_slice_id")
        _optional_parent(member["parent_session_id"])
        if not isinstance(member["coordinator"], bool):
            raise RegistryCorruptError(f"coordinator flag for {key!r} is not boolean")
    return record


class SliceRegistry:
    """Scheduler-owned immutable session-to-task-slice registry.

    ``path`` is the JSON registry path, not a directory.  Each instance reads
    the same path, so rebuilding an instance after a process restart preserves
    all bindings.  The sidecar ``.lock`` is managed by ``core.transactions``.
    """

    def __init__(self, path: str | os.PathLike[str]):
        if not isinstance(path, (str, os.PathLike)):
            raise InvalidIdentityError(f"registry path must be path-like, got {path!r}")
        self.path = os.path.abspath(os.fspath(path))
        if os.path.isdir(self.path):
            raise InvalidIdentityError(f"registry path is a directory: {self.path}")

    def _read(self) -> dict[str, Any]:
        if not os.path.isfile(self.path):
            raise UnknownSessionError("task-slice registry does not exist")
        readonly = bool(os.statvfs(self.path).f_flag & os.ST_RDONLY)
        return _check_record(transactions.read(self.path, readonly_lock=readonly))

    def bind(
        self,
        session_id: str,
        task_slice_id: str,
        *,
        parent_session_id: str | None = None,
        coordinator: bool = False,
    ) -> dict[str, Any]:
        """Bind one session exactly once; repeated identical binds are idempotent.

        This is intentionally the only public mutator and is scheduler-facing:
        no method accepts an agent tool payload as an identity source.  A
        caller may not move a session to another slice, alter its parent, or
        change its coordinator role after the first successful bind.
        """
        session_id = _text(session_id, "session_id")
        task_slice_id = _text(task_slice_id, "task_slice_id")
        parent_session_id = _optional_parent(parent_session_id)
        if parent_session_id == session_id:
            raise UnknownParentError("a session cannot be its own parent")
        if not isinstance(coordinator, bool):
            raise InvalidIdentityError("coordinator must be a boolean")

        def mutate(record: dict[str, Any]) -> dict[str, Any]:
            _check_record(record)
            members = record[_RECORD_KEY]
            current = members.get(session_id)
            if current is not None:
                if (
                    current["task_slice_id"] != task_slice_id
                    or current["parent_session_id"] != parent_session_id
                    or current["coordinator"] != coordinator
                ):
                    raise BindingConflictError(
                        f"session {session_id!r} already has an immutable task-slice binding"
                    )
                return copy.deepcopy(current)

            if parent_session_id is not None:
                parent = members.get(parent_session_id)
                if parent is None:
                    raise UnknownParentError(
                        f"parent session {parent_session_id!r} is not registered"
                    )
                if parent["task_slice_id"] != task_slice_id:
                    raise ParentSliceMismatchError(
                        f"child {session_id!r} must inherit parent {parent_session_id!r}"
                    )

            member = {
                "session_id": session_id,
                "task_slice_id": task_slice_id,
                "parent_session_id": parent_session_id,
                "coordinator": coordinator,
            }
            members[session_id] = member
            return copy.deepcopy(member)

        _, member = transactions.update(self.path, mutate, default=_empty_record())
        return member

    def bind_child(self, parent_session_id: str, agent_id: str) -> dict[str, Any]:
        """Register a child in the parent's slice without accepting a slice ID."""
        parent_session_id = _text(parent_session_id, "parent_session_id")
        agent_id = _text(agent_id, "agent_id")
        if parent_session_id == agent_id:
            raise BindingConflictError("a child agent must have a distinct identity")
        parent = self.resolve(parent_session_id)
        return self.bind(
            agent_id,
            parent["task_slice_id"],
            parent_session_id=parent_session_id,
        )

    def resolve(self, session_id: str) -> dict[str, Any]:
        """Return a copy of a scheduler-owned binding or raise a named error."""
        session_id = _text(session_id, "session_id")
        record = self._read()
        member = record[_RECORD_KEY].get(session_id)
        if member is None:
            raise UnknownSessionError(f"session {session_id!r} has no task-slice binding")
        return copy.deepcopy(member)

    def allow(self, sender_id: str, recipient_id: str) -> bool:
        """Allow direct communication only when both registered sessions share a slice."""
        try:
            sender_id = _text(sender_id, "sender_id")
            recipient_id = _text(recipient_id, "recipient_id")
        except InvalidIdentityError:
            return False
        if sender_id == recipient_id:
            return False
        try:
            record = self._read()
        except (UnknownSessionError, RegistryCorruptError):
            return False
        sender = record[_RECORD_KEY].get(sender_id)
        recipient = record[_RECORD_KEY].get(recipient_id)
        return bool(
            sender is not None
            and recipient is not None
            and sender["task_slice_id"] == recipient["task_slice_id"]
        )

    def snapshot_for(self, session_id: str) -> dict[str, dict[str, Any]]:
        """读取一次一致性快照，只返回请求者所属片；不跨操作缓存身份。"""
        session_id = _text(session_id, "session_id")
        record = self._read()
        member = record[_RECORD_KEY].get(session_id)
        if member is None:
            raise UnknownSessionError(f"session {session_id!r} has no task-slice binding")
        return {key: copy.deepcopy(value) for key, value in record[_RECORD_KEY].items()
                if value["task_slice_id"] == member["task_slice_id"]}

    def members(self, sender_id: str) -> list[str]:
        """Return only session IDs in the sender's slice, sorted for stability."""
        try:
            sender_id = _text(sender_id, "sender_id")
            record = self._read()
        except (InvalidIdentityError, UnknownSessionError, RegistryCorruptError):
            return []
        sender = record[_RECORD_KEY].get(sender_id)
        if sender is None:
            return []
        slice_id = sender["task_slice_id"]
        return sorted(
            member_id
            for member_id, member in record[_RECORD_KEY].items()
            if member["task_slice_id"] == slice_id
        )


__all__ = [
    "BindingConflictError",
    "InvalidIdentityError",
    "ParentSliceMismatchError",
    "RegistryCorruptError",
    "SliceRegistry",
    "TaskSliceError",
    "UnknownParentError",
    "UnknownSessionError",
]
