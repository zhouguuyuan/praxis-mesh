"""任务规划：从 Task DAG 与跨 Mission 依赖派生「现在能并行做什么、关键路径在哪、谁在阻塞」。

⭐ 与相邻模块的分工（⛔ 不得混淆）：
- `decomposition/tasks.py`：Task 是什么、谁持有、状态怎么走（**写**）；
- 本模块：把已登记的 Task DAG 投影成一张只读视图（**不写状态、不派活、不选 Agent**）；
- `coop/scheduling`：真正把任务交给某个执行资源（租约、会话）；
- `verification/`：判完成。本模块 ⛔ 不给完成结论。

⭐ 为什么要有它：多会话并行时最贵的错误是「所有会话都在等同一个前置任务，而没人知道」。
`ready` 把**依赖已满足且有人负责**的任务一次性点名；`critical_path` 回答「哪条链决定最早完成时间」；
`needs_owner` 把「能开工但没人负责」单独列出——这类责任缺口不会自己消失。
"""
from __future__ import annotations

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.governance.autonomy.scope import DOER_DIRECTIVE
from AgentOS.missions.dependencies import dependencies as mission_deps
from AgentOS.missions.decomposition import tasks as mission_tasks

SCHEMA = "agentos.mission-plan/1"
DONE = "DONE"


def _task_rows(mission) -> list[dict]:
    tasks = mission.data.get("tasks") or []
    if not isinstance(tasks, list):
        raise AgentOSError("Mission.tasks 必须是数组")
    return tasks


def _validate(tasks: list[dict]) -> dict[str, dict]:
    # 规划必须复用 Task DAG 的唯一校验器，不能把坏记录（尤其是 DONE 环）
    # 静默投影成可执行排期。
    return mission_tasks.validate_dag(tasks)


def _longest_chain(by_id: dict[str, dict], unfinished: set[str]) -> list[str]:
    """最长未完成依赖链；同长度按 id 排序取第一条，保证结果可复现。"""
    best: dict[str, list[str]] = {}
    visiting: set[str] = set()

    def chain(task_id: str) -> list[str]:
        if task_id in best:
            return best[task_id]
        if task_id in visiting:
            raise AgentOSError(f"Task 依赖成环，无法规划：{_describe_cycle(by_id, task_id)}")
        visiting.add(task_id)
        candidates = [chain(dep) for dep in by_id[task_id].get("depends_on") or ()
                      if dep in unfinished]
        longest = max(candidates, key=lambda path: (len(path), path), default=[])
        visiting.discard(task_id)
        best[task_id] = [*longest, task_id]
        return best[task_id]

    chain_paths = [chain(task_id) for task_id in sorted(unfinished)]
    return max(chain_paths, key=lambda path: (len(path), path), default=[])


def _describe_cycle(by_id: dict[str, dict], start: str) -> str:
    seen, path, current = set(), [], start
    while current not in seen:
        seen.add(current)
        path.append(current)
        deps = [dep for dep in by_id.get(current, {}).get("depends_on") or () if dep in by_id]
        if not deps:
            break
        current = deps[0]
    return " → ".join([*path, current])


def plan(mission, *, root: str = "") -> dict:
    """只读投影：并行就绪集 / 责任缺口 / 等待集 / 阻塞集 / 关键路径 / 跨 Mission 阻塞。"""
    tasks = _task_rows(mission)
    by_id = _validate(tasks)
    unfinished = {task_id for task_id, task in by_id.items() if task.get("status") != DONE}

    cross = []
    if root:
        # ⛔ 只挑 open 会把「依赖的 Mission 根本不存在」静默丢掉 —— 那正是责任缺口
        cross = [gap for gap in mission_deps.gaps(mission, root)
                 if gap["kind"] in ("mission-dependency-open", "mission-dependency-missing")]
    blocked_missions = sorted({str(gap.get("on") or "") for gap in cross if gap.get("on")})

    ready, needs_owner, waiting, blocked = [], [], [], []
    for task in tasks:
        task_id = task["task_id"]
        task_status = task.get("status")
        if task_status == "BLOCKED":
            reason = _latest_reason(task)
            blocked.append({
                "task": task_id,
                "owner": (task.get("owner") or {}).get("agent", ""),
                "reason": reason,
                "action_required": f"主动排查根因并解除阻塞（unblock：{reason or '查明具体阻断'}）；除花钱/上线/改红线外常规技术阻塞自主攻坚，严禁挂起观望",
            })
            continue
        if task_id not in unfinished:
            continue
        dependencies = task.get("depends_on") or ()
        open_deps = [dep for dep in dependencies if dep in unfinished]
        evidence_deps = []
        for dep in dependencies:
            if dep in open_deps:
                continue
            gaps = mission_tasks.task_evidence_gaps(mission, by_id[dep])
            if gaps:
                evidence_deps.append({"task": dep, "gaps": gaps})
        row = {"task": task_id, "owner": (task.get("owner") or {}).get("agent", ""),
               "goal": task.get("goal", ""), "status": task_status}
        if task_status in ("RUNNING", "WAITING_APPROVAL", "WAITING_EVENT"):
            waiting.append({**row, "waiting_on": [], "execution_state": task_status})
        elif open_deps or evidence_deps:
            waiting_row = {**row, "waiting_on": open_deps}
            if evidence_deps:
                waiting_row["waiting_on_evidence"] = evidence_deps
            waiting.append(waiting_row)
        elif row["owner"] and not blocked_missions:
            ready.append(row)
        elif blocked_missions:
            # 跨 Mission 依赖未满足 ⇒ 不是「现在能开工」；⛔ 只报提示会让读 ready 的会话误开工。
            waiting.append({**row, "waiting_on": [],
                            "blocked_by_missions": blocked_missions})
        else:
            needs_owner.append(row)

    path = _longest_chain(by_id, unfinished)
    return {
        "schema": SCHEMA,
        "mission_id": mission.mission_id,
        "status": mission.status,
        "counts": {"total": len(tasks), "done": len(tasks) - len(unfinished),
                   "ready": len(ready), "needs_owner": len(needs_owner),
                   "waiting": len(waiting), "blocked": len(blocked)},
        "ready": sorted(ready, key=lambda row: row["task"]),
        "needs_owner": sorted(needs_owner, key=lambda row: row["task"]),
        "waiting": sorted(waiting, key=lambda row: row["task"]),
        "blocked": sorted(blocked, key=lambda row: row["task"]),
        "critical_path": path,
        "critical_path_note": ("按未完成 Task 数量计的最长依赖链；它决定「最早完成」的下界，"
                               "不是完成判据，也不衡量单任务工作量。"),
        "cross_mission_blockers": sorted(cross, key=lambda row: row.get("on", "")),
        "doer_directive": DOER_DIRECTIVE,
        "boundary": ("只读投影：⛔ 不改状态、不派活、不选 Agent、不判完成；"
                     "真正占用执行资源由 coop 的租约决定。"),
    }


def _latest_reason(task: dict) -> str:
    for entry in reversed(task.get("history") or ()):
        if str(entry.get("reason") or "").strip():
            return str(entry["reason"])
    return ""


def load_and_plan(root: str, mission_id: str) -> dict:
    from AgentOS.missions.lifecycle.lifecycle import Mission   # 避免循环导入

    store_root = persistence.store_root(root)
    mission = Mission.load(store_root, mission_id)
    return plan(mission, root=store_root)
