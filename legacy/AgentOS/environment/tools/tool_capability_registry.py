"""工具能力登记：MCP 服务与外部 CLI 的**可用性现读**。

⭐ 用户设计 §3.5 `tools/`：Agent 能不能查外部系统，取决于工具真的在不在。
本模块只做观测：`shutil.which` 探测可执行文件、读 `.mcp.json` 列 MCP 服务。
⛔ 不安装、不登录、不改配置。

`declared=false` 的 MCP 服务（只在配置里、本会话未连接）必须如实标 `DECLARED_ONLY`。
"""
from __future__ import annotations

import json
import os
import shutil

from AgentOS.environment import config

SCHEMA = "agentos.tool-capability-registry/1"


def mcp_servers(project_root: str) -> list[dict]:
    path = os.path.join(os.path.abspath(project_root), ".mcp.json")
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return [{"name": "(unreadable)", "state": "INVALID_CONFIG"}]
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return []
    return [{"name": name,
             "state": "DECLARED_ONLY",
             "command": str((row or {}).get("command") or ""),
             "args_count": len((row or {}).get("args") or ())}
            for name, row in sorted(servers.items())]


def probe(binary: str) -> dict:
    found = shutil.which(binary)
    return {"name": binary, "state": "AVAILABLE" if found else "UNAVAILABLE",
            "path": found or ""}


def scan(project_root: str) -> dict:
    declared = config.capabilities().get("required_tools") or []
    tools = []
    for item in declared:
        row = probe(str(item.get("name") or ""))
        row.update({"required": bool(item.get("required")), "why": item.get("why", "")})
        tools.append(row)
    missing = [row["name"] for row in tools if row["required"] and row["state"] != "AVAILABLE"]
    return {"schema": SCHEMA, "project_root": os.path.abspath(project_root),
            "tools": tools, "mcp_servers": mcp_servers(project_root),
            "missing_required": missing,
            "status": "GAPS" if missing else "OK",
            "boundary": ("工具可用 ≠ 能力已验证；MCP 服务是否连上要由客户端会话取证"
                         "（本模块只看配置声明）。")}
