"""能力清单：每个能力的五态——`DECLARED / OBSERVED / VERIFIED / UNMANAGED / UNKNOWN`。

⭐ 用户设计 §4.2：不能把 README 里声称存在的能力当成已验证能力。
所以状态由**证据类型**决定，不由文件存在决定：

- `DECLARED`：只在 canonical 登记里（configs/capabilities.yaml）；
- `OBSERVED`：客户端配置里确实有对应产物（SKILL.md / agent md / rule md / hook 命令）；
- `VERIFIED`：有**当前源码版本**上的行为评估 PASS 记录（`environment/validation/`）；
- `UNMANAGED`：客户端配置里有产物，canonical 没登记 ⇒ 归属不明，⛔ 不静默丢弃；
- `UNKNOWN`：声明在、但读不到观测面（例如 settings 无法解析）⇒ ⛔ 不塌进 DECLARED。

⚠️ 只从 canonical 反向遍历会漏掉「盘上有、声明里没有」的能力，把在跑的能力报成不存在 ⇒
两个方向都要枚举（2026-10-27 实测：本仓 7 个在用 Skill 曾是清单外的幽灵）。

版本不一致时给 `REVALIDATION_REQUIRED`（⛔ 不因哈希变化就判失效）。
"""
from __future__ import annotations

import json
import os
import re

from AgentOS.environment import config
from AgentOS.reality import workspace

SCHEMA = "agentos.capability-inventory/1"
DECLARED, OBSERVED, VERIFIED, UNKNOWN = "DECLARED", "OBSERVED", "VERIFIED", "UNKNOWN"
UNMANAGED = "UNMANAGED"
REVALIDATION = "REVALIDATION_REQUIRED"
_SUBCOMMAND = re.compile(r"-m\s+AgentOS\s+hook\s+([a-z][a-z0-9-]*)")


def _deploy_path(project_root: str, kind: str, name: str) -> str:
    return {
        "skill": os.path.join(".claude", "skills", name, "SKILL.md"),
        "agent": os.path.join(".claude", "agents", f"{name}.md"),
        "rule": os.path.join(".claude", "rules", f"{name}.md"),
    }.get(kind, "")


def _deployed_names(project_root: str) -> dict[str, set[str]]:
    """客户端配置里**实际存在**的产物名（⛔ 不看 canonical 有没有登记）。"""
    found: dict[str, set[str]] = {"skill": set(), "agent": set(), "rule": set()}
    for kind, folder, suffix in (("skill", ".claude/skills", "SKILL.md"),
                                 ("agent", ".claude/agents", ".md"),
                                 ("rule", ".claude/rules", ".md")):
        base = os.path.join(project_root, folder)
        if not os.path.isdir(base):
            continue
        for entry in os.listdir(base):
            if kind == "skill":
                if os.path.isfile(os.path.join(base, entry, suffix)):
                    found[kind].add(entry)
            elif entry.endswith(suffix) and os.path.isfile(os.path.join(base, entry)):
                found[kind].add(entry[: -len(suffix)])
    return found


def _hook_installed(project_root: str, event: str, matcher: str,
                    command: str) -> bool | None:
    """`True/False` = 已观测；`None` = settings 不可读（⛔ 不当作未安装）。

    ⚠️ 实测（2026-10-27）：settings 里写的是包装脚本（`bash .claude/hooks/agentos-stop.sh`），
    真正转调 `-m AgentOS hook stop` 的动作在脚本正文里 ⇒ 只比对命令字面量会把**在跑的**
    Hook 报成未部署。脚本解析的唯一实现 = `hooks/hook_registry`，⛔ 不在这里写第二份。
    """
    from AgentOS.environment.hooks import hook_registry

    scan = hook_registry.scan(project_root)
    if not os.path.isfile(os.path.join(project_root, ".claude", "settings.json")):
        return False
    if any(row.get("kind") == "hook-settings-unavailable" for row in scan["findings"]):
        return None
    match = _SUBCOMMAND.search(command or "")
    subcommand = match.group(1) if match else ""
    for row in scan["hooks"]:
        configured_matcher = str(row.get("matcher") or "")
        if (row.get("event") != event
                or (configured_matcher != matcher and configured_matcher != "")):
            continue
        if command and command in str(row.get("command") or ""):
            return True
        if subcommand and subcommand in (row.get("delegated_subcommands") or ()):
            return True
    return False


def _validation(store_root: str, name: str) -> dict | None:
    path = os.path.join(store_root, "environment", "validation", f"{name}.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _state_for(project_root: str, store_root: str, kind: str, name: str,
               hook_event: str = "", hook_matcher: str = "",
               hook_command: str = "") -> tuple[str, str, str]:
    if kind == "hook":
        installed = _hook_installed(project_root, hook_event, hook_matcher, hook_command)
        if installed is None:
            return UNKNOWN, "", "无法解析 .claude/settings.json ⇒ 安装状态未知"
        if not installed:
            return DECLARED, "", "canonical 已声明，settings.json 里未观测到该命令（含包装脚本）"
        deployed, path = True, ".claude/settings.json"
    else:
        relative = _deploy_path(project_root, kind, name)
        path = relative
        deployed = bool(relative) and os.path.isfile(os.path.join(project_root, relative))
        if not deployed:
            return DECLARED, path, "canonical 已声明，客户端配置中未观测到产物"
    record = _validation(store_root, name)
    if not record:
        return OBSERVED, path, "已部署，但还没有行为评估记录"
    current = workspace.revision(project_root)
    if record.get("status") != "PASS":
        return OBSERVED, path, f"行为评估最近状态 {record.get('status')!r} ≠ PASS"
    if record.get("source_revision") != current:
        return REVALIDATION, path, (f"评估于 {str(record.get('source_revision'))[:12]}，"
                                    f"当前 {current[:12]} ⇒ 需重新验证")
    # ⚠️ 脏工作区上的 PASS 对应不到任何提交：换个会话就复现不出来 ⇒ ⛔ 不算 VERIFIED。
    # 判据必须与 `skills/skill_registry.staleness` 一致，否则两个量具对同一份记录给出相反读数。
    if record.get("source_clean") is False or not workspace.is_clean(project_root):
        return REVALIDATION, path, ("评估或当前工作区有未提交改动 ⇒ 证据绑定不到提交，"
                                    "需在干净工作区上重新评估")
    return VERIFIED, path, "当前版本上有 PASS 的行为评估"


def _runtime(project_root: str, store_root: str) -> dict:
    """真实会话取证（`environment attest` 的产物）；⛔ 不从文件存在推断「已加载」。"""
    from AgentOS.environment.validation import runtime_attestation   # 避免循环导入

    return runtime_attestation.current(project_root, store_root)


def build(project_root: str, store_root: str = "", declared: dict | None = None) -> dict:
    project_root = os.path.abspath(project_root)
    declared = declared or config.capabilities()
    rows = []
    declared_names: dict[str, set[str]] = {"skill": set(), "agent": set(), "rule": set()}
    for kind, key, name_field in (("skill", "skills", "name"), ("agent", "agents", "name"),
                                  ("rule", "rules", "name"), ("hook", "hooks", "hook_id")):
        for item in declared.get(key) or ():
            name = str(item.get(name_field) or item.get("name") or "")
            if not name:
                continue
            state, path, detail = _state_for(project_root, os.path.abspath(store_root)
                                             if store_root else "", kind, name,
                                             hook_event=str(item.get("event") or ""),
                                             hook_matcher=str(item.get("matcher") or ""),
                                             hook_command=str(item.get("command") or ""))
            declared_names.setdefault(kind, set()).add(name)
            rows.append({"kind": kind, "name": name,
                         "id": item.get("skill_id") or item.get("role_id")
                         or item.get("rule_id") or item.get("hook_id") or "",
                         "state": state, "deployed_path": path, "detail": detail,
                         "requires": list(item.get("requires") or ()),
                         "depends_on": list(item.get("depends_on") or ())})
    # 反向枚举：盘上有、canonical 没登记 ⇒ UNMANAGED（⛔ 不静默丢弃）
    from AgentOS.environment.planning.gap_analyzer import unmanaged

    deployed = _deployed_names(project_root)
    for kind in ("skill", "agent", "rule"):
        for name in unmanaged(deployed.get(kind) or set(), declared_names.get(kind) or set()):
            rows.append({"kind": kind, "name": name, "id": "", "state": UNMANAGED,
                         "deployed_path": _deploy_path(project_root, kind, name),
                         "detail": "客户端配置里有产物，但 canonical 未登记 ⇒ 归属不明",
                         "requires": [], "depends_on": []})
    counts = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    return {"schema": SCHEMA, "project_root": project_root,
            "source_revision": workspace.revision(project_root),
            "capabilities": rows, "counts": dict(sorted(counts.items())),
            "runtime_attestation": _runtime(project_root,
                                            os.path.abspath(store_root) if store_root else ""),
            "boundary": "能力状态由证据类型决定；⛔ 文件存在不等于客户端已加载或行为有效。"}


def summarize(rows: list[dict]) -> dict:
    """按状态计数；供 planner/report 使用（⛔ 不参与验收判决）。"""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    return dict(sorted(counts.items()))


def parse_kind_prefix(name: str) -> str:
    match = re.match(r"^([A-Z_]+)-", name or "")
    return match.group(1) if match else ""
