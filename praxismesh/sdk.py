"""CLI、API、MCP 共用的平台服务；Runtime 是可注入边界。"""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Any

from .core.store import Store, encode
from .tasks import TaskManager
from .workspaces import WorkspaceManager
# 仅定位本进程实际启动的 Runtime；不能根据历史 PID 取消无关进程。
_ACTIVE: dict[tuple[str, str], Any] = {}
_ACTIVE_LOCK = threading.Lock()


def _runtime_cleanup_confirmed(process):
    """确认实际执行资源，不把退出码升级为完整后代树清理保证。"""
    return _cleanup_evidence(process.environment, process.process_exit_code)


def _cleanup_evidence(environment, exit_code):
    if not isinstance(environment, dict):
        return False
    ownership = environment.get('owner_watchdog')
    return (isinstance(ownership, dict) and ownership.get('scope') == 'process_tree'
            and ownership.get('cleanup') == 'confirmed' and type(ownership.get('native_exit_code')) is int
            and type(exit_code) is int and not environment.get('cleanup_error')
            and environment.get('kind') != 'ssh' and (not isinstance(environment.get('cleanup'), dict)
            or environment['cleanup'].get('status') != 'remote_unknown'))


def _cleanup_config(config):
    import math
    defaults = {"dry_run": True, "idle_after": 86400, "archive_after": 604800, "recycle_after": 2592000}
    if not isinstance(config, dict) or set(config) - set(defaults):
        raise ValueError("清理配置仅接受 dry_run 与生命周期阈值，不执行命令或删除用户目录")
    options = defaults | config
    thresholds = [options[key] for key in ("idle_after", "archive_after", "recycle_after")]
    if (type(options["dry_run"]) is not bool
            or any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in thresholds)
            or not 0 <= thresholds[0] <= thresholds[1] <= thresholds[2]):
        raise ValueError("dry_run 须为 bool，清理阈值须有限、单调递增且非负")
    return options


class Platform:
    def __init__(self, home: str | Path | None = None, *, runtime_factory=None, runtime_registry=None,
                 context_index=None, organization_index=None):
        if runtime_factory is not None and runtime_registry is not None:
            raise ValueError("runtime_factory 与 runtime_registry 只选一个执行来源")
        self.store = Store(home)
        self.workspaces = WorkspaceManager(self.store, on_recycled=self._workspace_recycled)
        from .coordination import Coordination
        self.coordination = Coordination(self.workspaces)
        self.tasks = TaskManager(self.store, cleanup=self._cleanup_execution)
        from .organization import OrganizationService
        self.organization = OrganizationService(self.store, cleanup=self._cleanup_execution)
        self.organization.patrol_factory = lambda: self.patrol
        self._runtime_registry = runtime_registry
        self._runtime_factory = runtime_registry.create if runtime_registry is not None else runtime_factory
        self._context_index = context_index
        if organization_index is not None:
            from .organization_retrieval import OrganizationRetrieval
            self.organization.memory_retrieval = OrganizationRetrieval(self.organization, organization_index)

    def onboard_workspace(self, workspace_id, *, apply=False, agent_task=False,
                         runtime=None, model=None, timeout=600):
        """显式写入持久项目使用说明；仅指定 Runtime 时执行一次项目说明任务。"""
        from .project_onboarding import onboard
        return onboard(self, workspace_id, apply=apply, agent_task=agent_task,
                       runtime=runtime, model=model, timeout=timeout)

    def _execution_heartbeat(self, execution_id, token, adapter, run_id, stop):
        appointment = self.organization.get_appointment(self.organization.get_execution(execution_id).appointment_id)
        ttl = appointment.expires_at - time.time()
        if ttl <= 0:
            raise PermissionError('任职已失效，不能启动心跳')
        interval = min(ttl / 3, 10)
        first_due = time.monotonic() + interval
        home = self.store.home

        def maintain():
            from .organization import OrganizationService
            due = first_due
            with Store(home) as store:
                service = OrganizationService(store)
                # 建连、锁等待与上次写入都计入周期，不在它们之后再完整等待一次。
                while not stop.wait(max(0, due - time.monotonic())):
                    try:
                        due = time.monotonic() + interval
                        service.heartbeat(appointment.id, token, ttl=ttl)
                    except Exception as exc:
                        with store.transaction() as db:
                            Store.emit(db, 'execution.heartbeat_failed', run_id=run_id,
                                       payload={'execution_id': execution_id, 'error': type(exc).__name__ + ': ' + str(exc)})
                        if adapter is not None:
                            adapter.cancel(run_id)
                        return
        thread = threading.Thread(target=maintain, name='organization-heartbeat', daemon=True)
        thread.start()
        return thread

    def _cleanup_execution(self, execution):
        """只清理本服务实际持有的 Runtime；历史 PID 不具备所有权证据。"""
        if execution.run_id is None:
            return execution.cleanup == 'not_started'
        with _ACTIVE_LOCK:
            adapter = _ACTIVE.get((str(self.store.home), execution.run_id))
        if adapter is None:
            run = self.tasks.get_run(execution.run_id)
            if run.status not in ('pending', 'running') and run.result.get('organization_cleanup') == 'confirmed':
                if (run.result.get('execution_kind') == 'in_process'
                        and run.result.get('cleanup_scope') == 'synchronous_callback'):
                    return True
                process = run.result.get('process', run.result)
                if isinstance(process, dict) and _cleanup_evidence(
                        process.get('environment'), process.get('process_exit_code', run.process_exit_code)):
                    return True
            # 仅消费本次私有 supervisor 已写的真实清理事实；绝不凭历史 PID 发信号。
            fact_path = self.store.home / 'runs' / run.id / 'owner.json'
            if fact_path.is_symlink() or not fact_path.is_file():
                return False
            try:
                with fact_path.open('rb') as stream:
                    raw = stream.read(16385)
                fact = json.loads(raw) if len(raw) <= 16384 else None
            except (OSError, ValueError):
                return False
            if (not isinstance(fact, dict) or fact.get('schema') != 'agentos.owner/1' or fact.get('run_id') != run.id
                    or fact.get('scope') != 'process_tree' or fact.get('cleanup') != 'confirmed'
                    or type(fact.get('native_exit_code')) is not int):
                return False
            result = run.result | {'organization_cleanup': 'confirmed', 'owner_watchdog': fact,
                                   'outcome': 'unknown', 'recovery': 'inspect_existing_artifacts_before_execution'}
            with self.store.transaction() as db:
                if self.tasks.get_run(run.id).status in ("pending", "running"):
                    self.tasks._finish_run(db, run.id, "unknown", result, fact['native_exit_code'], run.session_id)
                Store.emit(db, 'execution.owner_cleanup_recovered', task_id=execution.task_id, run_id=run.id,
                           payload={'execution_id': execution.id, 'ownership': fact, 'task_outcome': 'unknown'})
            return True
        adapter.cancel(execution.run_id)
        adapter.close()
        result = adapter.wait(execution.run_id)
        return _runtime_cleanup_confirmed(result)

    @staticmethod
    def _workspace_recycled(db, workspace_id):
        from .automation import AutomationService
        return AutomationService.disable_workspace_jobs(db, workspace_id, now=time.time())

    @property
    def commands(self):
        """Durable idempotency seam shared by CLI/API/MCP adapters."""
        from .commands import CommandBus
        return CommandBus(self.store)

    @property
    def execution(self):
        """v3 execution coordinator; existing run/task methods remain compatible."""
        from .execution import ExecutionCoordinator
        return ExecutionCoordinator(self)

    def close(self):
        self.store.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def events(self, workspace_id, *, task_id=None, after=0, limit=100):
        self.workspaces.get(workspace_id)
        if task_id is not None and self.tasks.get(task_id).workspace_id != workspace_id:
            raise PermissionError("任务不属于该工作空间")
        return self.store.events(workspace_id, task_id=task_id, after=after, limit=limit)

    def project_map(self, workspace_id):
        self.workspaces.get(workspace_id)
        row = self.store.connection.execute("SELECT payload_json FROM project_maps WHERE workspace_id=?", (workspace_id,)).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _stable_project_map(document):
        """去掉每次扫描都会变化的收据字段，只比较地图事实本身。"""
        stable = dict(document)
        stable.pop("generated_at", None)
        # incremental 是本次扫描相对基线的瞬时 delta，不是项目地图事实。
        stable.pop("incremental", None)
        counts = stable.get("counts")
        if isinstance(counts, dict):
            stable["counts"] = {key: value for key, value in counts.items()
                                  if key not in {"parsed_files", "reused_files"}}
        return stable

    def scan(self, workspace_id, *, full=False):
        from .intelligence import analyze
        workspace = self.workspaces.get(workspace_id)
        # 目录清单不完整时保留原基线；单文件解析失败不阻断其余文件的增量缓存。
        baseline = self.store.connection.execute("SELECT payload_json FROM map_baselines WHERE workspace_id=?", (workspace_id,)).fetchone()
        previous = json.loads(baseline[0]) if baseline and not full else None
        deterministic = analyze(workspace.root, previous)
        with self.store.transaction() as db:
            from .intelligence_models import preserve_semantics
            # 在事务内读取最新认知；静态维护不清空有效模型结果，也不触发模型重算。
            latest = db.execute("SELECT payload_json FROM project_maps WHERE workspace_id=?", (workspace_id,)).fetchone()
            latest_document = json.loads(latest[0]) if latest else None
            document = preserve_semantics(deterministic, latest_document)
            changed = (latest_document is None
                       or self._stable_project_map(document) != self._stable_project_map(latest_document))
            now = time.time()
            if changed:
                db.execute("INSERT INTO project_maps VALUES(?,?,?) ON CONFLICT(workspace_id) DO UPDATE SET payload_json=excluded.payload_json,updated_at=excluded.updated_at", (workspace_id, encode(document), now))
            if deterministic.get("discovery", {}).get("inventory_complete", deterministic.get("status") == "complete"):
                baseline = db.execute("SELECT 1 FROM map_baselines WHERE workspace_id=?", (workspace_id,)).fetchone()
                if changed or baseline is None:
                    db.execute("INSERT INTO map_baselines VALUES(?,?) ON CONFLICT(workspace_id) DO UPDATE SET payload_json=excluded.payload_json", (workspace_id, encode(deterministic)))
            if changed:
                Store.emit(db, "project_map.updated", workspace_id=workspace_id,
                           payload={"status": document.get("status"), "incremental": document.get("incremental"), "runtime_verified": False})
        return document

    def context(self, *, workspace_id=None, run_id=None):
        from .context import ContextEngine
        if (workspace_id is None) == (run_id is None):
            raise ValueError("上下文须明确且仅指定 Workspace 或 Run")
        engine = ContextEngine(self.store)
        scope = engine.scope_for_run(run_id) if run_id is not None else engine.workspace_scope(workspace_id)
        if self._context_index is not None:
            engine.vector = self._context_index.for_scope(self.store, scope)
        return engine

    def runtime_capabilities(self):
        from .runtime import discover_runtimes
        if self._runtime_registry is not None:
            return self._runtime_registry.discover(self.store.home)
        return discover_runtimes(self.store.home)

    def create_task(self, workspace_id, goal, context='', constraints=(), acceptance=(), *,
                    role_id=None, slice_id=None, idempotency_key=None):
        from .commands import request
        from .core.models import Task
        cmd = request("task.create", idempotency_key, workspace_id=workspace_id, goal=goal, context=context,
                      constraints=constraints, acceptance=acceptance, role_id=role_id, slice_id=slice_id)
        data = self.commands.dispatch(cmd, lambda c: self.organization.create_workspace_task(**c.payload), atomic=True)
        return Task(**(data | {"constraints": tuple(data["constraints"]), "acceptance": tuple(data["acceptance"])}))

    def complete_task(self, task_id, evidence, *, idempotency_key=None):
        from .commands import request
        cmd = request("task.attest", idempotency_key, task_id=task_id, evidence=evidence)
        self.execution.attest(cmd, task_id, evidence)
        return self.tasks.get(task_id)

    @property
    def organization_evolution(self):
        from .organization_evolution import OrganizationEvolution
        return OrganizationEvolution(self.organization)

    @property
    def organization_lifecycle(self):
        from .organization_lifecycle import OrganizationLifecycle
        return OrganizationLifecycle(self)

    def organization_router(self, resolver=None, services=None):
        from .organization_routing import OrganizationRouter
        return OrganizationRouter(self.organization, resolver=resolver, services=services)

    def run_execution(self, execution_id, token, *, timeout=None, session_id=None, **options):
        execution = self.organization.get_execution(execution_id)
        agent = self.organization.get_agent(execution.agent_id)
        if agent.runtime == 'orchestra':
            raise PermissionError('Orchestra 父 Execution 禁止整任务运行；请改用 dispatch_sub')
        model = options.pop("model", None if options.get("execution_mode") == "native" else agent.model)
        return self.run(execution.task_id, agent.runtime, model=model, timeout=timeout,
                        session_id=session_id, execution_id=execution_id, token=token, **options)

    def run(self, task_id, runtime=None, *, model=None, timeout=None, session_id=None,
            access="read-write", terminal=False, on_started=None, execution_id=None, token=None,
            owner_protection=False, execution_mode=None, channel=None, include_retrieval=True, idempotency_key=None, **runtime_options):
        return self.execution.run(task_id, runtime, model=model, timeout=timeout, session_id=session_id,
                                  access=access, terminal=terminal, on_started=on_started, execution_id=execution_id,
                                  token=token, owner_protection=owner_protection, execution_mode=execution_mode,
                                  channel=channel, include_retrieval=include_retrieval,
                                  idempotency_key=idempotency_key, **runtime_options)

    def dispatch_sub(self, execution_id, token, *, key, goal, acceptance, context='', constraints=(),
                     sub=None, compute=None, replaces=None, files=None, heavy=False):
        from .delegation import dispatch_sub
        return dispatch_sub(self, execution_id, token, key=key, goal=goal, acceptance=acceptance,
                            context=context, constraints=constraints, sub=sub, compute=compute,
                            replaces=replaces, files=files, heavy=heavy)

    def plan_subs(self, jobs):
        """纯规划显式的两项叶子合包；不鉴权、不登记、不启动 Runtime。"""
        from .delegation import plan_subs
        return plan_subs(jobs)

    def dispatch_subs(self, execution_id, token, jobs, *, compact=False):
        """同批并行，按输入顺序返回每个叶子的实际结果；不自动验收或重试。"""
        from .delegation import dispatch_subs
        return dispatch_subs(self, execution_id, token, jobs, compact=compact)

    def subtasks(self, execution_id, token):
        return self.organization.subtasks(execution_id, token)

    def accept_sub(self, execution_id, token, key, evidence):
        return self.organization.accept_subtask(execution_id, token, key, evidence)

    def run_adaptive(self, task_id, features, *, bindings, profiles=(), discovery=None,
                     transport="native", allow_upgrade=False):
        from .orchestration import execute_proposal
        return execute_proposal(self, task_id, features, bindings=bindings, profiles=profiles,
                                discovery=discovery, transport=transport, allow_upgrade=allow_upgrade)

    def run_orchestra(self, task_id, features, *, sub=None, super_target=None, execution_id=None, token=None,
                      compute=None):
        """按宿主指定的运行池成员派工。同步等待和进程清理期间由平台持有租约。"""
        from .compute import ComputeRequest, process_budget
        from .plugin_targets import orchestra_bindings
        from .plugins import PluginManager
        if features.deterministic:
            raise ValueError("确定性操作使用 program，不读取 Orchestra 目录")
        self.tasks.get(task_id)
        request = compute if compute is not None else ComputeRequest(1, 1024, label='orchestra')
        with process_budget(request) as budget:
            bindings, profiles = orchestra_bindings(PluginManager(self.store.home), sub=sub, super_target=super_target,
                                                    execution_id=execution_id, token=token, budget=budget)
            return self.run_adaptive(task_id, features, bindings=bindings, profiles=profiles, transport="gateway")

    def cancel(self, run_id, *, idempotency_key=None):
        return self.execution.cancel(run_id, idempotency_key=idempotency_key)

    def _cancel_native(self, run_id):
        run = self.tasks.get_run(run_id)
        if run.status not in ("pending", "running"):
            return False
        with _ACTIVE_LOCK:
            adapter = _ACTIVE.get((str(self.store.home), run_id))
        return bool(adapter and adapter.cancel(run_id))

    def terminal_capabilities(self, run_id):
        run = self.tasks.get_run(run_id)
        with _ACTIVE_LOCK:
            adapter = _ACTIVE.get((str(self.store.home), run_id))
        capabilities = adapter.capabilities() if adapter is not None else {}
        terminal = capabilities.get("terminal") is True or run.result.get("terminal") is True
        return {"run_id": run_id, "terminal": terminal, "active": adapter is not None,
                "send": terminal and adapter is not None and capabilities.get("send") is True,
                "resize": terminal and adapter is not None and capabilities.get("resize") is True,
                "read": terminal, "structured_receipts": False if terminal else None}

    def _terminal_adapter(self, run_id, capability):
        self.tasks.get_run(run_id)
        with _ACTIVE_LOCK:
            adapter = _ACTIVE.get((str(self.store.home), run_id))
        if adapter is None:
            raise ValueError("本服务未持有该活跃终端；不能根据历史 PID 或 Session 隐式重开")
        capabilities = adapter.capabilities()
        if capabilities.get("terminal") is not True or capabilities.get(capability) is not True:
            raise NotImplementedError("选定 Runtime 未提供该终端能力")
        return adapter

    def run_send(self, run_id, data):
        return self._terminal_adapter(run_id, "send").send(run_id, data)

    def run_resize(self, run_id, rows, cols):
        return self._terminal_adapter(run_id, "resize").resize(run_id, rows=rows, cols=cols)

    @staticmethod
    def _log_bounds(offset, limit):
        if type(offset) is not int or not 0 <= offset < 2**63:
            raise ValueError("offset 必须是非负文件偏移")
        if type(limit) is not int or not 1 <= limit <= 65536:
            raise ValueError("limit 必须为 1 到 65536 字节")

    def _read_run_log(self, run, filename, *, offset, limit):
        import base64
        import os
        import stat

        # 文件名仅由宿主入口选择；不信任结果中的路径，不跟随任何一级 symlink。
        descriptors = []
        try:
            parent = os.open(self.store.home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            descriptors.append(parent)
            for name in ("runs", run.id):
                parent = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                descriptors.append(parent)
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            descriptors.append(fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PermissionError("运行日志须为独立普通文件")
            if offset > info.st_size:
                raise ValueError("offset 超过当前日志末尾；请从头重新读取")
            data = os.pread(fd, limit, offset)
            end = os.fstat(fd).st_size
        finally:
            for fd in reversed(descriptors):
                os.close(fd)
        next_offset = offset + len(data)
        return {"data": base64.b64encode(data).decode("ascii"), "encoding": "base64",
                "offset": offset, "next_offset": next_offset,
                "eof": run.status not in {"pending", "running"} and next_offset >= end}

    def terminal_read(self, run_id, *, offset=0, limit=65536):
        self._log_bounds(offset, limit)
        run = self.tasks.get_run(run_id)
        if not self.terminal_capabilities(run_id)["terminal"]:
            raise ValueError("该 Run 不是已登记的终端运行，不能读取任意日志路径")
        return self._read_run_log(run, "stdout.terminal", offset=offset, limit=limit)

    def run_logs(self, run_id, *, stream="stdout", offset=0, limit=32768):
        """只读有界原始输出；缺失日志不伪装成空文件，也不重新启动 Run。"""
        self._log_bounds(offset, limit)
        if stream not in ("stdout", "stderr"):
            raise ValueError("stream 必须为 stdout 或 stderr")
        run = self.tasks.get_run(run_id)
        filename = "stderr.log" if stream == "stderr" else (
            "stdout.terminal" if self.terminal_capabilities(run_id)["terminal"] else "stdout.jsonl")
        try:
            chunk = self._read_run_log(run, filename, offset=offset, limit=limit)
        except FileNotFoundError:
            return {"run_id": run.id, "stream": stream, "available": False,
                    "data": "", "encoding": "base64", "offset": offset, "next_offset": offset,
                    "eof": run.status not in {"pending", "running"}}
        return {"run_id": run.id, "stream": stream, "available": True, **chunk}

    def recover(self, run_id, *, owner_stopped=False, idempotency_key=None):
        from .commands import request
        from .core.models import Run
        cmd = request("execution.recover", idempotency_key, run_id=run_id, owner_stopped=owner_stopped,
                      task_id=self.tasks.get_run(run_id).task_id)
        return Run(**self.commands.dispatch(cmd, lambda c: self._recover(run_id, owner_stopped), atomic=True))

    def _recover(self, run_id, owner_stopped):
        """宿主崩溃后的显式认领；不假装清理过原生进程，也不自动重放。"""
        with _ACTIVE_LOCK:
            active = (str(self.store.home), run_id) in _ACTIVE
        if active or owner_stopped is not True:
            raise ValueError("原运行仍在本服务中，或尚未确认原宿主已停止；先联系原宿主，不自动重复执行")
        run = self.tasks.finish_run(run_id, "unknown", {
            "reason": "调用方确认原宿主已停止，释放状态占用；原生进程和副作用需另行核实",
            "authority": "caller_attestation", "native_cleanup": "unknown", "automatic_replay": False,
        })
        # 若宿主在 command handler 中崩溃，原 command 可能仍是 pending。
        # 恢复只把它终结为不可自动重放的 failed，不凭恢复动作重放 Runtime。
        with self.store.atomic() as db:
            row = db.execute(
                "SELECT a.command_id FROM run_attempts a JOIN protocol_commands c ON c.id=a.command_id "
                "WHERE a.run_id=? AND c.status='pending'", (run_id,),
            ).fetchone()
            if row:
                self.commands.resolve_interrupted(row[0], owner_stopped=owner_stopped)
        return run

    def compute(self, task_id, operation, callback, request, *, execution_id=None, token=None):
        """先准入再走 program；等待资源时不启动 Run，执行前照常检查角色和代次。"""
        from .compute import admit
        self.tasks.get(task_id)
        with admit(request) as allocation:
            return self.program(task_id, operation, callback, execution_id=execution_id, token=token,
                                _allocation=allocation)

    def program(self, task_id, operation, callback, *, touch_workspace=True, execution_id=None, token=None,
                _allocation=None):
        """可信宿主同步操作；角色任务须显式绑定有效 Execution，不创建替身 Agent。

        callback 不得遗留未登记的异步工作；返回仅证明同步调用结束，不证明外部副作用。
        Python 回调不能被强行取消；撤任立即 fence，回调返回后也不能提交成功。
        """
        if not isinstance(operation, str) or not operation.strip() or not callable(callback):
            raise ValueError("确定性操作须有明确名称与可信宿主 callable，不从项目配置导入代码")
        task = self.tasks.get(task_id)
        if task.owner_role_id is None and (execution_id is not None or token is not None):
            raise ValueError("Execution 参数只用于已有角色归属的任务")
        if task.owner_role_id is not None and (execution_id is None or token is None):
            raise PermissionError("角色确定性操作须提供有效 execution_id 与 token；先通过任职认领任务")
        if execution_id is not None:
            current = self.organization._execution(execution_id, token)
            if self.organization.get_agent(current.agent_id).runtime == 'orchestra':
                raise PermissionError('Orchestra Super 只能通过 dispatch_sub 交付叶子，不能直接调用确定性父操作')
        run = self.tasks.create_run(task_id, "deterministic:" + operation, touch_workspace=touch_workspace,
                                    execution_id=execution_id, token=token)
        started_at = time.monotonic()
        callback_started = False
        lease_stop = threading.Event()
        lease_thread = None
        result = {"operation": operation, "execution_kind": "in_process", "process_exit_code": None}
        if _allocation is not None:
            result['compute'] = _allocation.to_dict()

        def record_cleanup():
            if execution_id is None:
                return
            # 这是本次同步调用确实已返回的事实，不把后台执行者一并假清理。
            with self.store.transaction() as db:
                active = db.execute("SELECT 1 FROM internal_executors WHERE execution_id=? AND status='active'",
                                    (execution_id,)).fetchone()
                result.update(organization_cleanup='unknown' if active else 'confirmed',
                              cleanup_scope='synchronous_callback')
                db.execute('UPDATE executions SET cleanup=?,updated_at=? WHERE id=? AND run_id=?',
                           (result['organization_cleanup'], time.time(), execution_id, run.id))

        def checkpoint():
            current = self.organization.get_execution(execution_id)
            self.organization.checkpoint(execution_id, token, current.checkpoint | {
                'run_id': run.id, 'program_result': {'run_id': run.id, 'operation': operation},
            })

        try:
            self.tasks.start_run(run.id)
            if execution_id is not None:
                lease_thread = self._execution_heartbeat(execution_id, token, None, run.id, lease_stop)
                with self.store.transaction():
                    self.organization._execution(execution_id, token)
            callback_started = True
            value = callback()
            if not isinstance(value, dict):
                raise ValueError("确定性操作须返回结构化事实，而非任务验收声明")
            encode(value)  # 在写收据前验证可持久化，不把非法返回值带入失败记录。
            result.update(output=value, duration_seconds=time.monotonic() - started_at)
            record_cleanup()
            if execution_id is not None:
                checkpoint()
            with self.store.transaction() as db:
                if execution_id is not None:
                    current = self.organization._execution(execution_id, token)
                    db.execute("UPDATE tasks SET status='awaiting_acceptance',updated_at=? WHERE id=?",
                               (time.time(), task_id))
                    db.execute("UPDATE agents SET work_status='waiting' WHERE id=?", (current.agent_id,))
                Store.emit(db, "program.completed", workspace_id=task.workspace_id, task_id=task_id,
                           run_id=run.id, payload={"operation": operation})
                return self.tasks._finish_run(db, run.id, "succeeded", result)
        except BaseException as exc:
            result.update(error={"type": type(exc).__name__, "message": str(exc)},
                          partial_effects='unknown' if callback_started else 'not_started',
                          duration_seconds=time.monotonic() - started_at)
            record_cleanup()
            authority_lost = False
            if execution_id is not None:
                try:
                    checkpoint()
                    if result['organization_cleanup'] == 'confirmed':
                        self.organization.finish(execution_id, token, 'failed' if callback_started else 'blocked')
                except PermissionError:
                    authority_lost = True
                    result['authority_lost'] = True
            status = ('unknown' if authority_lost else 'failed') if callback_started else 'blocked'
            self.tasks.finish_run(run.id, status, result)
            raise
        finally:
            lease_stop.set()
            if lease_thread is not None:
                lease_thread.join(timeout=2)

    def git(self, workspace_id):
        from .git_integration import GitIntegration
        return GitIntegration(self, workspace_id)

    def complete_with_git(self, task_id, evidence, *, paths, idempotency_key=None):
        """宿主显式选择的 Auto Git：验收成功后存档；失败不倒写任务或盲目重试。"""
        if idempotency_key is not None:
            from .commands import request
            cmd = request('task.attest_with_git', idempotency_key, task_id=task_id, evidence=evidence, paths=paths)
            snapshot = self.commands.dispatch(cmd, lambda c: self.complete_with_git(
                task_id, c.payload['evidence'], paths=c.payload['paths'])['git'])
            return {'task': self.tasks.get(task_id), 'git': snapshot}
        service = self.git(self.tasks.get(task_id).workspace_id)
        service.snapshot(task_id, paths)  # 先验证文件与仓库，不在验收前写 Git 对象。
        task = self.complete_task(task_id, evidence)
        try:
            snapshot = service.snapshot(task_id, paths, apply=True)
        except Exception as exc:
            from .git_integration import GitError
            raise GitError("任务已验收；Git 存档未获完整确认，请先检查 Events/ref，不要重跑原任务：" + str(exc)) from exc
        return {"task": task, "git": snapshot}

    @property
    def patrol(self):
        from .patrol import Patrol
        return Patrol(self)

    def automation(self, *, clock=time.time):
        from .automation import AutomationService, DispatchResult
        service = AutomationService(self.store, self, clock=clock)

        def agent_task(api, event):
            config = event.config
            allowed = {"goal", "context", "constraints", "acceptance", "role_id", "runtime", "model", "timeout", "access",
                       "gateway_config", "gateway_url", "seatmux_agent", "seatmux_account", "execution_mode", "channel"}
            if set(config) - allowed:
                raise ValueError("agent_task 配置仅接受任务目标、验收与已注册资源适配参数；不能执行命令或扩大权限")
            options = {}
            if config["runtime"] == "orchestra":
                # 显式市场部署已有私有配置/端点；不要求用户再次复制这些派生值。
                if config.get("gateway_config"):
                    options["config"] = config["gateway_config"]
                if config.get("gateway_url"):
                    options["gateway_url"] = config["gateway_url"]
            elif config["runtime"] == "seatmux":
                if not config.get("seatmux_agent"):
                    raise ValueError("SeatMux 自动化须明确提供 seatmux_agent")
                options = {"agent": config["seatmux_agent"], "account": config.get("seatmux_account", "auto")}
            options.update({key: config[key] for key in ("execution_mode", "channel") if config.get(key) is not None})
            task = api.create_task(event.workspace_id, config["goal"], config.get("context", ""),
                                   config.get("constraints", ()), config["acceptance"], role_id=config.get("role_id"))
            run = api.run(task.id, config["runtime"], model=config.get("model"), timeout=config.get("timeout"),
                          access=config.get("access", "read-write"), **options)
            return DispatchResult(task.id, run.id)

        def project_scan(api, event):
            if set(event.config) - {"full"} or type(event.config.get("full", False)) is not bool:
                raise ValueError("project_scan 仅接受 full 布尔配置，不调用模型或导入代码")
            criterion = "地图已持久化且扫描完整或部分状态真实可读"
            task = api.tasks.create(event.workspace_id, "按有界预算增量维护项目地图，明确未观测范围", acceptance=[criterion], touch_workspace=False)

            def scan_operation():
                document = api.scan(event.workspace_id, full=event.config.get("full", False))
                if document.get("schema") != "agentos.project-map/1" or document.get("status") not in {"complete", "partial"}:
                    raise ValueError("扫描没有返回已声明地图契约")
                return {"workspace_id": event.workspace_id, "schema": document["schema"],
                        "scan_status": document["status"], "generated_at": document.get("generated_at"),
                        "files_observed": len(document.get("physical", {}).get("files", [])),
                        "model_calls": 0, "runtime_verified": False}

            run = api.program(task.id, "project_scan", scan_operation, touch_workspace=False)
            api.tasks.complete(task.id, {criterion: encode(run.result["output"])})
            return DispatchResult(task.id, run.id)

        def workspace_maintenance(api, event):
            options = _cleanup_config(event.config)
            criterion = "维护结果已记录，仅操作派生地图，源文件、未交付任务与成果保留"
            task = api.tasks.create(event.workspace_id, "按显式生命周期阈值安全维护工作空间", acceptance=[criterion], touch_workspace=False)

            def maintain_operation():
                own_run = next(run for run in api.tasks.runs(task.id) if run.status == "running")
                actions = api.workspaces.maintain(workspace_id=event.workspace_id, now=clock(),
                                                  maintenance_run_id=own_run.id, **options)
                disabled_jobs = [job_id for action in actions for job_id in action.get("disabled_jobs", [])]
                return {"workspace_id": event.workspace_id, "actions": actions, "disabled_jobs": disabled_jobs,
                        "dry_run": options["dry_run"], "source_deleted": False,
                        "artifacts_deleted": False, "model_calls": 0}

            run = api.program(task.id, "workspace_maintenance", maintain_operation, touch_workspace=False)
            api.tasks.complete(task.id, {criterion: encode(run.result["output"])})
            return DispatchResult(task.id, run.id)

        service.register("agent_task", agent_task)
        service.register("project_scan", project_scan)
        service.register("workspace_maintenance", workspace_maintenance)
        from .observer import register as register_observer
        register_observer(service, clock)
        from .patrol import CALLBACK
        service.register(CALLBACK, lambda api, event: api.patrol.dispatch(service, event))
        return service

    def schedule_observer(self, workspace_id, *, interval_seconds=86400, enabled=False, max_proposals=10,
                          stale_after_days=14, min_duplicate_bytes=256):
        from .observer import schedule
        return schedule(self, workspace_id, interval_seconds=interval_seconds, enabled=enabled,
                        max_proposals=max_proposals, stale_after_days=stale_after_days,
                        min_duplicate_bytes=min_duplicate_bytes)

    def observer_status(self, workspace_id):
        from .observer import status
        return status(self, workspace_id)

    def schedule_map(self, workspace_id, *, interval_seconds=3600, enabled=False):
        if type(enabled) is not bool:
            raise ValueError("enabled 必须是显式 bool")
        if self.workspaces.get(workspace_id).status == "recycled":
            raise ValueError("工作空间已回收；先重新 attach 项目，再明确恢复维护计划")
        scheduler = self.automation()
        job_id = "project-map-" + workspace_id
        scheduler.create_job(job_id, workspace_id=workspace_id, callback="project_scan", trigger="interval",
                             interval_seconds=interval_seconds, config={"full": False})
        if enabled:
            scheduler.set_enabled(job_id, True)
        return scheduler.job(job_id)

    def schedule_cleanup(self, workspace_id, *, interval_seconds=86400, enabled=False,
                         dry_run=True, idle_after=86400, archive_after=604800, recycle_after=2592000):
        if type(enabled) is not bool:
            raise ValueError("enabled 必须是显式 bool")
        if self.workspaces.get(workspace_id).status == "recycled":
            raise ValueError("工作空间已回收；先重新 attach 项目，再明确恢复维护计划")
        options = _cleanup_config({"dry_run": dry_run, "idle_after": idle_after,
                                   "archive_after": archive_after, "recycle_after": recycle_after})
        scheduler = self.automation()
        job_id = "workspace-cleanup-" + workspace_id
        scheduler.create_job(job_id, workspace_id=workspace_id, callback="workspace_maintenance",
                             trigger="interval", interval_seconds=interval_seconds, config=options)
        if enabled:
            scheduler.set_enabled(job_id, True)
        return scheduler.job(job_id)

    def cleanup_status(self, workspace_id):
        workspace = self.workspaces.get(workspace_id)
        jobs = [job for job in self.automation().jobs(workspace_id) if job["callback"] == "workspace_maintenance"]
        return {"workspace_id": workspace_id, "kind": workspace.kind, "status": workspace.status,
                "jobs": jobs, "source_deletion_supported": False, "artifact_deletion_supported": False}

    def map_maintenance_status(self, workspace_id):
        document = self.project_map(workspace_id)
        scheduler = self.automation()
        jobs = [job for job in scheduler.jobs(workspace_id) if job["callback"] == "project_scan"]
        return {"workspace_id": workspace_id, "map_present": document is not None,
                "generated_at": document.get("generated_at") if document else None,
                "freshness": "unknown", "execution_gate": False, "jobs": jobs,
                "detail": "定时扫描不等于实时文件监视；地图缺失或过时不阻塞普通任务"}

    def capabilities(self):
        return {"workspace": {"enabled": True}, "tasks": {"enabled": True},
                "project_intelligence": {"enabled": True, "reason": "确定性提取；模型分析需显式回调"},
                "runtime": {"enabled": True, "reason": "真实模型和外部环境需要各自授权与验收"},
                "context": {"enabled": True},
                "terminal_send": {"enabled": True, "reason": "显式 POSIX PTY 的活跃本地 Run；batch/ACP 不支持终端输入"}}
