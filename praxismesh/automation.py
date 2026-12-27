"""显式 tick 的持久触发队列；只分发给注册的平台 callback，不自建 Agent 管理器。"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import math
import re
import time
from typing import Callable

from .core.store import Store, new_id

MAX_PAYLOAD_BYTES = 1024 * 1024
TRIGGERS = {"manual", "interval", "git", "webhook"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_jobs (
 id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL REFERENCES workspaces(id),
 callback TEXT NOT NULL, trigger_kind TEXT NOT NULL, config_json TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 0, risk TEXT NOT NULL DEFAULT 'normal',
 interval_seconds REAL, next_due_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS automation_due ON automation_jobs(enabled,next_due_at);
CREATE TABLE IF NOT EXISTS automation_triggers (
 id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES automation_jobs(id),
 source TEXT NOT NULL, event_key TEXT NOT NULL, payload_json TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'queued', owner_id TEXT, task_id TEXT REFERENCES tasks(id),
 run_id TEXT REFERENCES runs(id), error_json TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
 UNIQUE(job_id,event_key)
);
CREATE INDEX IF NOT EXISTS automation_queue ON automation_triggers(state,created_at);
"""


def text(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError(f"{name} 必须是 1–256 字符的明确标识")
    if any(ord(char) < 32 for char in value):
        raise ValueError(f"{name} 不能包含控制字符")
    return value


def finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数值")
    return float(value)


def payload_json(value):
    if not isinstance(value, dict):
        raise ValueError("触发数据必须是 JSON object")
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValueError("触发数据不是可序列化 JSON") from exc
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError("触发数据超过 1 MiB")
    return encoded


@dataclass(frozen=True)
class AutomationEvent:
    id: str
    job_id: str
    workspace_id: str
    source: str
    event_key: str
    payload: dict
    config: dict
    risk: str

    def to_dict(self):
        return {"id": self.id, "job_id": self.job_id, "workspace_id": self.workspace_id,
                "source": self.source, "event_key": self.event_key,
                "payload": self.payload, "config": self.config, "risk": self.risk}


@dataclass(frozen=True)
class DispatchResult:
    """仅表示 callback 已把工作交给现存平台 Task／Run，不表示其目标完成。"""
    task_id: str
    run_id: str


class AutomationService:
    def __init__(self, store: Store, platform_api=None, *, clock=time.time,
                 secret_provider: Callable[[str], bytes] | None = None,
                 authorize_high_risk: Callable[[AutomationEvent], bool] | None = None):
        self.store, self.platform_api, self.clock = store, platform_api, clock
        self.secret_provider = secret_provider
        self.authorize_high_risk = authorize_high_risk
        self.owner_id = new_id("automation")
        self.callbacks: dict[str, Callable] = {}
        # 已有完整 schema 时构造服务只读；外层回滚后按数据库事实重新检查。
        required = {"automation_jobs": "table", "automation_triggers": "table",
                    "automation_due": "index", "automation_queue": "index"}
        existing = dict(self.store.connection.execute(
            "SELECT name,type FROM sqlite_master WHERE type IN ('table','index') AND name IN (?,?,?,?)",
            tuple(required),
        ))
        if existing != required:
            # 自有扩展表，不改变 Core 版本；逐条执行避免 executescript 提交外层事务。
            with self.store.schema_transaction() as db:
                for statement in SCHEMA.split(';'):
                    if statement.strip():
                        db.execute(statement)

    @staticmethod
    def disable_workspace_jobs(db, workspace_id, *, now) -> list[str]:
        """在回收所属的现有事务内停用 jobs；未启用自动化时不创建扩展表。"""
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='automation_jobs'").fetchone():
            return []
        if not db.in_transaction:
            raise ValueError("工作空间 job 停用须与回收处于同一现有事务")
        now = finite(now, "now")
        ids = [row[0] for row in db.execute(
            "SELECT id FROM automation_jobs WHERE workspace_id=? AND enabled=1 ORDER BY id", (workspace_id,)
        ).fetchall()]
        if ids:
            db.execute("UPDATE automation_jobs SET enabled=0,updated_at=? WHERE workspace_id=? AND enabled=1",
                       (now, workspace_id))
            for job_id in ids:
                Store.emit(db, "automation.job_disabled", workspace_id=workspace_id,
                           payload={"job_id": job_id, "reason": "workspace_recycled"})
        return ids

    def register(self, name: str, callback: Callable):
        text(name, "callback name")
        if not callable(callback):
            raise ValueError("callback 必须是可信的已注册 Python callable，不能是命令字符串")
        if name in self.callbacks:
            raise ValueError("callback 已登记，不能隐式替换")
        self.callbacks[name] = callback

    def create_job(self, job_id, *, workspace_id, callback, trigger="manual", config=None,
                   interval_seconds=None, next_due_at=None, risk="normal"):
        text(job_id, "job id")
        if callback not in self.callbacks:
            raise ValueError("callback 未注册；不会从配置导入代码或执行 Shell")
        if trigger not in TRIGGERS:
            raise ValueError("未知触发类型")
        if risk not in {"normal", "high"}:
            raise ValueError("risk 只能是 normal 或 high")
        now = finite(self.clock(), "clock")
        if trigger == "interval":
            interval_seconds = finite(interval_seconds, "interval_seconds")
            if interval_seconds <= 0:
                raise ValueError("interval_seconds 必须为正数")
            next_due_at = finite(next_due_at if next_due_at is not None else now + interval_seconds,
                                 "next_due_at")
            if next_due_at + interval_seconds <= next_due_at:
                raise ValueError("interval_seconds 小于该时点的可表示精度")
        elif interval_seconds is not None or next_due_at is not None:
            raise ValueError("只有 interval job 可以设置到期时间")
        encoded = payload_json(config if config is not None else {})
        with self.store.atomic() as db:
            if not db.execute("SELECT id FROM workspaces WHERE id=?", (workspace_id,)).fetchone():
                raise ValueError("工作空间尚未登记")
            if db.execute("SELECT id FROM automation_jobs WHERE id=?", (job_id,)).fetchone():
                raise ValueError("job id 已存在；不能因重启重复创建或覆盖配置")
            db.execute("INSERT INTO automation_jobs(id,workspace_id,callback,trigger_kind,config_json,"
                       "risk,interval_seconds,next_due_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (job_id, workspace_id, callback, trigger, encoded, risk,
                        interval_seconds, next_due_at, now, now))
            self.store.emit(db, "automation.job_created", workspace_id=workspace_id,
                            payload={"job_id": job_id, "enabled": False})
        return self.job(job_id)

    def _callback_filter(self, callback):
        if callback is None:
            return None
        text(callback, "callback filter")
        if callback not in self.callbacks:
            raise ValueError("callback 未注册；不会执行未加载的 callback")
        return callback

    def job(self, job_id):
        row = self.store.connection.execute("SELECT * FROM automation_jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise ValueError("自动化 job 不存在")
        result = dict(row)
        result["config"] = json.loads(result.pop("config_json"))
        result["enabled"] = bool(result["enabled"])
        return result

    def jobs(self, workspace_id):
        if not self.store.connection.execute("SELECT id FROM workspaces WHERE id=?", (workspace_id,)).fetchone():
            raise ValueError("工作空间尚未登记")
        rows = self.store.connection.execute("SELECT id FROM automation_jobs WHERE workspace_id=? "
                                             "ORDER BY created_at,id", (workspace_id,)).fetchall()
        return [self.job(row[0]) for row in rows]

    def set_enabled(self, job_id, enabled: bool):
        if type(enabled) is not bool:
            raise ValueError("enabled 必须是明确 bool")
        job = self.job(job_id)
        with self.store.atomic() as db:
            db.execute("UPDATE automation_jobs SET enabled=?,updated_at=? WHERE id=?",
                       (int(enabled), finite(self.clock(), "clock"), job_id))
            self.store.emit(db, "automation.job_enabled" if enabled else "automation.job_disabled",
                            workspace_id=job["workspace_id"], payload={"job_id": job_id})
        return self.job(job_id)

    def trigger(self, trigger_id):
        row = self.store.connection.execute("SELECT * FROM automation_triggers WHERE id=?", (trigger_id,)).fetchone()
        if not row:
            raise ValueError("触发记录不存在")
        result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json"))
        raw_error = result.pop("error_json")
        result["error"] = json.loads(raw_error) if raw_error else None
        return result

    def triggers(self, job_id, *, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit 必须为 1–1000")
        self.job(job_id)
        ids = self.store.connection.execute("SELECT id FROM automation_triggers WHERE job_id=? "
                                            "ORDER BY created_at,id LIMIT ?", (job_id, limit)).fetchall()
        return [self.trigger(row[0]) for row in ids]

    def _enqueue(self, db, job, source, key, payload, now):
        encoded = payload_json(payload)
        existing = db.execute("SELECT * FROM automation_triggers WHERE job_id=? AND event_key=?",
                              (job["id"], key)).fetchone()
        if existing:
            if existing["payload_json"] != encoded or existing["source"] != source:
                raise ValueError("同一触发标识携带了不同数据，拒绝覆盖或再次执行")
            return existing["id"]
        if not job["enabled"]:
            raise ValueError("自动化默认禁用；请明确启用该 job 后触发")
        trigger_id = new_id("trigger")
        db.execute("INSERT INTO automation_triggers(id,job_id,source,event_key,payload_json,created_at,updated_at) "
                   "VALUES(?,?,?,?,?,?,?)", (trigger_id, job["id"], source, key, encoded, now, now))
        self.store.emit(db, "automation.trigger_queued", workspace_id=job["workspace_id"],
                        payload={"job_id": job["id"], "trigger_id": trigger_id, "source": source})
        return trigger_id

    def _external_trigger(self, job_id, kind, event_id, payload):
        text(event_id, "event id")
        with self.store.transaction() as db:
            job = db.execute("SELECT * FROM automation_jobs WHERE id=?", (job_id,)).fetchone()
            if not job or job["trigger_kind"] != kind:
                raise ValueError("job 不存在或触发类型不匹配")
            key = f"{kind}:{event_id}"
            trigger_id = self._enqueue(db, job, kind, key, payload, finite(self.clock(), "clock"))
        return self.trigger(trigger_id)

    def manual(self, job_id, *, request_id, payload=None):
        return self._external_trigger(job_id, "manual", request_id, payload if payload is not None else {})

    def git_changed(self, job_id, *, change_id, paths=()):
        # change_id 来自 Git watcher／已有 Git Integration，不另建全仓扫描器或执行任意 Git 命令。
        paths = list(paths)
        if any(not isinstance(path, str) for path in paths):
            raise ValueError("Git paths 必须是数据字符串列表")
        return self._external_trigger(job_id, "git", change_id, {"change_id": change_id, "paths": paths})

    def webhook(self, job_id, *, delivery_id, timestamp, body: bytes, signature, max_skew=300):
        if (not isinstance(delivery_id, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", delivery_id)
                or not isinstance(timestamp, str) or not re.fullmatch(r"[0-9]{1,20}", timestamp)):
            raise ValueError("无效 Webhook delivery/timestamp")
        if not isinstance(body, bytes) or len(body) > MAX_PAYLOAD_BYTES:
            raise ValueError("Webhook body 必须是原始 bytes，且不超过 1 MiB")
        max_skew = finite(max_skew, "max_skew")
        if max_skew <= 0 or abs(finite(self.clock(), "clock") - int(timestamp)) > max_skew:
            raise ValueError("Webhook 未通过验证")
        if self.secret_provider is None:
            raise ValueError("Webhook signing secret 未配置；不会自动读取或保存凭据")
        secret = self.secret_provider(job_id)
        if not isinstance(secret, bytes) or len(secret) < 32:
            raise ValueError("Webhook secret_provider 必须返回至少 32 bytes 的密钥")
        signed = delivery_id.encode("ascii") + b"." + timestamp.encode("ascii") + b"." + body
        expected = "sha256=" + hmac.new(secret, signed, hashlib.sha256).hexdigest()
        if (not isinstance(signature, str) or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature)
                or not hmac.compare_digest(expected, signature)):
            raise ValueError("Webhook 未通过验证")
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError, RecursionError) as exc:
            raise ValueError("已签名 Webhook body 不是有效 JSON object") from exc
        return self._external_trigger(job_id, "webhook", delivery_id, payload)

    def queue_due(self, *, limit=100, callback: str | None = None):
        self._limit(limit)
        callback = self._callback_filter(callback)
        now = finite(self.clock(), "clock")
        ids = []
        with self.store.transaction() as db:
            query = ("SELECT * FROM automation_jobs WHERE enabled=1 AND trigger_kind='interval' "
                     "AND next_due_at<=?" + (" AND callback=?" if callback is not None else "") +
                     " ORDER BY next_due_at,id LIMIT ?")
            params = (now, callback, limit) if callback is not None else (now, limit)
            jobs = db.execute(query, params).fetchall()
            for job in jobs:
                interval = job["interval_seconds"]
                first = job["next_due_at"]
                missed = max(0, math.floor((now - first) / interval))
                scheduled = first + missed * interval
                next_due = scheduled + interval
                if not math.isfinite(next_due) or next_due <= now:
                    raise ValueError("调度时间精度不足或溢出，未推进计划")
                ids.append(self._enqueue(db, job, "interval", "interval:" + scheduled.hex(),
                                         {"scheduled_for": scheduled, "coalesced_missed": missed}, now))
                db.execute("UPDATE automation_jobs SET next_due_at=?,updated_at=? WHERE id=?",
                           (next_due, now, job["id"]))
        return [self.trigger(trigger_id) for trigger_id in ids]

    @staticmethod
    def _limit(limit):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("每次 tick 的 limit 必须为 1–100")

    def _claim(self, callback: str | None = None):
        callback = self._callback_filter(callback)
        with self.store.transaction() as db:
            query = ("SELECT e.*,j.workspace_id,j.callback,j.config_json,j.risk "
                     "FROM automation_triggers e JOIN automation_jobs j ON j.id=e.job_id "
                     "WHERE e.state='queued' AND j.enabled=1" +
                     (" AND j.callback=?" if callback is not None else "") +
                     " ORDER BY e.created_at,e.id LIMIT 1")
            row = db.execute(query, (callback,) if callback is not None else ()).fetchone()
            if not row:
                return None
            db.execute("UPDATE automation_triggers SET state='dispatching',owner_id=?,updated_at=? WHERE id=?",
                       (self.owner_id, finite(self.clock(), "clock"), row["id"]))
            self.store.emit(db, "automation.dispatch_started", workspace_id=row["workspace_id"],
                            payload={"job_id": row["job_id"], "trigger_id": row["id"]})
        return dict(row)

    def _validate_dispatch(self, result, workspace_id):
        if not isinstance(result, DispatchResult):
            raise ValueError("callback 必须返回明确 DispatchResult；None 或进程退出不等于已分发")
        row = self.store.connection.execute(
            "SELECT t.workspace_id FROM tasks t JOIN runs r ON r.task_id=t.id WHERE t.id=? AND r.id=?",
            (result.task_id, result.run_id),
        ).fetchone()
        if not row or row[0] != workspace_id:
            raise ValueError("callback 返回的 Task/Run 不存在、关联不符或属于其他工作空间")

    def run_pending(self, *, limit=100, callback: str | None = None):
        self._limit(limit)
        callback = self._callback_filter(callback)
        completed = []
        for _ in range(limit):
            claimed = self._claim(callback)
            if claimed is None:
                break
            event = AutomationEvent(
                claimed["id"], claimed["job_id"], claimed["workspace_id"], claimed["source"],
                claimed["event_key"], json.loads(claimed["payload_json"]),
                json.loads(claimed["config_json"]), claimed["risk"],
            )
            state, error, result = "failed", None, None
            try:
                if event.risk == "high" and (
                    self.authorize_high_risk is None or self.authorize_high_risk(event) is not True
                ):
                    state = "blocked"
                    error = {"type": "business_authorization_required", "message": "本服务不授予高风险业务执行权"}
                else:
                    registered_callback = self.callbacks.get(claimed["callback"])
                    if registered_callback is None:
                        raise ValueError("callback 未加载；重启后须由原插件重新注册")
                    result = registered_callback(self.platform_api, event)
                    self._validate_dispatch(result, event.workspace_id)
                    state = "dispatched"
            except Exception as exc:
                state = "failed"
                error = {"type": type(exc).__name__, "message": str(exc)[:4000]}
                result = None
            # BaseException（进程终止／中断）刻意不吞：在途事实保留，重启不自动重放。
            with self.store.transaction() as db:
                updated = db.execute("UPDATE automation_triggers SET state=?,task_id=?,run_id=?,error_json=?,updated_at=? "
                           "WHERE id=? AND owner_id=? AND state='dispatching'",
                           (state, result.task_id if result else None, result.run_id if result else None,
                            json.dumps(error, ensure_ascii=False) if error else None,
                            finite(self.clock(), "clock"), event.id, self.owner_id))
                kind = "automation." + state if updated.rowcount else "automation.dispatch_outcome_unattached"
                self.store.emit(db, kind, workspace_id=event.workspace_id,
                                task_id=result.task_id if result else None,
                                run_id=result.run_id if result else None,
                                payload={"job_id": event.job_id, "trigger_id": event.id,
                                         "observed_callback_outcome": state})
            completed.append(self.trigger(event.id))
        return completed

    def tick(self, *, limit=100, callback: str | None = None, idempotency_key=None):
        """显式重试同一批次时不能消费下一批；后台轮询仍按 Trigger 去重。"""
        from .commands import CommandBus, request

        callback = self._callback_filter(callback)

        def dispatch(_):
            self.queue_due(limit=limit, callback=callback)
            return self.run_pending(limit=limit, callback=callback)

        if idempotency_key is None:
            return dispatch(None)
        # Keep the historical default command payload unchanged. Filtered keys
        # carry their filter so a key cannot be reused across callback scopes.
        payload = {"limit": limit} if callback is None else {"limit": limit, "callback": callback}
        return CommandBus(self.store).dispatch(request('automation.tick', idempotency_key, **payload), dispatch)

    def mark_interrupted(self, trigger_id, *, reason):
        text(reason, "中断原因")
        with self.store.transaction() as db:
            row = db.execute("SELECT e.*,j.workspace_id FROM automation_triggers e "
                             "JOIN automation_jobs j ON j.id=e.job_id WHERE e.id=?", (trigger_id,)).fetchone()
            if not row or row["state"] != "dispatching":
                raise ValueError("只能标注已确认原所有者停止的在途触发，不重放")
            db.execute("UPDATE automation_triggers SET state='unknown',error_json=?,updated_at=? WHERE id=?",
                       (json.dumps({"type":"interrupted", "message":reason}, ensure_ascii=False),
                        finite(self.clock(), "clock"), trigger_id))
            self.store.emit(db, "automation.interrupted", workspace_id=row["workspace_id"],
                            payload={"trigger_id": trigger_id, "replay": False})
        return self.trigger(trigger_id)
