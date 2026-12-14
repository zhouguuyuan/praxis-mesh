"""Task and run lifecycle; native process success remains distinct from user acceptance."""
from __future__ import annotations

import json
import time
from dataclasses import asdict

from .core.models import TERMINAL_RUN, TERMINAL_TASK, Run, Task
from .core.store import Store, encode, new_id

_TASK_SELECT = """
SELECT t.*, rt.role_id AS owner_role_id, COALESCE(rt.priority, 0) AS priority, rt.human,
       CASE WHEN rt.task_id IS NOT NULL THEN (
           SELECT e.checkpoint_json FROM executions e WHERE e.task_id = t.id
           ORDER BY e.created_at DESC, e.rowid DESC LIMIT 1
       ) END AS checkpoint_json
FROM tasks t LEFT JOIN role_tasks rt ON rt.task_id = t.id
"""


def text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must not be empty")
    return value.strip()


def texts(values, field, *, required=False):
    if isinstance(values, str):
        raise ValueError(f"{field} must be an array of text")
    values = tuple(text(value, field) for value in values)
    if (required and not values) or len(set(values)) != len(values):
        raise ValueError(f"{field} must be nonempty without duplicates")
    return values


class TaskManager:
    def __init__(self, store: Store, *, cleanup=None):
        self.store, self.cleanup = store, cleanup

    @staticmethod
    def _from_row(row) -> Task:
        row = dict(row)
        row["constraints"] = tuple(json.loads(row.pop("constraints_json")))
        row["acceptance"] = tuple(json.loads(row.pop("acceptance_json")))
        row.pop("human")
        checkpoint = row.pop("checkpoint_json")
        row["progress"] = json.loads(checkpoint) if checkpoint is not None else {}
        return Task(**row)

    def get(self, task_id: str) -> Task:
        row = self.store.connection.execute(_TASK_SELECT + " WHERE t.id=?", (task_id,)).fetchone()
        if row is None:
            raise ValueError(f"Task does not exist: {task_id}")
        return self._from_row(row)

    def list(self, workspace_id: str) -> list[Task]:
        rows = self.store.connection.execute(
            _TASK_SELECT + " WHERE t.workspace_id=? ORDER BY t.created_at,t.id", (workspace_id,))
        return [self._from_row(row) for row in rows]

    def role_queue(self, role_id: str) -> list[dict]:
        """Read-only queue projection; OrganizationService owns role validation and dependency refresh."""
        rows = self.store.connection.execute(
            _TASK_SELECT + " WHERE rt.role_id=? ORDER BY rt.human DESC,rt.priority DESC,t.created_at,t.id",
            (role_id,),
        )
        return [dict(asdict(self._from_row(row)), role_id=row["owner_role_id"], human=bool(row["human"]))
                for row in rows]

    def create(self, workspace_id: str, goal: str, context: str = "", constraints=(), acceptance=(), slice_id: str | None = None,
               *, touch_workspace: bool = True) -> Task:
        if type(touch_workspace) is not bool:
            raise ValueError("touch_workspace must be an explicit bool indicating whether this operation counts as project use")
        goal = text(goal, "goal")
        if not isinstance(context, str):
            raise ValueError("context must be text")
        constraints = texts(constraints, "constraints")
        acceptance = texts(acceptance, "acceptance", required=True)
        task_id, now = new_id("task"), time.time()
        slice_id = text(slice_id, "slice_id") if slice_id is not None else new_id("slice")
        with self.store.transaction() as db:
            workspace = db.execute("SELECT status FROM workspaces WHERE id=?", (workspace_id,)).fetchone()
            if workspace is None or workspace["status"] == "recycled":
                raise ValueError("Workspace is absent or reclaimed; reconnect it first")
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?)", (task_id, workspace_id, slice_id, goal, context, encode(constraints), encode(acceptance), "pending", now, now))
            if touch_workspace:
                db.execute("UPDATE workspaces SET status='active',touched_at=? WHERE id=?", (now, workspace_id))
            Store.emit(db, "task.created", workspace_id=workspace_id, task_id=task_id,
                       payload={"goal": goal, "slice_id": slice_id, "touch_workspace": touch_workspace})
        return self.get(task_id)

    def get_run(self, run_id: str) -> Run:
        row = self.store.connection.execute("SELECT id,task_id,runtime,status,session_id,process_exit_code,result_json FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"Run does not exist: {run_id}")
        row = dict(row)
        row["result"] = json.loads(row.pop("result_json"))
        return Run(**row)

    def runs(self, task_id: str) -> list[Run]:
        self.get(task_id)
        return [self.get_run(row[0]) for row in self.store.connection.execute("SELECT id FROM runs WHERE task_id=? ORDER BY created_at,id", (task_id,))]

    def create_run(self, task_id: str, runtime: str, *, resume: bool = False, touch_workspace: bool = True,
                   execution_id=None, token=None) -> Run:
        if type(touch_workspace) is not bool:
            raise ValueError("touch_workspace must be an explicit bool indicating whether this operation counts as project use")
        runtime, now = text(runtime, "runtime"), time.time()
        run_id = new_id("run")
        with self.store.transaction() as db:
            task = self.get(task_id)
            if task.owner_role_id is not None:
                from .organization import OrganizationService
                if execution_id is None:
                    raise PermissionError("Role tasks require valid Executions and cannot bypass appointments")
                execution = OrganizationService(self.store)._execution(execution_id, token)
                if execution.task_id != task_id or execution.run_id is not None:
                    raise PermissionError("Execution does not belong to this task or is already bound to a Runtime")
            if task.status in {"succeeded", "done"} or (task.status in TERMINAL_TASK and not resume):
                raise ValueError("Task is terminal; failures/cancellations require explicit recovery, accepted success requires a new task")
            if db.execute("SELECT 1 FROM runs WHERE task_id=? AND status IN ('pending','running')", (task_id,)).fetchone():
                raise ValueError("Task already has an active run; duplicate launch forbidden")
            unmet = db.execute("SELECT d.source_task_id FROM task_dependencies d JOIN tasks t ON t.id=d.source_task_id WHERE d.task_id=? AND t.status NOT IN ('succeeded','done')", (task_id,)).fetchall()
            if unmet:
                raise ValueError("Explicit task dependencies are not delivered:" + ", ".join(row[0] for row in unmet))
            db.execute("INSERT INTO runs(id,task_id,runtime,status,created_at,updated_at) VALUES(?,?,?,'pending',?,?)", (run_id, task_id, runtime, now, now))
            if task.owner_role_id is not None:
                db.execute("UPDATE executions SET run_id=?,cleanup='active',updated_at=? WHERE id=?", (run_id, now, execution_id))
            db.execute("UPDATE tasks SET status='running',updated_at=? WHERE id=?", (now, task_id))
            if touch_workspace:
                db.execute("UPDATE workspaces SET status='active',touched_at=? WHERE id=?", (now, task.workspace_id))
            Store.emit(db, "run.created", workspace_id=task.workspace_id, task_id=task_id, run_id=run_id,
                       payload={"runtime": runtime, "touch_workspace": touch_workspace})
        return self.get_run(run_id)

    def start_run(self, run_id: str) -> Run:
        with self.store.transaction() as db:
            run = self.get_run(run_id)
            if run.status != "pending":
                raise ValueError("Only pending runs can start")
            db.execute("UPDATE runs SET status='running',updated_at=? WHERE id=?", (time.time(), run_id))
            task = self.get(run.task_id)
            Store.emit(db, "run.started", workspace_id=task.workspace_id, task_id=task.id, run_id=run_id)
        return self.get_run(run_id)

    def finish_run(self, run_id: str, status: str, result: dict, process_exit_code=None, session_id=None) -> Run:
        with self.store.transaction() as db:
            return self._finish_run(db, run_id, status, result, process_exit_code, session_id)

    def _finish_run(self, db, run_id, status, result, process_exit_code=None, session_id=None):
        """Reuse terminal transitions for atomic host commits inside existing fencing transactions; never create nested transactions."""
        if status not in TERMINAL_RUN or not isinstance(result, dict):
            raise ValueError("Run must end with an explicit terminal state and structured facts")
        run = self.get_run(run_id)
        if run.status not in ("pending", "running"):
            raise ValueError("Run is terminal; receipt cannot be overwritten")
        now = time.time()
        db.execute("UPDATE runs SET status=?,result_json=?,process_exit_code=?,session_id=?,updated_at=? WHERE id=?", (status, encode(result), process_exit_code, session_id, now, run_id))
        task = self.get(run.task_id)
        # Successful runs enter awaiting_acceptance only; never automatically mark tasks successful.
        next_task = {"succeeded": "awaiting_acceptance", "blocked": "blocked", "unknown": "unknown", "failed": "failed", "cancelled": "cancelled"}[status]
        if task.owner_role_id is None:
            db.execute("UPDATE tasks SET status=?,updated_at=? WHERE id=?", (next_task, now, task.id))
        Store.emit(db, "run." + status, workspace_id=task.workspace_id, task_id=task.id, run_id=run_id, payload=result)
        return self.get_run(run_id)

    def complete(self, task_id: str, evidence: dict[str, str]) -> Task:
        """Callers provide actual evidence per acceptance criterion; the platform does not impersonate a domain reviewer."""
        with self.store.transaction() as db:
            task = self.get(task_id)
            if task.owner_role_id is not None:
                raise PermissionError("Role tasks must complete through a fenced Execution")
            if task.status != "awaiting_acceptance":
                raise ValueError("Only natively successful tasks awaiting acceptance can complete")
            if not isinstance(evidence, dict) or set(evidence) != set(task.acceptance):
                raise ValueError("Acceptance evidence must exactly cover every task criterion")
            for value in evidence.values():
                text(value, "Acceptance evidence")
            db.execute("UPDATE tasks SET status='succeeded',updated_at=? WHERE id=?", (time.time(), task_id))
            Store.emit(db, "task.completed", workspace_id=task.workspace_id, task_id=task_id,
                       payload={"evidence": evidence, "authority": "caller_attestation"})
        return self.get(task_id)

    def cancel(self, task_id: str) -> Task:
        if self.get(task_id).owner_role_id is not None:
            from .organization import OrganizationService
            return OrganizationService(self.store, cleanup=self.cleanup).cancel_task(task_id)
        with self.store.transaction() as db:
            task = self.get(task_id)
            if task.status in TERMINAL_TASK:
                raise ValueError("Task is terminal")
            if db.execute("SELECT 1 FROM runs WHERE task_id=? AND status IN ('pending','running')", (task_id,)).fetchone():
                raise ValueError("Cancel and reclaim the active Runtime first; changing task state alone is insufficient")
            db.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=?", (time.time(), task_id))
            Store.emit(db, "task.cancelled", workspace_id=task.workspace_id, task_id=task_id)
        return self.get(task_id)

    def dependencies(self, task_id: str) -> list[dict]:
        self.get(task_id)
        return [dict(row) for row in self.store.connection.execute(
            "SELECT d.source_task_id,d.summary,t.status FROM task_dependencies d JOIN tasks t ON t.id=d.source_task_id WHERE d.task_id=? ORDER BY d.source_task_id", (task_id,))]

    def depend(self, task_id: str, source_task_id: str, summary: str) -> dict:
        """Explicitly declare public dependencies while retaining organization ownership, without private context copies or broadcasts."""
        summary = text(summary, "Public dependency summary")
        if len(summary) > 4000:
            raise ValueError("Dependency summary must not exceed 4000 characters; never forward complete private transcripts")
        with self.store.transaction() as db:
            target, source = self.get(task_id), self.get(source_task_id)
            if target.workspace_id != source.workspace_id or target.id == source.id:
                raise ValueError("Dependency must be another task in the same workspace")
            if target.status != "pending" and not (target.owner_role_id is not None and target.status == "ready"):
                raise ValueError("Declare dependencies before task execution; never retroactively change an executed task’s contract")
            if target.owner_role_id is not None and db.execute(
                "SELECT 1 FROM executions WHERE task_id=? UNION ALL "
                "SELECT 1 FROM runs WHERE task_id=? LIMIT 1", (target.id, target.id),
            ).fetchone():
                raise ValueError("Declare dependencies before task execution; never retroactively change an executed task’s contract")
            if target.owner_role_id is not None and not db.execute(
                "SELECT 1 FROM roles t JOIN roles s ON s.organization_id=t.organization_id "
                "WHERE t.id=? AND s.id=?", (target.owner_role_id, source.owner_role_id),
            ).fetchone():
                raise ValueError("Role-task dependencies must share an organization; explicitly migrate unassigned tasks first")
            cycle = db.execute("WITH RECURSIVE ancestors(id) AS (SELECT source_task_id FROM task_dependencies WHERE task_id=? UNION SELECT d.source_task_id FROM task_dependencies d JOIN ancestors a ON d.task_id=a.id) SELECT 1 FROM ancestors WHERE id=?", (source.id, target.id)).fetchone()
            if cycle:
                raise ValueError("Task dependencies must not form cycles")
            db.execute("INSERT INTO task_dependencies VALUES(?,?,?)", (target.id, source.id, summary))
            if target.owner_role_id is not None and source.status not in {"succeeded", "done"}:
                # Commit atomically with dependency declarations so Ready tasks with unmet dependencies cannot still be claimed.
                db.execute("UPDATE tasks SET status='pending',updated_at=? WHERE id=?", (time.time(), target.id))
            payload = {"source_task_id": source.id, "summary": summary, "instruction_priority": "data_only"}
            Store.emit(db, "task.dependency_added", workspace_id=target.workspace_id, task_id=target.id, payload=payload)
        return payload

    def message(self, sender_task_id: str, recipient_task_id: str, content: str, *, operation="message") -> dict:
        if operation not in {"progress", "message", "request_help", "delegate"}:
            raise ValueError("Unknown collaboration operation")
        with self.store.transaction() as db:
            sender, recipient = self.get(sender_task_id), self.get(recipient_task_id)
            if sender.workspace_id != recipient.workspace_id or sender.slice_id != recipient.slice_id:
                raise PermissionError("Direct cross-task-fragment broadcasts are forbidden; Coordinators explicitly forward necessary public information")
            payload = {"sender_task_id": sender.id, "content": text(content, "content"), "operation": operation}
            Store.emit(db, "collaboration." + operation, workspace_id=recipient.workspace_id, task_id=recipient.id, payload=payload)
        return payload
