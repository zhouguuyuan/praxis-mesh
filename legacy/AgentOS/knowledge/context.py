"""Build bounded, provenance-preserving task context from explicit CAP references."""
from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

from AgentOS.knowledge.project import (
    build_project_context,
    lookup_project_knowledge,
    reference_path,
)
from AgentOS.knowledge.work import lookup_work
from AgentOS.knowledge.writeback import validate_changes

from AgentOS.coop.workspace import paths_overlap
from AgentOS.core.errors import AgentOSError
from AgentOS.knowledge.cap import cap as cap_mod
from AgentOS.knowledge.retrieval import retrieval
from AgentOS.knowledge.sources import sources as source_mod
from AgentOS.reality.code_analysis.anchors import anchor_state
from AgentOS.verification.contracts import contracts

ALLOWED_SOURCE_STATUSES = {"AVAILABLE", "AVAILABLE_WITH_REDACTIONS", "UNDER_REVIEW"}
MAX_REFERENCES = 32
MAX_CONTEXT_BYTES = 32 * 1024


def _task_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in
            ("task_id", "goal", "status", "owner", "depends_on", "coop_task", "evidence",
             "source_refs", "targets", "owned_files", "acceptance")}


def _dependency_context(task: dict[str, Any], tasks: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    by_id = {row.get("task_id"): row for row in tasks}
    found, missing, pending = set(), [], list(task.get("depends_on") or ())
    while pending:
        task_id = pending.pop(0)
        if task_id in found:
            continue
        found.add(task_id)
        dependency = by_id.get(task_id)
        if dependency is None:
            missing.append(task_id)
        else:
            pending.extend(dependency.get("depends_on") or ())
    resolved = [_task_summary(by_id[task_id]) for task_id in by_id if task_id in found]
    return resolved, missing


def _memories(mission: dict[str, Any], task: dict[str, Any], store_root: str) -> dict:
    """只消费producer的精确scope查询；可选记忆异常不吞掉必要合同。"""
    scopes = list(dict.fromkeys(target["scope"] for target in task.get("targets", [])))
    if not scopes:
        return {"memories": [], "status": "NOT_REQUESTED", "problems": []}
    query = f"{mission.get('goal', '')} {task.get('goal', '')}"
    rows, problems, seen = [], [], set()
    partial = len(scopes) > 8
    for scope in scopes[:8]:
        try:
            from AgentOS.knowledge.memory.memory import query_memories

            result = query_memories(store_root, query, scope=scope, limit=3)
            partial = partial or result["status"] != "COMPLETE"
            problems.extend(result.get("problems", [])[:8])
            for fact in result["memories"]:
                if fact["memory_id"] not in seen:
                    seen.add(fact["memory_id"])
                    rows.append({**fact, "authoritative": False,
                                 "reason": "项目经验，不得当作验收要求"})
        except (AgentOSError, OSError, ValueError, TypeError, KeyError, ImportError) as exc:
            partial = True
            problems.append({"scope": scope, "code": "MEMORY_QUERY_UNAVAILABLE",
                             "error_type": type(exc).__name__})
    return {"memories": rows[:3], "status": "PARTIAL" if partial else "COMPLETE",
            "problems": problems[:8], "scope_truncated": len(scopes) > 8}


def _lessons(mission: dict[str, Any], task: dict[str, Any], store_root: str) -> dict:
    """具名scope的非权威经验；损坏记录只使经验通道降级。"""
    from AgentOS.evolution.lessons.lessons import query_lessons

    scopes = sorted({target["scope"] for target in task.get("targets", [])})
    if not scopes:
        return {"lessons": [], "status": "NOT_REQUESTED", "problems": []}
    query = f"{mission.get('goal', '')} {task.get('goal', '')}"
    rows, problems, seen = [], [], set()
    partial = len(scopes) > 8
    for scope in scopes[:8]:
        try:
            result = query_lessons(store_root, query, scope=scope, limit=3)
        except (OSError, ValueError, AgentOSError) as exc:
            partial = True
            problems.append({"scope": scope, "code": "LESSON_QUERY_FAILED", "reason": str(exc)[:200]})
            continue
        partial = partial or result["status"] != "COMPLETE"
        problems.extend(result.get("problems", [])[:8])
        for item in result["lessons"]:
            if item["lesson_id"] not in seen:
                seen.add(item["lesson_id"])
                rows.append({**item, "authoritative": False})
    return {"lessons": rows[:3], "status": "PARTIAL" if partial else "COMPLETE",
            "problems": problems[:8], "scope_truncated": len(scopes) > 8}


def _decisions(mission: dict[str, Any], store_root: str) -> list[dict]:
    """本 Mission 名下已接受的正式决策：这是「为什么这样改」的权威，可被取代。"""
    from AgentOS.deliberation.decisions import decisions

    rows = []
    for row in decisions.list_decisions(store_root):
        if row.get("mission_id") and row.get("mission_id") != mission.get("mission_id"):
            continue
        if row.get("status") != "ACCEPTED":
            continue
        rows.append({key: row.get(key) for key in
                     ("decision_id", "question", "target", "alternatives", "impact",
                      "status", "change_level")})
        rows[-1]["authoritative"] = True
    return rows[:5]


def _select_edges(mission: dict, task: dict, dependencies: list[dict],
                  repo_root: Path, project: dict) -> tuple[list[dict], dict]:
    """只选择直接路径/符号或验收具名关联；不沿已选 Edge 递归扩图。"""
    candidates = mission.get("edges", [])
    rows = [task, *dependencies]
    acceptance_text = json.dumps([row.get("acceptance") for row in rows], ensure_ascii=False)
    named = {edge.get("edge_id") for edge in candidates if isinstance(edge, dict)
             and isinstance(edge.get("edge_id"), str) and edge["edge_id"]
             and re.search(r"(?<![A-Za-z0-9_.:-])" + re.escape(edge["edge_id"])
                           + r"(?![A-Za-z0-9_.:-])", acceptance_text)}
    selection = {"mode": "TASK_DIRECT", "status": "COMPLETE",
                 "total_count": len(candidates), "selected_count": 0,
                 "deferred_count": 0, "deferred_reasons": {}, "unresolved": [],
                 "boundary": "只核对当前任务及依赖的直接关联；未展开不等于无关或运行覆盖。"}
    if not named and not any(row.get("targets") or row.get("owned_files") for row in rows):
        selection.update(mode="LEGACY_MISSION", status="UNSCOPED",
                         selected_count=sum(isinstance(edge, dict) for edge in candidates),
                         boundary="旧任务无目标、写域或具名Edge验收，兼容全部Mission边；未证明Task相关性。")
        return candidates, selection

    owned, references = [], []

    def location(ref):
        return (str(reference_path(repo_root, ref)), ref.partition("::")[2])

    for row in rows:
        for path in row.get("owned_files") or []:
            try:
                owned.append(location(path)[0])
            except (AgentOSError, OSError, ValueError) as exc:
                selection["unresolved"].append({"task_id": row.get("task_id"),
                                                 "ref": path, "reason": str(exc)})
        knowledge_rows = (project.get("targets", []) if row is task else
                          [{"ref": target["ref"], "knowledge": lookup_project_knowledge(
                              repo_root, target["ref"], target["scope"])}
                           for target in row.get("targets") or []])
        for target in knowledge_rows:
            knowledge = target["knowledge"]
            if knowledge["status"] != "RESOLVED":
                selection["unresolved"].append({"task_id": row.get("task_id"),
                                                 "ref": target["ref"],
                                                 "reason": knowledge["status"]})
            for binding in knowledge["authorities"]:
                if binding["fact_type"] not in {"evidence", "work", "handoff", "reference"}:
                    references.append(location(binding["target_ref"]))
    selected = []
    for edge in candidates:
        reason = "NO_DIRECT_MATCH"
        if not isinstance(edge, dict):
            reason = "INVALID_EDGE"
        elif edge.get("edge_id") in named:
            selected.append(edge)
            continue
        else:
            endpoints = []
            for side in ("producer", "consumer"):
                try:
                    endpoints.append(location(edge.get(side, "")))
                except (AgentOSError, OSError, ValueError) as exc:
                    reason = "UNRESOLVED_ENDPOINT"
                    selection["unresolved"].append({"edge_id": edge.get("edge_id"),
                                                     "side": side, "ref": edge.get(side),
                                                     "reason": str(exc)})
            if any(any(paths_overlap(path, endpoint[0]) for path in owned)
                   or any(ref[0] == endpoint[0] and (not ref[1] or ref[1] == endpoint[1])
                          for ref in references) for endpoint in endpoints):
                selected.append(edge)
                continue
        selection["deferred_reasons"][reason] = selection["deferred_reasons"].get(reason, 0) + 1
    selection.update(selected_count=len(selected), deferred_count=len(candidates) - len(selected))
    if selection["unresolved"] or any(reason != "NO_DIRECT_MATCH" for reason in selection["deferred_reasons"]):
        selection["status"] = "PARTIAL" if selected else "UNKNOWN"
    return selected, selection


def _edge_context(mission: dict[str, Any], repo_root: Path, store_root: str) -> tuple[list[dict], list[dict]]:
    edges, code_locations = [], []
    for edge in mission.get("edges", []):
        if not isinstance(edge, dict):
            continue
        row = {key: edge.get(key) for key in
               ("edge_id", "producer", "consumer", "contract", "owner", "status")}
        contract_ref = edge.get("contract")
        contract_view = contracts.resolve(contract_ref or "", store_root)
        if contract_view.get("registered"):
            definition = contracts.get(contract_view["name"], contract_view["version"], store_root)
            row["contract_definition"] = {
                "version": definition["version"],
                "definition_sha256": definition["definition_sha256"],
                "fields": definition["fields"],
                "description": definition.get("description", ""),
            }
        else:
            row["contract_status"] = {"status": "UNREGISTERED",
                                       "reason": contract_view.get("reason", "")}
        edges.append(row)
        for side in ("producer", "consumer"):
            anchor = edge.get(side, "")
            if not anchor:
                continue
            state, detail = anchor_state(anchor, str(repo_root))
            code_locations.append({"edge_id": edge.get("edge_id"), "side": side,
                                   "anchor": anchor, "state": state, "detail": detail})
    return edges, code_locations


def select_context_hits(hits: list[dict], *, limit: int = 5) -> list[dict]:
    """候选在权威/权限过滤后执行轻量MMR，不替代必要合同装配。"""
    unique = {}
    for hit in hits:
        unique.setdefault((hit.get("origin"), hit.get("id")), hit)
    # 当前权威先于候选；相似度不能让非权威片段挤掉现行权威引用。
    pool = sorted(unique.values(), key=lambda row: not bool(row.get("authoritative")))
    terms = [set(re.findall(r"[a-z0-9_]+|[一-鿿]", str(row.get("title", "")).lower()
                            + " " + str(row.get("snippet", "")).lower())) for row in pool]
    chosen, selected = [], []
    while len(chosen) < min(limit, len(pool)):
        def marginal(i):
            similarity = max((len(terms[i] & terms[j]) / max(1, len(terms[i] | terms[j]))
                              for j in chosen), default=0)
            return bool(pool[i].get("authoritative")), 0.65 / (1 + i) - 0.35 * similarity
        i = max((i for i in range(len(pool)) if i not in chosen), key=marginal)
        chosen.append(i)
        selected.append(pool[i])
    return selected


def _scope_retrieval(query: str, store_root: str, repo_root: Path, scope: str,
                     limit: int, knowledge_socket: str) -> tuple[dict, dict]:
    """固定域共享服务是显式增强；失败只回到同scope lexical，不自动载模型。"""
    service_scan = {"status": "NOT_REQUESTED"}
    if knowledge_socket:
        try:
            from AgentOS.knowledge.retrieval import service

            partitions = ["canonical", "source", "work"]
            description = service.request(knowledge_socket, action="status")
            server_id = service.validate_binding(description, repo_root=repo_root,
                root=store_root, scope=scope, partitions=partitions)
            response = service.request(knowledge_socket, query, limit=limit,
                                       expected_server_id=server_id, timeout_seconds=120)
            if response.get("status") != "OK" or response.get("server_id") != server_id:
                raise ValueError("shared service query failed or instance changed")
            result = response["result"]
            if not isinstance(result, dict) or not isinstance(result.get("hits"), list):
                raise TypeError("shared service response is malformed")
            return result, {"status": "COMPLETE", "scope": scope,
                            "server_id": server_id, "execution_mode": response.get("execution_mode")}
        except (AgentOSError, OSError, ValueError, KeyError, TypeError, ImportError) as exc:
            service_scan = {"status": "UNAVAILABLE", "scope": scope,
                            "error_type": type(exc).__name__, "fallback": "same_scope_lexical"}
    return retrieval.search(query, store_root, repo_root=repo_root, scope=scope,
                            limit=limit, method="lexical"), service_scan


def _retrieved_context(mission: dict[str, Any], task: dict[str, Any], store_root: str,
                       repo_root: Path, *, max_hits: int = 5,
                       knowledge_socket: str = "") -> tuple[list[dict], list[dict], dict]:
    query = f"{mission.get('goal', '')} {task.get('goal', '')}".strip()
    if not query:
        return [], [], {"status": "NOT_RUN", "reason": "mission/task goal is empty"}
    targets = task.get("targets") or []
    if targets:
        scopes = list(dict.fromkeys(target["scope"] for target in targets))
        results = [_scope_retrieval(query, store_root, repo_root, scope,
                                   min(50, max(10, max_hits * 2)), knowledge_socket)
                   for scope in scopes[:8]]
        candidates = [hit for result, _ in results for hit in result["hits"]]
        scans = [result.get("project_index", {}) for result, _ in results]
        services = [service_scan for _, service_scan in results]
        scan = {"status": "COMPLETE" if len(scopes) <= 8 and all(
            row.get("index_status") == "COMPLETE" for row in scans) and all(
            row["status"] != "UNAVAILABLE" for row in services) else "PARTIAL",
            "projects": scans, "services": services, "scope_truncated": len(scopes) > 8}
    else:
        # 旧无目标任务仍使用明确登记来源，不隐式扫描项目。
        result = retrieval.search(query, store_root, limit=10, method="hybrid")
        candidates, scan = result["hits"], result["source_scan"]
    hits = []
    for hit in select_context_hits(candidates, limit=max_hits):
        row = {key: hit.get(key) for key in
               ("origin", "id", "title", "citation", "score", "vector_score",
                "graph_score", "graph_edges", "authoritative", "authority_owner",
                "target_ref", "scope", "fact_type", "revision", "partition", "workspace")}
        if hit.get("target_ref"):
            expand_argv = ["knowledge", "expand", hit["target_ref"]]
            if hit.get("scope"):
                expand_argv.extend(["--scope", hit["scope"]])
            row["next_action"] = shlex.join(expand_argv)
        if hit.get("origin") == "knowledge.sources":
            try:
                status = source_mod.status(store_root, hit["id"])
                row["source_status"] = status["status"]
                row["source_detail"] = status.get("detail", "")
            except (AgentOSError, OSError, ValueError) as exc:
                row["source_status"] = "UNKNOWN"
                row["source_detail"] = f"来源状态无法现读：{type(exc).__name__}"
        hits.append(row)
    failures = [hit for hit in hits if hit.get("origin") == "evolution.incidents"]
    return hits, failures, scan


def build_task_context(mission: dict[str, Any], task: dict[str, Any], *,
                       repo_root: str | Path, store_root: str = "",
                       budget_bytes: int = MAX_CONTEXT_BYTES, max_hits: int = 5,
                       knowledge_socket: str = "") -> dict[str, Any]:
    """Assemble bounded Mission/Task facts, source provenance, contracts and code anchors.

    Similarity hits are candidates only; CAP claims are not copied into requirements, and
    retrieval status never implies semantic approval.
    """
    if (isinstance(budget_bytes, bool) or not isinstance(budget_bytes, int)
            or not 4096 <= budget_bytes <= MAX_CONTEXT_BYTES):
        raise ValueError(f"budget_bytes must be an integer in 4096..{MAX_CONTEXT_BYTES}")
    if isinstance(max_hits, bool) or not isinstance(max_hits, int) or not 1 <= max_hits <= 25:
        raise ValueError("max_hits must be an integer in 1..25")
    if not isinstance(knowledge_socket, str):
        raise TypeError("knowledge_socket must be an explicit socket path string")
    root = Path(repo_root)
    tasks = mission.get("tasks", [])
    if not isinstance(tasks, list):
        raise ValueError("mission.tasks must be a list")
    dependencies, unresolved_dependencies = _dependency_context(task, tasks)
    refs = []
    for row in [task, *dependencies]:
        for ref in row.get("source_refs", []) or ():
            if isinstance(ref, str):
                refs.append({"source_id": ref})
            elif isinstance(ref, dict) and isinstance(ref.get("source_id"), str):
                refs.append(ref)
            else:
                raise ValueError("each source reference must be an ID or contain source_id")
    if len(refs) > MAX_REFERENCES:
        raise ValueError(f"at most {MAX_REFERENCES} source references are allowed")
    unique = {}
    for ref in refs:
        unique[(ref["source_id"], ref.get("chunk_id"))] = ref
    refs = list(unique.values())
    if len(refs) > MAX_REFERENCES:
        raise ValueError(f"at most {MAX_REFERENCES} source references are allowed")

    sources = {}
    registry_problem = ""
    if refs:
        try:
            # CAP 适配器拥有路径解析；无显式来源时不默认读取历史来源台账。
            registry = cap_mod.registry(str(root))
            if registry["available"]:
                sources = {row["source_id"]: row for row in registry["sources"]
                           if row.get("source_id")}
            else:
                registry_problem = registry.get("reason") or "CAP 来源注册表不可用；来源状态未知"
        except (AgentOSError, OSError, ValueError) as exc:
            registry_problem = f"CAP 注册表不可读：{type(exc).__name__}"

    resolved, unresolved = [], []
    for ref in refs:
        source_id = ref["source_id"]
        source = sources.get(source_id)
        if source is None:
            unresolved.append({"source_id": source_id, "chunk_id": ref.get("chunk_id"),
                               "status": "REGISTRY_UNAVAILABLE" if registry_problem else "UNREGISTERED",
                               "reason": registry_problem or "source_id 未登记", "authoritative": False})
            continue
        status = source.get("status", "UNKNOWN")
        chunk_id = ref.get("chunk_id")
        chunk = None
        if chunk_id is not None:
            if not isinstance(chunk_id, str) or not chunk_id.strip():
                unresolved.append({"source_id": source_id, "chunk_id": chunk_id,
                                   "status": "CHUNK_UNRESOLVED",
                                   "reason": "chunk_id 必须是非空字符串", "authoritative": False})
                continue
            try:
                chunk = cap_mod.read_chunk(str(root), source_id, chunk_id)
            except (AgentOSError, OSError, ValueError) as exc:
                unresolved.append({"source_id": source_id, "chunk_id": chunk_id,
                                   "status": "CHUNK_UNRESOLVED",
                                   "reason": f"CAP chunk 无法解析：{exc}", "authoritative": False})
                continue
            if not chunk["sha_verified"]:
                unresolved.append({"source_id": source_id, "chunk_id": chunk_id,
                                   "status": "CHUNK_HASH_MISMATCH",
                                   "reason": "CAP chunk 内容哈希与索引不一致",
                                   "authoritative": False})
                continue
        row = {"source_id": source_id, "chunk_id": chunk_id,
               "status": status, "status_known": status in ALLOWED_SOURCE_STATUSES,
               "role": source.get("role"), "archive": source.get("archive"),
               "authoritative": False, "usable_as_requirement": False,
               "reason": "来源存在不等于语义审阅或决策批准"}
        if chunk is not None:
            row["chunk_verified"] = True
            row["chunk_sha256"] = chunk["sha256"]
        resolved.append(row)

    project = build_project_context(root, task["targets"]) if "targets" in task else {}
    selected_edges, edge_selection = _select_edges(mission, task, dependencies, root, project)
    edge_context, code_locations = _edge_context({"edges": selected_edges}, root, store_root)
    edge_selection["unresolved_dependencies"] = unresolved_dependencies
    edge_selection["unresolved_anchor_count"] = sum(
        row["state"] != "RESOLVED" for row in code_locations)
    if (unresolved_dependencies or edge_selection["unresolved_anchor_count"]) and edge_selection["mode"] == "TASK_DIRECT":
        edge_selection["status"] = "PARTIAL" if selected_edges else "UNKNOWN"
    try:
        relevant_knowledge, known_failures, retrieval_scan = _retrieved_context(
            mission, task, store_root, root, max_hits=max_hits, knowledge_socket=knowledge_socket)
    except (AgentOSError, OSError, ValueError, KeyError, TypeError, ImportError) as exc:
        relevant_knowledge, known_failures = [], []
        retrieval_scan = {"status": "UNAVAILABLE", "error_type": type(exc).__name__}
    lesson_query = _lessons(mission, task, store_root)
    memory_query = _memories(mission, task, store_root)
    try:
        decisions = _decisions(mission, store_root)
        decision_scan = {"status": "COMPLETE"}
    except (AgentOSError, OSError, ValueError, KeyError, TypeError, ImportError) as exc:
        decisions = []
        decision_scan = {"status": "UNAVAILABLE", "error_type": type(exc).__name__}
    context = {
        "schema": "agentos/task-context/v1",
        "mission": {key: mission.get(key) for key in
                    ("mission_id", "goal", "scope", "constraints", "acceptance")},
        "task": _task_summary(task),
        "dependencies": dependencies,
        "unresolved_dependencies": unresolved_dependencies,
        "edges": edge_context,
        "edge_selection": edge_selection,
        "relevant_code_locations": code_locations,
        "relevant_knowledge": relevant_knowledge,
        "retrieval_scan": retrieval_scan,
        "known_failures": known_failures,
        "blocking_dissents": [{key: dissent.get(key) for key in
                                ("dissent_id", "target", "claim", "severity", "status")}
                               for dissent in mission.get("dissents", [])
                               if isinstance(dissent, dict) and dissent.get("status") == "OPEN"
                               and dissent.get("severity") == "blocking"],
        "source_refs": resolved,
        "unresolved_sources": unresolved,
        "memories": memory_query["memories"],
        "memory_scan": {key: value for key, value in memory_query.items() if key != "memories"},
        "lessons": lesson_query["lessons"],
        "lesson_scan": {key: value for key, value in lesson_query.items() if key != "lessons"},
        "decisions": decisions,
        "decision_scan": decision_scan,
        "requirements": [],
        "boundary": "CAP source existence and retrieval are not semantic approval; hidden content is not reconstructed.",
    }
    if "targets" in task:
        context["project_knowledge"] = project
        work_refs = []
        for target in context["project_knowledge"]["targets"]:
            subjects = target["knowledge"]["subjects"]
            work_refs.extend([subject["ref"] for subject in subjects] or [target["ref"]])
        context["related_work"] = [
            {"subject_ref": ref, "work": lookup_work(root, ref)}
            for ref in dict.fromkeys(work_refs)]
    knowledge_updates = []
    by_id = {row.get("task_id"): row for row in tasks}
    for row in [task, *(by_id[dep["task_id"]] for dep in dependencies)]:
        execution = row.get("execution") or {}
        result = execution.get("last_result")
        result = result if isinstance(result, dict) else {}
        # 客户端适配器保存完整 TaskResult；普通调用者也可直接存知识变更字段。
        payload = result.get("result") if isinstance(result.get("result"), dict) else result
        changes = row.get("knowledge_changes", payload.get("knowledge_changes"))
        if "knowledge_changes" in row or "last_result" in execution:
            knowledge_updates.append({"task_id": row.get("task_id"),
                                      **validate_changes(root, changes)})
    if knowledge_updates:
        context["knowledge_changes"] = knowledge_updates
    deferred = []
    context["context_budget"] = {"preferred_bytes": budget_bytes, "max_hits": max_hits,
                                 "deferred": deferred, "expand_on_demand": True}

    def context_size():
        return len(json.dumps(context, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    # 软预算先退回文档引用，不截取安全约束/契约文本或丢弃显式来源。
    project = context.get("project_knowledge") or {}
    for document in reversed(project.get("documents", [])):
        if context_size() <= budget_bytes:
            break
        if "text" in document:
            document.pop("text")
            document.update(status="DEFERRED", next_action="按 ref 显式读取完整现行文档。")
            project["document_text_bytes"] = sum(
                len(row.get("text", "").encode("utf-8")) for row in project["documents"])
            deferred.append(document["ref"])
    for item in reversed(context.get("related_work", [])):
        if context_size() > budget_bytes and item["work"].get("matches"):
            item["work"] = {"status": "DEFERRED", "query": item["subject_ref"],
                            "next_action": "按 query 调用 lookup work 查询公开工作包指针。"}
            deferred.append(f"related_work:{item['subject_ref']}")
    for key in ("relevant_knowledge", "known_failures", "memories", "lessons"):
        if context_size() > budget_bytes and context[key]:
            deferred.append(key)
            context[key] = []
    size = context_size()
    if size > budget_bytes:
        raise ValueError(f"Task Context Capsule is {size} bytes; limit is {budget_bytes}; "
                         "required facts were not truncated; narrow explicit scope or load references directly")
    return context
