"""事件日志：**状态为什么变了**。

第一版把事件写在 Mission 记录自身的 `history` 里（与状态同一事务、同一次原子落盘 ⇒
⛔ 不会出现「状态变了但事件丢了」）。第二版才需要独立 JSONL / SQLite 事件表；
⛔ 现在不预建那层基础设施。
"""
from __future__ import annotations

from AgentOS.core.identity import now


def append(record: dict, event: str, by: str = "") -> dict:
    """向记录追加一条事件并返回该事件（调用方负责随后落盘）。"""
    row = {"at": now(), "event": str(event), "by": str(by or "")}
    record.setdefault("history", []).append(row)
    return row


def timeline(record: dict) -> list[dict]:
    return list(record.get("history") or ())
