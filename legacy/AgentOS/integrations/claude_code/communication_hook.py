"""原生通信的任务片边界；不替代操作系统沙箱或原生工具权限。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from AgentOS.coop.task_slices import SliceRegistry
from AgentOS.core.errors import AgentOSError


class CommunicationRefused(ValueError):
    """身份未知、目标不明确或跨片通信。"""


# 仅用原生 Hook matcher 与 Python re.fullmatch 都支持的普通正则语法。
# 通信工具的分支规则只在这里维护。
COMMUNICATION_TOOL_PATTERN = (
    r".*(?:SendMessage|ListAgents|shared_memory|session_search|mail|"
    r"broadcast|subscribe|send_message|team_message|queue|event).*"
)
PRE_TOOL_USE_MATCHER = (
    rf"(?:{COMMUNICATION_TOOL_PATTERN}|Read|Write|Edit|Glob|Grep|NotebookEdit)"
)
_PATH_TOOLS = frozenset(("Read", "Write", "Edit", "Glob", "Grep", "NotebookEdit"))
_SEARCH_TOOLS = frozenset(("Glob", "Grep"))
_GLOB_META = frozenset(("*", "?", "["))


def _text(value, name):
    if not isinstance(value, str) or not value or len(value) > 256:
        raise CommunicationRefused(f"invalid {name}")
    return value


def _identity(payload):
    session = _text(payload.get("session_id"), "session_id")
    return session, _text(payload.get("agent_id", session), "agent_id")


def _resolved(path: str | Path, cwd: Path) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = cwd / candidate
    return candidate.resolve()


def _cwd(payload) -> Path:
    value = payload.get("cwd", ".")
    if not isinstance(value, str) or not value:
        raise CommunicationRefused("invalid cwd")
    return Path(value).expanduser().resolve()


def _trusted_chain(registry, session: str) -> list[dict]:
    """解析会话及其不可变父链，发现环时拒绝。"""
    chain = []
    visited = set()
    current = session
    while current is not None:
        if current in visited:
            raise CommunicationRefused("cyclic task-slice parent chain")
        visited.add(current)
        member = registry.resolve(current)
        chain.append(member)
        current = member.get("parent_session_id")
    return chain


def _same_slice(registry, left: str, right: str) -> bool:
    return registry.resolve(left)["task_slice_id"] == registry.resolve(right)["task_slice_id"]


def _validate_outer_ownership(registry, session: str, sender: str) -> None:
    """仅使用 Hook 外层信封确认会话与 Agent 归属。"""
    _trusted_chain(registry, session)
    _trusted_chain(registry, sender)
    if not _same_slice(registry, session, sender):
        raise CommunicationRefused("agent identity does not belong to this session's task slice")


def _team(session, teams_root, registry=None):
    """返回由可信注册祖先领导的唯一原生 Team。"""
    lead_sessions = {session}
    if registry is not None:
        lead_sessions = {member["session_id"] for member in _trusted_chain(registry, session)}
    matches = []
    root = Path(teams_root).resolve()
    if not root.exists():
        return None
    for config in root.glob("*/config.json"):
        if config.is_symlink() or config.parent.is_symlink():
            continue
        data = json.loads(config.read_text(encoding="utf-8"))
        if data.get("leadSessionId") in lead_sessions:
            matches.append((config.parent, data))
    if len(matches) > 1:
        raise CommunicationRefused("ambiguous native team for trusted session")
    return matches[0] if matches else None


def _bind_child(registry, parent, child, registrar):
    if registrar is None:
        registry.bind_child(parent, child)
    else:
        registrar(child, parent_session_id=parent)


def _recipient(registry, session, sender, target, teams_root, registrar=None):
    target = _text(target, "recipient")
    if target == "main" and sender != session:
        return session
    # 原生 agent ID 先按精确身份判定；不得以相似名字/短号猜测。
    try:
        registry.resolve(target)
    except (ValueError, AgentOSError):
        pass
    else:
        return target
    team = _team(session, teams_root, registry)
    if team is None:
        raise CommunicationRefused("unknown recipient; use a registered native agent ID")
    _, data = team
    members = [member for member in data.get("members", [])
               if isinstance(member, dict)
               and target in (member.get("name"), member.get("agentId"))]
    if len(members) != 1:
        raise CommunicationRefused("unknown or ambiguous native team recipient")
    member = members[0]
    lead_session = data.get("leadSessionId")
    trusted_leads = {entry["session_id"] for entry in _trusted_chain(registry, session)}
    if lead_session not in trusted_leads:
        raise CommunicationRefused("native team lead is not a trusted registry ancestor")
    if member.get("agentId") == data.get("leadAgentId"):
        return lead_session
    agent_id = _text(member.get("agentId"), "native agent ID")
    # 原生身份继承可信 lead，而不是碰巧发送这条消息的后代。
    _bind_child(registry, lead_session, agent_id, registrar)
    return agent_id


def _private_roots(registry, teams_root):
    coop = Path(registry.path).parent.resolve()
    return {
        "workspace": coop / "workspaces",
        "session": coop / "sessions",
        "teams": Path(teams_root).resolve(),
        "tasks": Path(teams_root).resolve().parent / "tasks",
        "projects": Path(teams_root).resolve().parent / "projects",
    }


def _relative_target(root: Path, path: Path) -> str | None:
    try:
        relative = path.relative_to(root)
    except ValueError:
        return None
    return relative.parts[0] if relative.parts else ""


def _private_target_allowed(registry, session, sender, root: Path, path: Path) -> bool:
    target = _relative_target(root, path)
    if target is None or not target:
        return False
    try:
        target_member = registry.resolve(target)
        _validate_outer_ownership(registry, session, sender)
    except (ValueError, AgentOSError):
        return False
    return _same_slice(registry, session, target) and (
        target_member["task_slice_id"] == registry.resolve(sender)["task_slice_id"]
    )


def _path_is_under(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _path_is_ancestor(path: Path, child: Path) -> bool:
    return path == child or path in child.parents


def _transcript_path(payload, cwd: Path) -> Path | None:
    value = payload.get("transcript_path")
    if not isinstance(value, str) or not value:
        return None
    return _resolved(value, cwd)


def _native_path_allowed(payload, session, sender, roots, path: Path, tool: str) -> bool:
    _validate_outer_ownership(payload["_registry"], session, sender)
    teams = roots["teams"]
    tasks = roots["tasks"]
    projects = roots["projects"]
    team = _team(session, teams, payload["_registry"])
    if _path_is_under(path, teams):
        return bool(team and _path_is_under(path, team[0].resolve()))
    if _path_is_under(path, tasks):
        return bool(team and _path_is_under(path, tasks / team[0].name))
    if _path_is_under(path, projects):
        transcript = _transcript_path(payload, _cwd(payload))
        return transcript is not None and path == transcript and path.suffix == ".jsonl"
    return False


def _private_context_for_path(payload, registry, session, sender, roots, path: Path, tool: str) -> bool:
    """校验已解析路径，返回其是否属于受保护路径。"""
    protected = False
    for kind in ("workspace", "session"):
        root = roots[kind]
        if _path_is_under(path, root):
            protected = True
            if not _private_target_allowed(registry, session, sender, root, path):
                raise CommunicationRefused("other task slice's private context is inaccessible")
    for kind in ("teams", "tasks", "projects"):
        root = roots[kind]
        if _path_is_under(path, root):
            protected = True
            if not _native_path_allowed(payload, session, sender, roots, path, tool):
                raise CommunicationRefused("other native task context is private")
    return protected


def _search_scope(payload, registry, session, sender, roots, path: Path) -> None:
    """拒绝可枚举私有状态或调度身份数据的搜索范围。"""
    coop = Path(registry.path).parent.resolve()
    registry_file = Path(registry.path).resolve()
    lock_file = Path(registry.path + ".lock").resolve()
    protected_roots = (roots["workspace"], roots["session"], roots["teams"],
                       roots["tasks"], roots["projects"])
    scheduler_files = (registry_file, lock_file)

    # 搜索范围即使看似公共父目录，只要包含身份库或私有根目录，仍属宽范围。
    if any(_path_is_under(path, item) or _path_is_ancestor(path, item)
           for item in (*scheduler_files, *protected_roots)):
        narrowed = False
        for kind in ("workspace", "session"):
            root = roots[kind]
            if _path_is_under(path, root) and _private_target_allowed(
                    registry, session, sender, root, path):
                narrowed = True
        for kind in ("teams", "tasks", "projects"):
            root = roots[kind]
            if _path_is_under(path, root) and _native_path_allowed(
                    payload, session, sender, roots, path, "Glob"):
                narrowed = True
        # 身份库文件及包含它们的 coop 根目录不可搜索，不能从父目录枚举身份。
        if not narrowed or any(_path_is_under(path, item) for item in scheduler_files):
            raise CommunicationRefused("search scope includes scheduler or private state")


def _glob_prefix(pattern: str, base: Path) -> Path:
    candidate = Path(pattern).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    parts = candidate.parts
    prefix = []
    for part in parts:
        if any(marker in part for marker in _GLOB_META):
            break
        prefix.append(part)
    if not prefix:
        return Path(candidate.anchor or base)
    return Path(*prefix).resolve()


def _private_access(payload, registry, session, sender, teams_root, tool, inputs) -> None:
    """解析符号链接和父目录后，校验显式路径与搜索范围。"""
    roots = _private_roots(registry, teams_root)
    cwd = _cwd(payload)
    scope_value = inputs.get("path", inputs.get("file_path", str(cwd)))
    if not isinstance(scope_value, str) or not scope_value:
        raise CommunicationRefused("invalid path")
    scope = _resolved(scope_value, cwd)

    if tool in _SEARCH_TOOLS:
        _search_scope(payload, registry, session, sender, roots, scope)
        if tool == "Glob":
            pattern = inputs.get("pattern")
            if isinstance(pattern, str) and pattern:
                _search_scope(payload, registry, session, sender, roots,
                              _glob_prefix(pattern, scope))
        return

    found_path = False
    for key in ("file_path", "path", "notebook_path"):
        value = inputs.get(key)
        if not isinstance(value, str):
            continue
        found_path = True
        candidate = _resolved(value, cwd)
        registry_file = Path(registry.path).resolve()
        lock_file = Path(registry.path + ".lock").resolve()
        if candidate in (registry_file, lock_file):
            raise CommunicationRefused("task-slice identity storage is scheduler-owned")
        _private_context_for_path(payload, registry, session, sender, roots, candidate, tool)
    if not found_path:
        _private_context_for_path(payload, registry, session, sender, roots, cwd, tool)


def _tool_leaf(tool_name: str) -> str:
    return tool_name.rsplit(".", 1)[-1]


def _is_communication(tool_name: str) -> bool:
    return bool(re.fullmatch(COMMUNICATION_TOOL_PATTERN, tool_name))


def handle_event(event, payload, registry_path, *, teams_root, registrar=None,
                strict_slice=False):
    """检查私有边界；严格任务片入口才检查原生通信的任务片归属。

    ``strict_slice`` 只能由已验证的宿主入口传入，绝不从 tool_input 或环境变量
    读取。普通入口把 ListAgents/SendMessage 交还原生 Claude Code 协作，因而
    不猜测原生 peer 名称，也不要求本地 SliceRegistry 已登记这些身份。
    """
    registry = SliceRegistry(registry_path)
    if event == "SessionStart":
        session, _ = _identity(payload)
        try:
            registry.resolve(session)
        except (ValueError, AgentOSError):
            if registrar is None:
                registry.bind(session, f"session:{session}")
            else:
                registrar(session)
        return None
    if event == "SubagentStart":
        session = _text(payload.get("session_id"), "session_id")
        agent = _text(payload.get("agent_id"), "agent_id")
        _bind_child(registry, session, agent, registrar)
        return None
    if event != "PreToolUse":
        raise CommunicationRefused("unsupported communication hook event")
    raw_tool = _text(payload.get("tool_name"), "tool_name")
    tool = _tool_leaf(raw_tool)
    inputs = payload.get("tool_input", {})
    if not isinstance(inputs, dict):
        raise CommunicationRefused("invalid tool_input")
    communication = _is_communication(raw_tool) or (
        raw_tool != tool and _is_communication(tool)
    )
    path_tool = tool in _PATH_TOOLS
    if not communication and not path_tool:
        return None
    session, sender = _identity(payload)
    if communication:
        if strict_slice:
            _validate_outer_ownership(registry, session, sender)
            if tool != "SendMessage":
                raise CommunicationRefused("unscoped communication/discovery is disabled; use native slice members")
        elif raw_tool not in ("ListAgents", "SendMessage"):
            raise CommunicationRefused("non-native communication channel is disabled")
        if any(key in inputs for key in ("task_slice_id", "from_agent", "sender_id")):
            raise CommunicationRefused("tool input cannot assert a sender or task slice")
        target = inputs.get("to", inputs.get("recipient"))
        if target in ("*", "all") or inputs.get("type") == "broadcast":
            raise CommunicationRefused("global broadcast is disabled")
        if strict_slice:
            recipient = _recipient(registry, session, sender, target, teams_root, registrar)
            if not registry.allow(sender, recipient) and sender != recipient:
                raise CommunicationRefused("direct communication requires the same task slice")
    elif path_tool:
        # 公共源码保留无需登记的行为；一旦路径落入受保护状态，
        # _private_access 就校验两个外层身份及其同片归属。
        payload = dict(payload)
        payload["_registry"] = registry
        _private_access(payload, registry, session, sender, teams_root, tool, inputs)
    # 不发 permissionDecision=allow，避免绕过原有权限判定。
    return None


def denied(reason):
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"task-slice isolation: {reason}",
    }}
