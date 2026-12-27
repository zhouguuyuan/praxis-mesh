"""固定职责与任职代次的可选 MCP 服务；不开放组织成员/角色注册或跨角色领工。"""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import asdict
import math
import threading
from typing import Any

from .sdk import Platform


def create_server(home=None, *, workspace_id: str, role_id: str, execution_id=None,
                  token=None, enable_execution=False, runtime_factory=None,
                  runtime_options=None, access="read-write", session_id=None, organization_index=None):
    if type(enable_execution) is not bool:
        raise ValueError("enable_execution 必须是明确 bool，默认只读")
    if (execution_id is None) != (token is None) or (token is not None and (type(token) is not int or token < 1)):
        raise ValueError("预绑定 Execution 时必须同时提供有效 execution_id 和整数 token")
    if enable_execution and execution_id is None:
        raise ValueError("执行模式必须由宿主预先绑定 Execution 和 token；工具不能自行选择角色")
    if access not in {"read-only", "read-write"}:
        raise ValueError("access 必须明确为 read-only 或 read-write，原生权限仍然有效")
    if not isinstance(runtime_options, (dict, type(None))):
        raise ValueError("Runtime options 必须是宿主提供的明确对象")
    options = dict(runtime_options or {})
    if not all(isinstance(key, str) for key in options):
        raise ValueError("Runtime options 必须是宿主提供的明确对象")
    reserved = {"task_id", "runtime", "model", "timeout", "session_id", "execution_id", "token", "access", "on_started"}
    if reserved.intersection(options):
        raise ValueError("Runtime options 不能覆盖任务、Agent、任职、模型或访问模式")

    with Platform(home, organization_index=organization_index) as platform:
        workspace = platform.workspaces.get(workspace_id)
        role = platform.organization.get_role(role_id)
        platform.organization._workspace(role.organization_id, workspace.id)
        org_id, resolved_home = role.organization_id, platform.store.home
        task_id = None
        slice_id = None
        headed = False
        if execution_id is not None:
            execution = platform.organization.get_execution(execution_id)
            appointment = platform.organization.get_appointment(execution.appointment_id)
            task = platform.tasks.get(execution.task_id)
            if (appointment.role_id != role_id or task.owner_role_id != role_id or task.workspace_id != workspace_id
                    or appointment.token != token or execution.token != token):
                raise PermissionError("Execution 不属于宿主固定的 Workspace/Role/任职代次")
            platform.organization.build_context(execution_id, token)
            task_id, slice_id = task.id, task.slice_id
            from .patrol import HEADED_SUPER
            headed = (execution.run_id is None and
                      HEADED_SUPER in platform.organization.get_agent(execution.agent_id).capabilities)

    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise ImportError("组织 MCP 需要官方可选 mcp extra；不会自动安装或联网") from exc

    server = FastMCP("PraxisMesh Organization Role")
    run_lock = threading.Lock()

    def platform():
        return Platform(resolved_home, runtime_factory=runtime_factory, organization_index=organization_index)

    def scoped_execution(api, *, active=False):
        if execution_id is None:
            raise PermissionError("宿主没有绑定 Execution，不能访问任务私有上下文")
        execution = api.organization.get_execution(execution_id)
        appointment = api.organization.get_appointment(execution.appointment_id)
        task = api.tasks.get(execution.task_id)
        if (task.id != task_id or task.workspace_id != workspace_id or task.owner_role_id != role_id
                or appointment.role_id != role_id or appointment.token != token or execution.token != token):
            raise PermissionError("绑定的执行范围已变化，拒绝跨角色或跨工作空间访问")
        if active:
            api.organization._execution(execution_id, token)
        return execution

    def visible_messages(api):
        messages = []
        for message in api.organization.inbox(role_id, slice_id=slice_id):
            if message.task_id is not None:
                task = api.tasks.get(message.task_id)
                if task.workspace_id != workspace_id:
                    continue
            if message.slice_id is not None and message.slice_id != slice_id:
                continue
            messages.append(asdict(message))
        return messages

    def pagination(offset, limit):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("分页必须满足 offset>=0 和 1<=limit<=100")

    @server.tool()
    async def capabilities_get() -> dict[str, Any]:
        """报告真实固定范围；模型输出或内部 Subagent 不能扩大宿主预绑定权限。"""
        return {"workspace_id": workspace_id, "organization_id": org_id, "role_id": role_id,
                "execution_id": execution_id, "execution_enabled": enable_execution,
                "membership_tools": False, "role_acquisition_tools": False,
                "transport": "stdio", "native_permissions_changed": False,
                "request_cancellation_stops_runtime": False,
                "scope_boundary": "trusted_local_client_not_os_sandbox"}

    @server.tool()
    async def organization_get() -> dict[str, Any]:
        """只读组织与角色定义，不枚举其他工作空间、Agent 会话或任务私有上下文。"""
        with platform() as api:
            return {"organization": asdict(api.organization.get(org_id)),
                    "workspace": asdict(api.workspaces.get(workspace_id)),
                    "role": asdict(api.organization.get_role(role_id)),
                    "roles": [asdict(item) for item in api.organization.roles(org_id)]}

    @server.tool()
    async def project_map_get() -> dict[str, Any]:
        """读取固定工作空间已有 Project Map，不执行扫描或模型。"""
        with platform() as api:
            document = api.project_map(workspace_id)
            return {"map": document, "status": "missing" if document is None else document.get("status", "unknown")}

    @server.tool()
    async def role_queue(offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """当前 Workspace/Role 的任务概要；不返回其他任务片的 context/约束/检查点。"""
        pagination(offset, limit)
        with platform() as api:
            tasks = [task for task in api.organization.queue(role_id, refresh=False) if task["workspace_id"] == workspace_id]
            fields = {"id", "goal", "status", "owner_role_id", "priority", "human", "created_at", "updated_at"}
            return {"tasks": [{key: value for key, value in task.items() if key in fields}
                              for task in tasks[offset:offset + limit]], "total": len(tasks)}

    @server.tool()
    async def role_inbox(offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """读取本职责公开消息；仅预绑定任务片可以读取其片内消息。"""
        pagination(offset, limit)
        with platform() as api:
            messages = visible_messages(api)
            return {"messages": messages[offset:offset + limit], "total": len(messages)}

    @server.tool()
    async def memory_search(query: str, limit: int = 10) -> dict[str, Any]:
        """检索公共知识；有效预绑定执行可另检索自己的 Task/Agent，不接受任意私有身份。"""
        if not isinstance(query, str) or not query.strip() or len(query) > 400:
            raise ValueError("查询须为 1–400 字符")
        pagination(0, limit)
        with platform() as api:
            # ContextEngine 初始化包含自身兼容迁移，先完成它再进入范围校验事务。
            engine = api.context(workspace_id=workspace_id)
            # 私有范围验证与读取同事务，不能在撤任或任务迁移后读取新归属的资料。
            with (api.store.transaction() if execution_id is not None else nullcontext()):
                scopes = [("organization", org_id), ("workspace", workspace_id), ("role", role_id)]
                visibility = "organization_workspace_role_public"
                if execution_id is not None:
                    execution = scoped_execution(api, active=True)
                    scopes.extend((("task", execution.task_id), ("agent", execution.agent_id)))
                    visibility = "organization_workspace_role_task_agent_bound"
                records = []
                for scope, owner in scopes:
                    records.extend(asdict(item) for item in api.organization.memories(org_id, scope, owner, query=query))
                # 旧平台仅补充公开知识；不按自报 Task/Slice 扩大其私有范围。
                records.extend(engine.search(engine.workspace_scope(workspace_id), query, limit=limit))
                return {"records": records[:limit], "data_only": True, "scope": visibility}

    if execution_id is not None:
        @server.tool()
        async def execution_get() -> dict[str, Any]:
            """读取唯一预绑定 Execution；工具参数不能另选身份或任务。"""
            with platform() as api:
                return asdict(scoped_execution(api))

        @server.tool()
        async def context_get() -> dict[str, Any]:
            """加载本任职有效指令/任务与已有成果；旧代次被拒绝，不以 RAG 排名决定纪律。"""
            with platform() as api:
                scoped_execution(api, active=True)
                result = api.organization.build_context(execution_id, token)
                result["inbox"] = visible_messages(api)
                return result

    if headed:
        @server.tool()
        async def patrol_inbox() -> dict[str, Any]:
            """只读宿主预绑定任务的最新未读巡检数据；不是授权，无互发。"""
            with platform() as api:
                scoped_execution(api, active=True)
                return api.patrol.wait(execution_id, token, timeout=0, listening=True)

        if enable_execution:
            @server.tool()
            async def task_decompose(request_id: str, parts: list[dict[str, Any]]) -> dict[str, Any]:
                """分解当前正式任务并自动登记巡检。每项含 role_id、goal、acceptance 数组，可选 dependencies 等；同批重试沿用 request_id。不会启动模型。"""
                with platform() as api:
                    scoped_execution(api, active=True)
                    return api.patrol.decompose(execution_id, token, request_id, parts)

            @server.tool()
            async def patrol_ack(message_id: str) -> dict[str, Any]:
                """确认已接收本任务的指定巡检通知，不代表任务验收。"""
                with platform() as api:
                    scoped_execution(api, active=True)
                    return api.patrol.ack(execution_id, token, message_id)

    if enable_execution:
        @server.tool()
        async def role_knowledge_remember(content: str, supersedes: str | None = None) -> dict[str, Any]:
            """显式将可共享经验写入本职责知识；不保存整段私有上下文，不升级为指令。"""
            with platform() as api:
                scoped_execution(api, active=True)
                memory = api.organization.learn(execution_id, token, content, supersedes=supersedes)
                return {"memory": asdict(memory), "data_only": True, "native_permissions_changed": False}

        @server.tool()
        async def organization_request(target_role_id: str, content: str, request_id: str,
                                       mode: str = "assistance") -> dict[str, Any]:
            """向其他职责投递显式请求及持久任务；不共享来源私有上下文、不替目标领工。"""
            from .organization_collaboration import OrganizationCollaboration
            with platform() as api:
                scoped_execution(api, active=True)
                return OrganizationCollaboration(api.organization).request(
                    execution_id, token, target_role_id, content, request_id, mode=mode)

        @server.tool()
        async def organization_request_result(request_id: str) -> dict[str, Any]:
            """仅读取本来源任务已发请求的实际关联回复，Task Done 不自动成为答案。"""
            from .organization_collaboration import OrganizationCollaboration
            with platform() as api:
                scoped_execution(api, active=True)
                return OrganizationCollaboration(api.organization).result(execution_id, token, request_id)

        @server.tool()
        async def message_reply(message_id: str, content: str) -> dict[str, Any]:
            """以唯一绑定执行的真实 Agent 回复本职责/任务片消息；不能选择身份或扩大范围。"""
            with platform() as api:
                scoped_execution(api, active=True)
                return asdict(api.organization.reply(execution_id, token, message_id, content))

        @server.tool()
        async def execution_checkpoint(data: dict[str, Any]) -> dict[str, Any]:
            """持续保存本执行的实际进度；不依赖退出前交接。"""
            with platform() as api:
                scoped_execution(api, active=True)
                return asdict(api.organization.checkpoint(execution_id, token, data))

        @server.tool()
        async def execution_finish(status: str, evidence: dict[str, str] | None = None) -> dict[str, Any]:
            """结束本执行；Done 须逐项真实证据，原生退出不等于验收。"""
            with platform() as api:
                scoped_execution(api, active=True)
                return asdict(api.organization.finish(execution_id, token, status, evidence=evidence))

        @server.tool()
        async def effect_prepare(operation_key: str, description: str) -> dict[str, Any]:
            """记录本任务不可逆操作意图；未知结果禁止盲目重试，本工具不执行外部操作。"""
            with platform() as api:
                scoped_execution(api, active=True)
                return api.organization.prepare_effect(execution_id, token, operation_key, description)

        @server.tool()
        async def effect_resolve(operation_key: str, status: str, evidence: dict[str, Any]) -> dict[str, Any]:
            """仅在已核实外部实际状态时登记 applied/not_applied 及证据。"""
            with platform() as api:
                scoped_execution(api, active=True)
                return api.organization.resolve_effect(execution_id, token, operation_key, status, evidence)

        # 不能把宿主的只读、恢复或特定 Runtime 参数悄悄降级为默认的叶子启动。
        if access == 'read-write' and session_id is None and not options:
            def dispatch(jobs):
                with platform() as api:
                    scoped_execution(api, active=True)
                    return api.dispatch_subs(execution_id, token, jobs)

            @server.tool()
            async def execution_dispatch_batch(jobs: list[dict[str, Any]], execute: bool = False) -> dict[str, Any]:
                """明确 execute=true 后并行派发 1–4 个独立叶子。每项 key、goal、acceptance 数组；files 默认只读约定，非沙箱。不重放。"""
                if execute is not True:
                    raise PermissionError('须明确 execute=true')
                if any('sub' in job for job in jobs):
                    raise PermissionError('MCP 只能使用宿主默认 Sub 池，不能指定目标')
                return await asyncio.to_thread(dispatch, jobs)

        def execute(timeout):
            if not run_lock.acquire(blocking=False):
                raise ValueError("本服务已有 Runtime 调用；不排队或自动重放")
            try:
                with platform() as api:
                    execution = scoped_execution(api, active=True)
                    if execution.run_id is not None:
                        raise ValueError("本 Execution 已有 Run；请由宿主核实结果并显式恢复，不自动重放")
                    return asdict(api.run_execution(execution_id, token, timeout=timeout,
                                                   session_id=session_id, access=access, **options))
            finally:
                run_lock.release()

        @server.tool()
        async def execution_run(timeout: float = 600) -> dict[str, Any]:
            """显式启动预绑定 Agent 的 Runtime；不接受角色/模型/权限覆盖，保留原生审批。"""
            if isinstance(timeout, bool) or not math.isfinite(timeout) or not 0 < timeout <= 86400:
                raise ValueError("timeout 须为 0–86400 之间的有限秒数")
            return await asyncio.to_thread(execute, timeout)

        @server.tool()
        async def execution_cancel() -> dict[str, Any]:
            """只取消本 Execution 实际登记的在途 Run；不根据旧 PID 杀进程。"""
            with platform() as api:
                execution = scoped_execution(api)
                return {"cancelled": bool(execution.run_id and api.cancel(execution.run_id)),
                        "run_id": execution.run_id}

    return server
