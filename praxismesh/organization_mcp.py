"""Optional MCP service bound to one Role/appointment generation; no member/Role registration or cross-Role claims."""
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
        raise ValueError("enable_execution must be an explicit bool, default read-only")
    if (execution_id is None) != (token is None) or (token is not None and (type(token) is not int or token < 1)):
        raise ValueError("Prebinding Execution requires both valid execution_id and integer token")
    if enable_execution and execution_id is None:
        raise ValueError("Execution mode requires host-bound Execution/token; tools cannot choose their own Role")
    if access not in {"read-only", "read-write"}:
        raise ValueError("access must explicitly be read-only or read-write; native permissions remain authoritative")
    if not isinstance(runtime_options, (dict, type(None))):
        raise ValueError("Runtime options must be an explicit host-provided object")
    options = dict(runtime_options or {})
    if not all(isinstance(key, str) for key in options):
        raise ValueError("Runtime options must be an explicit host-provided object")
    reserved = {"task_id", "runtime", "model", "timeout", "session_id", "execution_id", "token", "access", "on_started"}
    if reserved.intersection(options):
        raise ValueError("Runtime options cannot override task, Agent, appointment, model or access mode")

    with Platform(home, organization_index=organization_index) as platform:
        workspace = platform.workspaces.get(workspace_id)
        role = platform.organization.get_role(role_id)
        platform.organization._workspace(role.organization_id, workspace.id)
        org_id, resolved_home = role.organization_id, platform.store.home
        task_id = None
        slice_id = None
        if execution_id is not None:
            execution = platform.organization.get_execution(execution_id)
            appointment = platform.organization.get_appointment(execution.appointment_id)
            task = platform.tasks.get(execution.task_id)
            if (appointment.role_id != role_id or task.owner_role_id != role_id or task.workspace_id != workspace_id
                    or appointment.token != token or execution.token != token):
                raise PermissionError("Execution does not belong to the host-bound Workspace/Role/appointment generation")
            platform.organization.build_context(execution_id, token)
            task_id, slice_id = task.id, task.slice_id

    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise ImportError("Organization MCP requires the optional official mcp extra; no automatic installation or network access") from exc

    server = FastMCP("PraxisMesh Organization Role")
    run_lock = threading.Lock()

    def platform():
        return Platform(resolved_home, runtime_factory=runtime_factory, organization_index=organization_index)

    def scoped_execution(api, *, active=False):
        if execution_id is None:
            raise PermissionError("Host has no bound Execution; task-private context unavailable")
        execution = api.organization.get_execution(execution_id)
        appointment = api.organization.get_appointment(execution.appointment_id)
        task = api.tasks.get(execution.task_id)
        if (task.id != task_id or task.workspace_id != workspace_id or task.owner_role_id != role_id
                or appointment.role_id != role_id or appointment.token != token or execution.token != token):
            raise PermissionError("Bound execution scope changed; cross-Role/Workspace access rejected")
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
            raise ValueError("Pagination requires offset>=0 and 1<=limit<=100")

    @server.tool()
    async def capabilities_get() -> dict[str, Any]:
        """Report real fixed scope; model output/internal Subagents cannot expand host-bound permissions."""
        return {"workspace_id": workspace_id, "organization_id": org_id, "role_id": role_id,
                "execution_id": execution_id, "execution_enabled": enable_execution,
                "membership_tools": False, "role_acquisition_tools": False,
                "transport": "stdio", "native_permissions_changed": False,
                "request_cancellation_stops_runtime": False,
                "scope_boundary": "trusted_local_client_not_os_sandbox"}

    @server.tool()
    async def organization_get() -> dict[str, Any]:
        """Read Organization/Role definitions only, without other Workspaces, Agent sessions or private Task context."""
        with platform() as api:
            return {"organization": asdict(api.organization.get(org_id)),
                    "workspace": asdict(api.workspaces.get(workspace_id)),
                    "role": asdict(api.organization.get_role(role_id)),
                    "roles": [asdict(item) for item in api.organization.roles(org_id)]}

    @server.tool()
    async def project_map_get() -> dict[str, Any]:
        """Read the bound Workspace’s existing Project Map without scans or models."""
        with platform() as api:
            document = api.project_map(workspace_id)
            return {"map": document, "status": "missing" if document is None else document.get("status", "unknown")}

    @server.tool()
    async def role_queue(offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """Current Workspace/Role task summaries only, excluding other slices’ context/constraints/checkpoints."""
        pagination(offset, limit)
        with platform() as api:
            tasks = [task for task in api.organization.queue(role_id, refresh=False) if task["workspace_id"] == workspace_id]
            fields = {"id", "goal", "status", "owner_role_id", "priority", "human", "created_at", "updated_at"}
            return {"tasks": [{key: value for key, value in task.items() if key in fields}
                              for task in tasks[offset:offset + limit]], "total": len(tasks)}

    @server.tool()
    async def role_inbox(offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """Read public Role messages; only the prebound task slice may access its private messages."""
        pagination(offset, limit)
        with platform() as api:
            messages = visible_messages(api)
            return {"messages": messages[offset:offset + limit], "total": len(messages)}

    @server.tool()
    async def memory_search(query: str, limit: int = 10) -> dict[str, Any]:
        """Search public knowledge; valid bound execution may also search its own Task/Agent, never arbitrary private identities."""
        if not isinstance(query, str) or not query.strip() or len(query) > 400:
            raise ValueError("query must contain 1–400 characters")
        pagination(0, limit)
        with platform() as api:
            # ContextEngine initializes compatibility migrations before entering the scope-validation transaction.
            engine = api.context(workspace_id=workspace_id)
            # Validate private scope and read atomically; revocation/task transfer must not expose new-owner data.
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
                # Legacy platform adds public knowledge only, never wider private scope from self-reported Task/Slice.
                records.extend(engine.search(engine.workspace_scope(workspace_id), query, limit=limit))
                return {"records": records[:limit], "data_only": True, "scope": visibility}

    if execution_id is not None:
        @server.tool()
        async def execution_get() -> dict[str, Any]:
            """Read the sole prebound Execution; tool arguments cannot choose another identity or task."""
            with platform() as api:
                return asdict(scoped_execution(api))

        @server.tool()
        async def context_get() -> dict[str, Any]:
            """Load this appointment’s effective instructions/task/deliverables; reject stale generations without RAG-ranked authority."""
            with platform() as api:
                scoped_execution(api, active=True)
                result = api.organization.build_context(execution_id, token)
                result["inbox"] = visible_messages(api)
                return result

    if enable_execution:
        @server.tool()
        async def role_knowledge_remember(content: str, supersedes: str | None = None) -> dict[str, Any]:
            """Explicitly save shareable experience as Role knowledge, never full private context or promoted instructions."""
            with platform() as api:
                scoped_execution(api, active=True)
                memory = api.organization.learn(execution_id, token, content, supersedes=supersedes)
                return {"memory": asdict(memory), "data_only": True, "native_permissions_changed": False}

        @server.tool()
        async def organization_request(target_role_id: str, content: str, request_id: str,
                                       mode: str = "assistance") -> dict[str, Any]:
            """Send an explicit request and durable task to another Role without private source context or acquiring its appointment."""
            from .organization_collaboration import OrganizationCollaboration
            with platform() as api:
                scoped_execution(api, active=True)
                return OrganizationCollaboration(api.organization).request(
                    execution_id, token, target_role_id, content, request_id, mode=mode)

        @server.tool()
        async def organization_request_result(request_id: str) -> dict[str, Any]:
            """Read actual linked replies to this source Task’s sent requests; Task Done is not an automatic answer."""
            from .organization_collaboration import OrganizationCollaboration
            with platform() as api:
                scoped_execution(api, active=True)
                return OrganizationCollaboration(api.organization).result(execution_id, token, request_id)

        @server.tool()
        async def message_reply(message_id: str, content: str) -> dict[str, Any]:
            """Reply as the bound Execution’s actual Agent within its Role/slice; no identity selection or scope expansion."""
            with platform() as api:
                scoped_execution(api, active=True)
                return asdict(api.organization.reply(execution_id, token, message_id, content))

        @server.tool()
        async def execution_checkpoint(data: dict[str, Any]) -> dict[str, Any]:
            """Persist actual execution progress continuously rather than relying on final handoff."""
            with platform() as api:
                scoped_execution(api, active=True)
                return asdict(api.organization.checkpoint(execution_id, token, data))

        @server.tool()
        async def execution_finish(status: str, evidence: dict[str, str] | None = None) -> dict[str, Any]:
            """Finish this Execution; Done requires actual evidence per criterion, not native exit alone."""
            with platform() as api:
                scoped_execution(api, active=True)
                return asdict(api.organization.finish(execution_id, token, status, evidence=evidence))

        @server.tool()
        async def effect_prepare(operation_key: str, description: str) -> dict[str, Any]:
            """Record irreversible-effect intent for this Task; unknown outcomes forbid blind retries and this tool performs no external action."""
            with platform() as api:
                scoped_execution(api, active=True)
                return api.organization.prepare_effect(execution_id, token, operation_key, description)

        @server.tool()
        async def effect_resolve(operation_key: str, status: str, evidence: dict[str, Any]) -> dict[str, Any]:
            """Record applied/not_applied and evidence only after verifying actual external state."""
            with platform() as api:
                scoped_execution(api, active=True)
                return api.organization.resolve_effect(execution_id, token, operation_key, status, evidence)

        def execute(timeout):
            if not run_lock.acquire(blocking=False):
                raise ValueError("This service already has a Runtime call; no queue or automatic replay")
            try:
                with platform() as api:
                    execution = scoped_execution(api, active=True)
                    if execution.run_id is not None:
                        raise ValueError("This Execution already has a Run; the host must inspect and explicitly resume, never auto-replay")
                    return asdict(api.run_execution(execution_id, token, timeout=timeout,
                                                   session_id=session_id, access=access, **options))
            finally:
                run_lock.release()

        @server.tool()
        async def execution_run(timeout: float = 600) -> dict[str, Any]:
            """Explicitly start the bound Agent’s Runtime without Role/model/permission overrides, preserving native approvals."""
            if isinstance(timeout, bool) or not math.isfinite(timeout) or not 0 < timeout <= 86400:
                raise ValueError("timeout must be finite seconds between 0 and 86400")
            return await asyncio.to_thread(execute, timeout)

        @server.tool()
        async def execution_cancel() -> dict[str, Any]:
            """Cancel only this Execution’s registered in-flight Run, never processes from old PIDs."""
            with platform() as api:
                execution = scoped_execution(api)
                return {"cancelled": bool(execution.run_id and api.cancel(execution.run_id)),
                        "run_id": execution.run_id}

    return server
