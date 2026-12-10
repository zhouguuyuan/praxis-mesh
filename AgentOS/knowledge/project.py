"""从项目既有 Registry 派生当前权威；不保存第二份知识或任务状态。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from AgentOS.core.errors import AgentOSError
from AgentOS.integrations.start import registry_reader
from AgentOS.reality.code_analysis.anchors import anchor_state

STATUSES = {"PROPOSED", "EXPERIMENTAL", "ADOPTED", "RETIRED"}
INTENTS = {"READ", "EXPERIMENT", "MODIFY", "ADOPT"}
MAX_TARGETS = 32
MAX_DOCUMENT_BYTES = 32 * 1024
READ_FACTS = {"public_api", "contract", "usage", "runbook", "handoff", "work"}
REFERENCE_FACTS = {"evidence", "work", "handoff", "reference"}


def reference_path(repo_root: str | Path, ref: str) -> Path:
    """解析仓内引用，允许安全的源码别名，不允许绝对路径或逃逸。"""
    if not isinstance(ref, str) or not ref.strip():
        raise AgentOSError("target_ref 必须是非空仓内引用")
    raw = ref.split("::", 1)[0].split("#", 1)[0]
    path = Path(raw)
    root = Path(repo_root).resolve()
    if not raw or path.is_absolute() or ".." in path.parts:
        raise AgentOSError(f"引用必须在项目内：{ref!r}")
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        raise AgentOSError(f"引用越出项目：{ref!r}")
    return resolved


def reference_state(repo_root: str | Path, ref: str) -> dict[str, Any]:
    """只核实引用可解析，不把文件存在或静态符号视为运行验收。"""
    try:
        path = reference_path(repo_root, ref)
        if not path.is_file():
            return {"status": "MISSING", "ref": ref}
        if "#" in ref:
            return {"status": "UNRESOLVED", "ref": ref,
                    "detail": "文档片段尚未核实；请读取具名文件定位锚点"}
        if "::" in ref:
            symbol = ref.partition("::")[2]
            lexical_path = ref.partition("::")[0]
            if symbol and path.suffix == ".py" and Path(lexical_path).suffix == ".py":
                state, detail = anchor_state(ref, str(repo_root))
                return {"status": state, "ref": ref, "detail": detail}
            return {"status": "UNRESOLVED", "ref": ref,
                    "detail": "非 Python 或空 :: 锚点须使用可验证的文件引用"}
        return {"status": "RESOLVED", "ref": ref}
    except (AgentOSError, OSError, RuntimeError, ValueError) as exc:
        return {"status": "UNRESOLVED", "ref": ref, "detail": str(exc)}


def _reference_role(repo_root: str | Path, ref: str) -> str:
    """词法与实际路径取最限制角色；安全解析失败仍由 reference_state 具名拒绝。"""
    path = Path(ref.split("::", 1)[0].split("#", 1)[0])
    candidates = [path.parts]
    try:
        root = Path(repo_root).resolve()
        candidates.append(reference_path(root, ref).relative_to(root).parts)
    except (AgentOSError, OSError, RuntimeError, ValueError):
        pass
    if any(parts[:2] in (("docs", "00-START-v1.0基线"), ("docs", "06-历史"))
           or any(part in {"history", "archive", "archives"} or part.startswith("failed-baseline")
                  for part in parts) for parts in candidates):
        return "HISTORICAL_REFERENCE"
    if any(parts[:2] == ("docs", "generated") for parts in candidates):
        return "GENERATED_PROJECTION"
    return "CURRENT"


def _strings(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or any(not isinstance(item, str) or not item.strip()
                                         for item in value):
        raise AgentOSError(f"{name} 必须是非空字符串的数组")
    return value


def _bindings(block: dict) -> tuple[list[str], list[dict]]:
    knowledge = block.get("knowledge", {})
    if not isinstance(knowledge, dict):
        raise AgentOSError(f"{block.get('id')} knowledge 必须是对象")
    aliases = _strings(knowledge.get("aliases", []), "knowledge.aliases")
    bindings = knowledge.get("bindings", [])
    if not isinstance(bindings, list):
        raise AgentOSError("knowledge.bindings 必须是数组")
    for binding in bindings:
        if not isinstance(binding, dict):
            raise AgentOSError("knowledge.bindings 条目必须是对象")
        for key in ("fact_type", "scope", "target_ref"):
            if not isinstance(binding.get(key), str) or not binding[key].strip():
                raise AgentOSError(f"knowledge.bindings.{key} 必须是非空字符串")
        if not isinstance(binding.get("status"), str) or binding["status"] not in STATUSES:
            raise AgentOSError(f"knowledge.bindings.status 必须属于 {sorted(STATUSES)}")
        _strings(binding.get("evidence_refs", []), "knowledge.bindings.evidence_refs")
    return aliases, bindings


def lookup_project_knowledge(repo_root: str | Path, query: str, scope: str = "") -> dict:
    """按已有 ID/别名/名称/符号查权威；相似命中只作候选，歧义不自动择优。"""
    if not isinstance(query, str) or not query.strip():
        raise AgentOSError("工程主题查询不能为空")
    if not isinstance(scope, str):
        raise AgentOSError("scope 必须是字符串")
    query, scope = query.strip(), scope.strip()
    result: dict[str, Any] = {
        "schema": "agentos/project-knowledge/v1", "query": query, "scope": scope,
        "status": "UNKNOWN", "subjects": [], "authorities": [], "candidates": [],
        "conflicts": [], "problems": [],
        "authority_owner": "configs/architecture/registry/blocks.yaml",
        "boundary": "只读派生；登记、引用可解析和测试通过是不同事实。",
    }
    try:
        blocks = registry_reader.blocks(str(repo_root))
        selected, related, exact_bindings = [], [], []
        for block in blocks:
            if not isinstance(block, dict) or not isinstance(block.get("id"), str):
                raise AgentOSError("blocks 条目必须包含字符串 id")
            aliases, bindings = _bindings(block)
            names = [block["id"], str(block.get("name", "")), *aliases]
            references = [b["target_ref"] for b in bindings]
            matching = [b for b in bindings if query.casefold() in
                        (b["target_ref"].casefold(), b["scope"].casefold())
                        and (not scope or b["scope"] == scope)]
            if matching:
                # 同一事实范围内的其他 ADOPTED 仍须参与冲突检查，不能被精确符号过滤掉。
                keys = {(b["fact_type"], b["scope"]) for b in matching}
                exact_bindings.append((block, [b for b in bindings
                                                if (b["fact_type"], b["scope"]) in keys]))
            if query.casefold() in {name.casefold() for name in names}:
                selected.append((block, bindings))
            elif query.casefold() in " ".join([*names, *references]).casefold():
                related.append({"ref": block["id"], "name": block.get("name"),
                                "match": "KEYWORD_CANDIDATE", "authoritative": False})
    except (AgentOSError, OSError, ValueError) as exc:
        result["problems"].append({"kind": "REGISTRY_UNAVAILABLE", "detail": str(exc)})
        return result

    result["candidates"].extend(related)
    if exact_bindings:
        selected = exact_bindings
    if scope and len(selected) > 1:
        narrowed = [(block, bindings) for block, bindings in selected
                    if any(binding["scope"] == scope for binding in bindings)]
        if narrowed:
            selected = narrowed
    if len(selected) > 1:
        result["status"] = "CONFLICT"
        result["conflicts"].append({"kind": "SUBJECT_AMBIGUOUS",
                                    "refs": [block["id"] for block, _ in selected]})
        return result
    if not selected:
        return result
    block, bindings = selected[0]
    subject = block["id"]
    binding_scopes = sorted({binding["scope"] for binding in bindings})
    if not scope and not exact_bindings and query.casefold() != subject.casefold() and len(binding_scopes) > 1:
        result["status"] = "CONFLICT"
        result["conflicts"].append({"kind": "SCOPE_AMBIGUOUS", "subject_ref": subject,
                                    "scopes": binding_scopes})
        return result
    result["subjects"].append({"ref": subject, "name": block.get("name"),
                               "domain": block.get("domain"), "anchors": block.get("anchors", [])})
    groups: dict[tuple[str, str], list[dict]] = {}
    for binding in bindings:
        if scope and binding["scope"] != scope:
            continue
        row = {**binding, "subject_ref": subject, "authoritative": False,
               "reference": reference_state(repo_root, binding["target_ref"]),
               "evidence": [reference_state(repo_root, ref)
                            for ref in binding.get("evidence_refs", [])]}
        if binding["status"] == "ADOPTED":
            groups.setdefault((binding["fact_type"], binding["scope"]), []).append(row)
        else:
            result["candidates"].append(row)
    for (fact_type, binding_scope), rows in groups.items():
        if len(rows) != 1:
            result["conflicts"].append({"kind": "AUTHORITY_CONFLICT", "subject_ref": subject,
                                        "fact_type": fact_type, "scope": binding_scope,
                                        "refs": [row["target_ref"] for row in rows]})
            continue
        row = rows[0]
        role = _reference_role(repo_root, row["target_ref"])
        if role == "HISTORICAL_REFERENCE" and fact_type != "evidence":
            result["problems"].append({"kind": "HISTORICAL_AUTHORITY", "ref": row["target_ref"]})
        elif role == "GENERATED_PROJECTION" and fact_type != "evidence":
            result["problems"].append({"kind": "GENERATED_AUTHORITY", "ref": row["target_ref"]})
        elif row["reference"]["status"] != "RESOLVED":
            result["problems"].append({"kind": "AUTHORITY_UNRESOLVED", **row["reference"]})
        elif all(evidence["status"] == "RESOLVED" for evidence in row["evidence"]):
            row["authoritative"] = True
            result["authorities"].append(row)
        for evidence in row["evidence"]:
            if evidence["status"] != "RESOLVED":
                result["problems"].append({"kind": "EVIDENCE_UNRESOLVED", **evidence})
    if result["conflicts"]:
        result["status"] = "CONFLICT"
    elif result["authorities"]:
        result["status"] = "PARTIAL" if result["problems"] else "RESOLVED"
    return result


def build_project_context(repo_root: str | Path, targets: list[dict]) -> dict:
    """按目标装配现行文档，源码/证据和历史只给指针，不递归加载快照。"""
    if not isinstance(targets, list) or len(targets) > MAX_TARGETS:
        raise AgentOSError(f"targets 必须是至多 {MAX_TARGETS} 项的数组")
    context: dict[str, Any] = {"schema": "agentos/project-context/v1", "targets": [],
                                "documents": [], "global_refs": [], "status": "UNKNOWN"}
    root = Path(repo_root).resolve()
    context["global_refs"] = [name for name in ("AGENTS.md", "CLAUDE.md")
                              if (root / name).is_file()]
    seen = set()
    for target in targets:
        if (not isinstance(target, dict) or not isinstance(target.get("ref"), str)
                or not target["ref"].strip() or not isinstance(target.get("scope"), str)
                or not target["scope"].strip() or not isinstance(target.get("intent"), str)
                or target["intent"] not in INTENTS):
            raise AgentOSError("target 必须含 ref、非空 scope 和 READ/EXPERIMENT/MODIFY/ADOPT intent")
        knowledge = lookup_project_knowledge(root, target["ref"], target["scope"])
        context["targets"].append({**target, "knowledge": knowledge})
        for binding in knowledge["authorities"]:
            if target["intent"] == "READ" and binding["fact_type"] not in READ_FACTS:
                continue
            ref = binding["target_ref"]
            if ref in seen or binding["fact_type"] in REFERENCE_FACTS:
                continue
            seen.add(ref)
            path = reference_path(root, ref)
            document = {"ref": ref, "fact_type": binding["fact_type"], "status": "POINTER_ONLY"}
            if path.suffix.lower() in (".md", ".txt") and "::" not in ref:
                try:
                    with path.open("rb") as handle:
                        raw = handle.read(MAX_DOCUMENT_BYTES + 1)
                    if len(raw) <= MAX_DOCUMENT_BYTES:
                        document.update(status="LOADED", text=raw.decode("utf-8"))
                    else:
                        document["next_action"] = "文档超过初始预算；按引用显式读取必要范围，不截断契约。"
                except (OSError, UnicodeError) as exc:
                    document.update(status="UNRESOLVED", detail=str(exc))
            context["documents"].append(document)
    statuses = [row["knowledge"]["status"] for row in context["targets"]]
    if "CONFLICT" in statuses:
        context["status"] = "CONFLICT"
    elif statuses and all(value == "RESOLVED" for value in statuses):
        context["status"] = "RESOLVED"
    elif any(value in ("RESOLVED", "PARTIAL") for value in statuses):
        context["status"] = "PARTIAL"
    context["document_text_bytes"] = sum(len(document.get("text", "").encode("utf-8"))
                                         for document in context["documents"])
    return context
