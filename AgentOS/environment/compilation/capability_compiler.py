"""能力编译器：canonical 能力 → 目标客户端配置（**写到 staging，不直接改项目**）。

⭐ 用户设计 §6（多客户端编译）：
```
Canonical Capability Registry → Capability Compiler → Claude Code / Codex
```
三条硬规则：
1. **能力协商**：目标客户端不支持的机制必须产出 `UNSUPPORTED` 并给替代路径，
   ⛔ 不静默丢弃（否则换客户端后关键能力凭空消失）；
2. **产物可审计**：每个文件都记在 manifest 里（路径 + 哈希 + 来源能力）；
3. **编译 ≠ 部署**：产物写进 `.agentos/environment/builds/<id>/`，部署是另一个显式动作。

目标能力表：
- `claude_code`：skills / agents / rules / hooks / agents_md 全支持（hooks 需人工合并 settings）；
- `codex`：只支持 `agents_md`（生成追加段），其余显式 UNSUPPORTED。
"""
from __future__ import annotations

import os

from AgentOS.core import persistence
from AgentOS.environment import config
from AgentOS.environment.compilation import manifest_builder
from AgentOS.integrations.codex import adapter as codex_adapter
from AgentOS.reality import workspace

SCHEMA = "agentos.capability-compile/1"
TARGETS = {
    "claude_code": {"skills", "agents", "rules", "hooks", "agents_md"},
    "codex": {"agents_md"},
}


def _frontmatter(fields: dict) -> str:
    lines = ["---"]
    for key, value in fields.items():
        if isinstance(value, list):
            lines.append(f"{key}:")
            lines.extend(f"  - {item}" for item in value)
        else:
            lines.append(f"{key}: {value}")
    lines.append("---")
    return "\n".join(lines)


def _skill_body(item: dict) -> str:
    steps = "\n".join(f"{index}. {step}" for index, step in enumerate(
        item.get("procedure") or (), 1))
    return (
        f"{_frontmatter({'name': item['name'], 'description': item.get('purpose', '')})}\n\n"
        f"# {item['name']}\n\n{item.get('purpose', '')}\n\n"
        f"## 触发\n\n" + "\n".join(f"- {t}" for t in item.get("triggers") or ()) +
        f"\n\n## 步骤\n\n{steps}\n\n"
        f"## 边界\n\n执行与判据全部走 AgentOS CLI；⛔ 本文档不复制验收逻辑。\n\n"
        f"> 由 AgentOS compiler 生成（{item.get('skill_id', '')}）；改动请改 "
        f"`AgentOS/configs/capabilities.yaml` 后重编译。\n")


def _agent_body(item: dict) -> str:
    responsibilities = "\n".join(f"- {row}" for row in item.get("responsibilities") or ())
    must_not = "\n".join(f"- {row}" for row in item.get("must_not") or ())
    return (
        f"{_frontmatter({'name': item['name'], 'description': item.get('description', '')})}\n\n"
        f"# {item['name']}\n\n{item.get('description', '')}\n\n"
        f"## 职责\n\n{responsibilities}\n\n## 不得\n\n{must_not}\n\n"
        f"> 由 AgentOS compiler 生成（{item.get('role_id', '')}）。\n")


def _rule_body(item: dict) -> str:
    statements = "\n".join(f"- {row}" for row in item.get("statements") or ())
    return (f"{_frontmatter({'paths': item.get('paths') or []})}\n\n"
            f"# {item['name']}\n\n{statements}\n\n"
            f"> 由 AgentOS compiler 生成（{item.get('rule_id', '')}）。\n")


def _write_staging(staging: str, relative: str, text: str) -> dict:
    full = os.path.join(staging, relative)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    data = text.encode("utf-8")
    with open(full, "wb") as handle:
        handle.write(data)
    return {"path": relative, "sha256": manifest_builder.sha256_bytes(data)}


def build(project_root: str, store_root: str = "", *, target: str = "claude_code") -> dict:
    if target not in TARGETS:
        raise ValueError(f"未知目标客户端 {target!r}（支持 {sorted(TARGETS)}）")
    caps = config.capabilities()
    project_root = os.path.abspath(project_root)
    revision = workspace.revision(project_root)
    build_root = os.path.join(persistence.store_root(store_root), "environment", "builds")
    # build_id 取决于内容：先写到临时目录，算完 id 再整体挪到位。
    tmp = os.path.join(build_root, ".staging")
    if os.path.isdir(tmp):
        import shutil

        shutil.rmtree(tmp)
    os.makedirs(tmp, exist_ok=True)

    files, unsupported, merge_required, skipped = [], [], [], []
    supported = TARGETS[target]

    def keep(item: dict, kind: str) -> bool:
        """`managed_by: handwritten` ⇒ 正文由人维护：AgentOS 只观测/评估，⛔ 不生成、不覆盖。"""
        if config.managed_by(item) != "handwritten":
            return True
        skipped.append({"capability": item.get("skill_id") or item.get("role_id")
                        or item.get("rule_id") or item.get("hook_id") or item.get("name"),
                        "kind": kind, "name": item.get("name") or item.get("hook_id"),
                        "reason": "managed_by=handwritten ⇒ 产物由人维护，编译与部署都不碰它"})
        return False


    def negotiate(capability: dict, feature: str) -> bool:
        if feature in supported:
            return True
        if target == "codex":
            alternative = (codex_adapter.negotiate([feature]).get("unsupported")
                           or [{}])[0].get("alternative", "")
        else:
            alternative = "目标客户端未声明该机制 ⇒ 先补 TARGETS 能力表再编译"
        unsupported.append({"capability": capability.get("name")
                            or capability.get("hook_id") or "",
                            "feature": feature,
                            "alternative": alternative or "在目标客户端确认等价机制后再启用"})
        return False

    for item in caps.get("skills") or ():
        if keep(item, "skill") and negotiate(item, "skills"):
            entry = _write_staging(tmp, os.path.join(
                ".claude", "skills", item["name"], "SKILL.md"), _skill_body(item))
            files.append({**entry, "capability": item.get("skill_id"), "kind": "skill"})
    for item in caps.get("agents") or ():
        if keep(item, "agent") and negotiate(item, "agents"):
            entry = _write_staging(tmp, os.path.join(
                ".claude", "agents", f"{item['name']}.md"), _agent_body(item))
            files.append({**entry, "capability": item.get("role_id"), "kind": "agent"})
    for item in caps.get("rules") or ():
        if keep(item, "rule") and negotiate(item, "rules"):
            entry = _write_staging(tmp, os.path.join(
                ".claude", "rules", f"{item['name']}.md"), _rule_body(item))
            files.append({**entry, "capability": item.get("rule_id"), "kind": "rule"})
    for item in caps.get("hooks") or ():
        if keep(item, "hook") and negotiate(item, "hooks"):
            # settings.json 是活配置：只产出 fragment，部署时必须人工/显式合并。
            merge_required.append({"capability": item.get("hook_id"),
                                   "event": item.get("event"), "matcher": item.get("matcher", ""),
                                   "command": item.get("command"),
                                   "target_file": ".claude/settings.json"})
    if target == "codex" and negotiate({"name": "codex-addendum"}, "agents_md"):
        entry = _write_staging(tmp, "AGENTS.md.addendum",
                               codex_adapter.compile_addendum(caps.get("skills") or ()))
        files.append({**entry, "capability": "codex-addendum", "kind": "agents_md_addendum"})

    manifest = manifest_builder.build_manifest(
        target=target, source_revision=revision, files=files,
        unsupported=unsupported, merge_required=merge_required, skipped=skipped)
    build_id = manifest["build_id"]
    staging = os.path.join(build_root, build_id)
    os.makedirs(staging, exist_ok=True)
    for row in files:
        destination = os.path.join(staging, row["path"])
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        os.replace(os.path.join(tmp, row["path"]), destination)
    import shutil

    shutil.rmtree(tmp, ignore_errors=True)
    manifest_path = os.path.join(staging, "manifest.json")
    persistence.atomic_write_json(manifest_path, manifest)
    return {"schema": SCHEMA, "build_id": build_id, "target": target,
            "staging": staging, "manifest_path": manifest_path,
            "files": len(files), "unsupported": unsupported,
            "merge_required": merge_required, "skipped": skipped,
            "status": "BUILT" if files else "EMPTY",
            "boundary": "编译产物在 staging；⛔ 未部署前不影响任何客户端。"}
