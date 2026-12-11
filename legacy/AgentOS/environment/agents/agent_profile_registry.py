"""Agent 角色登记：canonical 角色是权威声明，`.claude/agents/` 只是部署产物。

⭐ 用户设计 §7：⛔ 不在 `.claude/agents/` 与 `AgentOS/coop/agents/` 维护两套互相矛盾的定义。
本模块的判据：
- 每个 canonical 角色都必须说明**职责**与**不得做什么**（后者防止职责膨胀）；
- 部署侧缺角色 ⇒ `NOT_DEPLOYED`；部署侧多出未登记角色 ⇒ `UNMANAGED`（⛔ 不静默保留）。
"""
from __future__ import annotations

import os

from AgentOS.environment import config, frontmatter

SCHEMA = "agentos.agent-registry/1"


def roles() -> list[dict]:
    return list(config.capabilities().get("agents") or ())


def deployed(project_root: str) -> list[dict]:
    directory = os.path.join(os.path.abspath(project_root), ".claude", "agents")
    if not os.path.isdir(directory):
        return []
    rows = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(directory, name)
        fields, body, problem = frontmatter.parse_file(path)
        rows.append({"file": f".claude/agents/{name}",
                     "name": fields.get("name") or name[:-3],
                     "description": fields.get("description") or "",
                     "problem": problem, "body_chars": len(body)})
    return rows


def report(project_root: str) -> dict:
    canonical = roles()
    found = deployed(project_root)
    by_name = {row["name"]: row for row in found}
    rows, findings = [], []
    for role in canonical:
        name = str(role.get("name"))
        problems = [f"缺 {field}" for field in ("role_id", "name", "description",
                                                "responsibilities", "must_not")
                    if not role.get(field)]
        deployed_row = by_name.get(name)
        state = "DEPLOYED" if deployed_row else "NOT_DEPLOYED"
        if not deployed_row:
            findings.append({"kind": "agent-not-deployed", "role": name,
                             "detail": "canonical 已声明但 .claude/agents/ 中没有对应文件"})
        elif deployed_row["problem"]:
            findings.append({"kind": "agent-frontmatter-invalid", "role": name,
                             "detail": deployed_row["problem"]})
        rows.append({"role_id": role.get("role_id"), "name": name,
                     "description": role.get("description"), "state": state,
                     "problems": problems,
                     "deployed_file": deployed_row["file"] if deployed_row else ""})
    for name, row in by_name.items():
        if name not in {str(role.get("name")) for role in canonical}:
            findings.append({"kind": "agent-unmanaged", "role": name,
                             "detail": "部署侧存在未登记角色 ⇒ 需补登记或移除"})
    return {"schema": SCHEMA, "roles": rows, "deployed": found, "findings": findings,
            "counts": {"canonical": len(canonical), "deployed": len(found),
                       "not_deployed": sum(1 for row in rows if row["state"] == "NOT_DEPLOYED")},
            "boundary": "角色是责任分工，不是权限；⛔ 认领角色不获得额外权限。"}
