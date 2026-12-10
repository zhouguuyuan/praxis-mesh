"""AgentOS Coop (Multi-Agent Cooperation) package.

提供参考内容 §3.5 与 §7 所规范的 8 大协同领域模块：
- agents: Agent 角色、能力、身份与职责划分
- teams: 团队编组与生命周期
- communication: 消息、事件通知、结果传递
- coordination: 资源协调、协作协议、所有权独占锁
- scheduling: 任务调度与 Agent 负载分配
- workspace: 工作区、文件所有权与环境隔离
- handoff: 跨会话结构化交接与凭单 (HND)
- session_mgr / sessions: Agent 会话与执行实例管理
"""
from AgentOS.coop import (
    agents,
    communication,
    coordination,
    handoff,
    scheduling,
    session_mgr,
    teams,
    workspace,
)

sessions = session_mgr

__all__ = [
    "agents",
    "teams",
    "communication",
    "coordination",
    "scheduling",
    "workspace",
    "handoff",
    "session_mgr",
    "sessions",
]
