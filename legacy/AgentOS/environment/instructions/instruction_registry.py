"""指令登记：**谁在说、说了几遍、说在哪一层**。

⭐ 用户设计 §7/§8：指令散在 `CLAUDE.md` / `AGENTS.md` / rules / skills / agents 里时，
真正的风险不是「文件多」，而是**同一段规则在多处并列**（迟早互相打架）和
**层与层之间互相覆盖**。本模块只做两件可机器判定的事：

1. 登记每个指令文件的层级（user / project / module）、类型、哈希与行数；
2. 找出**逐字重复的段落**（规范化后相同、长度 ≥ 60），给出所有位置。

⛔ 不判断哪一条更权威（那是 `governance/`），也不改写任何指令文件。
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import re
from collections import defaultdict

from AgentOS.core import persistence
from AgentOS.environment import config, frontmatter
from AgentOS.environment.planning import static_plan
from AgentOS.reality import snapshots

SCHEMA = "agentos.instruction-registry/1"
MIN_DUPLICATE_CHARS = 60
TEXT_SUFFIXES = (".md", ".yaml", ".yml")


def _kind(path: str) -> str:
    name = os.path.basename(path)
    if name == "AGENTS.md":
        return "tool_neutral_instructions"
    if name == "CLAUDE.md":
        return "claude_instructions"
    if path in (".claude/settings.json", ".claude/settings.local.json"):
        return "claude_settings"
    if path.startswith(".claude/rules/"):
        return "claude_rule"
    if path.startswith(".claude/skills/"):
        return "claude_skill"
    if path.startswith(".claude/agents/"):
        return "claude_agent"
    return "other_instruction"


def _layer(path: str) -> str:
    return "project" if "/" not in path else "module"


def _digest(path: str) -> tuple[str, int, int]:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        data = handle.read()
    digest.update(data)
    return digest.hexdigest(), data.count(b"\n"), len(data)


def _user_level_entries() -> list[dict]:
    """用户级指令：只登记路径/哈希（⛔ 不复制内容，避免跨项目噪声进本仓台账）。"""
    home = os.path.expanduser("~/.claude/CLAUDE.md")
    if not os.path.isfile(home):
        return []
    sha, lines, size = _digest(home)
    return [{"path": home, "scope": "user", "kind": "claude_instructions",
             "sha256": sha, "lines": lines, "bytes": size,
             "content_read": False}]


def scan(project_root: str, store_root: str = "") -> dict:
    project_root = os.path.abspath(project_root)
    entries = []
    for relative in snapshots.instruction_paths(project_root):
        full = os.path.join(project_root, relative)
        sha, lines, size = _digest(full)
        row = {"path": relative, "scope": _layer(relative), "kind": _kind(relative),
               "sha256": sha, "lines": lines, "bytes": size, "content_read": True}
        if relative.endswith(".md"):
            fields, _body, problem = frontmatter.parse_file(full)
            if problem:
                row["frontmatter_problem"] = problem
            elif "paths" in fields:
                row["declared_paths"] = (fields["paths"]
                                         if isinstance(fields["paths"], list)
                                         else [fields["paths"]])
            if isinstance(fields.get("name"), str):
                row["name"] = fields["name"]
        entries.append(row)
    entries.extend(_user_level_entries())
    authority = _authority_matrix(entries)
    authority_by_path = {row["source"]: row for row in authority}
    for entry in entries:
        entry["authority_mapping"] = authority_by_path[entry["path"]]
    duplicates = _duplicates(project_root, entries)
    atoms = _source_blocks(project_root, entries)
    for atom in atoms:
        atom["authority_mapping"] = authority_by_path[atom["path"]]
    imports = _imports(project_root, entries)
    result = {"schema": SCHEMA, "project_root": project_root,
              "entries": entries, "atoms": atoms, "imports": imports,
              "authority_matrix": authority,
              "duplicates": duplicates,
              "atomization": "STRUCTURAL_BLOCKS_NOT_SEMANTICALLY_ATOMIC",
              "counts": {"files": len(entries), "source_blocks": len(atoms),
                         "declared_imports": len(imports),
                         "authority_mapped": sum(row["status"] == "MAPPED" for row in authority),
                         "authority_unresolved": sum(row["status"] != "MAPPED" for row in authority),
                         "duplicate_groups": len(duplicates)},
              "boundary": ("逐字保存可读项目指令的结构块、来源位置与哈希；不声称语义原子化，"
                           "不读取用户级私有内容，不判断权威或改写指令文件。")}
    if store_root:
        result["path"] = _save(result, store_root)
    return result


def _save(result: dict, store_root: str) -> str:
    directory = os.path.join(persistence.store_root(store_root), "environment", "instructions")
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "latest.json")
    persistence.atomic_write_json(path, result)
    return path


def _paragraphs(text: str):
    """规范化段落；只保留 ≥ 阈值的散文（标题/代码块/单行清单不计）。"""
    buffer: list[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            if buffer:
                yield " ".join(buffer)
                buffer = []
            continue
        if fenced:
            continue
        if not line.strip():
            if buffer:
                yield " ".join(buffer)
                buffer = []
            continue
        if line.lstrip().startswith(("#", "|", ">")):
            if buffer:
                yield " ".join(buffer)
                buffer = []
            continue
        buffer.append(line.strip())
    if buffer:
        yield " ".join(buffer)


def _mapping_specificity(pattern: str) -> int:
    score = 0
    index = 0
    while index < len(pattern):
        if pattern[index] == "[":
            end = pattern.find("]", index + 1)
            if end > index + 1:
                index = end + 1
                continue
        if pattern[index] not in "*?":
            score += 1
        index += 1
    return score


def _authority_matrix(entries: list[dict]) -> list[dict]:
    """Map observed instruction sources to declared owners and migration targets."""
    project_config = config.project()
    capabilities = config.capabilities()
    declared = {
        "claude_skill": capabilities.get("skills", []),
        "claude_agent": capabilities.get("agents", []),
        "claude_rule": capabilities.get("rules", []),
    }
    rows = []
    for entry in entries:
        path = entry["path"]
        if entry.get("scope") == "user":
            rows.append({"source": path, "status": "MAPPED", "category": "GLOBAL_POLICY",
                         "authority_owner": path, "declaration_owner": "user_configuration",
                         "migration_target": "NOT_COPIED", "disposition": "PRIVATE_METADATA_ONLY"})
            continue

        explicit = [row for row in project_config.get("instruction_mappings", [])
                    if fnmatch.fnmatchcase(path, row["source"])]
        if explicit:
            best = max(_mapping_specificity(row["source"]) for row in explicit)
            winners = [row for row in explicit
                       if _mapping_specificity(row["source"]) == best]
            if len(winners) == 1:
                mapping = winners[0]
                target = path if mapping["migration_target"] == "$source" else mapping["migration_target"]
                rows.append({"source": path, "status": "MAPPED",
                             "category": mapping["category"],
                             "authority_owner": mapping["authority_owner"],
                             "declaration_owner": "AgentOS/configs/project.yaml",
                             "migration_target": target,
                             "disposition": "RETAIN" if target == path else "MIGRATE"})
                continue
            rows.append({"source": path, "status": "UNRESOLVED", "category": "",
                         "authority_owner": "", "declaration_owner": "",
                         "migration_target": "", "disposition": "REVIEW_REQUIRED",
                         "reason": "equal_specificity_explicit_mappings",
                         "conflicting_mappings": winners})
            continue

        kind = entry.get("kind")
        if kind in declared:
            name = entry.get("name") or os.path.basename(os.path.dirname(path))
            if kind != "claude_skill":
                name = os.path.splitext(os.path.basename(path))[0]
            candidates = [item for item in declared[kind]
                          if str(item.get("name") or "") == name]
            if len(candidates) == 1:
                item = candidates[0]
                handwritten = config.managed_by(item) == "handwritten"
                rows.append({"source": path, "status": "MAPPED", "category": {
                    "claude_skill": "WORKFLOW_SKILL", "claude_agent": "AGENT_ROLE",
                    "claude_rule": "SCOPED_RULE"}[kind],
                    "authority_owner": path if handwritten
                    else "AgentOS/environment/compilation/capability_compiler.py",
                    "declaration_owner": "AgentOS/configs/capabilities.yaml",
                    "capability_id": item.get("skill_id") or item.get("role_id")
                    or item.get("rule_id") or "",
                    "migration_target": path,
                    "disposition": "RETAIN_HANDWRITTEN" if handwritten
                    else "COMPILE_FROM_CANONICAL"})
                continue
            rows.append({"source": path, "status": "UNRESOLVED",
                         "category": {"claude_skill": "WORKFLOW_SKILL",
                                      "claude_agent": "AGENT_ROLE",
                                      "claude_rule": "SCOPED_RULE"}[kind],
                         "authority_owner": "", "declaration_owner": "",
                         "migration_target": "", "disposition": "UNMANAGED"})
            continue

        if kind == "claude_settings":
            local = path.endswith("settings.local.json")
            rows.append({"source": path, "status": "MAPPED",
                         "category": "ENFORCEMENT_CHECK", "authority_owner": path,
                         "declaration_owner": "" if local else "AgentOS/configs/capabilities.yaml",
                         "migration_target": "NOT_COPIED" if local else path,
                         "disposition": "LOCAL_OVERRIDE" if local
                         else "RETAIN_RUNTIME_REGISTRY"})
            continue
        rows.append({"source": path, "status": "UNRESOLVED", "category": "",
                     "authority_owner": "", "declaration_owner": "",
                     "migration_target": "", "disposition": "REVIEW_REQUIRED"})
    return rows


def _imports(project_root: str, entries: list[dict]) -> list[dict]:
    """Report explicit instruction imports without inferring authority from them."""
    root = os.path.realpath(project_root)
    imports = []
    for entry in entries:
        if entry.get("kind") not in ("claude_instructions", "tool_neutral_instructions"):
            continue
        full = os.path.join(root, entry["path"])
        try:
            with open(full, encoding="utf-8") as handle:
                lines = handle.readlines()
        except (OSError, UnicodeError):
            continue
        fenced = False
        for number, line in enumerate(lines, 1):
            if line.lstrip().startswith("```"):
                fenced = not fenced
                continue
            if fenced:
                continue
            target_text = static_plan.import_target(line)
            if not target_text:
                continue
            target = os.path.realpath(os.path.join(os.path.dirname(full), target_text))
            try:
                inside_project = os.path.commonpath((root, target)) == root
            except ValueError:
                inside_project = False
            if not inside_project:
                status = "OUTSIDE_PROJECT"
                resolved_path = ""
            else:
                resolved_path = os.path.relpath(target, root)
                status = "RESOLVED" if os.path.isfile(target) else "MISSING"
            imports.append({"source": entry["path"], "line": number,
                            "target": target_text, "resolved_path": resolved_path,
                            "status": status})
    return imports


def _source_blocks(project_root: str, entries: list[dict]) -> list[dict]:
    """Preserve every nonblank Markdown source block with exact provenance.

    Structural blocks are a lossless review aid, not claims of semantic atomicity.
    """
    atoms = []
    for entry in entries:
        if not entry.get("content_read") or not entry["path"].endswith(".md"):
            continue
        full = os.path.join(project_root, entry["path"])
        try:
            with open(full, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeError):
            continue
        lines = text.splitlines()
        start = None
        block = []

        def append_block():
            if not block:
                return
            source = "\n".join(block)
            content_sha256 = hashlib.sha256(source.encode("utf-8")).hexdigest()
            identity = f"{entry['path']}:{start}:{content_sha256}"
            atoms.append({
                "source_id": "SRC-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12],
                "path": entry["path"], "line_start": start,
                "line_end": start + len(block) - 1,
                "content_sha256": content_sha256, "text": source,
                "category": entry["kind"],
            })

        for number, line in enumerate(lines, 1):
            starts_item = re.match(r"^\s*(?:#{1,6}\s|[-*+]\s|\d+[.)]\s)", line)
            if line.strip():
                if block and starts_item:
                    append_block()
                    start = None
                    block = []
                if start is None:
                    start = number
                block.append(line)
            elif block:
                append_block()
                start = None
                block = []
        append_block()
    return atoms


def _duplicates(project_root: str, entries: list[dict]) -> list[dict]:
    by_text: dict[str, list[dict]] = defaultdict(list)
    for entry in entries:
        if not entry.get("content_read") or not entry["path"].endswith(TEXT_SUFFIXES):
            continue
        full = os.path.join(project_root, entry["path"])
        try:
            with open(full, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeError):
            continue
        # frontmatter 不是「同一段规则」：不剥掉会让同一段正文因文件头不同而漏判。
        _fields, text, _problem = frontmatter.parse(text)
        for paragraph in _paragraphs(text):
            normalized = " ".join(paragraph.split())
            if len(normalized) < MIN_DUPLICATE_CHARS:
                continue
            by_text[normalized].append({"path": entry["path"], "scope": entry["scope"]})
    groups = []
    for normalized, locations in by_text.items():
        paths = sorted({row["path"] for row in locations})
        if len(paths) < 2:
            continue
        groups.append({"normalized_sha256": hashlib.sha256(
            normalized.encode("utf-8")).hexdigest(),
            "chars": len(normalized),
            "excerpt": normalized[:160],
            "paths": paths,
            "scopes": sorted({row["scope"] for row in locations})})
    groups.sort(key=lambda row: (-row["chars"], row["normalized_sha256"]))
    return groups
