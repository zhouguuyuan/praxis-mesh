"""AgentOS 全局身份与时间。

编号使用**独立命名空间** `AGOS-<类>-<序号>`：START 的 `B/L/C/X/T` 编号表达业务架构身份，
AgentOS 的 `AGOS-*` 表达治理对象身份，两者通过引用关联，⛔ 不互相顶替、⛔ 不合并成一套。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from AgentOS.core.errors import AgentOSError

PREFIX = "AGOS"

#: 类 → 中文名。⛔ 新增类必须在这里登记，否则 `make_id` 拒绝。
NAMESPACES = {
    "MIS": "Mission（使命/目标）",
    "TSK": "Task（可执行任务）",
    "EDG": "Edge（模块之间的连接）",
    "DEC": "Decision（技术决策）",
    "EVD": "Evidence（证据）",
    "INC": "Incident（事故）",
    "AGT": "Agent（执行者）",
    "PRP": "Proposal（变更提案：假设 → 替代方案 → 影响面）",
    "EXP": "Experiment（隔离实验：探索性读数，⛔ 不是验收证据）",
    "SKL": "Skill（项目能力：PSEP 准入与失效登记）",
    "APP": "Approval（人类授权凭证）",
    "ESC": "Escalation（升级上抛记录）",
    "HYP": "Hypothesis（检验假设）",
    "ALT": "Alternative（方案比选）",
    "HND": "Handoff（跨会话交接凭单）",
    "LES": "Lesson（工程经验沉淀）",
    "IMP": "Improvement（系统改进跟踪）",
    "EVL": "ProtocolEvolution（协议演进追踪）",
    "TEM": "Team（协作编组与协同团队）",
    "MSG": "Message（协作消息与事件通知）",
    "LCK": "Lock（资源协调与所有权锁）",
    "SCH": "Schedule（可执行任务调度）",
    "WSP": "Workspace（隔离工作区与 worktree）",
    "SES": "Session（Agent 会话与任务执行实例）",
}

#: 兼容早期记录 `MIS-0001`（无前缀）与测试用短号 `MIS-9`；新记录一律带 `AGOS-`。
_LEGACY = {kind: re.compile(rf"^{kind}-\d{{1,4}}$") for kind in NAMESPACES}


def now() -> str:
    """UTC 秒级时刻（ISO-8601，带 `Z`）。日志/台账只用这一种时间口径。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_id(kind: str, serial: int) -> str:
    if kind not in NAMESPACES:
        raise AgentOSError(f"未登记的编号类 {kind!r}（已登记：{sorted(NAMESPACES)}）")
    if serial <= 0:
        raise AgentOSError(f"序号必须是正整数，收到 {serial!r}")
    return f"{PREFIX}-{kind}-{serial:04d}"


def check_id(kind: str, ident: str) -> str:
    """校验并原样返回。新式 `AGOS-MIS-0001` 与旧式 `MIS-0001` 都接受。"""
    if not isinstance(ident, str) or not ident.strip():
        raise AgentOSError(f"{kind} id 必须是非空字符串")
    ident = ident.strip()
    if kind not in NAMESPACES:
        raise AgentOSError(f"未登记的编号类 {kind!r}")
    if ident.startswith(f"{PREFIX}-{kind}-"):
        tail = ident[len(f"{PREFIX}-{kind}-"):]
        if not (tail.isdigit() and len(tail) == 4):
            raise AgentOSError(f"{kind} id 形如 {PREFIX}-{kind}-0001，收到 {ident!r}")
        return ident
    if _LEGACY[kind].match(ident):
        return ident
    raise AgentOSError(f"{kind} id 形如 {PREFIX}-{kind}-0001 或 {kind}-0001，收到 {ident!r}")


def require_text(value, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AgentOSError(f"{what} 必须是非空字符串")
    return value.strip()


#: Claude Code 适配层写入的 agent 标识前缀（`claude-code:<session-id>`）。
AGENT_PREFIX = "claude-code:"
#: 前缀比较的最短会话段；更短的前缀会歧义，一律不认。
MIN_SESSION_PREFIX = 8


def agent_matches(recorded: str, current: str) -> bool:
    """两个 agent 标识是否**可以**指同一个执行者（前缀相容，不是唯一判定）。

    ⚠️ 口径实测（2026-10-27）：Mission 里记的可能是 8 位短号 `claude-code:679ba2f1`，
    而当前会话给的是完整 uuid ⇒ 直接相等比较会把「本人的 Mission」判成别人的，
    收尾钩子于是静默放行（绿而无效）。故按会话段**前缀相容**比较。

    ⛔ 这不是「就是同一人」的结论：短号可能同时相容于多个活会话。要先拿到活会话集合
    再用 `agent_matches` 收敛成唯一解的是 `observability/ownership.py::owner_liveness`。
    ⛔ 不分大小写、不做模糊匹配；只有一个前缀相同（不构成包含）时返回 `False`。
    """
    left, right = (recorded or "").strip(), (current or "").strip()
    if not left or not right:
        return False
    if left == right:
        return True
    if not (left.startswith(AGENT_PREFIX) and right.startswith(AGENT_PREFIX)):
        return False
    a, b = left[len(AGENT_PREFIX):], right[len(AGENT_PREFIX):]
    short, long = sorted((a, b), key=len)
    return len(short) >= MIN_SESSION_PREFIX and long.startswith(short)
