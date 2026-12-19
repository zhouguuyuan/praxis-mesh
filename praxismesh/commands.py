"""Durable, idempotent command envelope handling for all PraxisMesh adapters."""
from __future__ import annotations

from dataclasses import dataclass
import json
import time
from typing import Any, Callable

from .core.protocol import CommandEnvelope, protocol_id
from .core.store import Store, encode


class CommandError(ValueError):
    """Base class for errors at the command seam."""


class CommandConflict(CommandError):
    """The same idempotency key was used for a different command."""


class CommandInFlight(CommandError):
    """A previous owner reserved the command but has not completed it."""


class CommandAlreadyFailed(CommandError):
    """A prior attempt failed and is never silently replayed."""


@dataclass(frozen=True)
class CommandRecord:
    command_id: str
    idempotency_key: str
    command: str
    status: str
    result: Any = None
    error: dict[str, str] | None = None


class CommandBus:
    """Persist command intent once, then execute it through a caller-supplied handler.

    The bus does not own domain transitions.  It only gives adapters one durable
    idempotency seam: a retry with the same key returns the original result, a
    different payload conflicts, and an in-flight/failed command is never replayed
    automatically.
    """

    def __init__(self, store: Store):
        self.store = store

    @staticmethod
    def _result_value(value: Any) -> Any:
        if hasattr(value, "to_dict") and callable(value.to_dict):
            value = value.to_dict()
        elif hasattr(value, "__dataclass_fields__"):
            from dataclasses import asdict
            value = asdict(value)
        try:
            value = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise CommandError("command handler 必须返回有限 JSON 值") from exc
        return value

    def _existing(self, envelope: CommandEnvelope) -> CommandRecord | None:
        row = self.store.connection.execute(
            "SELECT * FROM protocol_commands WHERE idempotency_key=?",
            (envelope.idempotency_key,),
        ).fetchone()
        if row is None:
            return None
        payload = json.loads(row["payload_json"])
        if (any(row[name] != getattr(envelope, name) for name in
                ("command", "actor", "authority", "expected_version"))
                or json.dumps(payload, sort_keys=True) != json.dumps(envelope.payload, sort_keys=True)):
            raise CommandConflict("idempotency_key 已用于不同 command 或 payload")
        result = json.loads(row["result_json"]) if row["result_json"] is not None else None
        error = json.loads(row["error_json"]) if row["error_json"] is not None else None
        return CommandRecord(row["id"], row["idempotency_key"], row["command"], row["status"], result, error)

    def pending(self):
        """只读排查入口，不输出请求正文、幂等键或错误详情。"""
        return [dict(row) for row in self.store.connection.execute(
            "SELECT c.id AS command_id,c.command,c.created_at,a.run_id FROM protocol_commands c "
            "LEFT JOIN run_attempts a ON a.command_id=c.id WHERE c.status='pending' ORDER BY c.created_at,c.id")]

    @staticmethod
    def _scope(db, payload):
        task_id = payload.get('task_id')
        if isinstance(task_id, str):
            row = db.execute('SELECT workspace_id FROM tasks WHERE id=?', (task_id,)).fetchone()
            if row:
                return {'workspace_id': row[0], 'task_id': task_id}
        elif isinstance(payload.get('workspace_id'), str):
            return {'workspace_id': payload['workspace_id']}
        return {}

    def resolve_interrupted(self, command_id: str, *, owner_stopped: bool) -> CommandRecord:
        """只终结调用方已确认失去宿主的保留记录，不推断业务结果。"""
        if owner_stopped is not True:
            raise PermissionError("须先确认原 command 宿主已停止")
        with self.store.atomic() as db:
            row = db.execute("SELECT * FROM protocol_commands WHERE id=?", (command_id,)).fetchone()
            if not row or row["status"] != "pending":
                raise CommandConflict("只能终结已有的 pending command")
            if db.execute("SELECT 1 FROM run_attempts WHERE command_id=? AND status IN ('pending','running')",
                          (command_id,)).fetchone():
                raise CommandConflict("关联 Run 尚未终结；请先用 recover 恢复 Run")
            payload = json.loads(row["payload_json"])
            error = {"type": "UnknownExecution", "message": "调用方确认原宿主已停止；结果未知，不自动重放"}
            db.execute("UPDATE protocol_commands SET status='failed',error_json=?,updated_at=? WHERE id=?",
                       (encode(error), time.time(), command_id))
            Store.emit(db, "command.failed", **self._scope(db, payload),
                       payload={"command_id": command_id, "command": row["command"], "reason": error["message"]})
            return CommandRecord(command_id, row["idempotency_key"], row["command"], "failed", error=error)

    def dispatch(self, envelope: CommandEnvelope, handler: Callable[[CommandEnvelope], Any], *,
                 atomic=False) -> Any:
        meta = {"command_id": envelope.command_id, "command": envelope.command,
                "actor": envelope.actor, "authority": envelope.authority,
                "correlation_id": envelope.correlation_id, "causation_id": envelope.causation_id}
        # BEGIN IMMEDIATE 在查键前取得唯一写锁。其他完整性错误不是并发重试。
        with self.store.transaction() as db:
            existing = self._existing(envelope)
            if existing is not None:
                if existing.status == "applied":
                    return existing.result
                if existing.status == "pending":
                    raise CommandInFlight("command 已被另一调用者保留，不能并发重放")
                raise CommandAlreadyFailed((existing.error or {}).get("message", "command 已失败"))
            if envelope.expected_version is not None:
                raise NotImplementedError("尚无可比较的领域版本，拒绝 expected_version")
            scope = self._scope(db, envelope.payload)
            db.execute(
                "INSERT INTO protocol_commands "
                "(id,command,idempotency_key,actor,authority,correlation_id,causation_id,"
                "expected_version,payload_json,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?)",
                (envelope.command_id, envelope.command, envelope.idempotency_key,
                 envelope.actor, envelope.authority, envelope.correlation_id,
                 envelope.causation_id, envelope.expected_version, encode(envelope.payload),
                 envelope.created_at, envelope.created_at),
            )
            Store.emit(db, "command.accepted", payload=meta, **scope)

        def apply(db, value):
            if db.execute("UPDATE protocol_commands SET status='applied',result_json=?,updated_at=? "
                          "WHERE id=? AND status='pending'",
                          (encode(value), time.time(), envelope.command_id)).rowcount != 1:
                raise CommandConflict("命令已终结")
            Store.emit(db, "command.applied", payload=meta, **scope)
            return value

        try:
            if atomic:
                with self.store.transaction() as db:
                    return apply(db, self._result_value(handler(envelope)))
            value = self._result_value(handler(envelope))
            with self.store.transaction() as db:
                return apply(db, value)
        except BaseException as exc:
            error = {"type": type(exc).__name__, "message": str(exc)[:2000]}
            with self.store.transaction() as db:
                if db.execute("UPDATE protocol_commands SET status='failed',error_json=?,updated_at=? "
                              "WHERE id=? AND status='pending'", (encode(error), time.time(), envelope.command_id)).rowcount:
                    Store.emit(db, "command.failed", payload=meta, **scope)
            raise

    def get(self, idempotency_key: str) -> CommandRecord | None:
        row = self.store.connection.execute(
            "SELECT * FROM protocol_commands WHERE idempotency_key=?", (idempotency_key,)
        ).fetchone()
        if row is None:
            return None
        return CommandRecord(
            row["id"], row["idempotency_key"], row["command"], row["status"],
            json.loads(row["result_json"]) if row["result_json"] else None,
            json.loads(row["error_json"]) if row["error_json"] else None,
        )


def request(command, key, **payload):
    return CommandEnvelope(command, payload, protocol_id("key") if key is None else key)
