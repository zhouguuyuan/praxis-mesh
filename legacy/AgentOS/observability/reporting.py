"""综合报告：把各域的**只读读数**拼成一张表，⛔ 不下判决、不做排名。

⭐ 用户设计 §3.9 `reporting/`：回答「现在哪里卡住、代价花在哪」。
每个数字都写清分母与来源；拿不到的写 `UNKNOWN` 而不是 0（⛔ 0 会被读成「没有」）。
"""
from __future__ import annotations

from AgentOS.core import persistence
from AgentOS.evolution import incidents as incident_mod
from AgentOS.evolution.postmortems import postmortems
from AgentOS.evolution.regression_cases import regression_cases
from AgentOS.governance.policies import policies
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.observability import metrics as metrics_mod
from AgentOS.reality.dependency_graph import graph as dependency_graph
from AgentOS.observability import ownership as ownership_view
from AgentOS.observability import telemetry
from AgentOS.verification.acceptance import acceptance

UNKNOWN = "UNKNOWN"


def _mission_row(mission, root: str, repo_root: str, live_ids, live_note: str,
                 implementation_graph=None) -> dict:
    # 与 finalize 同口径；⛔ 同一 Mission 不得在同一个 payload 里既「0 缺口」又「假完成」。
    gaps = acceptance.finalize_gaps(mission, repo_root, runtime_root=root)
    coverage = metrics_mod.mission_metrics(
        mission, root=root, repo_root=repo_root,
        implementation_graph=implementation_graph)["metrics"]
    return {"mission_id": mission.mission_id, "status": mission.status,
            "owner_liveness": ownership_view.owner_liveness(
                mission.data, live_ids or set(), available=not live_note,
                note=live_note)["status"],
            "gaps": len(gaps),
            "gap_kinds": sorted({gap.get("kind", "") for gap in gaps}),
            "edge_coverage": coverage.get("edge", {}).get("coverage"),
            "task_coverage": coverage.get("task", {}).get("coverage"),
            "e2e_coverage": coverage.get("e2e", {}).get("coverage"),
            "ownership_coverage": coverage.get("ownership_coverage"),
            "implementation_coverage": coverage.get("implementation_coverage"),
            "runtime_coverage": coverage.get("runtime_coverage"),
            "acceptance_covered": coverage.get("e2e", {}).get("covered"),
            "acceptance_denominator": coverage.get("e2e", {}).get("denominator")}


def _rate(numerator: int, denominator: int, source: str, note: str = "") -> dict:
    if denominator <= 0:
        return {"status": UNKNOWN, "numerator": None, "denominator": denominator,
                "rate": None, "source": source, "reason": "empty denominator"}
    return {"status": "KNOWN", "numerator": numerator, "denominator": denominator,
            "rate": numerator / denominator, "source": source, "reason": note}


def _handoff_failure_rate(root: str) -> dict:
    events = [row for row in telemetry.tail(root, limit=telemetry.MAX_TAIL)
              if row.get("event") == "agentos.command"
              and isinstance(row.get("attributes"), dict)
              and row["attributes"].get("cmd") == "handoff"]
    known = [row for row in events if isinstance(row.get("exit_code"), int)]
    failures = sum(row["exit_code"] != 0 for row in known)
    return {"status": UNKNOWN, "rate": None, "observed_attempts": len(events),
            "observed_nonzero_exits": failures,
            "unknown_exit_count": len(events) - len(known),
            "source": "recent AgentOS CLI telemetry",
            "reason": "telemetry cannot distinguish operational handoffs from tests/probes; "
                      "native coop handoffs are also excluded",
            "sampling_note": f"最近最多 {telemetry.MAX_TAIL} 条；仅为诊断计数，不是失败率"}


def _process_audit(missions, rows, incidents, root: str, repo_root: str) -> dict:
    """Expose process signals without ranking agents or inventing missing denominators."""
    total = len(rows)
    done_pairs = [(mission, row) for mission, row in zip(missions, rows)
                  if row["status"] == "DONE"]
    done = len(done_pairs)
    done_gaps = [acceptance.finalize_gaps(
        mission, repo_root or persistence.REPO_ROOT, runtime_root=root)
        for mission, _row in done_pairs]
    delivered = sum(not gaps for gaps in done_gaps)
    false_done = sum(bool(gaps) for gaps in done_gaps)
    stale_kinds = {"evidence-stale", "edge-runtime-evidence-invalid"}
    stale_only_count = sum(bool(gaps) and all(g.get("kind") in stale_kinds for g in gaps)
                           for gaps in done_gaps)
    substantive_gap_count = sum(any(g.get("kind") not in stale_kinds for g in gaps)
                                for gaps in done_gaps)
    acceptance_covered = [row["acceptance_covered"] for row in rows]
    acceptance_total = [row["acceptance_denominator"] for row in rows]
    edge_arrays = [mission.data.get("edges") for mission in missions]
    valid_edges = bool(edge_arrays) and all(isinstance(edges, list) for edges in edge_arrays)
    valid_edges = valid_edges and all(
        isinstance(edge, dict) for edges in edge_arrays for edge in edges)
    # 零条 Edge 不是「依赖全部有主」：没有分母就没法说 0 条无主。
    valid_edges = valid_edges and any(edge_arrays)
    if valid_edges:
        edges = [edge for group in edge_arrays for edge in group]
        unowned = sum(not str(edge.get("owner") or "").strip() for edge in edges)
        dependency_count = {"status": "KNOWN", "count": unowned,
                            "denominator": len(edges),
                            "source": "Mission edges[].owner",
                            "reason": ""}
    else:
        dependency_count = {"status": UNKNOWN, "count": None, "denominator": None,
                            "source": "Mission edges[].owner",
                            "reason": "no declared edges; empty set is not a 0 count"}
    evidence_source = "Mission acceptance[] explicitly linked by evidence[].accepts[]"
    if all(isinstance(value, int) for value in (*acceptance_covered, *acceptance_total)):
        covered = sum(acceptance_covered)
        required = sum(acceptance_total)
        evidence_rate = _rate(covered, required, evidence_source)
    else:
        evidence_rate = {"status": UNKNOWN, "numerator": None, "denominator": None,
                         "rate": None, "source": evidence_source,
                         "reason": "one or more Mission acceptance evidence sources are unknown"}
    closed = [row for row in incidents if row.get("status") == "CLOSED"]
    false_rate_dict = _rate(
        false_done, done, "DONE Missions with current finalize gaps / DONE Missions",
        f"当前可观察的 DONE-with-gaps 共 {false_done} 个（其中 {stale_only_count} 个仅为版本前进后的待回归状态 evidence-stale，实质缺口任务 {substantive_gap_count} 个）" if done else "仅表示当前可观察的 DONE-with-gaps，不推断历史因果")
    false_rate_dict["stale_only_count"] = stale_only_count
    false_rate_dict["substantive_gap_count"] = substantive_gap_count
    return {
        "end_to_end_completion_rate": _rate(
            delivered, total, "Mission records; DONE and zero current finalize gaps"),
        "false_completion_rate": false_rate_dict,
        "regression_needed": {
            "status": "KNOWN" if done else UNKNOWN,
            "count": stale_only_count,
            "denominator": done,
            "rate": (stale_only_count / done) if done else None,
            "source": "DONE Missions whose current finalize gaps are exclusively evidence-stale / runtime-evidence-invalid",
            "reason": "代码库 HEAD 前进后需重新运行回归并 amend 证据的已交付任务",
        },
        "unowned_dependency_count": dependency_count,
        "handoff_failure_rate": _handoff_failure_rate(root),
        "reopened_issue_rate": {"status": "NOT_APPLICABLE" if closed else UNKNOWN,
                                 "rate": None, "denominator": len(closed),
                                 "source": "incident state machine",
                                 "reason": "CLOSED 为终态；复发需新建 incident" if closed else "无 CLOSED incident"},
        "evidence_coverage": evidence_rate,
        "process_overhead": {"status": UNKNOWN, "value": None,
                              "source": "telemetry duration without task wall-time denominator",
                              "reason": "不能把 AgentOS 命令耗时冒充流程总开销"},
        "recovery_time": {"status": UNKNOWN, "value": None,
                           "source": "checkpoint timestamps without actual resume event",
                           "reason": "checkpoint 保存时间不等于恢复完成时间"},
        "boundary": "仅供流程改进；未知保持 UNKNOWN，不对 Agent 排名，不作验收判决。",
    }


def report(root: str = "", repo_root: str = "", *, live_ids=None,
           live_note: str = "") -> dict:
    missions = [Mission.load(root, mission_id)
                for mission_id in persistence.list_missions(root)]
    implementation_graph = None
    if repo_root and any(mission.data.get("edges") for mission in missions):
        try:
            implementation_graph = dependency_graph.build(repo_root)
        except (OSError, ValueError, TypeError, KeyError):
            implementation_graph = {"_unavailable": True}
    rows = [_mission_row(mission, root, repo_root, live_ids, live_note,
                         implementation_graph)
            for mission in missions]
    incidents = incident_mod.list_incidents(root)
    incident_counts: dict[str, int] = {}
    for row in incidents:
        incident_counts[row.get("status", "?")] = incident_counts.get(row.get("status", "?"), 0) + 1
    closed = [row for row in incidents if row.get("status") == "CLOSED"]
    with_postmortem = {row["incident_id"] for row in postmortems.list_postmortems(root)}
    cases = regression_cases.list_cases(root)
    alive_cases = [case for case in cases if regression_cases.status(case["case_id"], root)["status"] == "ALIVE"]
    return {
        "schema": "agentos.observability-report/1",
        "missions": rows,
        "mission_counts": {
            "total": len(rows),
            "done": sum(1 for row in rows if row["status"] == "DONE"),
            "blocked_with_gaps": sum(1 for row in rows if row["gaps"] > 0
                                     and row["status"] != "DONE"),
            "owners_unknown": sum(1 for row in rows if row["owner_liveness"] == UNKNOWN),
            "owner_liveness": {state: sum(1 for row in rows
                                          if row["owner_liveness"] == state)
                               for state in ("ALIVE", "ORPHAN", "UNOWNED", "UNKNOWN")},
        },
        "incidents": {"counts": dict(sorted(incident_counts.items())),
                      "closed_without_postmortem": len(closed) - len(
                          {row["incident_id"] for row in closed} & with_postmortem)},
        "regression_cases": {"total": len(cases), "alive": len(alive_cases)},
        "policies": {"unaccountable": len(policies.audit(root))},
        "telemetry": telemetry.summary(root),
        "anti_bureaucracy": _process_audit(missions, rows, incidents, root, repo_root),
        "boundary": ("报告只拼读数：分母缺失记 UNKNOWN；⛔ 不据此宣布完成、不给 Agent 排名。"),
    }
