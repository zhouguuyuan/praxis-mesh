"""PraxisMesh v3 protocol values: commands, grants, attempts and evidence.

These values deliberately separate caller intent, authorization, runtime facts and
caller attestations.  They are transport-neutral and contain no Runtime imports.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import time
from typing import Any, Literal, Mapping
from uuid import uuid4

__all__ = [
    "Attestation", "AttemptStatus", "CommandEnvelope", "EvidenceClass", "ExecutionGrant",
    "Observation", "Receipt", "RunAttempt", "decode_protocol", "protocol_id",
]


EvidenceClass = Literal["observed", "declared", "unknown"]
AttemptStatus = Literal[
    "pending", "running", "succeeded", "failed", "blocked", "cancelled", "unknown"
]


def protocol_id(prefix: str) -> str:
    if not isinstance(prefix, str) or not prefix or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for ch in prefix):
        raise ValueError("协议 ID 前缀无效")
    return f"{prefix}_{uuid4().hex}"


def _text(value: Any, name: str, *, max_length: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise ValueError(f"{name} 必须是长度不超过 {max_length} 的非空字符串")
    return value.strip()


def _optional_text(value: Any, name: str, *, max_length: int = 512) -> str | None:
    if value is None:
        return None
    return _text(value, name, max_length=max_length)


def _finite(value: Any, name: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是有限数值")
    value = float(value)
    if not math.isfinite(value) or value < minimum:
        raise ValueError(f"{name} 必须是有限且不小于 {minimum} 的数值")
    return value


def _json_object(value: Any, name: str, *, max_bytes: int = 64 * 1024) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} 必须是 JSON 对象")
    result = dict(value)
    def check_keys(item):
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    raise ValueError("JSON 对象的键必须是字符串")
                check_keys(child)
        elif isinstance(item, (list, tuple)):
            for child in item:
                check_keys(child)
    try:
        check_keys(result)
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"{name} 必须只包含有限 JSON 值") from exc
    if len(encoded.encode("utf-8")) > max_bytes:
        raise ValueError(f"{name} 超过 {max_bytes} 字节预算")
    return json.loads(encoded)


def _tuple_texts(value: Any, name: str, *, max_items: int = 32) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple, set, frozenset)):
        raise ValueError(f"{name} 必须是字符串数组")
    values = tuple(_text(item, name, max_length=200) for item in value)
    if len(values) > max_items or len(set(values)) != len(values):
        raise ValueError(f"{name} 数量超限或包含重复值")
    return values


@dataclass(frozen=True)
class CommandEnvelope:
    """A retryable request; the command itself is not execution evidence."""

    command: str
    payload: dict[str, Any]
    idempotency_key: str
    command_id: str = field(default_factory=lambda: protocol_id("cmd"))
    actor: str = "local-user"
    authority: str = "caller"
    correlation_id: str | None = None
    causation_id: str | None = None
    expected_version: int | None = None
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        object.__setattr__(self, "command", _text(self.command, "command", max_length=120))
        object.__setattr__(self, "payload", _json_object(self.payload, "payload", max_bytes=1024 * 1024))
        object.__setattr__(self, "idempotency_key", _text(self.idempotency_key, "idempotency_key", max_length=256))
        object.__setattr__(self, "command_id", _text(self.command_id, "command_id"))
        object.__setattr__(self, "actor", _text(self.actor, "actor", max_length=200))
        object.__setattr__(self, "authority", _text(self.authority, "authority", max_length=200))
        object.__setattr__(self, "correlation_id", _optional_text(self.correlation_id, "correlation_id"))
        object.__setattr__(self, "causation_id", _optional_text(self.causation_id, "causation_id"))
        if self.expected_version is not None and (type(self.expected_version) is not int or self.expected_version < 0):
            raise ValueError("expected_version 必须是非负整数或 None")
        object.__setattr__(self, "created_at", _finite(self.created_at, "created_at"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "praxismesh.command/1",
            "command": self.command,
            "payload": self.payload,
            "idempotency_key": self.idempotency_key,
            "command_id": self.command_id,
            "actor": self.actor,
            "authority": self.authority,
            "correlation_id": self.correlation_id,
            "causation_id": self.causation_id,
            "expected_version": self.expected_version,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ExecutionGrant:
    """Explicit authorization for one task execution attempt."""

    task_id: str
    workspace_id: str
    runtime: str
    access: Literal["read-only", "read-write"]
    actor: str
    authority: str
    grant_id: str = field(default_factory=lambda: protocol_id("grant"))
    fencing_token: str = field(default_factory=lambda: protocol_id("fence"))
    execution_id: str | None = None
    session_id: str | None = None
    capabilities: tuple[str, ...] = ()
    budget_usd: float | None = None
    issued_at: float = field(default_factory=time.time)
    expires_at: float | None = None

    def __post_init__(self) -> None:
        for name in ("task_id", "workspace_id", "runtime", "actor", "authority", "grant_id", "fencing_token"):
            object.__setattr__(self, name, _text(getattr(self, name), name))
        if self.access not in {"read-only", "read-write"}:
            raise ValueError("access 只能是 read-only 或 read-write")
        object.__setattr__(self, "execution_id", _optional_text(self.execution_id, "execution_id"))
        object.__setattr__(self, "session_id", _optional_text(self.session_id, "session_id", max_length=1000))
        object.__setattr__(self, "capabilities", _tuple_texts(self.capabilities, "capabilities"))
        if self.budget_usd is not None:
            object.__setattr__(self, "budget_usd", _finite(self.budget_usd, "budget_usd"))
        object.__setattr__(self, "issued_at", _finite(self.issued_at, "issued_at"))
        if self.expires_at is not None:
            object.__setattr__(self, "expires_at", _finite(self.expires_at, "expires_at"))
            if self.expires_at < self.issued_at:
                raise ValueError("expires_at 不能早于 issued_at")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "praxismesh.execution-grant/1",
            "grant_id": self.grant_id,
            "task_id": self.task_id,
            "workspace_id": self.workspace_id,
            "runtime": self.runtime,
            "access": self.access,
            "actor": self.actor,
            "authority": self.authority,
            "fencing_token": self.fencing_token,
            "execution_id": self.execution_id,
            "session_id": self.session_id,
            "capabilities": list(self.capabilities),
            "budget_usd": self.budget_usd,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }


@dataclass(frozen=True)
class RunAttempt:
    task_id: str
    grant_id: str
    runtime: str
    status: AttemptStatus = "pending"
    attempt_id: str = field(default_factory=lambda: protocol_id("attempt"))
    run_id: str | None = None
    unknown_reason: str | None = None
    resumed_from_attempt_id: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        for name in ("task_id", "grant_id", "runtime", "attempt_id"):
            object.__setattr__(self, name, _text(getattr(self, name), name))
        if self.status not in {"pending", "running", "succeeded", "failed", "blocked", "cancelled", "unknown"}:
            raise ValueError("未知 attempt status")
        object.__setattr__(self, "run_id", _optional_text(self.run_id, "run_id"))
        object.__setattr__(self, "unknown_reason", _optional_text(self.unknown_reason, "unknown_reason", max_length=2000))
        object.__setattr__(self, "resumed_from_attempt_id", _optional_text(self.resumed_from_attempt_id, "resumed_from_attempt_id"))
        object.__setattr__(self, "created_at", _finite(self.created_at, "created_at"))
        object.__setattr__(self, "updated_at", _finite(self.updated_at, "updated_at"))

    def to_dict(self) -> dict[str, Any]:
        return {"schema": "praxismesh.run-attempt/1", **self.__dict__}


@dataclass(frozen=True)
class Observation:
    attempt_id: str
    kind: str
    payload: dict[str, Any]
    evidence_class: EvidenceClass = "observed"
    cursor: int = 0
    observation_id: str = field(default_factory=lambda: protocol_id("obs"))
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        object.__setattr__(self, "attempt_id", _text(self.attempt_id, "attempt_id"))
        object.__setattr__(self, "kind", _text(self.kind, "kind", max_length=160))
        object.__setattr__(self, "payload", _json_object(self.payload, "observation payload"))
        if self.evidence_class not in {"observed", "declared", "unknown"}:
            raise ValueError("未知 evidence_class")
        if type(self.cursor) is not int or self.cursor < 0:
            raise ValueError("cursor 必须是非负整数")
        object.__setattr__(self, "observation_id", _text(self.observation_id, "observation_id"))
        object.__setattr__(self, "created_at", _finite(self.created_at, "created_at"))

    def to_dict(self) -> dict[str, Any]:
        return {"schema": "praxismesh.observation/1", **self.__dict__}


@dataclass(frozen=True)
class Receipt:
    attempt_id: str
    status: AttemptStatus
    payload: dict[str, Any]
    native_exit_code: int | None = None
    session_id: str | None = None
    authority: str = "runtime"
    receipt_id: str = field(default_factory=lambda: protocol_id("receipt"))
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        object.__setattr__(self, "attempt_id", _text(self.attempt_id, "attempt_id"))
        if self.status not in {"pending", "running", "succeeded", "failed", "blocked", "cancelled", "unknown"}:
            raise ValueError("未知 receipt status")
        object.__setattr__(self, "payload", _json_object(self.payload, "receipt payload"))
        if self.native_exit_code is not None and type(self.native_exit_code) is not int:
            raise ValueError("native_exit_code 必须是整数或 None")
        object.__setattr__(self, "session_id", _optional_text(self.session_id, "session_id", max_length=1000))
        object.__setattr__(self, "authority", _text(self.authority, "authority", max_length=200))
        object.__setattr__(self, "receipt_id", _text(self.receipt_id, "receipt_id"))
        object.__setattr__(self, "created_at", _finite(self.created_at, "created_at"))

    def to_dict(self) -> dict[str, Any]:
        return {"schema": "praxismesh.receipt/1", **self.__dict__}


@dataclass(frozen=True)
class Attestation:
    task_id: str
    evidence: dict[str, str]
    actor: str
    authority: str = "caller_attestation"
    attestation_id: str = field(default_factory=lambda: protocol_id("att"))
    created_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        object.__setattr__(self, "task_id", _text(self.task_id, "task_id"))
        if not isinstance(self.evidence, Mapping) or not self.evidence:
            raise ValueError("evidence 必须是非空 JSON 对象")
        clean: dict[str, str] = {}
        for key, value in self.evidence.items():
            name = _text(key, "evidence key", max_length=262144)
            if name in clean or name != key:
                raise ValueError("验收条件重复或含首尾空白")
            _text(value, "evidence value", max_length=262144)
            clean[name] = value
        object.__setattr__(self, "evidence", clean)
        object.__setattr__(self, "actor", _text(self.actor, "actor", max_length=200))
        object.__setattr__(self, "authority", _text(self.authority, "authority", max_length=200))
        object.__setattr__(self, "attestation_id", _text(self.attestation_id, "attestation_id"))
        object.__setattr__(self, "created_at", _finite(self.created_at, "created_at"))

    def to_dict(self) -> dict[str, Any]:
        return {"schema": "praxismesh.attestation/1", **self.__dict__}

def decode_protocol(raw: str | bytes):
    """只接受带版本的协议对象，重复键在任何层级均拒绝。"""
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("协议 JSON 含重复字段")
        return result

    if len(raw.encode() if isinstance(raw, str) else raw) > 1024 * 1024:
        raise ValueError("协议正文超过 1 MiB")
    data = json.loads(raw, object_pairs_hook=unique)
    data = _json_object(data, "protocol", max_bytes=1024 * 1024)
    types = {"command": CommandEnvelope, "execution-grant": ExecutionGrant, "run-attempt": RunAttempt,
             "observation": Observation, "receipt": Receipt, "attestation": Attestation}
    schema = data.pop("schema", None)
    for name, cls in types.items():
        if schema == f"praxismesh.{name}/1":
            try:
                return cls(**data)
            except TypeError as exc:
                raise ValueError("协议字段无效") from exc
    raise ValueError("未知协议版本")
