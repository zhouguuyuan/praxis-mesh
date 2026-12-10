"""调用链：给一次 CLI/工具操作一个 span，父子关系可重建。

⭐ 与 `telemetry/` 的分工：遥测回答「发生了什么」，span 回答「这一件事里各步花了多久」。
实现保持最小：进程级 span 用环境变量 `AGENTOS_TRACE_ID` 继承（子进程自动归到同一条链），
⛔ 不引入 OpenTelemetry（本仓没有第二个消费者，先不付那个维护成本）。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time

from AgentOS.core import persistence
from AgentOS.core.identity import now

SCHEMA = "agentos.span/1"
TRACE_ENV = "AGENTOS_TRACE_ID"


def _path(root: str) -> str:
    directory = os.path.join(persistence.store_root(root), "observability")
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, "spans.jsonl")


def _append(root: str, row: dict) -> None:
    with open(_path(root), "a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def new_id(prefix: str, seed: str) -> str:
    return f"{prefix}-{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]}"


class Span:
    """`with tracing.span("agentos.command", command=...) as span: ...`"""

    def __init__(self, name: str, *, root: str = "", attributes: dict | None = None):
        self.name = name
        self.root = root
        self.attributes = dict(attributes or {})
        self.trace_id = os.environ.get(TRACE_ENV, "")
        self.parent_id = os.environ.get("AGENTOS_PARENT_SPAN", "")
        self.span_id = ""
        self._started = 0.0
        self.error = ""

    def __enter__(self) -> "Span":
        self._started = time.monotonic()
        seed = f"{self.name}:{now()}:{os.getpid()}:{id(self)}"
        self.span_id = new_id("SPN", seed)
        if not self.trace_id:
            self.trace_id = new_id("TRC", seed)
        _append(self.root, {"schema": SCHEMA, "event": "start", "span": self.span_id,
                            "parent": self.parent_id, "trace": self.trace_id,
                            "name": self.name, "at": now(), "attributes": self.attributes,
                            "evidence_class": "TELEMETRY"})
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc is not None:
            self.error = f"{exc_type.__name__}: {exc}"
        _append(self.root, {"schema": SCHEMA, "event": "end", "span": self.span_id,
                            "parent": self.parent_id, "trace": self.trace_id,
                            "name": self.name, "at": now(),
                            "duration_seconds": round(time.monotonic() - self._started, 3),
                            "error": self.error, "attributes": self.attributes,
                            "evidence_class": "TELEMETRY"})
        return False                     # ⛔ 不吞异常


def span(name: str, *, root: str = "", **attributes) -> Span:
    return Span(name, root=root, attributes=attributes)


def tail(root: str = "", *, limit: int = 50) -> list[dict]:
    if limit <= 0:
        raise ValueError("limit 必须是正整数")
    path = _path(root)
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as handle:
        lines = handle.readlines()
    return [json.loads(line) for line in lines[-limit:] if line.strip()]
