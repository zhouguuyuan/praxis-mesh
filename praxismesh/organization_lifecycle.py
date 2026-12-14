"""Agent creation, responsibility matching and recovery without a separate scheduler or automatic model calls."""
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
                raise ValueError("Selected organization is archived")
            # Explicit organization selection may associate another environment without copying projects or runtime configuration.
            return service.link_workspace(org_id, workspace.id)
        # First-connect automatic organization selection must be atomic so two new Agents cannot create duplicate organizations.
        with self.platform.store.transaction() as db:
            candidates = [item for item in service.list(workspace_id=workspace.id) if item.status == "active"]
            if len(candidates) > 1:
                raise ValueError("Workspace links multiple organizations; specify org_id explicitly rather than guessing responsibility ownership")
            if candidates:
                return candidates[0]
            identity, now = new_id("org"), service.clock()
            name = Path(workspace.root).name or "Temporary organization"
            db.execute("INSERT INTO organizations(id,name,kind,status,created_at) VALUES(?,?, 'temporary','active',?)", (identity, name, now))
            db.execute("INSERT INTO organization_workspaces(organization_id,workspace_id) VALUES(?,?)", (identity, workspace.id))
            role_id = new_id("role")
            db.execute("INSERT INTO roles(id,organization_id,name,purpose,requirements_json,capacity,status,generation) VALUES(?,?, 'Generalist',?,'[]',1,'active',0)",
                       (role_id, identity, "Continuing delivery responsibility for a temporary project"))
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
        workspace = self.platform.workspaces.attach(cwd)
        organization = self._organization_for(workspace, org_id)
        # Reclaim expired appointments using actual leases before candidate selection, allowing newly started Agents to take over expired running tasks.
        self.organization.reap()
        # Invalid explicit task/responsibility inputs must not create useless Agent registrations.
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
                raise ValueError("Human-selected responsibility is outside the current organization")
            if human_role.status != "active":
                raise ValueError("Human-selected responsibility is archived")
            if not set(human_role.requirements) <= set(capabilities):
                raise ValueError("Agent lacks capabilities for the selected responsibility; explicitly choose suitable capabilities, without automatic model upgrades")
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
                    raise ValueError("Human-selected task is outside the selected responsibility or current organization/workspace")
                raise ValueError("Human-selected task has no active responsibility in this organization/workspace")
            role, task = specified
            if not set(role.requirements) <= set(capabilities):
                raise ValueError("Agent lacks capabilities for the selected task; explicitly choose suitable capabilities, without automatic model upgrades")
            return [specified] if task["status"] in {"ready", "interrupted"} else []
        # Human-designated precedence comes before task priority; directory/job names do not imply capabilities.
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
                # Try other responsibilities only for confirmed seat contention; unknown failures are not successful idle states.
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
                # Skip confirmed claim conflicts/pending cleanup only; never swallow failures as idleness.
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
        """Revoke subsequent controlled writes; existing cleanup callbacks report actual process reclamation."""
        return self.organization.close_agent(agent_id)

    def recover(self, agent_id):
        """Restore logical identity without reviving old appointments; load previous deliverables first, without automatic replay."""
        agent = self.organization.recover_agent(agent_id)
        previous = self.platform.store.connection.execute(
            "SELECT e.task_id FROM executions e JOIN tasks t ON t.id=e.task_id "
            "WHERE e.agent_id=? AND e.status='interrupted' AND t.status='interrupted' "
            "ORDER BY e.updated_at DESC,e.id DESC LIMIT 1", (agent_id,)).fetchone()
        candidates = self._candidates(agent.organization_id, agent.workspace_id, agent.capabilities)
        if previous:
            # Prefer historical tasks only while their responsibility remains active and capabilities match; never treat this as human designation.
            candidates.sort(key=lambda item: item[1]["id"] != previous[0])
        return self._select(agent, candidates)

    def observe(self, run_id, event):
        """Consume structured trusted Runtime events, not terminal text or inferred process liveness."""
        from .runtime.process import RuntimeEvent

        if not isinstance(event, RuntimeEvent):
            raise ValueError("Lifecycle observation requires RuntimeEvent; model body text is not a runtime event")
        observed_at = event.timestamp
        now = self.organization.clock()
        if (isinstance(observed_at, bool) or not isinstance(observed_at, (int, float))
                or not math.isfinite(observed_at) or observed_at > now):
            raise ValueError("Runtime event time must be finite and already elapsed")
        states = {"runtime.started": "working", "agent.message": "working", "tool.started": "waiting",
                  "tool.finished": "working", "runtime.waiting": "waiting", "runtime.needs_input": "needs_input",
                  "agent.turn_ended": "waiting"}
        if event.kind not in states:
            return {"observed": False, "reason": "unsupported_event"}
        with self.platform.store.transaction() as db:
            row = db.execute("SELECT e.id,e.appointment_id,e.token,e.agent_id,r.status AS run_status "
                             "FROM executions e JOIN runs r ON r.id=e.run_id WHERE e.run_id=?", (run_id,)).fetchone()
            if row is None:
                raise ValueError("Run has no bound actual organization Execution")
            if row["run_status"] not in {"pending", "running"}:
                return {"observed": False, "reason": "run_ended"}
            execution = self.organization._execution(row["id"], row["token"])
            agent = self.organization.get_agent(execution.agent_id)
            # Host heartbeats and work events are independent; newer liveness must not hide actual Needs Input.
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
        # No lease renewal here: only heartbeats from the actual Runtime-owning host renew leases; historical output does not prove present liveness.
        return {"observed": True, "agent_id": agent.id, "work_status": states[event.kind]}

    def tick(self, events=()):
        observations = [self.observe(run_id, event) for run_id, event in events]
        return {**self.organization.reap(), "observations": observations}

    def work_once(self, selection: StartResult, *, execute=False, **options):
        """Enter the existing Runtime only on explicit execution requests; native approvals remain authoritative."""
        if execute is not True:
            raise PermissionError("work_once requires explicit execute=True; responsibility matching does not authorize model calls or external operations")
        if not isinstance(selection, StartResult):
            raise ValueError("work_once requires the actual selection returned by start/recover")
        if selection.execution is None:
            return None
        return self.platform.run_execution(selection.execution.id, selection.execution.token, **options)
