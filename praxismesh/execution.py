"""Execution coordinator for the v3 protocol.

The coordinator is a compatibility seam: existing Runtime adapters and Task/Run
projections remain authoritative for their public contracts, while this module
records explicit grants, attempts, observations, receipts and attestations.
"""
from __future__ import annotations

import threading
import json
import time
from typing import Literal

from .commands import CommandBus, CommandConflict, request
from .core.attempts import observe
from .core.protocol import (
    Attestation,
    CommandEnvelope,
    ExecutionGrant,
    Observation,
    RunAttempt,
    protocol_id,
)
from .core.store import Store, encode


class ExecutionCoordinator:
    """Keep authorization, runtime execution and evidence in one narrow seam."""

    def __init__(self, platform):
        self.platform = platform
        self.store = platform.store
        self.commands = CommandBus(self.store)

    def grant_execution(
        self,
        task_id: str,
        runtime: str,
        *,
        access: Literal["read-only", "read-write"] = "read-write",
        actor: str = "local-user",
        authority: str = "caller",
        session_id: str | None = None,
        execution_id: str | None = None,
        token: int | None = None,
        capabilities=(),
        budget_usd: float | None = None,
        expires_at: float | None = None,
        idempotency_key: str | None = None,
    ) -> ExecutionGrant:
        if capabilities or budget_usd is not None:
            raise NotImplementedError("当前 Runtime 无法强制执行额外能力或预算限制")
        if idempotency_key is not None:
            command = CommandEnvelope("execution.grant", {
                "task_id": task_id, "runtime": runtime, "access": access, "session_id": session_id,
                "execution_id": execution_id, "token": token, "expires_at": expires_at,
            }, idempotency_key, actor=actor, authority=authority)
            grant_id = self.commands.dispatch(command, lambda _: self.grant_execution(
                task_id, runtime, access=access, actor=actor, authority=authority, session_id=session_id,
                execution_id=execution_id, token=token, expires_at=expires_at).grant_id, atomic=True)
            return self._grant(grant_id)
        task = self.platform.tasks.get(task_id)
        if task.owner_role_id is not None:
            if not execution_id or type(token) is not int:
                raise PermissionError("角色任务授权必须绑定有效 Execution 和 fencing token")
        elif execution_id is not None or token is not None:
            raise PermissionError("普通 Task 不能借用组织 Execution")
        grant = ExecutionGrant(
            task_id=task.id,
            workspace_id=task.workspace_id,
            runtime=runtime,
            access=access,
            actor=actor,
            authority=authority,
            fencing_token=str(token) if token is not None else protocol_id("fence"),
            execution_id=execution_id,
            session_id=session_id,
            capabilities=tuple(capabilities),
            budget_usd=budget_usd,
            expires_at=expires_at,
        )
        with self.store.atomic() as db:
            if execution_id is not None:
                self.platform.organization.runtime_binding(execution_id, token, task_id, runtime)
            db.execute(
                "INSERT INTO execution_grants "
                "(id,task_id,workspace_id,runtime,access,actor,authority,fencing_token,execution_id,session_id,"
                "capabilities_json,budget_usd,issued_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (grant.grant_id, grant.task_id, grant.workspace_id, grant.runtime, grant.access,
                 grant.actor, grant.authority, grant.fencing_token, grant.execution_id, grant.session_id,
                 encode(grant.capabilities), grant.budget_usd, grant.issued_at, grant.expires_at),
            )
            Store.emit(db, "execution.grant_issued", workspace_id=grant.workspace_id,
                       task_id=grant.task_id, payload={"grant_id": grant.grant_id, "runtime": runtime, "access": access})
        return grant

    def _grant(self, grant_id: str) -> ExecutionGrant:
        row = self.store.connection.execute(
            "SELECT * FROM execution_grants WHERE id=?", (grant_id,)
        ).fetchone()
        if row is None:
            raise ValueError("ExecutionGrant 不存在")
        if row["expires_at"] is not None and row["expires_at"] < time.time():
            raise PermissionError("ExecutionGrant 已过期")
        return ExecutionGrant(
            task_id=row["task_id"], workspace_id=row["workspace_id"], runtime=row["runtime"],
            access=row["access"], actor=row["actor"], authority=row["authority"],
            grant_id=row["id"], fencing_token=row["fencing_token"], execution_id=row["execution_id"],
            session_id=row["session_id"],
            capabilities=tuple(json.loads(row["capabilities_json"])), budget_usd=row["budget_usd"],
            issued_at=row["issued_at"], expires_at=row["expires_at"],
        )

    def observe_attempt(self, attempt_id: str, *, after: int = 0, limit: int = 100) -> list[Observation]:
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("after/limit 范围无效")
        rows = self.store.connection.execute(
            "SELECT * FROM protocol_observations WHERE attempt_id=? AND cursor>? ORDER BY cursor,id LIMIT ?",
            (attempt_id, after, limit),
        )
        return [Observation(
            attempt_id=row["attempt_id"], kind=row["kind"], payload=json.loads(row["payload_json"]),
            evidence_class=row["evidence_class"], cursor=row["cursor"], observation_id=row["id"],
            created_at=row["created_at"],
        ) for row in rows]


    def run(self, task_id, runtime, *, idempotency_key=None, **options):
        fields = {"model", "timeout", "session_id", "access", "terminal", "execution_id",
                  "owner_protection", "execution_mode", "channel", "include_retrieval", "resume_from_run_id",
                  "subtask", "subtask_key", "subtask_prompt", "sub_only", "harness", "host_channel", "executor"}
        if 'resume_from_attempt_id' in options:
            raise ValueError('显式 Attempt 恢复须使用 resume_attempt 和新的 ExecutionGrant')
        if idempotency_key is not None and (options.keys() - fields - {"token", "on_started"}
                                             or options.get("on_started") is not None or options.get("token") is not None):
            raise ValueError("带宿主私有参数的执行不能复用幂等键")
        name = "execution.resume" if options.get("session_id") is not None else "execution.submit"
        cmd = request(name, idempotency_key, task_id=task_id, runtime=runtime,
                      **{k: v for k, v in options.items() if k in fields})
        run_id = self.commands.dispatch(cmd, lambda c: self._execute(c, None, task_id, runtime, **options).id)
        return self.platform.tasks.get_run(run_id)

    def submit_attempt(self, command: CommandEnvelope, grant: ExecutionGrant) -> RunAttempt:
        name = "execution.resume" if grant.session_id is not None else "execution.submit"
        expected = {"task_id": grant.task_id, "grant_id": grant.grant_id}
        if name == "execution.resume":
            source = command.payload.get("resume_from_attempt_id")
            if not isinstance(source, str) or not source.strip():
                raise PermissionError("恢复命令必须明确指定历史 Attempt")
            expected["resume_from_attempt_id"] = source
        if (command.command != name or command.actor != grant.actor or command.authority != grant.authority
                or command.payload != expected):
            raise PermissionError("命令与授权范围不一致")

        def submit(cmd):
            if self._grant(grant.grant_id) != grant:
                raise PermissionError("授权已变化")
            return self._execute(cmd, grant, grant.task_id, grant.runtime, access=grant.access,
                                 session_id=grant.session_id,
                                 resume_from_attempt_id=expected.get("resume_from_attempt_id")).id

        return self.attempt_for(self.commands.dispatch(command, submit))

    def attempt_for(self, run_id):
        row = self.store.connection.execute(
            "SELECT id AS attempt_id,task_id,grant_id,run_id,runtime,status,unknown_reason,"
            "resumed_from_attempt_id,created_at,updated_at "
            "FROM run_attempts WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            raise ValueError("Run 没有对应 Attempt")
        return RunAttempt(**dict(row))

    def resume_attempt(self, command, attempt_id, grant):
        if command.command != "execution.resume" or command.payload.get("resume_from_attempt_id") != attempt_id:
            raise PermissionError("恢复命令必须绑定指定 Attempt")
        return self.submit_attempt(command, grant)

    def _resume_source(self, task_id, runtime, session_id, attempt_id, run_id):
        if session_id is None:
            if attempt_id is not None or run_id is not None:
                raise PermissionError("恢复必须指定 Session")
            return None
        # 旧 Run 可以没有 Attempt；显式来源必须精确匹配，不能退回同 Session 的另一条记录。
        row = self.store.connection.execute(
            "SELECT a.id, a.status AS attempt_status, r.status FROM runs r "
            "LEFT JOIN run_attempts a ON a.run_id=r.id AND a.task_id=r.task_id AND a.runtime=r.runtime "
            "WHERE r.task_id=? AND r.runtime=? AND r.session_id=? AND (? IS NULL OR a.id=?) "
            "AND (? IS NULL OR r.id=?) ORDER BY r.created_at DESC,r.id DESC LIMIT 1",
            (task_id, runtime, session_id, attempt_id, attempt_id, run_id, run_id),
        ).fetchone()
        if (not session_id or not row or row["status"] in ("pending", "running")
                or row["attempt_status"] in ("pending", "running")):
            raise PermissionError("恢复必须来自同一 Task 和 Runtime 的历史 Session")
        return row["id"]

    def cancel(self, run_id, *, idempotency_key=None):
        run = self.platform.tasks.get_run(run_id)
        row = self.store.connection.execute("SELECT id FROM run_attempts WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            cmd = request("run.cancel", idempotency_key, task_id=run.task_id, run_id=run_id)
            return self.commands.dispatch(cmd, lambda c: self.platform._cancel_native(run_id))
        cmd = request("execution.interrupt", idempotency_key, attempt_id=row[0])
        return self.interrupt_attempt(cmd, row[0]).payload["requested"]

    def interrupt_attempt(self, command, attempt_id):
        if command.command != "execution.interrupt" or command.payload != {"attempt_id": attempt_id}:
            raise ValueError("中断目标不匹配")

        def interrupt(cmd):
            row = self.store.connection.execute("SELECT run_id FROM run_attempts WHERE id=?", (attempt_id,)).fetchone()
            if not row or not row[0]:
                raise ValueError("Attempt 没有绑定 Run")
            run_id = row[0]
            task = self.platform.tasks.get(self.platform.tasks.get_run(run_id).task_id)
            requested = self.platform._cancel_native(run_id)
            with self.store.transaction() as db:
                obs = observe(db, attempt_id, "interrupt.requested",
                              {"run_id": run_id, "requested": requested, "runtime_stopped": None})
                Store.emit(db, "attempt.interrupt_requested", workspace_id=task.workspace_id,
                           task_id=task.id, run_id=run_id, payload=obs.to_dict())
                return obs

        data = self.commands.dispatch(command, interrupt)
        data.pop("schema")
        return Observation(**data)

    def attest(self, command, task_id, evidence):
        if command.command != "task.attest" or command.payload != {"task_id": task_id, "evidence": evidence}:
            raise ValueError("验收命令与证据不一致")

        def record(cmd):
            task = self.platform.tasks.get(task_id)
            role = task.owner_role_id is not None
            att = Attestation(task.id, cmd.payload["evidence"], cmd.actor,
                              "human_host_attestation" if role else "caller_attestation")
            accept = self.platform.organization.accept_task if role else self.platform.tasks.complete
            accept(task.id, att.evidence)
            db = self.store.connection
            db.execute("INSERT INTO protocol_attestations VALUES(?,?,?,?,?,?)",
                       (att.attestation_id, task.id, att.actor, att.authority, encode(att.evidence), att.created_at))
            Store.emit(db, "task.attested", workspace_id=task.workspace_id, task_id=task.id,
                       payload={"attestation_id": att.attestation_id, "authority": att.authority})
            return att

        data = self.commands.dispatch(command, record, atomic=True)
        data.pop("schema")
        return Attestation(**data)

    def _execute(self, command, grant, task_id, runtime=None, *, model=None, timeout=None, session_id=None,
            resume_from_attempt_id=None, resume_from_run_id=None,
            access: Literal["read-only", "read-write"] = "read-write", terminal=False, on_started=None,
            execution_id=None, token=None,
            owner_protection=False, execution_mode=None, channel=None, include_retrieval=True,
            process_budget=None, subtask=False, subtask_key=None, subtask_prompt=None, sub_only=False,
            **runtime_options):
        """显式执行一次；子 Run 复用父 Execution 的任职和 Runtime 生命周期，不覆盖父收据。"""
        if type(include_retrieval) is not bool or type(subtask) is not bool or type(sub_only) is not bool:
            raise ValueError('include_retrieval/subtask/sub_only 须为布尔值')
        if subtask and (not isinstance(subtask_key, str) or not subtask_key.strip()
                        or not isinstance(subtask_prompt, str) or not subtask_prompt.strip()
                        or execution_id is None or token is None or runtime != 'orchestra' or sub_only is not True):
            raise PermissionError('叶子执行必须绑定 Orchestra 父 Execution、明确 key/prompt 并启用 sub_only')
        if not subtask and (subtask_key is not None or subtask_prompt is not None or sub_only):
            raise ValueError('子执行参数只能用于 dispatch_sub')
        from .sdk import _ACTIVE, _ACTIVE_LOCK, _runtime_cleanup_confirmed
        from .runtime import RuntimeRequest, runtime_for
        from .runtime.receipts import classify_receipt

        if execution_mode not in (None, "managed", "native"):
            raise ValueError("execution_mode 只支持 managed/native")
        if channel is not None and execution_mode != "native":
            raise ValueError("channel 仅适用于明确的原生执行模式")
        if execution_mode == "native" and (not isinstance(channel, str) or not channel):
            raise ValueError("原生执行须明确选择 channel")
        requested_model = model
        task = self.platform.tasks.get(task_id)
        if grant is not None and grant.execution_id is not None:
            execution_id = grant.execution_id
            try:
                token = int(grant.fencing_token)
            except ValueError as exc:
                raise PermissionError("组织授权的 fencing token 无效") from exc
        if not subtask and execution_id is not None:
            bound = self.platform.organization.get_agent(
                self.platform.organization.get_execution(execution_id).agent_id
            )
            if bound.runtime == 'orchestra':
                raise PermissionError('Orchestra 父 Execution 禁止整任务运行；请改用 dispatch_sub')
        if execution_id is not None:
            runtime, default_model = self.platform.organization.runtime_binding(execution_id, token, task_id, runtime)
            if model is None and not subtask:
                model = default_model
        elif token is not None:
            raise ValueError("没有 execution_id 时不能提供 fencing token")
        workspace = self.platform.workspaces.get(task.workspace_id)
        from .config import resolve
        settings = resolve(self.store.home, workspace.root, runtime=runtime, model=model, timeout=timeout,
                           available_runtimes=self.platform._runtime_registry.names() if self.platform._runtime_registry is not None else None)
        runtime, model, timeout = settings["runtime"], settings["model"], settings["timeout"]
        if subtask:
            # 子目标不继承项目 config 或父 Super 的模型；显式 sub 才有目标 ID。
            model = requested_model
            runtime_options['sub_only'] = True
            if self.platform._runtime_factory is not None:
                # 可信测试/宿主 factory 可观察本次选择；部署插件仍从 RuntimeRequest 取 model。
                runtime_options['model'] = model
        if execution_mode == "native":
            # 原生模型名不继承托管目标 ID；仅本次显式模型可以覆盖原生默认。
            model = requested_model
            if not 1 <= timeout <= 3600:
                raise ValueError("原生任务超时须为 1–3600 秒；请明确选择较短超时，不自动截断配置")
        if runtime is None:
            raise ValueError("请显式选择 Runtime，或在用户/项目 config.toml 中配置 runtime")
        if (task.owner_role_id is not None and execution_id is None and runtime == 'orchestra'
                and not subtask and execution_mode != 'native'):
            raise PermissionError('Orchestra 角色任务不能整任务自动任职运行；请由 Super 认领后用 dispatch_sub 派发叶子')
        resume_from_attempt_id = self._resume_source(task.id, runtime, session_id, resume_from_attempt_id,
                                                     resume_from_run_id)
        if on_started is not None and not callable(on_started):
            raise ValueError("on_started 必须是可信宿主 callable")
        if type(terminal) is not bool or type(owner_protection) is not bool:
            raise ValueError("terminal 与 owner_protection 必须是显式 bool")
        if terminal:
            runtime_options["terminal"] = True
        if execution_mode is not None:
            runtime_options["execution_mode"] = execution_mode
        if channel is not None:
            runtime_options["channel"] = channel
        factory = self.platform._runtime_factory or runtime_for
        adapter = None
        try:
            adapter = factory(runtime, self.store.home, **runtime_options)
            modes = adapter.capabilities().get("execution_modes", "") if hasattr(adapter, "capabilities") else ""
            if execution_mode is not None and execution_mode not in modes.split(","):
                raise NotImplementedError("所选 Runtime 未声明此执行模式，不能静默忽略参数")
            selection = ({"execution": {"mode": execution_mode or "managed", "channel": channel,
                                         "requested_model": model}} if modes else {})
            from .runtime.process import ProcessRuntime
            if (not terminal and isinstance(adapter, ProcessRuntime)
                    and type(adapter)._spawn is ProcessRuntime._spawn
                    and (adapter.environment is None or adapter.environment.name in {'local', 'worktree'})):
                if process_budget is not None:
                    from .compute import ProcessBudget
                    if session_id or type(adapter).start is not ProcessRuntime.start:
                        raise NotImplementedError('进程预算仅适用于本机标准新启动路径')
                    if not isinstance(process_budget, ProcessBudget) or process_budget.allocation.pass_fds:
                        raise ValueError('Runtime 只接受不传递租约 FD 的进程预算')
                    selection['compute'] = process_budget.allocation.to_dict()
                if task.owner_role_id is not None or owner_protection:
                    adapter.owner_watchdog = True
            elif process_budget is not None:
                raise NotImplementedError('此 Runtime 不能消费本地进程预算，不静默忽略约束')
            if terminal and adapter.capabilities().get("terminal") is not True:
                raise NotImplementedError("选定 Runtime 不支持真实 PTY；不能降级成 Shell 或批处理")
        except BaseException as exc:
            if adapter is not None:
                try:
                    adapter.close()
                except Exception as close_error:
                    exc.add_note(f"Runtime 关闭失败：{close_error}")
            if execution_id is not None and not subtask:
                try:
                    current = self.platform.organization.get_execution(execution_id)
                    if current.status == 'running' and current.run_id is None:
                        self.platform.organization.finish(execution_id, token, 'blocked')
                except (PermissionError, ValueError):
                    pass
            raise
        auto_agent = None
        try:
            if task.owner_role_id is not None and execution_id is None:
                # 宿主显式执行是顶层 Agent 的合法启动 producer；不是内部子执行者自授角色。
                execution_id, token, auto_agent = self.platform.organization.claim_runtime(task, runtime, model)
            with self.store.transaction() as db:
                if grant is None:
                    grant = self.grant_execution(task_id, runtime, access=access, session_id=session_id,
                                                 execution_id=execution_id, token=token)
                elif self._grant(grant.grant_id) != grant or grant.workspace_id != workspace.id:
                    raise PermissionError("授权不匹配")
                if db.execute("SELECT 1 FROM run_attempts WHERE grant_id=?", (grant.grant_id,)).fetchone():
                    raise CommandConflict("授权已消费")
                run = self.platform.tasks.create_run(task_id, runtime, resume=session_id is not None,
                                                     execution_id=execution_id, token=token, subtask=subtask)
                if subtask:
                    self.platform.organization.mark_subtask_running(execution_id, token, subtask_key, run.id)
                attempt = RunAttempt(task_id, grant.grant_id, runtime, run_id=run.id,
                                     resumed_from_attempt_id=resume_from_attempt_id)
                db.execute("INSERT INTO run_attempts(id,task_id,grant_id,run_id,runtime,status,created_at,"
                           "updated_at,command_id,execution_id,resumed_from_attempt_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           (attempt.attempt_id, task_id, grant.grant_id, run.id, runtime, attempt.status,
                            attempt.created_at, attempt.updated_at, command.command_id, execution_id,
                            resume_from_attempt_id))
                Store.emit(db, "attempt.created", workspace_id=workspace.id, task_id=task_id, run_id=run.id,
                           payload={"attempt_id": attempt.attempt_id, "command_id": command.command_id})
                if terminal or selection:
                    db.execute("UPDATE runs SET result_json=? WHERE id=?",
                               (encode(selection | ({"terminal": True} if terminal else {})), run.id))
        except BaseException:
            adapter.close()
            if auto_agent is not None:
                self.platform.organization.close_agent(auto_agent)
            raise
        key = (str(self.store.home), run.id)
        started = False
        start_attempted = False
        receipt = {}
        observed_denial = False
        observed_failure = False
        incomplete_events = False
        lease_stop = threading.Event()
        lease_thread = None
        try:
            if execution_id is not None:
                lease_thread = self.platform._execution_heartbeat(execution_id, token, adapter, run.id, lease_stop)
            context = self.platform.context(run_id=run.id).build(run.id, include_retrieval=include_retrieval)
            context["dependencies"] = self.platform.tasks.dependencies(task.id)
            if len(encode(context)) > 16_000:
                raise ValueError("依赖摘要加入后超出上下文字符预算；请缩短显式转交的摘要，不静默截断目标")
            organization_context = (self.platform.organization.build_context(execution_id, token)
                                    if execution_id is not None and not subtask else None)
            request = RuntimeRequest.from_context(run.id, workspace.root, context, grant, organization_context,
                                                  model=model, timeout=timeout)
            if subtask:
                # from_context 仅复用 RuntimeRequest 的校验；替换掉父任务 spec，
                # 使适配器收到的 prompt 和结构化请求都只包含叶子公开边界。
                from dataclasses import replace
                request = replace(request, prompt=subtask_prompt, task_spec=None,
                                  context_ref=None, grant_ref=grant.grant_id)
            if grant.expires_at is not None and time.time() >= grant.expires_at:
                raise PermissionError("启动前授权已过期")
            if execution_id is not None:
                self.platform.organization._execution(execution_id, token)
            with _ACTIVE_LOCK:
                _ACTIVE[key] = adapter
            start_attempted = True
            if process_budget is not None and isinstance(adapter, ProcessRuntime):
                adapter.start(request, process_budget=process_budget)
            elif session_id:
                adapter.resume(request)
            else:
                adapter.start(request)
            started = True
            self.platform.tasks.start_run(run.id)
            if on_started is not None:
                on_started(run.id)
            for event in adapter.events(run.id):
                if execution_id is not None:
                    with self.store.transaction():
                        self.platform.organization._execution(execution_id, token)
                    if not subtask:
                        self.platform.organization_lifecycle.observe(run.id, event)
                with self.store.transaction() as db:
                    Store.emit(db, event.kind, workspace_id=workspace.id, task_id=task_id, run_id=run.id,
                               payload=event.payload)
                    observe(db, attempt.attempt_id, "runtime.event",
                            {"event_seq": db.execute("SELECT last_insert_rowid()").fetchone()[0],
                             "kind": event.kind})
                    if event.kind == "runtime.native_event" and event.payload.get("type") in ("system", "thread.started", "result"):
                        native_session = event.payload.get("session_id") or event.payload.get("thread_id")
                        if isinstance(native_session, str) and native_session:
                            db.execute("UPDATE runs SET session_id=?,updated_at=? WHERE id=?", (native_session, time.time(), run.id))
                if event.kind == "runtime.protocol_warning":
                    incomplete_events = True
                if event.kind == "runtime.native_event" and (event.payload.get("type") in ("error", "turn.failed") or event.payload.get("status") in ("error", "failed")):
                    observed_failure = True
                if event.kind == "agent.turn_ended":
                    receipt = event.payload
                if event.kind == "runtime.native_event" and (event.payload.get("error") or event.payload.get("permission_denials")):
                    raw_error = event.payload.get("error")
                    code = raw_error.get("code") if isinstance(raw_error, dict) else None
                    observed_denial = observed_denial or bool(event.payload.get("permission_denials")) or code in ("permission_required", "permission_denied")
            process = adapter.wait(run.id)
            result = process.to_dict()
            decision = classify_receipt(receipt, process.process_exit_code)
            if observed_denial:
                decision = {"status": "blocked", "reason": "执行期间原生权限被拒绝；不能由后续成功覆盖"}
            elif process.cancelled:
                decision = {"status": "cancelled", "reason": "本次 Runtime 已请求取消并回收；不代表其他进程或远端后代已清理"}
            elif process.timed_out or process.error or observed_failure:
                decision = {"status": "failed", "reason": process.error or ("原生明确失败事件不能被后续成功覆盖" if observed_failure else "运行超过时限")}
            elif incomplete_events:
                decision = {"status": "unknown", "reason": "原生事件存在解析缺口；不能排除丢失的失败或权限拒绝"}
            result.update(selection)
            result.update(classification=decision, receipt=receipt, native_started=True, terminal=terminal)
            with self.store.transaction() as db:
                if execution_id is not None:
                    if subtask:
                        self.platform.organization.record_subtask_result(
                            execution_id, token, subtask_key, run, decision['status'], result)
                    else:
                        result['organization_cleanup'] = 'confirmed' if _runtime_cleanup_confirmed(process) else 'unknown'
                        result['organization_auto_agent'] = auto_agent is not None
                        self.platform.organization.record_runtime_result(execution_id, token, run, result)
                return self.platform.tasks.finish_run(run.id, decision["status"], result,
                                             process.process_exit_code, process.session_id)
        except (Exception, KeyboardInterrupt) as exc:
            # 出错后清理本次 Runtime；已启动或不明时不做跨通道重放。
            adapter.close()
            failure = selection | {"error": {"type": type(exc).__name__, "message": str(exc)},
                       "native_started": True if started else (None if start_attempted else False), "terminal": terminal}
            if execution_id is not None:
                cleanup = 'unknown' if start_attempted else 'not_started'
                if start_attempted:
                    try:
                        observed = adapter.wait(run.id)
                    except (ValueError, KeyError):
                        observed = None
                    if observed is not None:
                        failure['process'] = observed.to_dict()
                        if _runtime_cleanup_confirmed(observed):
                            cleanup = 'confirmed'
                if subtask:
                    child_status = 'unknown' if start_attempted else 'blocked'
                    failure['classification'] = {'status': child_status, 'reason': failure['error']['message']}
                    self.platform.organization.record_subtask_result(
                        execution_id, token, subtask_key, run, child_status, failure)
                else:
                    failure['organization_cleanup'] = cleanup
                    try:
                        self.platform.organization.interrupt_runtime(execution_id, token, cleanup)
                    except PermissionError:
                        self.platform.organization.reap()
            if self.platform.tasks.get_run(run.id).status in ("pending", "running"):
                self.platform.tasks.finish_run(run.id, "unknown" if start_attempted else "blocked", failure)
            raise
        finally:
            lease_stop.set()
            if lease_thread is not None:
                lease_thread.join(timeout=2)
            with _ACTIVE_LOCK:
                _ACTIVE.pop(key, None)
            adapter.close()
            if auto_agent is not None:
                self.platform.organization.close_agent(auto_agent)

