"""Read-only, reproducible coverage metrics over a Mission record."""
from __future__ import annotations

from collections.abc import Mapping
from types import SimpleNamespace

from AgentOS.core import persistence
from AgentOS.reality.code_analysis.anchors import ABSENT, RESOLVED, anchor_state
from AgentOS.reality.dependency_graph import graph as dependency_graph
from AgentOS.reality.runtime_tracing import latest_consumption_state, latest_valid_consumption
from AgentOS.verification.contracts import contracts
from AgentOS.verification.evidence import evidence as evidence_mod
from AgentOS.verification.integration import integration


def _metric(total: int | None, covered: int = 0, *, source: str, unknown: str = "",
            vacuous: bool = False) -> dict:
    """空分母默认 `UNKNOWN`（⛔ 0/0 不是 100%）；只有登记过的真空豁免才传 `vacuous=True`。"""
    if total is None:
        return {"status": "UNKNOWN", "covered": None, "denominator": None,
                "coverage": None, "denominator_source": source, "reason": unknown}
    if total == 0 and not vacuous:
        return {"status": "UNKNOWN", "covered": covered, "denominator": 0,
                "coverage": None, "denominator_source": source,
                "reason": "empty denominator"}
    return {"status": "KNOWN", "covered": covered, "denominator": total,
            "coverage": (covered / total if total else 1.0),
            "denominator_source": source, "reason": ""}


def _rows(data: Mapping, name: str) -> list[Mapping] | None:
    value = data.get(name)
    if not isinstance(value, list) or any(not isinstance(row, Mapping) for row in value):
        return None
    return value


def _refs(row: Mapping, name: str) -> list[str] | None:
    value = row.get(name, [])
    if not isinstance(value, list) or any(not isinstance(ref, str) for ref in value):
        return None
    return value


def _coverage(states: list[bool | None], source: str) -> dict:
    denominator = len(states)
    covered = sum(state is True for state in states)
    unknown_count = sum(state is None for state in states)
    status = "UNKNOWN" if denominator == 0 or unknown_count == denominator else (
        "PARTIAL" if unknown_count else "KNOWN")
    known_count = denominator - unknown_count
    return {"status": status, "covered": covered, "denominator": denominator,
            "coverage": covered / denominator if denominator and not unknown_count else None,
            "known_coverage": covered / known_count if known_count else None,
            "unknown_count": unknown_count, "denominator_source": source,
            "reason": "empty denominator" if denominator == 0 else (
                f"{unknown_count} item(s) could not be determined" if unknown_count else "")}


def _edge_anchor_module(anchor: str, graph: Mapping) -> str | None:
    rel = anchor.split("::", 1)[0]
    return next((module for module, row in graph.get("modules", {}).items()
                 if row.get("path") == rel), None)


def _edge_implementation(edge: Mapping, repo_root: str, graph: Mapping | None) -> bool | None:
    try:
        states = [anchor_state(edge.get(side, ""), repo_root)[0]
                  for side in ("producer", "consumer")]
    except (OSError, TypeError, ValueError):
        return None
    if ABSENT in states:
        return False
    if any(state != RESOLVED for state in states) or graph is None:
        return None
    modules = graph.get("modules", {})
    producer = _edge_anchor_module(edge.get("producer", ""), graph)
    consumer = _edge_anchor_module(edge.get("consumer", ""), graph)
    if (not producer or not consumer
            or modules[producer].get("state") != dependency_graph.RESOLVED
            or modules[consumer].get("state") != dependency_graph.RESOLVED):
        return None
    connected, _reason = integration._connected(
        edge.get("producer", ""), edge.get("consumer", ""), graph)
    if connected == integration.CONNECTED:
        return True
    if connected == integration.DISCONNECTED:
        return False
    return None


def _new_edge_metrics(mission, edges, root: str, repo_root: str,
                      implementation_graph: Mapping | None) -> dict:
    data = mission.data if hasattr(mission, "data") else mission
    source = "Mission JSON edges[] (all declared edges; missing/empty is UNKNOWN)"
    if (not isinstance(edges, list) or not edges or any(
            not isinstance(row, Mapping) or not isinstance(row.get("edge_id"), str)
            or not row.get("edge_id") for row in edges)):
        unknown = _coverage([], source)
        unknown.update(status="UNKNOWN", covered=None, denominator=None, coverage=None,
                       unknown_count=None, reason="edges[] missing, malformed, or empty")
        return {key: dict(unknown, denominator_source=f"{source}; {key} criteria")
                for key in ("ownership_coverage", "implementation_coverage", "runtime_coverage")}

    ownership_states = []
    for edge in edges:
        fields_present = bool(
            isinstance(edge.get("owner"), str) and edge["owner"].strip()
            and isinstance(edge.get("why"), str) and edge["why"].strip()
            and isinstance(edge.get("exit_condition"), str) and edge["exit_condition"].strip())
        if not fields_present:
            ownership_states.append(False)
            continue
        contract_ref = edge.get("contract")
        if not isinstance(contract_ref, str) or not contract_ref.strip():
            ownership_states.append(False)
            continue
        try:
            resolved = contracts.resolve(contract_ref, root)
        except (OSError, ValueError, TypeError):
            ownership_states.append(None)
            continue
        ownership_states.append(bool(resolved.get("registered") and resolved.get("version")
                                     and resolved.get("definition_sha256")))

    graph = implementation_graph
    graph_problem = ""
    if graph is not None and graph.get("_unavailable"):
        graph_problem = "dependency graph unavailable"
        graph = None
    if graph is None and not graph_problem:
        if repo_root:
            try:
                graph = dependency_graph.build(repo_root)
            except (OSError, ValueError, TypeError, KeyError):
                graph_problem = "dependency graph unavailable"
        else:
            graph_problem = "repo_root not provided"
    implementation_states = [_edge_implementation(edge, repo_root, graph) for edge in edges]

    mission_id = getattr(mission, "mission_id", data.get("mission_id"))
    if not isinstance(mission_id, str) or not mission_id.strip():
        runtime_states = [None] * len(edges)
    else:
        runtime_states = []
        mission_view = mission if hasattr(mission, "mission_id") else SimpleNamespace(
            mission_id=mission_id, data=mission)
        for edge in edges:
            try:
                state, event, _problem = latest_consumption_state(
                    root, mission_id, edge["edge_id"])
                if state == "UNREADABLE":
                    runtime_state = None
                elif event is None:
                    runtime_state = False
                else:
                    valid, _ = latest_valid_consumption(root, mission_view, edge, repo_root)
                    runtime_state = valid is not None
            except (OSError, ValueError, TypeError, KeyError):
                runtime_state = None
            runtime_states.append(runtime_state)

    result = {}
    for key, states in (("ownership_coverage", ownership_states),
                        ("implementation_coverage", implementation_states),
                        ("runtime_coverage", runtime_states)):
        item = _coverage(states, f"{source}; {key} criteria")
        if key == "implementation_coverage" and graph_problem:
            item["reason"] = graph_problem
        result[key] = item
    return result


def mission_metrics(mission, *, root: str = "", repo_root: str = "",
                    implementation_graph: Mapping | None = None) -> dict:
    """Summarize a Mission object or its JSON mapping without mutating it.

    Coverage is structural presence only; it is not a quality judgment, ranking,
    completion verdict, or inference that a tool invocation passed a test.
    """
    data = mission.data if hasattr(mission, "data") else mission
    if not isinstance(data, Mapping):
        raise TypeError("mission must be a Mission or mapping")
    root = persistence.store_root(root)

    acceptance = _rows(data, "acceptance")
    tasks = _rows(data, "tasks")
    edges = _rows(data, "edges")
    evidence = _rows(data, "evidence")
    metrics = {}
    metrics.update(_new_edge_metrics(mission, edges, root, repo_root, implementation_graph))
    evidence_ids_valid = evidence is not None and all(
        isinstance(row.get("id"), str) and row.get("id") for row in evidence)
    if acceptance is not None and evidence_ids_valid and all(
            isinstance(row.get("id"), str) and row.get("id") for row in acceptance):
        accepted, malformed = set(), False
        for row in evidence:
            refs = _refs(row, "accepts")
            if refs is None:
                malformed = True
                break
            # 与 `finalize_gaps` 同一口径：只有通过的读数才算覆盖（旧记录按历史口径）。
            if (row.get("outcome") or "LEGACY") in ("PASS", "LEGACY"):
                accepted.update(refs)
        if malformed:
            metrics["e2e"] = _metric(None, source="Mission JSON acceptance[] + evidence[].accepts[]",
                                     unknown="acceptance evidence links are malformed")
        else:
            metrics["e2e"] = _metric(len(acceptance), sum(
                str(row.get("id")) in accepted for row in acceptance),
                source=("Mission JSON acceptance[]; linked by evidence[].accepts[] whose "
                        "outcome is PASS (legacy rows without outcome count by history)"))
    else:
        metrics["e2e"] = _metric(None, source="Mission JSON acceptance[] + evidence[]",
                                 unknown="acceptance or evidence source missing/malformed")

    owner = data.get("owner")
    task_owners_valid = tasks is not None and all(
        row.get("owner") is None or isinstance(row.get("owner"), Mapping) for row in tasks)
    if tasks is not None and isinstance(owner, Mapping) and task_owners_valid:
        metrics["owner"] = _metric(1 + len(tasks), int(bool(owner.get("agent"))) + sum(
            bool((row.get("owner") or {}).get("agent")) for row in tasks),
            source="Mission owner plus Mission JSON tasks[]")
    else:
        metrics["owner"] = _metric(None, source="Mission owner plus Mission JSON tasks[]",
                                    unknown="owner/tasks source missing or malformed")

    valid_evidence = {str(row["id"]) for row in evidence if isinstance(row.get("id"), str)} \
        if evidence is not None else set()
    if edges is not None and edges and evidence_ids_valid:
        covered = 0
        malformed = False
        for row in edges:
            refs = _refs(row, "evidence")
            if refs is None:
                malformed = True
                break
            covered += int(row.get("status") == "VERIFIED" and bool(refs)
                           and all(ref in valid_evidence for ref in refs))
        metrics["edge"] = _metric(None if malformed else len(edges), 0 if malformed else covered,
                                  source="Mission JSON edges[] + evidence[].id",
                                  unknown="edge evidence references are malformed" if malformed else "")
    else:
        metrics["edge"] = _metric(None, source="Mission JSON edges[] + evidence[]",
                                  unknown="edges denominator is empty/malformed or evidence is missing/malformed")

    if tasks is not None and evidence_ids_valid:
        covered = 0
        malformed = False
        for row in tasks:
            refs = _refs(row, "evidence")
            if refs is None:
                malformed = True
                break
            covered += int(row.get("status") == "DONE" and bool(refs)
                           and all(ref in valid_evidence for ref in refs))
        metrics["task"] = _metric(None if malformed else len(tasks), 0 if malformed else covered,
                                  source="Mission JSON tasks[] + evidence[].id",
                                  unknown="task evidence references are malformed" if malformed else "")
    else:
        metrics["task"] = _metric(None, source="Mission JSON tasks[] + evidence[]",
                                  unknown="tasks or evidence source missing/malformed")

    if edges is not None and tasks is not None and evidence_ids_valid:
        refs, malformed = set(), False
        for row in evidence:
            acceptance_refs = _refs(row, "accepts")
            if acceptance_refs is None:
                malformed = True
                break
            if acceptance_refs and isinstance(row.get("id"), str):
                refs.add(row["id"])
        for row in [*edges, *tasks]:
            row_refs = _refs(row, "evidence")
            if row_refs is None:
                malformed = True
                break
            refs.update(row_refs)
        metrics["evidence"] = _metric(None if malformed else len(refs),
                                      0 if malformed else sum(ref in valid_evidence for ref in refs),
                                      source="distinct evidence IDs referenced by acceptance, tasks, and edges",
                                      unknown="evidence references are malformed" if malformed else "",
                                      vacuous=True)
    else:
        metrics["evidence"] = _metric(None, source="Mission acceptance/tasks/edges/evidence arrays",
                                      unknown="one or more reference-source arrays are missing/malformed")
    return {"metrics": metrics,
            "interpretation": "process coverage only; not agent ranking or acceptance verdict"}


def render_report(mission, *, root: str = "", repo_root: str = "") -> str:
    """Render stable plain-text summary from :func:`mission_metrics`."""
    report = mission_metrics(mission, root=root, repo_root=repo_root)
    lines = ["AgentOS Mission coverage (process indicators; not a verdict)"]
    for name, item in report["metrics"].items():
        if item["status"] == "UNKNOWN":
            value = f"UNKNOWN — {item['reason']}"
        elif item["status"] == "PARTIAL":
            known = item["denominator"] - item["unknown_count"]
            value = (f"PARTIAL known={item['covered']}/{known}"
                     f"; unknown_count={item['unknown_count']}")
        else:
            value = f"{item['covered']}/{item['denominator']} ({item['coverage']:.1%})"
        lines.append(f"{name}: {value}; denominator: {item['denominator_source']}")
    return "\n".join(lines)
