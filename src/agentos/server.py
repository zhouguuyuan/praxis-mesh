"""工作台的本地 API；所有领域行为委托 Platform，不接管原生 Runtime 权限。"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, is_dataclass
import hmac
from importlib.util import find_spec
import json
from pathlib import Path
from typing import Literal
import secrets
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

_LOCAL = {"localhost", "127.0.0.1", "::1"}
_MAX_BODY = 256 * 1024


class WorkspaceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=4096)
    kind: str = "persistent"


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=64_000)
    context: str = Field(default="", max_length=64_000)
    constraints: list[str] = Field(default_factory=list, max_length=100)
    acceptance: list[str] = Field(min_length=1, max_length=100)


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runtime: str = Field(min_length=1, max_length=100)
    model: str | None = Field(default=None, max_length=200)
    timeout: float = Field(default=600, gt=0, le=86400, allow_inf_nan=False)
    session_id: str | None = Field(default=None, max_length=1000)
    access: Literal["read-only", "read-write"] = "read-write"


class CompletionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence: dict[str, str] = Field(min_length=1, max_length=100)


class PluginDirectoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=4096)


class PluginGitHubInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repository: str = Field(min_length=1, max_length=200)
    revision: str = Field(pattern=r"^[0-9a-fA-F]{40}$")


class PluginGrantInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    granted_permissions: list[str] = Field(max_length=20)


class PluginVersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=100)


class ProfileInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Literal["minimal", "developer", "team", "researcher", "automation", "custom"]
    custom: list[str] | None = Field(default=None, max_length=256)


class AutomationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=200)
    task: TaskInput
    run: RunInput
    trigger: Literal["manual", "interval"] = "manual"
    interval_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    risk: Literal["normal", "high"] = "normal"


class ModelSuggestionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    complexity: Literal["low", "medium", "high"] = "medium"
    risk: Literal["low", "medium", "high"] = "low"
    deterministic: StrictBool = False
    required_capabilities: list[str] = Field(default_factory=list, max_length=32)
    context_tokens: int | None = Field(default=None, ge=0)
    budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    transport: Literal["native", "gateway"] = "native"


class AutomationStateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class ManualTriggerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(min_length=1, max_length=200)


def _origin(value: str) -> tuple[str, str, int]:
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or parsed.hostname not in _LOCAL
            or parsed.username or parsed.password or parsed.path not in {"", "/"}
            or parsed.query or parsed.fragment):
        raise ValueError("仅允许明确的本机 HTTP(S) Origin")
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def _data(value):
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, (list, tuple)):
        return [_data(item) for item in value]
    return value


def create_app(home: str | Path | None = None, *, token: str | None = None,
               allowed_origins: tuple[str, ...] = ()) -> FastAPI:
    access_token = token if token is not None else secrets.token_urlsafe(32)
    if not access_token or access_token.strip() != access_token:
        raise ValueError("API Bearer token 不能为空或包含首尾空白")
    permitted_origins = {_origin(origin) for origin in allowed_origins}
    app = FastAPI(title="AgentOS Local API", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.access_token = access_token
    app.state.data_home = home

    # 每个同步调用在同一线程内构造、消费、关闭 Platform，避免跨线程共享 SQLite。
    def platform():
        from .sdk import Platform
        return Platform(home)

    def plugins():
        try:
            from .plugins import PluginManager
        except ModuleNotFoundError as exc:
            if exc.name != "packaging":
                raise
            raise HTTPException(503, "插件服务需要安装 AgentOS 的 plugins extra") from exc
        with platform() as service:
            return PluginManager(service.store.home)

    def automation(service):
        return service.automation()

    @app.middleware("http")
    async def local_security(request: Request, call_next):
        try:
            host = request.url.hostname
            if host not in _LOCAL:
                return JSONResponse({"detail": "仅接受本机 Host，拒绝 DNS rebinding"}, status_code=403)
            origin = request.headers.get("origin")
            if origin:
                supplied = _origin(origin)
                own = _origin(str(request.base_url))
                if supplied != own and supplied not in permitted_origins:
                    return JSONResponse({"detail": "Origin 未获允许"}, status_code=403)
        except ValueError:
            return JSONResponse({"detail": "Host 或 Origin 无效"}, status_code=403)
        if request.url.path.startswith("/api/"):
            authorization = request.headers.get("authorization", "")
            scheme, _, supplied_token = authorization.partition(" ")
            if scheme.lower() != "bearer" or not hmac.compare_digest(supplied_token.encode(), access_token.encode()):
                return JSONResponse({"detail": "需要本地服务的 Bearer token；请在工作台设置中输入"},
                                    status_code=401, headers={"WWW-Authenticate": "Bearer"})
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > _MAX_BODY:
                    return JSONResponse({"detail": "请求体超过 256 KiB"}, status_code=413)
            request._body = bytes(body)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(ValueError)
    async def invalid_input(request: Request, exc: ValueError):
        code = getattr(exc, "code", None)
        return JSONResponse({"detail": str(exc), "code": code}, status_code=501 if code == "unsupported" else 400)

    @app.exception_handler(KeyError)
    async def not_found(request: Request, exc: KeyError):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(PermissionError)
    async def permission_denied(request: Request, exc: PermissionError):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(FileNotFoundError)
    async def missing_path(request: Request, exc: FileNotFoundError):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.get("/api/workspaces")
    def workspaces():
        with platform() as service:
            return {"workspaces": _data(service.workspaces.list())}

    @app.post("/api/workspaces", status_code=201)
    def attach(body: WorkspaceInput):
        if body.kind not in {"temporary", "persistent", "external"}:
            raise HTTPException(422, "kind 须为 temporary/persistent/external")
        with platform() as service:
            return _data(service.workspaces.attach(body.path, kind=body.kind))

    @app.get("/api/tasks")
    def tasks(workspace_id: str):
        with platform() as service:
            service.workspaces.get(workspace_id)
            return {"tasks": _data(service.tasks.list(workspace_id))}

    @app.post("/api/tasks", status_code=201)
    def create_task(body: TaskInput):
        with platform() as service:
            return _data(service.tasks.create(body.workspace_id, body.goal, context=body.context,
                                             constraints=body.constraints, acceptance=body.acceptance))

    @app.get("/api/tasks/{task_id}/runs")
    def runs(task_id: str):
        with platform() as service:
            service.tasks.get(task_id)
            return {"runs": _data(service.tasks.runs(task_id))}

    @app.post("/api/tasks/{task_id}/runs")
    def run(task_id: str, body: RunInput):
        with platform() as service:
            return _data(service.run(task_id, body.runtime, model=body.model, timeout=body.timeout,
                                     session_id=body.session_id, access=body.access))

    @app.post("/api/tasks/{task_id}/complete")
    def complete(task_id: str, body: CompletionInput):
        with platform() as service:
            return _data(service.tasks.complete(task_id, body.evidence))

    @app.post("/api/runs/{run_id}/cancel")
    def cancel(run_id: str):
        with platform() as service:
            cancelled = service.cancel(run_id)
            if not cancelled:
                raise HTTPException(409, "此进程没有可取消的活跃 Runtime；不会伪造取消成功")
            return {"run_id": run_id, "cancel_requested": True}

    @app.get("/api/runtimes")
    def runtimes():
        with platform() as service:
            discovered = service.runtime_capabilities()
            return {"runtimes": [{**row, "id": row["runtime"], "available": row["installed"],
                                  "reason": row.get("detail"),
                                  "capabilities": {key: value for key, value in row.items() if key not in {"runtime", "installed", "detail"}}}
                                 for row in discovered]}

    @app.get("/api/workspaces/{workspace_id}/map")
    def project_map(workspace_id: str):
        with platform() as service:
            service.workspaces.get(workspace_id)
            result = service.project_map(workspace_id)
            if result is None:
                raise HTTPException(404, "还没有项目地图；运行结构扫描即可，地图缺失不阻止任务")
            return result

    @app.post("/api/workspaces/{workspace_id}/scan")
    def scan(workspace_id: str):
        with platform() as service:
            return service.scan(workspace_id)

    def read_events(workspace_id: str, task_id: str | None, after: int, limit: int):
        with platform() as service:
            service.workspaces.get(workspace_id)
            if task_id:
                task = service.tasks.get(task_id)
                if task.workspace_id != workspace_id:
                    raise ValueError("Task 不属于此工作空间")
            return service.events(workspace_id, task_id=task_id, after=after, limit=limit)

    @app.get("/api/events")
    def events(workspace_id: str, task_id: str | None = None,
               after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=1000)):
        return {"events": read_events(workspace_id, task_id, after, limit)}

    @app.get("/api/events/stream")
    async def stream(request: Request, workspace_id: str, task_id: str | None = None,
                     after: int = Query(0, ge=0), once: bool = False):
        # 在发送 HTTP 200 前完成身份与查询校验；SQLite 连接从不跨 yield 保留。
        first = await asyncio.to_thread(read_events, workspace_id, task_id, after, 100)

        async def frames():
            cursor = after
            rows = first
            while not await request.is_disconnected():
                for row in rows:
                    cursor = row["seq"]
                    yield "id: " + str(cursor) + "\ndata: " + json.dumps(row, ensure_ascii=False) + "\n\n"
                if once:
                    return
                if not rows:
                    yield ": heartbeat\n\n"
                    await asyncio.sleep(1)
                rows = await asyncio.to_thread(read_events, workspace_id, task_id, cursor, 100)

        return StreamingResponse(frames(), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})

    @app.get("/api/memory/search")
    def memory_search(workspace_id: str, q: str = Query(min_length=1, max_length=400),
                      limit: int = Query(10, ge=1, le=100)):
        from .context import ContextEngine
        with platform() as service:
            engine = ContextEngine(service.store)
            return {"records": engine.search(engine.workspace_scope(workspace_id), q, limit=limit)}

    @app.post("/api/models/suggest")
    def model_suggest(body: ModelSuggestionInput):
        from .orchestration import TaskFeatures, propose
        features = TaskFeatures(**body.model_dump(exclude={"transport"}))
        return propose(features, profiles=[], transport=body.transport).to_dict()

    @app.get("/api/automation/jobs")
    def automation_jobs(workspace_id: str):
        with platform() as service:
            return {"jobs": automation(service).jobs(workspace_id)}

    @app.post("/api/automation/jobs", status_code=201)
    def automation_create(body: AutomationInput):
        with platform() as service:
            if body.run.session_id is not None:
                raise HTTPException(422, "自动化每次创建新 Task，不能从其他任务恢复 Session")
            config = {**body.task.model_dump(exclude={"workspace_id"}), **body.run.model_dump(exclude={"session_id"})}
            return automation(service).create_job(body.id, workspace_id=body.task.workspace_id,
                callback="agent_task", trigger=body.trigger, config=config,
                interval_seconds=body.interval_seconds, risk=body.risk)

    @app.post("/api/automation/jobs/{job_id}/state")
    def automation_state(job_id: str, body: AutomationStateInput):
        with platform() as service:
            return automation(service).set_enabled(job_id, body.enabled)

    @app.post("/api/automation/jobs/{job_id}/manual", status_code=202)
    def automation_manual(job_id: str, body: ManualTriggerInput):
        with platform() as service:
            return automation(service).manual(job_id, request_id=body.request_id)

    @app.get("/api/automation/jobs/{job_id}/triggers")
    def automation_triggers(job_id: str, limit: int = Query(100, ge=1, le=1000)):
        with platform() as service:
            return {"triggers": automation(service).triggers(job_id, limit=limit)}

    @app.post("/api/automation/tick")
    def automation_tick(limit: int = Query(1, ge=1, le=20)):
        with platform() as service:
            return {"triggers": automation(service).tick(limit=limit)}

    @app.get("/api/plugins")
    def plugin_list():
        manager = plugins()
        return {"plugins": manager.list(), "profile": manager.profile()}

    @app.post("/api/plugins/install-directory", status_code=201)
    def plugin_install_directory(body: PluginDirectoryInput):
        return plugins().install_directory(body.path)

    @app.post("/api/plugins/install-github", status_code=201)
    def plugin_install_github(body: PluginGitHubInput):
        return plugins().install_github(body.repository, body.revision)

    @app.get("/api/plugins/{plugin_id}/versions")
    def plugin_versions(plugin_id: str):
        return {"versions": plugins().versions(plugin_id)}

    @app.post("/api/plugins/{plugin_id}/version")
    def plugin_version(plugin_id: str, body: PluginVersionInput):
        return plugins().select_version(plugin_id, body.version)

    @app.post("/api/plugins/{plugin_id}/enable")
    def plugin_enable(plugin_id: str, body: PluginGrantInput):
        return plugins().enable(plugin_id, granted_permissions=body.granted_permissions)

    @app.post("/api/plugins/{plugin_id}/disable")
    def plugin_disable(plugin_id: str):
        return plugins().disable(plugin_id)

    @app.delete("/api/plugins/{plugin_id}")
    def plugin_uninstall(plugin_id: str):
        return plugins().uninstall(plugin_id)

    @app.post("/api/profile")
    def plugin_profile(body: ProfileInput):
        return plugins().apply_profile(body.name, custom=body.custom)

    @app.get("/api/capabilities")
    def capabilities():
        with platform() as service:
            declared = dict(service.capabilities())
        declared.update({
            "model_management": {"enabled": False, "reason": "不读取或修改生产模型配置；公开模型目录尚未接入此 API"},
            "model_requirements": {"enabled": True, "reason": "纯能力需求建议，不选择账号、调用模型或启动重放"},
            "automation_management": {"enabled": True, "reason": "持久队列与显式 tick；默认 disabled，没有后台守护进程"},
            "plugin_management": {"enabled": find_spec("packaging") is not None, "reason": "声明式插件管理；第三方进程没有 OS 沙箱时仍 Unsupported"},
            "interactive_terminal": {"enabled": False, "reason": "当前输出为只读事件，不是交互 Shell"},
        })
        return {"capabilities": declared}

    return app
