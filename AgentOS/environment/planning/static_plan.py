"""由环境画像派生不改文件的最小验证计划。"""
from __future__ import annotations

import json
import os
import shlex

from AgentOS.core.errors import AgentOSError
from AgentOS.environment.profile import SCHEMA


_REQUIRED_SKILL_KEYS = ("name", "description")


def import_target(line: str) -> str:
    """返回单行 @import 目标；调用方负责排除围栏代码和非指令文件。"""
    value = line.strip()
    if not value.startswith("@") or not value[1:]:
        return ""
    target = value[1:]
    if any(ch.isspace() for ch in target):
        return ""
    return target if ("/" in target or "." in target) else ""


def _skill_frontmatter_issue(path: str) -> str:
    """返回不可用原因；空串表示 frontmatter 至少具备 name 与 description。"""
    with open(path, encoding="utf-8") as source:
        lines = source.read().splitlines()
    if not lines or lines[0].strip() != "---":
        return "NO_FRONTMATTER"
    try:
        closing = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration:
        return "UNCLOSED_FRONTMATTER"
    fields = {}
    for line in lines[1:closing]:
        if not line or line[0].isspace() or line.lstrip().startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        fields[key.strip()] = value.strip()
    missing = [key for key in _REQUIRED_SKILL_KEYS if not fields.get(key)]
    return f"MISSING_{'_'.join(key.upper() for key in missing)}" if missing else ""


def _static_issues(project_root: str, artifacts: list[dict]) -> list[dict]:
    root = os.path.realpath(project_root)
    issues = []
    for artifact in artifacts:
        relative = artifact["path"]
        if os.path.isabs(relative) or ".." in relative.split("/"):
            raise AgentOSError(f"环境画像含不安全路径：{relative!r}")
        kind = artifact.get("kind")
        path = os.path.join(root, relative)
        if os.path.islink(path):
            issues.append({"action": "replace_symlinked_configuration", "status": "UNSAFE",
                           "path": relative})
            continue
        if kind in ("claude_instructions", "tool_neutral_instructions"):
            try:
                with open(path, encoding="utf-8") as source:
                    lines = list(source)
            except (OSError, UnicodeError):
                continue
            fenced = False
            for line_number, line in enumerate(lines, 1):
                if line.lstrip().startswith("```"):
                    fenced = not fenced
                    continue
                if fenced:
                    continue
                target_text = import_target(line)
                if not target_text:
                    continue
                target = os.path.realpath(os.path.join(os.path.dirname(path), target_text))
                try:
                    inside_project = os.path.commonpath((root, target)) == root
                except ValueError:
                    inside_project = False
                if not inside_project:
                    issues.append({"action": "repair_instruction_import", "status": "UNSAFE",
                                   "path": relative, "line": line_number, "target": target_text})
                elif not os.path.isfile(target):
                    issues.append({"action": "repair_instruction_import", "status": "MISSING",
                                   "path": relative, "line": line_number, "target": target_text})
        if kind == "claude_skill":
            try:
                problem = _skill_frontmatter_issue(path)
            except (OSError, UnicodeError):
                continue
            if problem:
                issues.append({"action": "repair_skill_frontmatter", "status": "INVALID",
                               "path": relative, "reason": problem})
        if kind == "claude_settings" and artifact.get("static_validation") == "VALID_JSON":
            try:
                with open(path, encoding="utf-8") as source:
                    settings = json.load(source)
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            hooks_by_event = settings.get("hooks") if isinstance(settings, dict) else None
            if not isinstance(hooks_by_event, dict):
                continue
            for event, groups in hooks_by_event.items():
                if not isinstance(groups, list):
                    continue
                for group in groups:
                    hooks = group.get("hooks") if isinstance(group, dict) else None
                    if not isinstance(hooks, list):
                        continue
                    for hook in hooks:
                        command = hook.get("command") if isinstance(hook, dict) else None
                        if not isinstance(command, str):
                            continue
                        try:
                            tokens = shlex.split(command)
                        except ValueError:
                            continue
                        for token in tokens:
                            if "$" in token or "`" in token or not token.endswith((".sh", ".py", ".js", ".mjs")):
                                continue
                            if not os.path.isabs(token) and "/" not in token:
                                continue
                            target = token if os.path.isabs(token) else os.path.join(root, token)
                            if not os.path.exists(target):
                                issues.append({"action": "repair_hook_command", "status": "MISSING",
                                               "path": relative, "event": event, "target": token})
    return issues


def build(profile: dict) -> dict:
    """规划已观测配置的下一步；不猜测缺失能力，也不生成配置。"""
    if not isinstance(profile, dict) or profile.get("schema") != SCHEMA:
        raise AgentOSError("环境计划需要受支持的环境画像")
    artifacts = profile.get("artifacts")
    project_root = profile.get("project_root")
    if not isinstance(artifacts, list):
        raise AgentOSError("环境画像 artifacts 格式无效")
    if not isinstance(project_root, str) or not project_root:
        raise AgentOSError("环境画像缺少有效 project_root")

    invalid = []
    observed_clients = set()
    for artifact in artifacts:
        if not isinstance(artifact, dict) or not isinstance(artifact.get("path"), str):
            raise AgentOSError("环境画像包含无效 artifact")
        if artifact.get("status") == "INVALID":
            invalid.append(artifact["path"])
        if artifact.get("kind") == "claude_instructions" or artifact["path"].startswith(".claude/"):
            observed_clients.add("claude_code")

    static_issues = _static_issues(project_root, artifacts)

    actions = []
    if invalid:
        actions.append({
            "action": "repair_static_configuration",
            "status": "REQUIRED",
            "paths": sorted(invalid),
        })
    actions.extend(static_issues)
    if invalid or static_issues:
        status = "STATIC_REPAIR_REQUIRED"
    elif observed_clients:
        actions.append({
            "action": "verify_client_runtime_loading",
            "client": "claude_code",
            "status": "EVIDENCE_REQUIRED",
            "reason": "静态画像不能证明当前 Claude Code 会话已加载项目配置。",
            "recommended_evidence": {
                "standalone": "claude doctor（只验证设置诊断，不证明当前会话已加载）",
                "session": ["/context", "/skills", "/hooks", "/status"],
                "hook_execution": "claude --debug 后触发对应事件并检查调试日志",
            },
        })
        status = "RUNTIME_EVIDENCE_REQUIRED"
    elif artifacts:
        status = "STATIC_ONLY"
    else:
        status = "NO_CAPABILITIES_OBSERVED"
    return {
        "schema": "agentos.environment-plan.v1",
        "snapshot_id": profile.get("snapshot_id", ""),
        "status": status,
        "actions": actions,
        "planned_mutations": [],
        "scope_note": "本计划只核对已声明/已观测配置；不根据目录缺失臆造 Skill、Rule 或 Agent。",
    }
