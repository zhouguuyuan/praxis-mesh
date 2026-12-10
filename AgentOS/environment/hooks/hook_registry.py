"""Hooks 登记：**确定性防线必须指向同一个验收器**。

⭐ 用户设计 §6：Hook 只能充当即时防线，且必须转调统一校验器（`agentos hook ...`）；
⛔ 不允许每个 Hook 自己写一套完成标准，否则关掉 Hook 或换个客户端就绕过了验收。

判据（告警而非拦截，本模块只读）：
- 脚本路径不存在 ⇒ `hook-command-missing`（HIGH：那条防线根本不会触发）；
- `Stop` / `TaskCompleted` 的 Hook 不引用 `AgentOS`/`agentos` ⇒ `hook-bypasses-validator`（HIGH）；
- 其它事件不引用 ⇒ advisory（可能只是日志/格式化）。
"""
from __future__ import annotations

import json
import os
import re
import shlex

SCHEMA = "agentos.hook-registry/1"
VALIDATED_EVENTS = ("Stop", "TaskCompleted", "SubagentStop")
_AGENTOS_HINTS = ("AgentOS", "agentos")
_SUBCOMMAND = re.compile(r"-m\s+AgentOS\s+hook\s+([a-z][a-z0-9-]*)")


def _subcommands(text: str) -> list[str]:
    """`-m AgentOS hook <sub>` 的子命令名（命令与包装脚本正文都用同一判据）。"""
    return sorted(set(_SUBCOMMAND.findall(text or "")))


def _settings(project_root: str) -> tuple[dict, str]:
    path = os.path.join(os.path.abspath(project_root), ".claude", "settings.json")
    if not os.path.isfile(path):
        return {}, f"settings.json 不存在：{path}"
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {}, f"settings.json 不可解析：{type(exc).__name__}"
    if not isinstance(data, dict):
        return {}, "settings.json 不是对象"
    return data, ""


def scan(project_root: str) -> dict:
    settings, problem = _settings(project_root)
    hooks = []
    findings = []
    if problem:
        findings.append({"kind": "hook-settings-unavailable", "detail": problem})
    hooks_by_event = settings.get("hooks")
    groups_by_event = hooks_by_event.items() if isinstance(hooks_by_event, dict) else ()
    for event, groups in groups_by_event:
        if not isinstance(groups, list):
            continue
        for group in groups:
            matcher = str((group or {}).get("matcher") or "")
            for hook in (group or {}).get("hooks") or ():
                command = str((hook or {}).get("command") or "")
                if not command:
                    continue
                row = {"event": event, "matcher": matcher, "command": command,
                       "delegates_to_agentos": any(hint in command for hint in _AGENTOS_HINTS),
                       "delegates_via_script": False,
                       "delegated_subcommands": _subcommands(command),
                       "script_path": "", "script_exists": None}
                for token in _script_tokens(command):
                    candidate = token if os.path.isabs(token) else os.path.join(
                        os.path.abspath(project_root), token)
                    row["script_path"] = token
                    row["script_exists"] = os.path.isfile(candidate)
                    if not row["script_exists"]:
                        findings.append({"kind": "hook-command-missing", "event": event,
                                         "severity": "HIGH", "target": token,
                                         "detail": f"Hook 命令引用的文件不存在：{token}"})
                    else:
                        # ⚠️ 实测（2026-10-27）：settings 里写的是包装脚本，
                        # 真正转调 AgentOS 的动作发生在脚本内部 ⇒ 必须读脚本，否则误报。
                        with open(candidate, encoding="utf-8", errors="replace") as handle:
                            head = handle.read(8192)
                        row["delegates_via_script"] = any(
                            hint in head for hint in _AGENTOS_HINTS)
                        row["delegated_subcommands"] = sorted(
                            set(row["delegated_subcommands"]) | set(_subcommands(head)))
                    break
                delegates = row["delegates_to_agentos"] or row["delegates_via_script"]
                if event in VALIDATED_EVENTS and not delegates:
                    findings.append({"kind": "hook-bypasses-validator", "event": event,
                                     "severity": "HIGH",
                                     "detail": "该事件的 Hook 没有转调 AgentOS 统一校验器 ⇒ "
                                               "会出现第二套完成标准"})
                hooks.append(row)
    return {"schema": SCHEMA, "hooks": hooks, "findings": findings,
            "counts": {"hooks": len(hooks),
                       "high": sum(1 for row in findings if row.get("severity") == "HIGH")},
            "boundary": "Hook 只是即时防线；最终判据仍由 agentos verify/finalize 负责。"}


def _script_tokens(command: str) -> list[str]:
    try:
        tokens = shlex.split(command)
    except ValueError:
        return []
    return [token for token in tokens
            if token.endswith((".sh", ".py", ".js", ".mjs", ".ts"))
            and "$" not in token and "`" not in token]


def audit(project_root: str) -> list[dict]:
    return scan(project_root)["findings"]
