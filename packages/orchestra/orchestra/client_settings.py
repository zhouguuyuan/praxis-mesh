"""部署接线的唯一字段定义；只合并路由，不修改权限或原生登录文件。"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .config import ConfigError
from .super_session import _ROUTE_RESET


def settings_path(state):
    saved = state.get("deployment", {}).get("client_settings_path")
    if saved:
        return Path(saved)
    directory = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return directory.expanduser().absolute() / "settings.json"


def client_mode(state):
    return state.get("deployment", {}).get("mode") or ("service-only" if os.environ.get("SSH_CONNECTION") else "local")


def available_pools(cfg):
    available = set(cfg.aliases)
    if cfg.settings.get("native_claude_bridge"):
        available.update(cfg.model_pools)
    return all(role in available for role in ("agentos-superior", "agentos-subordinate"))


def merged_settings(settings, state):
    if not isinstance(settings, dict) or not isinstance(settings.get("env", {}), dict):
        raise ConfigError("Claude Code settings.json 及 env 必须是对象；保留原文件")
    binding = dict(_ROUTE_RESET)
    binding.update(ANTHROPIC_BASE_URL=f"http://127.0.0.1:{state['port']}",
                   ANTHROPIC_API_KEY="", ANTHROPIC_AUTH_TOKEN="local-gateway",
                   ANTHROPIC_MODEL="agentos-superior", CLAUDE_CODE_SUBAGENT_MODEL="agentos-subordinate",
                   CLAUDE_CODE_SUBAGENT_MODEL_FORCE="1")
    for family in ("SONNET", "OPUS", "FABLE", "HAIKU"):
        role = "agentos-subordinate" if family == "HAIKU" else "agentos-superior"
        binding[f"ANTHROPIC_DEFAULT_{family}_MODEL"] = role
        binding[f"ANTHROPIC_DEFAULT_{family}_MODEL_NAME"] = role
    env = {**settings.get("env", {}), **binding}
    for key in ("NO_PROXY", "no_proxy"):
        bypass = env.get(key, os.environ.get(key, ""))
        if not isinstance(bypass, str):
            raise ConfigError(f"Claude Code env.{key} 必须是字符串；保留原文件")
        env[key] = ",".join(dict.fromkeys(
            ["127.0.0.1", "localhost", "::1"] + [item.strip() for item in bypass.split(",") if item.strip()]))
    return {**settings, "env": env, "apiKeyHelper": "", "customHeadersHelper": ""}


def inspect_claude_settings(cfg, state):
    """只读诊断仅返回键名，不返回认证值或用户配置正文。"""
    from .service import _regular

    mode = client_mode(state)
    path = settings_path(state)
    result = {"mode": mode, "path": str(path), "drift": [],
              "backup": state.get("deployment", {}).get("backup"), "reason": None}
    if mode == "service-only" or not available_pools(cfg):
        return result | {"status": "skipped", "reason": "service_only" if mode == "service-only" else "canonical_pools_unavailable"}
    try:
        _regular(path)
        if not path.exists():
            return result | {"status": "missing", "reason": "settings_missing"}
        settings = json.loads(path.read_text())
        expected = merged_settings(settings, state)
        drift = ["env." + key for key, value in expected["env"].items() if settings.get("env", {}).get(key) != value]
        drift.extend(key for key in ("apiKeyHelper", "customHeadersHelper") if settings.get(key) != expected[key])
        return result | {"status": "drifted" if drift else "bound", "drift": drift}
    except (OSError, ValueError):
        return result | {"status": "error", "reason": "settings_unreadable_or_invalid"}


def sync_claude_settings(home, state):
    from .agent_routes import change
    from .service_runner import load_configuration

    if client_mode(state) != "local":
        return {"status": "skipped", "reason": client_mode(state).replace("-", "_"), "changed": False}
    cfg, setup = load_configuration(state["config"], setup_mode=True)
    if setup or not available_pools(cfg):
        return {"status": "skipped", "reason": "canonical_pools_unavailable", "changed": False}
    return change(home, state, "claude-code", remove=False, apply=True, automatic=True)
