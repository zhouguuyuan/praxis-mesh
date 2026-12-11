"""遥测：**AgentOS 自己做了什么**——append-only JSONL，⛔ 不是验收证据。

⭐ 用户设计 §3.9：可观测性回答「哪个 Mission 阻塞、哪些交接失败、哪些规则增加延迟」。
前提是先有原始事件。本模块只负责写与读，⛔ 不做聚合判断（那是 `reporting/` 与 `alerts/`）。

⛔ 硬边界：遥测里出现 `pytest` 命令 ≠ 测试通过；出现 `exit_code=0` ≠ 交付完成。
判决只在 `verification/`。因此每条记录都带 `evidence_class="TELEMETRY"`。
"""
from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timezone

from AgentOS.core import persistence
from AgentOS.core.identity import now

SCHEMA = "agentos.telemetry/1"
MAX_TAIL = 500


def _path(root: str) -> str:
    directory = os.path.join(persistence.store_root(root), "observability")
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, "telemetry.jsonl")


def record(*, event: str, root: str = "", agent: str = "", command: str = "",
           exit_code: int | None = None, duration_seconds: float | None = None,
           span_id: str = "", trace_id: str = "", attributes: dict | None = None) -> dict:
    """追加一条事件；返回落盘的那一行（调用方一般只关心是否成功）。"""
    row = {"schema": SCHEMA, "event": str(event), "at": now(),
           "agent": str(agent or ""), "command": str(command or ""),
           "exit_code": exit_code,
           "duration_seconds": None if duration_seconds is None else round(duration_seconds, 3),
           "span_id": str(span_id or ""), "trace_id": str(trace_id or ""),
           "attributes": dict(attributes or {}),
           "evidence_class": "TELEMETRY"}
    path = _path(root)
    with open(path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return row


def tail(root: str = "", *, limit: int = 50) -> list[dict]:
    """读最后 N 条；坏行具名拒（⛔ 不跳过——跳过会让统计静默变少）。"""
    if limit <= 0 or limit > MAX_TAIL:
        raise ValueError(f"limit 必须在 1..{MAX_TAIL} 之间")
    path = _path(root)
    if not os.path.isfile(path):
        return []
    with open(path, encoding="utf-8") as handle:
        lines = handle.readlines()
    rows = []
    for index, line in enumerate(lines[-limit:], 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"遥测第 {index} 行不是合法 JSON：{exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"遥测第 {index} 行不是对象")
        rows.append(row)
    return rows


def summary(root: str = "", *, limit: int = MAX_TAIL) -> dict:
    """计数视图；分母写清（只统计被读到的行），⛔ 不把尾部样本说成全量。"""
    rows = tail(root, limit=limit)
    by_event: dict[str, int] = {}
    failures = 0
    unknown_exits = 0
    durations: dict[str, list[float]] = {}
    for row in rows:
        by_event[row.get("event", "")] = by_event.get(row.get("event", ""), 0) + 1
        if row.get("exit_code") is None:
            # 崩溃/未落码 ≠ 成功；单列计数，⛔ 不让它混进「零失败」。
            unknown_exits += 1
        elif row.get("exit_code") != 0:
            failures += 1
        if isinstance(row.get("duration_seconds"), (int, float)):
            durations.setdefault(row.get("event", ""), []).append(row["duration_seconds"])
    p50 = {event: sorted(values)[len(values) // 2]
           for event, values in durations.items() if values}
    return {"sampled_rows": len(rows), "by_event": dict(sorted(by_event.items())),
            "non_zero_exits": failures, "unknown_exit_count": unknown_exits,
            "median_duration_seconds": p50,
            "sampling_note": f"仅统计最近 {len(rows)} 条；不是全量",
            "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
