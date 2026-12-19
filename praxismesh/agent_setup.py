"""工作台用户级部署：同一把客户端锁、一次预检与补偿，复用原生安装计划。"""

from __future__ import annotations

import os
import sys
from importlib.util import find_spec
from pathlib import Path

import tomlkit

from .client_install import (
    _client_command,
    _commit,
    _encode,
    _lock,
    _object,
    _paths,
    _plan,
    _read,
)

CLIENTS = ("claude-code", "codex", "opencode", "dsh")


def _locations(client):
    root = Path.home()
    owner = "claude-code" if client == "claude-code" else "codex"
    base = _paths(owner, root, "user")[0]
    return owner, base, base / ".praxismesh-agent.json"


def inventory(installed):
    result = []
    for client in CLIENTS:
        _, _, marker = _locations(client)
        try:
            saved = _read(marker)
            managed = saved is not None and _object(saved).get("client") == client
        except (OSError, ValueError, TypeError):
            managed = False
        if client in installed or managed:
            result.append({"client": client, "installed": client in installed, "managed": managed})
    return result


def _mcp_path(client):
    root = Path.home()
    return (
        root / ".claude.json"
        if client == "claude-code"
        else Path(os.getenv("CODEX_HOME") or root / ".codex").expanduser().absolute() / "config.toml"
    )


def _mcp(client, binding, remove, first):
    claude = client == "claude-code"
    path = _mcp_path(client)
    if str(path) != binding["path"]:
        raise ValueError("MCP 配置目录已改变，请恢复原目录后撤销")
    old = _read(path)
    if claude:
        doc = _object(old if old is not None else b"{}")
    else:
        try:
            doc = tomlkit.parse((old or b"").decode())
        except (ValueError, tomlkit.exceptions.TOMLKitError):
            raise ValueError("Codex config.toml 无法解析，请先修复") from None
    key = "mcpServers" if claude else "mcp_servers"
    if first:
        binding["created_section"] = key not in doc
    if key not in doc:
        doc[key] = {}
    servers = doc[key]
    if not isinstance(servers, dict):
        raise TypeError("MCP 服务声明不是配置表，保留原文件")
    expected = binding["server"]
    if first:
        if "praxismesh" in servers:
            raise ValueError("已有同名 MCP 服务，不接管用户配置")
        binding["created_file"] = old is None
        servers["praxismesh"] = expected
    elif servers.get("praxismesh") != expected:
        raise ValueError("MCP 入口缺失或已修改；请核对原配置后再操作")
    elif not remove:
        return []
    else:
        del servers["praxismesh"]
        if not servers and binding["created_section"]:
            del doc[key]
    new = _encode(doc) if claude else tomlkit.dumps(doc).encode()
    if remove and binding["created_file"] and not doc and (claude or not new.strip()):
        new = None
    return [(path, old, new)]


def _prepare(client, home, workspace, remove):
    owner, _, marker = _locations(client)
    raw = _read(marker)
    first = raw is None
    if remove and first:
        raise ValueError("没有可撤销的工作台部署")
    if owner == "claude-code" and os.environ.get("CLAUDE_CONFIG_DIR"):
        raise ValueError("检测到自定义 CLAUDE_CONFIG_DIR；请使用标准用户目录后部署，避免写错位置")
    python = str(Path(sys.executable).absolute())
    record = (
        {"client": client, "data_home": str(home), "workspace_id": workspace, "existing": []}
        if first
        else _object(raw)
    )
    if not first and (
        not isinstance(record.get("existing"), list)
        or "workspace_id" not in record
        or (
            client in ("claude-code", "codex")
            and (
                not {"path", "created_section", "created_file"} <= record.keys()
                or not isinstance(record.get("server"), dict)
                or "command" not in record["server"]
            )
        )
    ):
        raise ValueError("部署记录不完整；请核对记录后重试")
    if record.get("client") != client or record.get("data_home") != str(home):
        raise ValueError("此目录已由其他实例或共享 .agents 的客户端部署，请先从原入口撤销")
    if not remove and record.get("workspace_id") != workspace:
        raise ValueError("已绑定其他工作空间，请先撤销原部署")
    changes = []
    for bundle in ("platform", "skills"):
        receipt = _paths(owner, Path.home(), "user", bundle)[3]
        prior = _read(receipt)
        if first and prior is not None:
            record["existing"].append(bundle)
            if bundle == "platform":
                record["had_hook"] = bool(_object(prior).get("hook"))
        if not first and prior is None:
            raise ValueError("部署收据缺失，请先核对技能目录")
        report, edits = _plan(
            "uninstall" if remove else "install", owner, Path.home(), "user", home, python, bundle
        )
        if report["data_home"] != str(home):
            raise ValueError("技能已绑定其他实例，不会接管")
        if remove and bundle in record["existing"]:
            # bootstrap 已安装的技能不属于这次部署。只撤回本次新增的 Hook。
            if owner == "claude-code" and bundle == "platform" and not record.get("had_hook"):
                changes.extend(edit for edit in edits if edit[0].name == "settings.json")
                changes.append((receipt, prior, _encode(_object(prior) | {"hook": None})))
        else:
            changes.extend(edits)
    if client in ("claude-code", "codex"):
        if not remove and (not workspace or find_spec("mcp") is None):
            raise ValueError("请选择已登记的工作空间，并为此实例安装 praxismesh[mcp]")
        if first:
            record["path"] = str(_mcp_path(client))
            record["server"] = {
                "command": python,
                "args": [*_client_command(python, home)[1:], "mcp", "--workspace-id", workspace],
            }
        elif not remove and record["server"]["command"] != python:
            raise ValueError("实例解释器已改变，请先撤销旧接入")
        changes.extend(_mcp(client, record, remove, first))
    if first:
        record["created_settings"] = any(p.name == "settings.json" and old is None for p, old, _ in changes)
    elif remove and record.get("created_settings"):
        changes = [
            (p, old, None if p.name == "settings.json" and new == _encode({}) else new)
            for p, old, new in changes
        ]
    if remove or first:
        changes.append((marker, raw, None if remove else _encode(record)))
    return record, changes


def deploy(client, home, workspace, *, remove, apply):
    def plan():
        return _prepare(client, home.resolve(), workspace, remove)

    record, changes = plan()
    backups = []
    if apply and changes:
        with _lock(_locations(client)[1]):
            record, changes = plan()
            backups = _commit(changes)
    return {
        "client": client,
        "workspace_id": record["workspace_id"],
        "settings_backups": backups,
        "status": "unchanged"
        if not changes
        else "planned"
        if not apply
        else "removed"
        if remove
        else "installed",
        "changes": [
            {"path": str(p), "operation": "delete" if new is None else "create" if old is None else "update"}
            for p, old, new in changes
        ],
        "activation": "next_session",
        "client_loaded": "unverified",
    }
