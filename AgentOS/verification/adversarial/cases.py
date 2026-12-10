"""对抗用例矩阵：证明门禁**能变红**，也证明它**不会把好 Mission 判死**。

⭐ 为什么必须有它：单条回归只能证明「那一条断言没被违反」。若某次改动让 `finalize` 恒红，
所有「必须被拒」的用例都会照样通过 —— 恒红的门禁和恒绿的门禁一样没有鉴别力。
所以矩阵里同时放两类用例：

    ACCEPT  「这条必须放行」——没它，恒红也能满分
    REJECT  「这条必须以具名缺口拒绝」——没它，恒绿也能满分

⭐ 每条 REJECT 用例都是「绿基线 + **一处**定向破坏」：与基线只差一个变量，
所以它证明的是**那个**缺陷被拦下，而不是「随便哪里坏了都会红」。

⛔ 本模块不修改任何 Mission 文件：它只构造内存夹具、调用只读的 `finalize_gaps` 并比对缺口种类。
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Callable

from AgentOS.core.errors import AgentOSError
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.missions.ownership import ownership
from AgentOS.missions.specifications.spec import MissionSpec
from AgentOS.reality import workspace
from AgentOS.reality.runtime_tracing import record_consumption
from AgentOS.verification.acceptance import acceptance
from AgentOS.verification.contracts import contracts
from AgentOS.verification.evidence import evidence as evidence_mod

MISSION_ID = "MIS-0001"
ACCEPTANCE_ID = "AC-1"
EVIDENCE_ID = "EV-1"
_CHAIN = (("a", "b", "EDGE-1"), ("b", "c", "EDGE-2"), ("c", "d", "EDGE-3"))
_CONSUMER_LINK = "link.py"


@dataclass(frozen=True)
class Case:
    case_id: str
    defect: str                      # 这条用例模仿哪一类事故
    expectation: str                 # "ACCEPT" | "REJECT"
    must_contain: tuple[str, ...]    # REJECT 时必现的缺口 kind


def _git(repo: str, *args: str) -> None:
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)


def _build_repo(repo: str) -> None:
    os.makedirs(repo, exist_ok=True)
    for left, right, _ in _CHAIN:
        for name in (left, right):
            with open(os.path.join(repo, f"{name}.py"), "w", encoding="utf-8") as handle:
                handle.write(f"def {name}_fn():\n    return '{name}'\n")
    # 静态 import 存在（AST 图上可达），但没有任何运行期消费事件 —— 用于「静态可达≠运行证据」。
    with open(os.path.join(repo, _CONSUMER_LINK), "w", encoding="utf-8") as handle:
        handle.write("import c\n\n\ndef link_fn():\n    return c.c_fn()\n")
    _git(repo, "init", "-q", ".")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=Adversarial", "-c", "user.email=a@example.invalid",
         "commit", "-qm", "adversarial-fixture")


def _green_mission(repo: str, store: str) -> Mission:
    """构造一个**必须被放行**的 Mission：三跳链路都有运行期消费证据。"""
    contracts.define(name="artifact", version=1, fields=["fixture_edge:string"],
                     owner="integration-owner", root=store)
    mission = Mission.create(store, MissionSpec(
        mission_id=MISSION_ID, goal="对抗矩阵的绿基线",
        acceptance=((ACCEPTANCE_ID, "D 收到 A 的产物"),)))
    ownership.claim(mission, "session-adversarial")
    evidence_mod.add(mission, evidence_id=EVIDENCE_ID, kind="test",
                     ref="pytest AgentOS/tests -q → 24 passed", accepts=[ACCEPTANCE_ID],
                     outcome="PASS",
                     repo_root=repo)
    for left, right, edge_id in _CHAIN:
        mission.edges.append({
            "edge_id": edge_id, "producer": f"{left}.py::{left}_fn",
            "consumer": f"{right}.py::{right}_fn", "contract": "artifact/1",
            "owner": "integration-owner", "why": "防 producer 有了但没人调用",
            "exit_condition": "该连接并入上级 Edge 后", "status": "VERIFIED",
            "runtime_verified": False, "evidence": []})
        mission.save(store)
        event = record_consumption(MISSION_ID, edge_id, {"fixture_edge": edge_id},
                                   root=store, repo_root=repo)
        mission = Mission.load(store, MISSION_ID)
        edge = mission.edge(edge_id)
        edge.update({"runtime_verified": True, "runtime_event_id": event["event_id"],
                     "evidence": [EVIDENCE_ID]})
        mission.save(store)
    mission = Mission.load(store, MISSION_ID)
    for status in ("IN_PROGRESS", "IMPLEMENTED", "INTEGRATED", "VERIFIED"):
        mission.set_status(status)
    mission.save(store)
    return Mission.load(store, MISSION_ID)


def _gaps(mission: Mission, repo: str, store: str) -> list[dict]:
    return acceptance.finalize_gaps(mission, repo, runtime_root=store)


# ── 用例断言（每条都只做一处定向破坏） ──────────────────────────────────────

def _case_green(mission, repo, store):
    """正控：完整的 Mission 必须被放行。恒红的门禁在这里当场露馅。"""
    return _gaps(mission, repo, store), []


def _case_missing_runtime_evidence(mission, repo, store):
    mission.edge("EDGE-2")["runtime_verified"] = False
    mission.edge("EDGE-2").pop("runtime_event_id", None)
    return _gaps(mission, repo, store), []


def _case_static_reachability_is_not_runtime_evidence(mission, repo, store):
    """`link.py` 静态 import 了 `c.py`，AST 图可达 —— 但没有消费事件时仍必须被拒。"""
    mission.edges.append({
        "edge_id": "EDGE-4", "producer": "c.py::c_fn", "consumer": f"{_CONSUMER_LINK}::link_fn",
        "contract": "artifact/1", "owner": "integration-owner", "why": "静态可达不是运行证据",
        "exit_condition": "该连接并入上级 Edge 后", "status": "VERIFIED",
        "runtime_verified": False, "evidence": [EVIDENCE_ID]})
    return _gaps(mission, repo, store), []


def _case_uncovered_acceptance(mission, repo, store):
    mission.evidence[0]["accepts"] = []
    return _gaps(mission, repo, store), []


def _case_bound_inputs_changed(mission, repo, store):
    with tempfile.TemporaryDirectory(dir=repo) as directory:
        path = os.path.join(directory, "input.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("original input")
        mission.evidence[0]["source_binding"] = workspace.content_binding(
            repo, [os.path.relpath(path, repo)])
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("changed input")
        return _gaps(mission, repo, store), []


def _case_unregistered_edge_evidence(mission, repo, store):
    mission.edge("EDGE-1")["evidence"] = ["EV-404"]
    return _gaps(mission, repo, store), []


def _case_blocking_dissent(mission, repo, store):
    mission.data.setdefault("dissents", []).append({
        "dissent_id": "DIS-1", "target": "EDGE-1", "claim": "契约表达不了运行期候选特征",
        "evidence": "reality/paths.py::audit_required_paths 现读", "severity": "blocking",
        "status": "OPEN"})
    return _gaps(mission, repo, store), []


def _case_task_without_owner(mission, repo, store):
    mission.data.setdefault("tasks", []).append({
        "task_id": "AGOS-TSK-0001", "goal": "补连接", "owner": {"role": "integration-owner",
                                                              "agent": ""},
        "depends_on": [], "coop_task": "", "source_refs": [], "status": "DONE",
        "evidence": [EVIDENCE_ID], "history": []})
    return _gaps(mission, repo, store), []


def _case_ordinary_state_can_complete(mission, repo, store):
    mission.data["status"] = "IMPLEMENTED"
    return _gaps(mission, repo, store), []


CASES: tuple[Case, ...] = (
    Case("green-mission-is-accepted", "完整 Mission 被误判为未完成（恒红门禁）", "ACCEPT", ()),
    Case("missing-runtime-evidence", "模块齐全、Edge 静态核验通过，但中间连接无运行期消费证据",
         "REJECT", ("edge-no-runtime-evidence",)),
    Case("static-reachability-is-not-runtime", "AST import 图可达被当成运行证据",
         "REJECT", ("edge-no-runtime-evidence",)),
    Case("uncovered-acceptance", "验收项没有任何证据覆盖", "REJECT", ("acceptance-uncovered",)),
    Case("bound-inputs-changed", "显式绑定的输入内容在测量后变化", "REJECT",
         ("evidence-inputs-changed",)),
    Case("unregistered-edge-evidence", "Edge 引用了未登记的 evidence id",
         "REJECT", ("edge-evidence-missing",)),
    Case("blocking-dissent-open", "阻断级异议未处置就宣布完成", "REJECT", ("dissent-open",)),
    Case("task-without-owner", "DONE 的 Task 没有 accountable owner",
         "REJECT", ("task-owner-missing",)),
    Case("ordinary-state-can-complete", "实际结果已齐，却被中间状态仪式阻断",
         "ACCEPT", ()),
)

_BUILDERS: dict[str, Callable] = {
    "green-mission-is-accepted": _case_green,
    "missing-runtime-evidence": _case_missing_runtime_evidence,
    "static-reachability-is-not-runtime": _case_static_reachability_is_not_runtime_evidence,
    "uncovered-acceptance": _case_uncovered_acceptance,
    "bound-inputs-changed": _case_bound_inputs_changed,
    "unregistered-edge-evidence": _case_unregistered_edge_evidence,
    "blocking-dissent-open": _case_blocking_dissent,
    "task-without-owner": _case_task_without_owner,
    "ordinary-state-can-complete": _case_ordinary_state_can_complete,
}


def _judge(expectation: str, must_contain: tuple[str, ...], kinds: list[str]) -> bool:
    """用例判定：ACCEPT 要求零缺口；REJECT 要求缺口种类**恰好**等于点名的那几种。

    ⭐ 用相等而不是「包含」：只破坏一处的用例若顺带冒出别的缺口，说明夹具本身坏了
    （或某条检查被意外收紧），必须当场红，而不是被「包含」这一宽松判据吸收。
    """
    if expectation == "ACCEPT":
        return not kinds
    return set(kinds) == set(must_contain)


def _verdict(rows: list[dict]) -> str:
    return "GATE_LEAKED" if any(not row["passed"] for row in rows) else "ALL_CASES_HONOURED"


def _self_checks() -> list[dict]:
    """把「恒红」「恒绿」两种坏门禁的产物喂给判定器：两种都必须被判失败。

    ⛔ 没有这一步，判定器可能本身恒真 —— 恒红门禁会让所有 REJECT 用例满分通过。
    """
    rows = []
    for label, factory in (
        ("always-red", lambda case: list(case.must_contain) + ["fabricated-gap"]),
        ("always-green", lambda case: []),
    ):
        synthetic = [{"case_id": case.case_id, "expectation": case.expectation,
                      "observed_kinds": factory(case),
                      "passed": _judge(case.expectation, case.must_contain, factory(case))}
                     for case in CASES]
        verdict = _verdict(synthetic)
        rows.append({"case_id": f"self-check-{label}-gate-is-detected",
                     "defect": f"{'恒红' if label == 'always-red' else '恒绿'}门禁能否被判定器发现",
                     "expectation": "REJECT", "observed_kinds": [verdict],
                     "passed": verdict == "GATE_LEAKED"})
    return rows


def run() -> dict:
    """在一次性临时工作区里跑完矩阵；返回每条用例的实测缺口种类与总体判词。"""
    rows: list[dict] = []
    baseline_kinds: list[str] = []
    with tempfile.TemporaryDirectory(prefix="agentos-adversarial-") as tmp:
        repo, store = os.path.join(tmp, "repo"), os.path.join(tmp, "store")
        _build_repo(repo)
        baseline = _green_mission(repo, store)
        baseline_kinds = sorted({gap["kind"] for gap in _gaps(baseline, repo, store)})
        for case in CASES:
            # 每条用例都从同一份磁盘基线重新加载：用例之间不共享可变状态。
            mission = Mission.load(store, MISSION_ID)
            gaps, _ = _BUILDERS[case.case_id](mission, repo, store)
            kinds = sorted({gap["kind"] for gap in gaps})
            rows.append({"case_id": case.case_id, "defect": case.defect,
                         "expectation": case.expectation, "observed_kinds": kinds,
                         "passed": _judge(case.expectation, case.must_contain, kinds)})
    rows.extend(_self_checks())
    return {
        "schema": "agentos.adversarial/1",
        "status": _verdict(rows),
        "cases": rows,
        "failed": [row["case_id"] for row in rows if not row["passed"]],
        "baseline_gap_kinds": baseline_kinds,
        "boundary": ("矩阵只证明「这些已知缺陷形态会被拒绝 / 这份绿基线会被放行」；"
                     "⛔ 不证明未列入的缺陷形态也会被拒，也不替代真实业务 E2E。"),
    }
