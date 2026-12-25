"""Agent 诞生、职责匹配和恢复入口；不启动独立调度器或自动模型调用。"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import sqlite3

from .core.models import Agent
from .core.organization import Appointment, Execution
from .core.store import Store, new_id
from .organization import TaskUnavailableError
from .tasks import text, texts


@dataclass(frozen=True)
class StartResult:
    agent: Agent
    appointment: Appointment | None
    execution: Execution | None
    reason: str


class OrganizationLifecycle:
    def __init__(self, platform):
        self.platform = platform
        self.organization = platform.organization

    def _organization_for(self, workspace, org_id):
        service = self.organization
        if org_id is not None:
            organization = service.get(org_id)
            if organization.status != "active":
                raise ValueError("指定组织已归档")
            # 显式组织选择可以增加工作环境关联，不复制项目或运行配置。
            return service.link_workspace(org_id, workspace.id)
        # 首次接入的自动组织选择必须原子化，避免两个新 Agent 各造一个组织。
        with self.platform.store.transaction() as db:
            candidates = [item for item in service.list(workspace_id=workspace.id) if item.status == "active"]
            if len(candidates) > 1:
                raise ValueError("工作空间关联多个组织，请明确指定 org_id；不会猜测责任归属")
            if candidates:
                return candidates[0]
            identity, now = new_id("org"), service.clock()
            name = Path(workspace.root).name or "Temporary organization"
            db.execute("INSERT INTO organizations(id,name,kind,status,created_at) VALUES(?,?, 'temporary','active',?)", (identity, name, now))
            db.execute("INSERT INTO organization_workspaces(organization_id,workspace_id) VALUES(?,?)", (identity, workspace.id))
            role_id = new_id("role")
            db.execute("INSERT INTO roles(id,organization_id,name,purpose,requirements_json,capacity,status,generation) VALUES(?,?, 'Generalist',?,'[]',1,'active',0)",
                       (role_id, identity, "临时项目的持续交付职责"))
            Store.emit(db, "organization.created", workspace_id=workspace.id,
                       payload={"organization_id": identity, "automatic": True})
            Store.emit(db, "role.created", workspace_id=workspace.id,
                       payload={"organization_id": identity, "role_id": role_id})
        return service.get(identity)

    def start(self, cwd, runtime, org_id=None, human_task_id=None, model=None, capabilities=(),
              human_role_id=None):
        runtime, capabilities = text(runtime, "runtime"), texts(capabilities, "capabilities")
        if human_task_id is not None:
            human_task_id = text(human_task_id, "human_task_id")
        if human_role_id is not None:
            human_role_id = text(human_role_id, "human_role_id")
        if runtime == 'orchestra':
            from .plugin_targets import validate_orchestra_super
            from .plugins import PluginManager
            validate_orchestra_super(PluginManager(self.platform.store.home), model)
        workspace = self.platform.workspaces.attach(cwd)
        organization = self._organization_for(workspace, org_id)
        # 选择候选前先按实际租约清理过期任职，使过期 running 任务可被新启动接管。
        self.organization.reap()
        # 显式任务/职责输入错误时不制造一个无用途的 Agent 登记。
        candidates = self._candidates(organization.id, workspace.id, capabilities, human_task_id,
                                      human_role_id=human_role_id)
        agent = self.organization.register(organization.id, workspace.id, runtime, model=model,
                                           capabilities=capabilities)
        return self._select(agent, candidates, human_role_id=human_role_id, human_task_id=human_task_id)

    def _candidates(self, org_id, workspace_id, capabilities, human_task_id=None, human_role_id=None):
        human_role = None
        if human_role_id is not None:
            human_role = self.organization.get_role(human_role_id)
            if human_role.organization_id != org_id:
                raise ValueError("人类指定职责不属于当前组织")
            if human_role.status != "active":
                raise ValueError("人类指定职责已归档")
            if not set(human_role.requirements) <= set(capabilities):
                raise ValueError("Agent 能力不足以承担指定职责；请明确选择合适能力，不自动升级模型")
        candidates = []
        specified = None
        roles = [human_role] if human_role is not None else self.organization.roles(org_id)
        for role in roles:
            if role.status != "active":
                continue
            for task in self.organization.queue(role.id):
                if task["workspace_id"] != workspace_id:
                    continue
                if task["id"] == human_task_id:
                    specified = (role, task)
                if task["status"] in {"ready", "interrupted"} and set(role.requirements) <= set(capabilities):
                    candidates.append((role, task))
        if human_task_id is not None:
            if specified is None:
                if human_role is not None:
                    raise ValueError("人类指定任务不属于指定职责或当前组织/工作空间")
                raise ValueError("人类指定任务不属于此组织/工作空间的有效职责")
            role, task = specified
            if not set(role.requirements) <= set(capabilities):
                raise ValueError("Agent 能力不足以承担指定任务；请明确选择合适能力，不自动升级模型")
            return [specified] if task["status"] in {"ready", "interrupted"} else []
        # 人类明确标记优先，其次任务优先级；不把目录或岗位名称当作能力。
        return sorted(candidates, key=lambda item: (-int(item[1].get("human", False)),
                      -item[1].get("priority", 0), item[1]["created_at"], item[1]["id"]))

    def _role_full(self, role):
        now = self.organization.clock()
        occupied = self.platform.store.connection.execute(
            "SELECT COUNT(*) FROM appointments WHERE role_id=? AND status IN (?,?) AND expires_at>?",
            (role.id, "active", "switching", now),
        ).fetchone()[0]
        return occupied >= role.capacity

    def _select(self, agent, candidates, *, human_role_id=None, human_task_id=None):
        if human_role_id is not None:
            role = self.organization.get_role(human_role_id)
            try:
                appointment = self.organization.acquire(agent.id, role.id)
            except (ValueError, sqlite3.IntegrityError):
                if self._role_full(role):
                    return StartResult(self.organization.get_agent(agent.id), None, None, "roles_unavailable")
                raise
            blocked = False
            for _, task in candidates:
                try:
                    execution = self.organization.claim(appointment.id, appointment.token, task_id=task["id"])
                except TaskUnavailableError:
                    if human_task_id is not None:
                        self.organization.release(appointment.id, appointment.token)
                        raise
                    blocked = True
                    continue
                except ValueError:
                    self.organization.release(appointment.id, appointment.token)
                    raise
                if execution is None:
                    blocked = True
                    continue
                return StartResult(self.organization.get_agent(agent.id), appointment, execution, "claimed")
            return StartResult(self.organization.get_agent(agent.id), appointment, None,
                               "tasks_unavailable" if blocked else "no_ready_work")
        blocked = False
        for role, task in candidates:
            try:
                appointment = self.organization.acquire(agent.id, role.id)
            except (ValueError, sqlite3.IntegrityError):
                # 只有可确认的席位竞争才尝试其它职责；未知错误不冒充空闲成功。
                if self._role_full(role):
                    blocked = True
                    continue
                raise
            try:
                execution = self.organization.claim(appointment.id, appointment.token, task_id=task["id"])
            except TaskUnavailableError:
                self.organization.release(appointment.id, appointment.token)
                if human_task_id is not None:
                    raise
                # 仅跳过可确认的认领冲突或清理待定，不把故障吞成空闲。
                blocked = True
                continue
            except ValueError:
                self.organization.release(appointment.id, appointment.token)
                raise
            if execution is None:
                self.organization.release(appointment.id, appointment.token)
                blocked = True
                continue
            return StartResult(self.organization.get_agent(agent.id), appointment, execution, "claimed")
        return StartResult(self.organization.get_agent(agent.id), None, None,
                           "roles_unavailable" if blocked else "no_ready_work")

    def stop(self, agent_id):
        """撤销后续受控写入，实际进程清理由原有 cleanup 回调报告。"""
        return self.organization.close_agent(agent_id)

    def recover(self, agent_id):
        """恢复逻辑身份，不复活旧任职；首先加载旧成果，不自动重放。"""
        agent = self.organization.recover_agent(agent_id)
        previous = self.platform.store.connection.execute(
            "SELECT e.task_id FROM executions e JOIN tasks t ON t.id=e.task_id "
            "WHERE e.agent_id=? AND e.status='interrupted' AND t.status='interrupted' "
            "ORDER BY e.updated_at DESC,e.id DESC LIMIT 1", (agent_id,)).fetchone()
        candidates = self._candidates(agent.organization_id, agent.workspace_id, agent.capabilities)
        if previous:
            # 历史任务只在当前职责仍有效且能力匹配时优先，不冒充人类指定。
            candidates.sort(key=lambda item: item[1]["id"] != previous[0])
        return self._select(agent, candidates)

    def observe(self, run_id, event):
        """消费可信 Runtime 的结构化事件，不解析终端正文或推测进程存活。"""
        from .runtime.process import RuntimeEvent

        if not isinstance(event, RuntimeEvent):
            raise ValueError("生命周期观察须来自 RuntimeEvent，不把模型正文当作运行事件")
        observed_at = event.timestamp
        now = self.organization.clock()
        if (isinstance(observed_at, bool) or not isinstance(observed_at, (int, float))
                or not math.isfinite(observed_at) or observed_at > now):
            raise ValueError("Runtime 事件时间必须是已发生的有限时间")
        states = {"runtime.started": "working", "agent.message": "working", "tool.started": "waiting",
                  "tool.finished": "working", "runtime.waiting": "waiting", "runtime.needs_input": "needs_input",
                  "agent.turn_ended": "waiting"}
        if event.kind not in states:
            return {"observed": False, "reason": "unsupported_event"}
        with self.platform.store.transaction() as db:
            row = db.execute("SELECT e.id,e.appointment_id,e.token,e.agent_id,r.status AS run_status "
                             "FROM executions e JOIN runs r ON r.id=e.run_id WHERE e.run_id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("Run 没有绑定实际组织 Execution")
            if row["run_status"] not in {"pending", "running"}:
                return {"observed": False, "reason": "run_ended"}
            execution = self.organization._execution(row["id"], row["token"])
            agent = self.organization.get_agent(execution.agent_id)
            # 宿主心跳与工作事件是不同维度：不能因较新的存活心跳吞掉真实 Needs Input。
            latest = db.execute("SELECT payload_json FROM events WHERE kind='agent.runtime_observed' AND run_id=? ORDER BY seq DESC LIMIT 1",
                                (run_id,)).fetchone()
            last_observed = json.loads(latest[0]).get("observed_at", float("-inf")) if latest else float("-inf")
            if observed_at <= last_observed:
                return {"observed": False, "reason": "stale_event"}
            db.execute("UPDATE agents SET work_status=?,heartbeat_at=? WHERE id=?",
                       (states[event.kind], max(agent.heartbeat_at, observed_at), agent.id))
            Store.emit(db, "agent.runtime_observed", workspace_id=agent.workspace_id,
                       task_id=execution.task_id, run_id=run_id,
                       payload={"agent_id": agent.id, "kind": event.kind, "state": states[event.kind],
                                "observed_at": observed_at})
        # 不续租：租约只能由实际持有 Runtime 的宿主心跳维护，历史输出不证明现在还存活。
        return {"observed": True, "agent_id": agent.id, "work_status": states[event.kind]}

    def tick(self, events=()):
        observations = [self.observe(run_id, event) for run_id, event in events]
        return {**self.organization.reap(), "observations": observations}

    def work_once(self, selection: StartResult, *, execute=False, **options):
        """仅在调用方明确要求执行时进入已有 Runtime，原生审批仍然有效。"""
        if execute is not True:
            raise PermissionError("work_once 需要明确 execute=True；职责匹配本身不授权模型调用或外部操作")
        if not isinstance(selection, StartResult):
            raise ValueError("work_once 需要实际 start/recover 返回的选择结果")
        if selection.execution is None:
            return None
        return self.platform.run_execution(selection.execution.id, selection.execution.token, **options)
