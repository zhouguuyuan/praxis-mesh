"""可执行任务调度与 Agent 负载分配模块。

实现参考内容 §3.5 scheduling：
将 Mission 规划层分解出的 Task 按依赖、职责、能力与独占路径生成单轮排期。
本层只产出 PLANNED，不调用 dispatcher、不占执行租约，也不声称启动成功。
规则防止下游抢跑、职责错配和并行覆盖；由针对性正负测试核验。
当受信任执行控制器提供同等原子校验时，可将本层降为其只读计划投影。
"""
from __future__ import annotations

import fcntl
import os
import re
from pathlib import Path

from AgentOS.coop import agents, coordination, workspace
from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.missions.decomposition import tasks as task_decomp

SCHEMA = "agentos.schedule/1"
_ID = re.compile(r"^AGOS-SCH-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "coop", "scheduling")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, schedule_id: str) -> str:
    if not isinstance(schedule_id, str) or not _ID.fullmatch(schedule_id):
        raise AgentOSError(f"Schedule id 形如 AGOS-SCH-0001，收到 {schedule_id!r}")
    return os.path.join(_directory(root), f"{schedule_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")  # noqa: SIM115 — 句柄交给调用方 with 关闭
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def _strings(value, name: str) -> set[str]:
    if not isinstance(value, list):
        raise AgentOSError(f"{name} 必须是字符串数组")
    return {identity.require_text(item, name) for item in value}


def _extend_matching(task_id: str, candidates: dict[str, list[str]],
                     current: dict[str, str]) -> dict[str, str] | None:
    """增广二分匹配：必要时移动已选任务，不让通用任务抢占唯一专长资源。

    current 是 Agent → Task；失败不改变原匹配。只优化 Agent 分配，不改变
    已由依赖/路径规则选出的任务集，也不声称求解全局最优路径冲突组合。
    """
    updated = dict(current)
    seen = set()

    def assign(task: str) -> bool:
        # 优先空闲边，避免不必要的重排；同级按 Agent id 保证可复现。
        for agent_id in sorted(candidates[task], key=lambda aid: (aid in updated, aid)):
            if agent_id in seen:
                continue
            seen.add(agent_id)
            previous = updated.get(agent_id)
            if previous is None or assign(previous):
                updated[agent_id] = task
                return True
        return False

    return updated if assign(task_id) else None


def write_paths(paths, repo_root: str = "") -> list[str]:
    """保留展示路径，比较时按可信仓根解析物理别名，拒绝越界写域。"""
    names = coordination.normalize_owned_files(paths)
    if not repo_root:
        return names
    base = Path(repo_root).resolve()
    resolved = [(base / name).resolve() for name in names]
    if any(not path.is_relative_to(base) for path in resolved):
        raise AgentOSError("owned_files 物理写域越出 repo_root")
    return [str(path) for path in resolved]


def claimability(task: dict, by_id: dict, *, active_claims=(), repo_root: str = "") -> tuple[str, list]:
    """排期与执行共用快照判据；通过仍须原子租约认领，不能代替授权。"""
    if task["status"] not in ("OPEN", "READY"):
        return "task-not-open", [task["status"]]
    pending = [dep for dep in task["depends_on"] if by_id[dep]["status"] != "DONE"]
    if pending:
        return "dependency-not-done", pending
    try:
        files = write_paths(task.get("owned_files", []), repo_root)
    except AgentOSError as exc:
        return "invalid-write-scope", [str(exc)]
    targets = coordination.normalize_targets(task.get("targets", []))
    for claim in active_claims:
        if claim.get("status") != "ACTIVE":
            continue
        other = write_paths(claim.get("owned_files", []), repo_root)
        overlaps = sorted(path for path in files
                          if any(coordination._path_overlap(path, item) for item in other))
        if overlaps:
            return "owned-files-conflict", overlaps
        if coordination._write_conflict(targets, coordination.normalize_targets(
                claim.get("targets", [])), [], []):
            return "target-write-conflict", [claim.get("task_id") or claim.get("task_ref", "active-claim")]
    return "", []


def plan_ready_tasks(*, task_rows: list[dict], available_agents: list[dict],
                     active_workspaces: list[dict] | None = None,
                     requested_assignments: list[dict] | None = None,
                     repo_root: str = "") -> dict:
    """纯函数：从完整 DAG 选出一轮可并行任务，不启动会话、不占租约、不判成功。

    OPEN/READY 可候选；依赖必须在输入快照中已经 DONE，
    同轮选中上游不代表其完成。每个 IDLE Agent 每轮至多一个任务。
    自动排期通过增广匹配重分配 Agent，避免可替代任务占掉唯一专长资源；
    只优化已选路径兼容任务集的 Agent 匹配，不保证路径冲突组合的全局最优。
    手工排期固定调用方指定的 Agent，不因自动优化而静默替换。
    OPEN/BLOCKED 与新建任务共用职责闭集；历史 DONE 自定义角色不追溯限制。
    职责/能力来自调用方档案，仅用于匹配，不是可信身份或权限凭证。
    显式 repo_root 时比较物理写域；本层仍不执行原子派发或授予角色权限。
    手工排期使用同一判据，任何不满足项立即报错，不能绕过自动调度门禁。
    """
    by_id = task_decomp.validate_dag(task_rows)
    roles, required, files = {}, {}, {}
    for task_id, task in by_id.items():
        # DONE 仍参加依赖/环校验，但不会再执行；不对历史职责追溯套用新闭集。
        if task["status"] == "DONE":
            continue
        owner = task.get("owner")
        if not isinstance(owner, dict):
            raise AgentOSError(f"Task {task_id} 缺少 owner.role")
        roles[task_id] = task_decomp.canonical_role(owner.get("role"))
        required[task_id] = _strings(task.get("required_capabilities", []), "required_capabilities")
        files[task_id] = workspace.normalize_owned_files(task.get("owned_files", []))

    if not isinstance(available_agents, list):
        raise AgentOSError("available_agents 必须是数组")
    pool, capabilities = {}, {}
    for agent in available_agents:
        if not isinstance(agent, dict):
            raise AgentOSError("Agent 档案必须是对象")
        agent_id = identity.check_id("AGT", agent.get("agent_id"))
        if agent_id in pool:
            raise AgentOSError(f"Agent id 重复：{agent_id}")
        pool[agent_id] = {**agent, "role": task_decomp.canonical_role(agent.get("role"))}
        capabilities[agent_id] = _strings(agent.get("capabilities", []), "capabilities")

    held = []
    claims = [] if active_workspaces is None else active_workspaces
    if not isinstance(claims, list):
        raise AgentOSError("active_workspaces 必须是数组")
    for claim in claims:
        if not isinstance(claim, dict):
            raise AgentOSError("Workspace 必须是对象")
        if claim.get("status") != "ACTIVE":
            continue
        # 同一 session 的另一任务也不能与当前独占写域并行。
        held.append(claim)

    explicit = requested_assignments is not None
    if explicit:
        if not isinstance(requested_assignments, list):
            raise AgentOSError("assignments 必须是数组")
        requests, seen = [], set()
        for item in requested_assignments:
            if not isinstance(item, dict):
                raise AgentOSError("assignment 必须是对象")
            task_id, agent_id = item.get("task_id"), item.get("agent_id")
            if not isinstance(task_id, str) or task_id not in by_id:
                raise AgentOSError(f"排期引用不存在的 Task：{task_id!r}")
            if not isinstance(agent_id, str) or agent_id not in pool:
                raise AgentOSError(f"排期引用不存在的 Agent：{agent_id!r}")
            if task_id in seen:
                raise AgentOSError(f"排期 Task 重复：{task_id}")
            if item.get("status", "PLANNED") != "PLANNED":
                raise AgentOSError("排期只能记录 PLANNED，不能自报派发或执行成功")
            if by_id[task_id]["status"] == "DONE":
                raise AgentOSError(f"Task {task_id} 不可并行调度：task-not-open ['DONE']")
            if "role" in item and task_decomp.canonical_role(item["role"]) != roles[task_id]:
                raise AgentOSError(f"排期职责不匹配：{task_id}")
            seen.add(task_id)
            requests.append((task_id, agent_id))
    else:
        requests = [(task_id, None) for task_id in sorted(by_id)
                    if by_id[task_id]["status"] != "DONE"]

    assignments, blocked = [], []
    candidates, allocation = {}, {}
    for task_id, requested_agent in requests:
        task = by_id[task_id]
        reason, detail = claimability(task, by_id, active_claims=held, repo_root=repo_root)
        matching = [agent_id for agent_id, agent in sorted(pool.items())
                    if agent["role"] == roles[task_id]
                    and required[task_id] <= capabilities[agent_id]
                    and (requested_agent is None or requested_agent == agent_id)]
        candidates[task_id] = [agent_id for agent_id in matching
                               if pool[agent_id].get("status") == "IDLE"]
        proposed = None
        if reason:
            pass
        elif not matching:
            reason = "role-capability-mismatch"
        else:
            proposed = _extend_matching(task_id, candidates, allocation)
            if proposed is None:
                reason = "no-idle-agent"
        if reason:
            if explicit:
                raise AgentOSError(f"Task {task_id} 不可并行调度：{reason} {detail}")
            blocked.append({"task_id": task_id, "reason": reason, "detail": detail})
            continue
        allocation = proposed
        held.append({**task, "status": "ACTIVE"})
        assignments.append({"task_id": task_id,
                            "role": roles[task_id], "owned_files": list(files[task_id]),
                            "status": "PLANNED"})
    assigned_agents = {task_id: agent_id for agent_id, task_id in allocation.items()}
    for assignment in assignments:
        assignment["agent_id"] = assigned_agents[assignment["task_id"]]
    return {"assignments": assignments, "blocked": blocked, "status": "PLANNED"}


def _save_schedule(*, mission_id: str, plan_name: str, plan: dict, root: str) -> dict:
    directory = _directory(root)
    with _lock(directory):
        serials = [int(n[-9:-5]) for n in os.listdir(directory)
                   if re.fullmatch(r"AGOS-SCH-[0-9]{4}\.json", n)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-SCH 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        sch_id = identity.make_id("SCH", serial)
        row = {"schema": SCHEMA, "schedule_id": sch_id, "mission_id": mission_id,
               "plan_name": plan_name, **plan, "created_at": identity.now()}
        persistence.atomic_write_json(_path(root, sch_id), row)
        return row


def _load_mission(mission_id: str, root: str):
    from AgentOS.missions.dependencies import dependencies as mission_deps
    from AgentOS.missions.lifecycle.lifecycle import Mission

    mission = Mission.load(persistence.store_root(root), mission_id)
    mission.require_mutable()
    cross = mission_deps.gaps(mission, persistence.store_root(root))
    if cross:
        raise AgentOSError(f"Mission 依赖未满足，拒绝排期：{cross}")
    return mission


def create_schedule(*, mission_id: str, plan_name: str,
                    assignments: list[dict], root: str = "", repo_root: str = "") -> dict:
    """复核手工排期后保存；不静默丢弃坏行，不接受自报派发成功。"""
    mission_id = identity.check_id("MIS", mission_id)
    plan_name = identity.require_text(plan_name, "plan_name")
    mission = _load_mission(mission_id, root)
    plan = plan_ready_tasks(task_rows=mission.data.get("tasks", []),
                            available_agents=agents.list_agents(root=root),
                            active_workspaces=workspace.list_workspaces(root=root),
                            requested_assignments=assignments, repo_root=repo_root)
    return _save_schedule(mission_id=mission_id, plan_name=plan_name, plan=plan, root=root)


def schedule_ready_tasks(*, mission_id: str, available_agents: list[dict] | None = None,
                         root: str = "", repo_root: str = "") -> dict:
    """从 Mission 快照生成单轮排期；输入错误原样报错，不执行真实派发。

    PLANNED 不是租约：跨进程启动仍须由执行控制器原子认领并重验最新快照。
    本函数不证明可信角色绑定，也不保证计划生成后的运行时排他性。
    """
    mission_id = identity.check_id("MIS", mission_id)
    mission = _load_mission(mission_id, root)
    plan = plan_ready_tasks(
        task_rows=mission.data.get("tasks", []),
        available_agents=available_agents if available_agents is not None else agents.list_agents(root=root),
        active_workspaces=workspace.list_workspaces(root=root), repo_root=repo_root,
    )
    return _save_schedule(
        mission_id=mission_id,
        plan_name=f"Schedule for {mission_id} ({len(plan['assignments'])} tasks)",
        plan=plan, root=root,
    )


def get_schedule(schedule_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, schedule_id))


def list_schedules(*, mission_id: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-SCH-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if not mission_id or rec.get("mission_id") == mission_id:
                records.append(rec)
    return records
