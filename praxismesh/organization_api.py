"""组织核心的本机 HTTP 适配；复用 Platform、认证中间件与同一持久状态。"""
from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .patrol import DEFAULT_INTERVAL_SECONDS as PATROL_INTERVAL


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OrganizationInput(Input):
    name: str = Field(min_length=1, max_length=200)
    kind: Literal["temporary", "persistent"] = "persistent"
    workspace_id: str | None = Field(default=None, min_length=1, max_length=200)


class WorkspaceLinkInput(Input):
    workspace_id: str = Field(min_length=1, max_length=200)


class RoleInput(Input):
    name: str = Field(min_length=1, max_length=200)
    purpose: str = Field(default="", max_length=8000)
    requirements: list[str] = Field(default_factory=list, max_length=100)
    capacity: int = Field(default=1, ge=1, le=100, strict=True)


class AgentInput(Input):
    workspace_id: str = Field(min_length=1, max_length=200)
    runtime: str = Field(min_length=1, max_length=100)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    capabilities: list[str] = Field(default_factory=list, max_length=100)


class AppointmentInput(Input):
    role_id: str = Field(min_length=1, max_length=200)
    ttl: float = Field(default=60, gt=0, le=86400, allow_inf_nan=False)


class TokenInput(Input):
    token: int = Field(ge=1, strict=True)


class PatrolMembers(Input):
    members: list[str] = Field(min_length=1, max_length=199)


class PatrolSchedule(PatrolMembers):
    interval_seconds: int = Field(default=PATROL_INTERVAL, ge=1, strict=True)
    stale_after: int = Field(default=1800, ge=1, strict=True)
    enabled: StrictBool = False


class DecompositionInput(TokenInput):
    request_id: str = Field(min_length=1, max_length=200)
    parts: list[dict] = Field(min_length=1, max_length=199)


class PatrolWait(TokenInput):
    listening: StrictBool = False
    timeout: float = Field(default=30, ge=0, le=60, allow_inf_nan=False)


class PatrolAck(TokenInput):
    message_id: str = Field(min_length=1, max_length=200)


class DispatchBatchInput(TokenInput):
    execute: StrictBool = False
    jobs: list[dict] = Field(min_length=1, max_length=4)


class HeartbeatInput(TokenInput):
    ttl: float = Field(default=60, gt=0, le=86400, allow_inf_nan=False)


class RoleTaskInput(Input):
    workspace_id: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=64000)
    acceptance: list[str] = Field(min_length=1, max_length=100)
    context: str = Field(default="", max_length=64000)
    constraints: list[str] = Field(default_factory=list, max_length=100)
    priority: int = Field(default=0, strict=True)
    human: StrictBool = False
    dependencies: list[str] = Field(default_factory=list, max_length=100)


class ClaimInput(TokenInput):
    task_id: str | None = Field(default=None, min_length=1, max_length=200)


class ExecutionRunInput(TokenInput):
    timeout: float = Field(default=600, gt=0, le=86400, allow_inf_nan=False)
    session_id: str | None = Field(default=None, min_length=1, max_length=1000)
    access: Literal["read-only", "read-write"] = "read-write"


class CheckpointInput(TokenInput):
    data: dict


class ReplyInput(TokenInput):
    message_id: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=64000)


class OrganizationRequestInput(TokenInput):
    target_role_id: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=64000)
    request_id: str = Field(min_length=1, max_length=200)
    mode: Literal["assistance", "collaboration"] = "assistance"


class OrganizationRequestResultInput(TokenInput):
    request_id: str = Field(min_length=1, max_length=200)


class FinishInput(TokenInput):
    status: Literal["done", "failed", "blocked", "interrupted", "cancelled"]
    evidence: dict[str, str] | None = None


class MessageInput(Input):
    role_id: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=64000)
    sender: str = Field(default="human", min_length=1, max_length=200)
    kind: Literal["inform", "request", "reply", "propose", "decide"] = "inform"
    mode: Literal["collaboration", "service", "assistance"] = "collaboration"
    task_id: str | None = Field(default=None, min_length=1, max_length=200)
    slice_id: str | None = Field(default=None, min_length=1, max_length=200)
    reply_to: str | None = Field(default=None, min_length=1, max_length=200)


class MemoryInput(Input):
    scope: Literal["organization", "workspace", "role", "task", "agent"]
    owner_id: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=64000)
    source: str = Field(min_length=1, max_length=2000)
    kind: Literal["knowledge", "instruction", "constraint"] = "knowledge"
    supersedes: str | None = Field(default=None, min_length=1, max_length=200)


class OverrideInput(Input):
    replacement_id: str | None = Field(default=None, min_length=1, max_length=200)


class DirectiveTargetInput(Input):
    role_id: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=64000)
    task_id: str | None = Field(default=None, min_length=1, max_length=200)


class IntakeInput(Input):
    content: str = Field(min_length=1, max_length=64000)
    request_id: str = Field(min_length=1, max_length=200)
    source: str = Field(default="human", min_length=1, max_length=200)
    intent: Literal["question", "task", "directive", "discussion"] | None = None
    role_id: str | None = Field(default=None, min_length=1, max_length=200)
    workspace_id: str | None = Field(default=None, min_length=1, max_length=200)
    received_by: str | None = Field(default=None, min_length=1, max_length=200)
    targets: list[DirectiveTargetInput] | None = Field(default=None, min_length=1, max_length=200)


class InteractInput(IntakeInput):
    task_id: str | None = Field(default=None, min_length=1, max_length=200)
    execute: StrictBool = False
    runtime: str | None = Field(default=None, min_length=1, max_length=100)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    timeout: float = Field(default=120, gt=0, le=600, allow_inf_nan=False)


class ResolveInput(Input):
    intent: Literal["question", "task", "directive", "discussion"]
    role_id: str | None = Field(default=None, min_length=1, max_length=200)
    workspace_id: str | None = Field(default=None, min_length=1, max_length=200)
    task_id: str | None = Field(default=None, min_length=1, max_length=200)
    targets: list[DirectiveTargetInput] | None = Field(default=None, min_length=1, max_length=200)


class ResizeInput(Input):
    capacity: int = Field(ge=1, le=100, strict=True)


class MergeInput(Input):
    role_ids: list[str] = Field(min_length=2, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    purpose: str = Field(default="", max_length=8000)


class SplitInput(Input):
    parts: list[RoleInput] = Field(min_length=2, max_length=100)
    assignments: dict[str, str]


class TransferInput(Input):
    target_role_id: str = Field(min_length=1, max_length=200)


class RoleDefinitionInput(Input):
    responsibilities: list[str] = Field(default_factory=list, max_length=100)
    authority: list[str] = Field(default_factory=list, max_length=100)
    scope: list[str] = Field(default_factory=list, max_length=100)
    interfaces: list[str] = Field(default_factory=list, max_length=100)


class ModelReplacementInput(Input):
    model: str = Field(min_length=1, max_length=200)
    runtime: str | None = Field(default=None, min_length=1, max_length=100)
    capabilities: list[str] | None = Field(default=None, max_length=100)


class TaskReasonInput(Input):
    reason: str = Field(min_length=1, max_length=2000)


class TaskReassignInput(Input):
    role_id: str = Field(min_length=1, max_length=200)


class CleanupInput(Input):
    owner_stopped: StrictBool
    evidence: dict = Field(min_length=1)


class FileWriteInput(TokenInput):
    path: str = Field(min_length=1, max_length=4096)
    content: str = Field(max_length=128000)
    expected_content: str | None = Field(default=None, max_length=128000)
    expected_version: int = Field(default=0, ge=0, strict=True)


class InternalInput(TokenInput):
    native_id: str = Field(min_length=1, max_length=200)
    kind: Literal["subagent", "teammate", "process"] = "subagent"


class InternalResultInput(TokenInput):
    result: dict


class EffectInput(TokenInput):
    operation_key: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=8000)


class EffectResolutionInput(TokenInput):
    operation_key: str = Field(min_length=1, max_length=200)
    status: Literal["applied", "not_applied"]
    evidence: dict = Field(min_length=1)


class RoleProposalsInput(Input):
    workspace_id: str = Field(min_length=1, max_length=200)
    proposals: list[dict] = Field(min_length=1, max_length=100)
    confirmed: StrictBool = False


class LifecycleInput(Input):
    cwd: str = Field(min_length=1, max_length=4096)
    runtime: str = Field(min_length=1, max_length=100)
    org_id: str | None = Field(default=None, min_length=1, max_length=200)
    human_task_id: str | None = Field(default=None, min_length=1, max_length=200)
    human_role_id: str | None = Field(default=None, min_length=1, max_length=200)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    capabilities: list[str] = Field(default_factory=list, max_length=100)


def install_organization_api(app, platform, *, resolver=None, services=None):
    """platform factory 在请求线程内打开和关闭 SQLite，不共享连接或复制状态。"""
    router = APIRouter(prefix="/api", tags=["organization"])

    def call(method, *args, **kwargs):
        try:
            with platform() as service:
                return jsonable_encoder(getattr(service.organization, method)(*args, **kwargs))
        except sqlite3.IntegrityError as exc:
            # 不把原始 SQL、数据库路径或内容返回给浏览器。
            raise HTTPException(409, "组织对象或并发状态冲突；请刷新后核对当前任职与任务") from exc

    def evolve(method, *args, **kwargs):
        from .organization_evolution import OrganizationEvolution
        try:
            with platform() as service:
                return jsonable_encoder(getattr(OrganizationEvolution(service.organization), method)(*args, **kwargs))
        except sqlite3.IntegrityError as exc:
            raise HTTPException(409, "组织演化与当前职责状态冲突；请核对名称和归属，不自动重试") from exc

    @router.post('/executions/{execution_id}/decompose')
    def decompose(execution_id: str, body: DecompositionInput):
        with platform() as service:
            return service.patrol.decompose(execution_id, **body.model_dump())

    @router.post('/patrol/{planner_id}/schedule', status_code=201)
    def schedule_patrol(planner_id: str, body: PatrolSchedule):
        with platform() as service:
            return service.patrol.schedule(planner_id, **body.model_dump())

    @router.post('/patrol/{planner_id}/members')
    def add_patrol_members(planner_id: str, body: PatrolMembers):
        with platform() as service:
            return service.patrol.add(planner_id, body.members)

    @router.get('/patrol/{planner_id}')
    def patrol_status(planner_id: str):
        with platform() as service:
            return service.patrol.status(planner_id)

    @router.post('/executions/{execution_id}/patrol/wait')
    def wait_patrol(execution_id: str, body: PatrolWait):
        with platform() as service:
            return service.patrol.wait(execution_id, **body.model_dump())

    @router.post('/executions/{execution_id}/patrol/ack')
    def ack_patrol(execution_id: str, body: PatrolAck):
        with platform() as service:
            return service.patrol.ack(execution_id, **body.model_dump())

    @router.get("/organizations")
    def organizations(workspace_id: str | None = None):
        return {"organizations": call("list", workspace_id=workspace_id)}

    @router.post("/organizations", status_code=201)
    def create_organization(body: OrganizationInput):
        return call("create", **body.model_dump())

    @router.get("/organizations/{organization_id}")
    def organization(organization_id: str):
        return call("get", organization_id)

    @router.post("/organizations/{organization_id}/workspaces")
    def link_workspace(organization_id: str, body: WorkspaceLinkInput):
        return call("link_workspace", organization_id, body.workspace_id)

    @router.get("/organizations/{organization_id}/snapshot")
    def snapshot(organization_id: str):
        return call("snapshot", organization_id)

    @router.get("/organizations/{organization_id}/roles")
    def roles(organization_id: str):
        return {"roles": call("roles", organization_id)}

    @router.post("/organizations/{organization_id}/roles", status_code=201)
    def create_role(organization_id: str, body: RoleInput):
        return call("create_role", organization_id, **body.model_dump())

    @router.get("/organizations/{organization_id}/agents")
    def agents(organization_id: str):
        return {"agents": call("agents", organization_id)}

    @router.post("/organizations/{organization_id}/agents", status_code=201)
    def register_agent(organization_id: str, body: AgentInput):
        return call("register", organization_id, **body.model_dump())

    @router.post("/organizations/{organization_id}/agents/match", status_code=201)
    def match_agent(organization_id: str, body: AgentInput):
        from .organization_lifecycle import OrganizationLifecycle
        with platform() as service:
            workspace = service.workspaces.get(body.workspace_id)
            return jsonable_encoder(OrganizationLifecycle(service).start(workspace.root, body.runtime,
                org_id=organization_id, model=body.model, capabilities=body.capabilities))

    @router.post("/agents/{agent_id}/close")
    def close_agent(agent_id: str):
        return call("close_agent", agent_id)

    @router.post("/agents/{agent_id}/recover")
    def recover_agent(agent_id: str):
        return call("recover_agent", agent_id)

    @router.post("/roles/{role_id}/archive")
    def archive_role(role_id: str):
        return call("archive_role", role_id)

    @router.post("/agents/{agent_id}/appointments", status_code=201)
    def acquire(agent_id: str, body: AppointmentInput):
        return call("acquire", agent_id, **body.model_dump())

    @router.post("/agents/{agent_id}/switch")
    def switch(agent_id: str, body: AppointmentInput):
        return call("switch", agent_id, **body.model_dump())

    @router.post("/appointments/{appointment_id}/heartbeat")
    def heartbeat(appointment_id: str, body: HeartbeatInput):
        return call("heartbeat", appointment_id, **body.model_dump())

    @router.post("/appointments/{appointment_id}/release")
    def release(appointment_id: str, body: TokenInput):
        return call("release", appointment_id, **body.model_dump())

    @router.post("/appointments/{appointment_id}/revoke")
    def revoke(appointment_id: str):
        return call("revoke", appointment_id)

    @router.get("/roles/{role_id}/tasks")
    def queue(role_id: str):
        return {"tasks": call("queue", role_id)}

    @router.post("/roles/{role_id}/tasks", status_code=201)
    def create_task(role_id: str, body: RoleTaskInput):
        return call("create_task", role_id, **body.model_dump())

    @router.post("/appointments/{appointment_id}/claim")
    def claim(appointment_id: str, body: ClaimInput):
        return call("claim", appointment_id, **body.model_dump())

    @router.post("/roles/{role_id}/definition")
    def configure_role(role_id: str, body: RoleDefinitionInput):
        return call("configure_role", role_id, **body.model_dump())

    @router.post("/agents/{agent_id}/model")
    def replace_model(agent_id: str, body: ModelReplacementInput):
        return call("replace_model", agent_id, **body.model_dump())

    @router.post("/organization-tasks/{task_id}/cancel")
    def cancel_task(task_id: str, body: TaskReasonInput):
        return call("cancel_task", task_id, **body.model_dump())

    @router.post("/organization-tasks/{task_id}/requeue")
    def requeue_task(task_id: str, body: TaskReasonInput):
        return call("requeue", task_id, **body.model_dump())

    @router.post("/organization-tasks/{task_id}/reassign")
    def reassign_task(task_id: str, body: TaskReassignInput):
        return call("reassign_task", task_id, **body.model_dump())

    @router.post("/executions/{execution_id}/confirm-cleanup")
    def confirm_cleanup(execution_id: str, body: CleanupInput):
        return call("confirm_cleanup", execution_id, **body.model_dump())

    @router.post("/executions/{execution_id}/file")
    def write_file(execution_id: str, body: FileWriteInput):
        return call("write_file", execution_id, **body.model_dump())

    @router.post("/executions/{execution_id}/internal", status_code=201)
    def register_internal(execution_id: str, body: InternalInput):
        return call("internal", execution_id, **body.model_dump())

    @router.post("/internal-executors/{identity}/finish")
    def finish_internal(identity: str, body: InternalResultInput):
        return call("finish_internal", identity, **body.model_dump())

    @router.post("/executions/{execution_id}/effects", status_code=201)
    def prepare_effect(execution_id: str, body: EffectInput):
        return call("prepare_effect", execution_id, **body.model_dump())

    @router.post("/executions/{execution_id}/effects/resolve")
    def resolve_effect(execution_id: str, body: EffectResolutionInput):
        return call("resolve_effect", execution_id, **body.model_dump())

    @router.get("/tasks/{task_id}/executions")
    def task_executions(task_id: str):
        with platform() as service:
            task = service.tasks.get(task_id)
            executions = service.organization.executions(task_id=task_id)
            events = service.events(task.workspace_id, task_id=task_id, limit=1000)
            failures = [event for event in events if event["kind"] == "execution.dispatch_failed"]
            return jsonable_encoder({"executions": executions, "dispatch_errors": failures})

    @router.get("/executions/{execution_id}")
    def execution(execution_id: str):
        return call("get_execution", execution_id)

    def run_background(execution_id, body):
        from .core.store import Store
        with platform() as service:
            try:
                service.run_execution(execution_id, **body.model_dump())
            except Exception as exc:
                # 运行收据仍由 SDK 保存。额外保留启动前/失联错误，不能把 HTTP 202 当成功。
                execution = service.organization.get_execution(execution_id)
                with service.store.transaction() as db:
                    Store.emit(db, "execution.dispatch_failed", task_id=execution.task_id,
                               workspace_id=service.tasks.get(execution.task_id).workspace_id,
                               payload={"execution_id": execution_id, "error_type": type(exc).__name__,
                                        "error": str(exc), "automatic_retry": False})

    @router.post("/executions/{execution_id}/run", status_code=202)
    def run_execution(execution_id: str, body: ExecutionRunInput, background: BackgroundTasks):
        from .core.store import Store
        with platform() as service:
            context = service.organization.build_context(execution_id, body.token)
            execution = service.organization.get_execution(execution_id)
            if execution.run_id is not None:
                raise HTTPException(409, "此执行已绑定 Runtime；请查询真实状态，不能重复启动")
            with service.store.transaction() as db:
                Store.emit(db, "execution.dispatch_requested", workspace_id=context["task"]["workspace_id"],
                           task_id=execution.task_id, payload={"execution_id": execution_id,
                                                              "native_started": False, "automatic_retry": False})
        background.add_task(run_background, execution_id, body)
        return {"execution_id": execution_id, "dispatch_requested": True,
                "status": "pending", "task_succeeded": False,
                "detail": "仅已请求后台运行；实际启动、权限、进程结果与用户验收分别记录"}

    @router.post("/executions/{execution_id}/dispatch-batch")
    def dispatch_batch(execution_id: str, body: DispatchBatchInput):
        # 同步返回每个叶子的真实终态；FastAPI 在线程池执行，叶子各自独立连接并行运行。
        if not body.execute:
            raise PermissionError("并行派发叶子会启动 Runtime，须明确 execute=true")
        with platform() as service:
            return service.dispatch_subs(execution_id, body.token, body.jobs)

    @router.post("/executions/{execution_id}/checkpoint")
    def checkpoint(execution_id: str, body: CheckpointInput):
        return call("checkpoint", execution_id, **body.model_dump())

    @router.post("/executions/{execution_id}/requests", status_code=201)
    def organizational_request(execution_id: str, body: OrganizationRequestInput):
        from .organization_collaboration import OrganizationCollaboration
        with platform() as service:
            return OrganizationCollaboration(service.organization).request(execution_id, **body.model_dump())

    @router.post("/executions/{execution_id}/requests/result")
    def organizational_request_result(execution_id: str, body: OrganizationRequestResultInput):
        from .organization_collaboration import OrganizationCollaboration
        with platform() as service:
            return OrganizationCollaboration(service.organization).result(execution_id, **body.model_dump())

    @router.post("/executions/{execution_id}/reply", status_code=201)
    def reply(execution_id: str, body: ReplyInput):
        return call("reply", execution_id, **body.model_dump())

    @router.post("/executions/{execution_id}/finish")
    def finish(execution_id: str, body: FinishInput):
        return call("finish", execution_id, **body.model_dump())

    @router.get("/roles/{role_id}/inbox")
    def inbox(role_id: str, slice_id: str | None = Query(default=None, min_length=1, max_length=200)):
        return {"messages": call("inbox", role_id, slice_id=slice_id)}

    @router.post("/organizations/{organization_id}/messages", status_code=201)
    def send(organization_id: str, body: MessageInput):
        return call("send", organization_id, **body.model_dump())

    @router.get("/organizations/{organization_id}/memories")
    def memories(organization_id: str,
                 scope: Literal["organization", "workspace", "role", "task", "agent"],
                 owner_id: str = Query(min_length=1, max_length=200),
                 q: str = Query(default="", max_length=400)):
        return {"memories": call("memories", organization_id, scope, owner_id, query=q)}

    @router.post("/organizations/{organization_id}/memories", status_code=201)
    def remember(organization_id: str, body: MemoryInput):
        return call("remember", organization_id, **body.model_dump())

    @router.post("/organizations/{organization_id}/intake", status_code=201)
    def intake(organization_id: str, body: IntakeInput):
        with platform() as service:
            result = service.organization_router(resolver=resolver, services=services).receive(organization_id, **body.model_dump())
            # 保留早期 HTTP 的顶层指令字段，同时完整返回回答、路由错误和原始输入。
            return jsonable_encoder({**result["input"], "input": result["input"], "response": result["response"],
                                     "routing_error": result["error"], "runtime": result.get("runtime"),
                                     "native_permissions_changed": False})

    @router.get("/organizations/{organization_id}/intake/{input_id}")
    def input_response(organization_id: str, input_id: str):
        with platform() as service:
            try:
                record = service.organization.get_directive(input_id)
            except ValueError as exc:
                raise HTTPException(404, "目标组织中不存在此输入") from exc
            if record["organization_id"] != organization_id:
                raise HTTPException(404, "目标组织中不存在此输入")
            result = service.organization_router(resolver=resolver, services=services).response(input_id)
            return jsonable_encoder({**result["input"], "input": result["input"], "response": result["response"],
                                     "routing_error": result["error"], "runtime": result.get("runtime"),
                                     "native_permissions_changed": False})

    @router.post("/organizations/{organization_id}/interact", status_code=201)
    def interact(organization_id: str, body: InteractInput):
        from .organization_routing import RuntimeResolver
        with platform() as service:
            selected_resolver = resolver
            if body.execute:
                if body.runtime is None or body.workspace_id is None:
                    raise HTTPException(422, "语义解析须明确选择 Runtime、Workspace 和执行授权")
                selected_resolver = RuntimeResolver(service, body.workspace_id, body.runtime, execute=True,
                                                    model=body.model, timeout=body.timeout)
            result = service.organization_router(resolver=selected_resolver, services=services).receive(
                organization_id, **body.model_dump(exclude={"execute", "runtime", "model", "timeout"}))
            return jsonable_encoder({**result["input"], "input": result["input"], "response": result["response"],
                                     "routing_error": result["error"], "runtime": result.get("runtime"),
                                     "native_permissions_changed": False})

    @router.post("/directives/{directive_id}/resolve")
    def resolve_intake(directive_id: str, body: ResolveInput):
        return call("resolve_intake", directive_id, **body.model_dump())

    @router.post("/organization-lifecycle/start", status_code=201)
    def start_lifecycle(body: LifecycleInput):
        from .organization_lifecycle import OrganizationLifecycle
        with platform() as service:
            return jsonable_encoder(OrganizationLifecycle(service).start(**body.model_dump()))

    @router.post("/organization-lifecycle/{agent_id}/recover")
    def recover_lifecycle(agent_id: str):
        from .organization_lifecycle import OrganizationLifecycle
        with platform() as service:
            return jsonable_encoder(OrganizationLifecycle(service).recover(agent_id))

    @router.get("/roles/{role_id}/inventory")
    def role_inventory(role_id: str):
        return evolve("inventory", role_id)

    @router.post("/roles/{role_id}/resize")
    def resize_role(role_id: str, body: ResizeInput):
        return evolve("resize", role_id, body.capacity)

    @router.post("/roles/{role_id}/split")
    def split_role(role_id: str, body: SplitInput):
        return evolve("split", role_id, **body.model_dump())

    @router.post("/roles/{role_id}/transfer")
    def transfer_role(role_id: str, body: TransferInput):
        return evolve("transfer", role_id, body.target_role_id)

    @router.post("/organization-evolution/merge")
    def merge_roles(body: MergeInput):
        return evolve("merge", **body.model_dump())

    @router.post("/organizations/{organization_id}/archive")
    def archive_organization(organization_id: str):
        return evolve("archive", organization_id)

    @router.get("/organizations/{organization_id}/role-proposals")
    def role_proposals(organization_id: str, workspace_id: str = Query(min_length=1, max_length=200)):
        return evolve("propose_roles", organization_id, workspace_id)

    @router.post("/organizations/{organization_id}/role-proposals/apply")
    def apply_role_proposals(organization_id: str, body: RoleProposalsInput):
        return evolve("apply_role_proposals", organization_id, **body.model_dump())

    @router.post("/tasks/{task_id}/adopt")
    def adopt_task(task_id: str, body: TaskReassignInput):
        return call("adopt_task", task_id, body.role_id)

    @router.get("/organizations/{organization_id}/metrics")
    def organization_metrics(organization_id: str):
        return evolve("metrics", organization_id)

    @router.get("/organizations/{organization_id}/suggestions")
    def organization_suggestions(organization_id: str):
        return evolve("suggest", organization_id)

    @router.post("/directives/{directive_id}/override")
    def override_directive(directive_id: str, body: OverrideInput):
        return call("override_directive", directive_id, **body.model_dump())

    @router.post("/organization-memories/{memory_id}/invalidate")
    def invalidate_memory(memory_id: str):
        return call("invalidate_memory", memory_id)

    @router.post("/organization-maintenance/reap")
    def reap():
        # 仅显式维护；读取快照本身不会更新租期或启动 Runtime。
        return call("reap")

    app.include_router(router)
