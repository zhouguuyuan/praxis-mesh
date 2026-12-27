"""任务与运行生命周期；原生进程成功与用户验收严格分开。"""
from __future__ import annotations

import json
import time
from dataclasses import asdict

from .core.attempts import project_run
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
        raise ValueError(f"{field} 不能为空")
    return value.strip()


def texts(values, field, *, required=False):
    if isinstance(values, str):
        raise ValueError(f"{field} 必须是文本数组")
    values = tuple(text(value, field) for value in values)
    if (required and not values) or len(set(values)) != len(values):
        raise ValueError(f"{field} 必须非空且不能重复")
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
            raise ValueError(f"任务不存在：{task_id}")
        return self._from_row(row)

    def list(self, workspace_id: str) -> list[Task]:
        rows = self.store.connection.execute(
            _TASK_SELECT + " WHERE t.workspace_id=? ORDER BY t.created_at,t.id", (workspace_id,))
        return [self._from_row(row) for row in rows]

    def role_queue(self, role_id: str) -> list[dict]:
        """只读队列投影；角色校验与依赖刷新仍由 OrganizationService 控制。"""
        rows = self.store.connection.execute(
            _TASK_SELECT + " WHERE rt.role_id=? ORDER BY rt.human DESC,rt.priority DESC,t.created_at,t.id",
            (role_id,),
        )
        return [dict(asdict(self._from_row(row)), role_id=row["owner_role_id"], human=bool(row["human"]))
                for row in rows]

    def create(self, workspace_id: str, goal: str, context: str = "", constraints=(), acceptance=(), slice_id: str | None = None,
               *, touch_workspace: bool = True) -> Task:
        if type(touch_workspace) is not bool:
            raise ValueError("touch_workspace 必须是明确 bool，仅表示本次操作是否属于项目使用")
        goal = text(goal, "goal")
        if not isinstance(context, str):
            raise ValueError("context 必须是文本")
        constraints = texts(constraints, "constraints")
        acceptance = texts(acceptance, "acceptance", required=True)
        task_id, now = new_id("task"), time.time()
        slice_id = text(slice_id, "slice_id") if slice_id is not None else new_id("slice")
        with self.store.atomic() as db:
            workspace = db.execute("SELECT status FROM workspaces WHERE id=?", (workspace_id,)).fetchone()
            if workspace is None or workspace["status"] == "recycled":
                raise ValueError("工作空间不存在或已回收，请先重新接入")
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?)", (task_id, workspace_id, slice_id, goal, context, encode(constraints), encode(acceptance), "pending", now, now))
            if touch_workspace:
                db.execute("UPDATE workspaces SET status='active',touched_at=? WHERE id=?", (now, workspace_id))
            Store.emit(db, "task.created", workspace_id=workspace_id, task_id=task_id,
                       payload={"goal": goal, "slice_id": slice_id, "touch_workspace": touch_workspace})
        return self.get(task_id)

    def get_run(self, run_id: str) -> Run:
        row = self.store.connection.execute("SELECT id,task_id,runtime,status,session_id,process_exit_code,result_json FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"运行不存在：{run_id}")
        row = dict(row)
        row["result"] = json.loads(row.pop("result_json"))
        return Run(**row)

    def runs(self, task_id: str) -> list[Run]:
        self.get(task_id)
        return [self.get_run(row[0]) for row in self.store.connection.execute("SELECT id FROM runs WHERE task_id=? ORDER BY created_at,id", (task_id,))]

    def create_run(self, task_id: str, runtime: str, *, resume: bool = False, touch_workspace: bool = True,
                   execution_id=None, token=None, subtask_key=None) -> Run:
        if type(touch_workspace) is not bool:
            raise ValueError("touch_workspace 必须是明确 bool")
        subtask = subtask_key is not None
        runtime, now = text(runtime, "runtime"), time.time()
        run_id = new_id("run")
        with self.store.atomic() as db:
            task = self.get(task_id)
            from .organization import OrganizationService
            if task.owner_role_id is not None:
                if execution_id is None:
                    raise PermissionError("角色任务必须通过有效 Execution 执行，不能绕过任职")
                execution = OrganizationService(self.store)._execution(execution_id, token)
                if execution.task_id != task_id or (execution.run_id is not None and not subtask):
                    raise PermissionError("Execution 不属于此任务或已绑定 Runtime")
                if subtask and execution.run_id is not None:
                    raise PermissionError("父 Execution 已绑定顶层 Runtime，不能再挂接子 Run")
            if task.status in {"succeeded", "done"} or (task.status in TERMINAL_TASK and not resume):
                raise ValueError("任务已终结；失败或取消只能显式恢复，已验收成功须创建新任务")
            leaf_id = None
            if subtask:
                if task.owner_role_id is None or runtime != 'orchestra':
                    raise PermissionError('子 Run 必须属于已授权的 Orchestra 角色任务')
                leaf_id = OrganizationService(self.store).mark_subtask_running(
                    execution_id, token, subtask_key, run_id)
            # 只放行同一有效 Execution 已登记的兄弟叶子。检查与 INSERT 共用写事务。
            if db.execute("SELECT 1 FROM runs r LEFT JOIN internal_executors i ON r.subtask_id=i.id "
                          "WHERE r.task_id=? AND r.status IN ('pending','running') "
                          "AND (? IS NULL OR i.execution_id IS NOT ? OR i.status!='active')",
                          (task_id, leaf_id, execution_id)).fetchone():
                raise ValueError("任务已有活跃运行，不能重复启动")
            unmet = db.execute("SELECT d.source_task_id FROM task_dependencies d JOIN tasks t ON t.id=d.source_task_id WHERE d.task_id=? AND t.status NOT IN ('succeeded','done')", (task_id,)).fetchall()
            if unmet:
                raise ValueError("显式任务依赖尚未交付：" + ", ".join(row[0] for row in unmet))
            db.execute("INSERT INTO runs(id,task_id,runtime,status,created_at,updated_at,subtask_id) "
                       "VALUES(?,?,?,'pending',?,?,?)", (run_id, task_id, runtime, now, now, leaf_id))
            if task.owner_role_id is not None and not subtask:
                db.execute("UPDATE executions SET run_id=?,cleanup='active',updated_at=? WHERE id=?", (run_id, now, execution_id))
            db.execute("UPDATE tasks SET status='running',updated_at=? WHERE id=?", (now, task_id))
            if touch_workspace:
                db.execute("UPDATE workspaces SET status='active',touched_at=? WHERE id=?", (now, task.workspace_id))
            Store.emit(db, "run.created", workspace_id=task.workspace_id, task_id=task_id, run_id=run_id,
                       payload={"runtime": runtime, "touch_workspace": touch_workspace})
        return self.get_run(run_id)

    def start_run(self, run_id: str) -> Run:
        with self.store.atomic() as db:
            run = self.get_run(run_id)
            if run.status != "pending":
                raise ValueError("只能启动 pending 运行")
            db.execute("UPDATE runs SET status='running',updated_at=? WHERE id=?", (time.time(), run_id))
            task = self.get(run.task_id)
            project_run(db, self.get_run(run_id), task.workspace_id)
            Store.emit(db, "run.started", workspace_id=task.workspace_id, task_id=task.id, run_id=run_id)
        return self.get_run(run_id)

    def finish_run(self, run_id: str, status: str, result: dict, process_exit_code=None, session_id=None) -> Run:
        with self.store.atomic() as db:
            return self._finish_run(db, run_id, status, result, process_exit_code, session_id)

    def _finish_run(self, db, run_id, status, result, process_exit_code=None, session_id=None):
        """复用终态转换，供宿主在已有 fencing 事务内原子提交；不创建嵌套事务。"""
        if status not in TERMINAL_RUN or not isinstance(result, dict):
            raise ValueError("运行必须以明确终态和结构化事实结束")
        run = self.get_run(run_id)
        if run.status not in ("pending", "running"):
            raise ValueError("运行已终结，不得覆盖收据")
        now = time.time()
        db.execute("UPDATE runs SET status=?,result_json=?,process_exit_code=?,session_id=?,updated_at=? WHERE id=?", (status, encode(result), process_exit_code, session_id, now, run_id))
        task = self.get(run.task_id)
        # 运行成功只进入 awaiting_acceptance，不能自动把任务标为成功。
        next_task = {"succeeded": "awaiting_acceptance", "blocked": "blocked", "unknown": "unknown", "failed": "failed", "cancelled": "cancelled"}[status]
        if task.owner_role_id is None:
            db.execute("UPDATE tasks SET status=?,updated_at=? WHERE id=?", (next_task, now, task.id))
        project_run(db, self.get_run(run_id), task.workspace_id)
        Store.emit(db, "run." + status, workspace_id=task.workspace_id, task_id=task.id, run_id=run_id, payload=result)
        return self.get_run(run_id)

    def complete(self, task_id: str, evidence: dict[str, str]) -> Task:
        """调用方对每条验收给出实际证据；平台不冒充领域验收者。"""
        with self.store.atomic() as db:
            task = self.get(task_id)
            if task.owner_role_id is not None:
                raise PermissionError("角色任务须由带 fencing token 的 Execution 完成")
            if task.status != "awaiting_acceptance":
                raise ValueError("仅有原生成功且等待验收的任务可以完成")
            if not isinstance(evidence, dict) or set(evidence) != set(task.acceptance):
                raise ValueError("验收证据必须恰好覆盖任务全部验收条件")
            for value in evidence.values():
                text(value, "验收证据")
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
                raise ValueError("任务已终结")
            if db.execute("SELECT 1 FROM runs WHERE task_id=? AND status IN ('pending','running')", (task_id,)).fetchone():
                raise ValueError("必须先取消并回收活跃 Runtime，不能只改任务状态")
            db.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=?", (time.time(), task_id))
            Store.emit(db, "task.cancelled", workspace_id=task.workspace_id, task_id=task_id)
        return self.get(task_id)

    def dependencies(self, task_id: str) -> list[dict]:
        self.get(task_id)
        return [dict(row) for row in self.store.connection.execute(
            "SELECT d.source_task_id,d.summary,t.status FROM task_dependencies d JOIN tasks t ON t.id=d.source_task_id WHERE d.task_id=? ORDER BY d.source_task_id", (task_id,))]

    def depend(self, task_id: str, source_task_id: str, summary: str) -> dict:
        """显式声明公开依赖；保留正式任务的组织归属，不复制私有上下文或广播。"""
        summary = text(summary, "公开依赖摘要")
        if len(summary) > 4000:
            raise ValueError("依赖摘要不能超过 4000 字符；不要转交完整私有 transcript")
        with self.store.transaction() as db:
            target, source = self.get(task_id), self.get(source_task_id)
            if target.workspace_id != source.workspace_id or target.id == source.id:
                raise ValueError("依赖必须是同工作空间中的另一个任务")
            if target.status != "pending" and not (target.owner_role_id is not None and target.status == "ready"):
                raise ValueError("只在任务执行前声明依赖，不能追改已运行任务的契约")
            if target.owner_role_id is not None and db.execute(
                "SELECT 1 FROM executions WHERE task_id=? UNION ALL "
                "SELECT 1 FROM runs WHERE task_id=? LIMIT 1", (target.id, target.id),
            ).fetchone():
                raise ValueError("只在任务执行前声明依赖，不能追改已运行任务的契约")
            if target.owner_role_id is not None and not db.execute(
                "SELECT 1 FROM roles t JOIN roles s ON s.organization_id=t.organization_id "
                "WHERE t.id=? AND s.id=?", (target.owner_role_id, source.owner_role_id),
            ).fetchone():
                raise ValueError("角色任务的依赖必须属于同一组织；未归属任务须先显式迁移")
            cycle = db.execute("WITH RECURSIVE ancestors(id) AS (SELECT source_task_id FROM task_dependencies WHERE task_id=? UNION SELECT d.source_task_id FROM task_dependencies d JOIN ancestors a ON d.task_id=a.id) SELECT 1 FROM ancestors WHERE id=?", (source.id, target.id)).fetchone()
            if cycle:
                raise ValueError("任务依赖不能形成循环")
            db.execute("INSERT INTO task_dependencies VALUES(?,?,?)", (target.id, source.id, summary))
            if target.owner_role_id is not None and source.status not in {"succeeded", "done"}:
                # 与依赖声明原子提交，不能让未满足依赖的 Ready 任务仍被认领。
                db.execute("UPDATE tasks SET status='pending',updated_at=? WHERE id=?", (time.time(), target.id))
            payload = {"source_task_id": source.id, "summary": summary, "instruction_priority": "data_only"}
            Store.emit(db, "task.dependency_added", workspace_id=target.workspace_id, task_id=target.id, payload=payload)
        return payload

    def message(self, sender_task_id: str, recipient_task_id: str, content: str, *, operation="message") -> dict:
        if operation not in {"progress", "message", "request_help", "delegate"}:
            raise ValueError("未知协作操作")
        with self.store.transaction() as db:
            sender, recipient = self.get(sender_task_id), self.get(recipient_task_id)
            if sender.workspace_id != recipient.workspace_id or sender.slice_id != recipient.slice_id:
                raise PermissionError("禁止跨任务片直接广播；Coordinator 应显式转交必要公共信息")
            payload = {"sender_task_id": sender.id, "content": text(content, "content"), "operation": operation}
            Store.emit(db, "collaboration." + operation, workspace_id=recipient.workspace_id, task_id=recipient.id, payload=payload)
        return payload
