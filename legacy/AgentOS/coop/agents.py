"""Agent 角色、能力与身份管理模块。

实现参考内容 §7.1 与 §3.5 agents：
规范五种核心 Agent 职责：
- MISSION_OWNER：持续负责全局系统级目标闭环
- DOMAIN_ENGINEER：负责具体领域技术实现与针对性单测
- INTEGRATION_OWNER：负责跨模块 Edge 连接、契约核验与运行时消费
- CHALLENGER：提出有证据的反例、替代方案与异议
- INDEPENDENT_VERIFIER：独立核验端到端验收证据，实现者不独占验收权
"""
from __future__ import annotations

import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.missions.decomposition.tasks import AGENT_ROLES, canonical_role

SCHEMA = "agentos.agent_profile/1"
#: 与 Mission Task 的 `owner.role` 共用同一闭集，避免「Agent 可注册、任务却排不上」。
ROLES = AGENT_ROLES
_ID = re.compile(r"^AGOS-AGT-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "coop", "agents")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, agent_id: str) -> str:
    if not isinstance(agent_id, str) or not _ID.fullmatch(agent_id):
        raise AgentOSError(f"Agent id 形如 AGOS-AGT-0001，收到 {agent_id!r}")
    return os.path.join(_directory(root), f"{agent_id}.json")


def register_agent(*, name: str, role: str, capabilities: list[str] | None = None,
                   client_type: str = "claude_code", root: str = "") -> dict:
    """登记一个 Agent 角色及其专业能力。"""
    name = identity.require_text(name, "agent_name")
    role = canonical_role(role)

    caps = [str(c).strip() for c in capabilities or [] if str(c).strip()]
    directory = _directory(root)

    # 查找是否已有同名 agent
    existing = list_agents(root=root)
    for a in existing:
        if a.get("name") == name:
            a["role"] = role
            a["capabilities"] = caps
            a["client_type"] = client_type
            a["updated_at"] = identity.now()
            persistence.atomic_write_json(_path(root, a["agent_id"]), a)
            return a

    serials = [int(name_f[-9:-5]) for name_f in os.listdir(directory)
               if re.fullmatch(r"AGOS-AGT-[0-9]{4}\.json", name_f)]
    serial = max([persistence.id_highwater(directory), *serials]) + 1
    if serial > 9999:
        raise AgentOSError("AGOS-AGT 编号已用尽")
    persistence.set_id_highwater(directory, serial)
    agt_id = identity.make_id("AGT", serial)

    row = {
        "schema": SCHEMA,
        "agent_id": agt_id,
        "name": name,
        "role": role,
        "capabilities": caps,
        "client_type": client_type,
        "status": "IDLE",
        "registered_at": identity.now(),
        "updated_at": identity.now()
    }
    persistence.atomic_write_json(_path(root, agt_id), row)
    return row


def get_agent(agent_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, agent_id))


def list_agents(*, role: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-AGT-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if not role or rec.get("role") == role:
                records.append(rec)
    return records
