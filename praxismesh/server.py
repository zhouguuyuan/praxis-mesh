"""Local workbench API; delegate domain behavior to Platform without taking over native runtime permissions."""
from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import asdict, is_dataclass
import hmac
from importlib.util import find_spec
import json
from pathlib import Path
from typing import Literal
import secrets
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

_LOCAL = {"localhost", "127.0.0.1", "::1"}
_MAX_BODY = 256 * 1024


class GatewayPoolInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pool: Literal["super", "sub"]
    targets: list[str] = Field(min_length=1, max_length=200)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class WorkspaceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=4096)
    kind: str = "persistent"


class WorkspaceStatusInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["active", "idle", "archived"]


class RecycleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dry_run: StrictBool = True


class MapScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interval_seconds: float = Field(default=3600, gt=0, allow_inf_nan=False)
    enabled: StrictBool = False


class CleanupScheduleInput(MapScheduleInput):
    interval_seconds: float = Field(default=86400, gt=0, allow_inf_nan=False)
    dry_run: StrictBool = True
    idle_after: float = Field(default=86400, ge=0, allow_inf_nan=False)
    archive_after: float = Field(default=604800, ge=0, allow_inf_nan=False)
    recycle_after: float = Field(default=2592000, ge=0, allow_inf_nan=False)


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: str = Field(min_length=1, max_length=200)
    role_id: str | None = Field(default=None, min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=64_000)
    context: str = Field(default="", max_length=64_000)
    constraints: list[str] = Field(default_factory=list, max_length=100)
    acceptance: list[str] = Field(min_length=1, max_length=100)


class RunInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    runtime: str = Field(min_length=1, max_length=100)
    model: str | None = Field(default=None, max_length=200)
    timeout: float | None = Field(default=None, gt=0, le=86400, allow_inf_nan=False)
    session_id: str | None = Field(default=None, max_length=1000)
    access: Literal["read-only", "read-write"] = "read-write"
    terminal: StrictBool = False
    execution_mode: Literal["managed", "native"] | None = None
    channel: str | None = Field(default=None, min_length=1, max_length=64)


class RecoverInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Accept explicit caller confirmation that the original host stopped; absent/false confirmation is rejected.
    owner_stopped: Literal[True]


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
    subdirectory: str | None = Field(default=None, min_length=1, max_length=4096)


class PluginGrantInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    granted_permissions: list[str] = Field(max_length=20)


class PluginDeployInput(PluginGrantInput):
    start_service: StrictBool = True


class PluginVersionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=100)


class PluginActivateInput(PluginGrantInput):
    version: str = Field(min_length=1, max_length=100)


class PluginUpgradeInput(PluginActivateInput):
    revision: str = Field(pattern=r"^[0-9a-fA-F]{40}$")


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


class SemanticAnalysisInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sub_runtime: str = Field(min_length=1, max_length=100)
    super_runtime: str = Field(min_length=1, max_length=100)
    sub_model: str | None = Field(default=None, min_length=1, max_length=200)
    super_model: str | None = Field(default=None, min_length=1, max_length=200)
    execute: StrictBool = False
    refresh: StrictBool = False
    max_sub_calls: int = Field(default=2, ge=1, le=8, strict=True)
    timeout: float = Field(default=60, gt=0, le=300, allow_inf_nan=False)
    access: Literal["read-only", "read-write"] = "read-only"


class MemoryWriteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=64000)
    source: str = Field(min_length=1, max_length=2000)
    kind: Literal["knowledge", "decision", "experience", "procedure"] = "knowledge"


class MemoryIndexInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    record_ids: list[str] = Field(min_length=1, max_length=100)


class MemoryUpdateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str | None = Field(default=None, min_length=1, max_length=64000)
    source: str | None = Field(default=None, min_length=1, max_length=2000)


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
        raise ValueError("Only explicit local HTTP(S) origins are allowed")
    return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def _data(value):
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, (list, tuple)):
        return [_data(item) for item in value]
    return value


def create_app(home: str | Path | None = None, *, token: str | None = None,
               allowed_origins: tuple[str, ...] = (), organization_resolver=None,
               organization_services=None, context_index=None, organization_index=None,
               gateway_url: str | None = None) -> FastAPI:
    access_token = token if token is not None else secrets.token_urlsafe(32)
    if not access_token or access_token.strip() != access_token:
        raise ValueError("API Bearer token must be nonempty without surrounding whitespace")
    permitted_origins = {_origin(origin) for origin in allowed_origins}
    app = FastAPI(title="PraxisMesh Local API", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.access_token = access_token
    app.state.data_home = home
    from .gateway_view import snapshot as gateway_snapshot, validate_gateway_url
    app.state.gateway_url = validate_gateway_url(gateway_url)

    def connected_gateway_url():
        if app.state.gateway_url is not None:
            return app.state.gateway_url
        from .plugins.deployment import deployed
        for plugin in deployed(home):
            state = plugin["source"]["deployment"].get("service_state", {})
            if plugin["id"] == "orchestra" and state.get("status") == "ready":
                return validate_gateway_url(state.get("url"))
        return None

    @app.get("/api/gateway")
    def gateway_view():
        return gateway_snapshot(connected_gateway_url())

    @app.get("/api/gateway/pools")
    def gateway_pools():
        from .gateway_management import GatewayManagementError, describe
        try:
            return describe(connected_gateway_url())
        except GatewayManagementError as exc:
            raise HTTPException(exc.status, exc.detail) from exc

    @app.put("/api/gateway/pools")
    def save_gateway_pool(body: GatewayPoolInput):
        from .gateway_management import GatewayManagementError, replace_pool
        try:
            return replace_pool(connected_gateway_url(), **body.model_dump())
        except GatewayManagementError as exc:
            raise HTTPException(exc.status, exc.detail) from exc

    from .browser_auth import BrowserSessions
    browser_sessions = BrowserSessions(access_token, _origin)
    app.state.browser_sessions = browser_sessions
    browser_sessions.install(app)

    # Construct, consume and close Platform on the same thread for each synchronous call; never share SQLite connections across threads.
    def platform():
        from .sdk import Platform
        return Platform(home, context_index=context_index, organization_index=organization_index)

    from .organization_api import install_organization_api
    install_organization_api(app, platform, resolver=organization_resolver, services=organization_services)

    from .client_api import install_client_api
    install_client_api(app, platform)

    def plugins():
        try:
            from .plugins import PluginManager
        except ModuleNotFoundError as exc:
            if exc.name != "packaging":
                raise
            raise HTTPException(503, "Plugin services require the PraxisMesh plugins extra") from exc
        with platform() as service:
            return PluginManager(service.store.home)

    def automation(service):
        return service.automation()

    @app.middleware("http")
    async def local_security(request: Request, call_next):
        try:
            host = request.url.hostname
            if host not in _LOCAL:
                return JSONResponse({"detail": "Local Host required; DNS rebinding rejected"}, status_code=403)
            origin = request.headers.get("origin")
            if origin:
                supplied = _origin(origin)
                own = _origin(str(request.base_url))
                if supplied != own and supplied not in permitted_origins:
                    return JSONResponse({"detail": "Origin is not allowed"}, status_code=403)
        except ValueError:
            return JSONResponse({"detail": "Invalid Host or Origin"}, status_code=403)
        if request.url.path.startswith("/api/"):
            authorization = request.headers.get("authorization", "")
            scheme, _, supplied_token = authorization.partition(" ")
            bearer_ok = scheme.lower() == "bearer" and hmac.compare_digest(supplied_token.encode(), access_token.encode())
            exchange = request.url.path == "/api/auth/exchange"
            session_ok = not authorization and browser_sessions.authenticated(request)
            if not exchange and not bearer_ok and not session_ok:
                return JSONResponse({"detail": "Open the workbench with local praxismesh open for automatic login; no manual Bearer entry needed"},
                                    status_code=401, headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
            request.state.auth_kind = "bearer" if bearer_ok else "session" if session_ok else "exchange"
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > _MAX_BODY:
                    return JSONResponse({"detail": "Request body exceeds 256 KiB"}, status_code=413)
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

    @app.exception_handler(NotImplementedError)
    async def unsupported_operation(request: Request, exc: NotImplementedError):
        return JSONResponse({"detail": str(exc), "code": "unsupported", "automatic_retry": False}, status_code=501)

    @app.exception_handler(KeyError)
    async def not_found(request: Request, exc: KeyError):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(PermissionError)
    async def permission_denied(request: Request, exc: PermissionError):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(FileNotFoundError)
    async def missing_path(request: Request, exc: FileNotFoundError):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.get("/api/health")
    def health():
        # Apply normal API authentication and actually open persistent state; process liveness alone is not readiness.
        from . import __version__
        with platform() as service:
            service.store.connection.execute("SELECT 1").fetchone()
        return {"status": "ready", "version": __version__, "database": "ok",
                "workbench_bundled": app.state.web_workbench["enabled"]}

    @app.get("/api/system/deployment")
    def deployment_status():
        # 只读快照；运行版本即本进程，不回读 token 文件，不返回凭据路径。
        from . import __version__
        from .core.store import data_home
        from .deployment import report
        with platform() as service:
            service.store.connection.execute("SELECT 1").fetchone()
        return report(data_home(home), probe=False, running_version=__version__)

    @app.get("/api/workspaces")
    def workspaces():
        with platform() as service:
            return {"workspaces": _data(service.workspaces.list())}

    @app.post("/api/workspaces", status_code=201)
    def attach(body: WorkspaceInput):
        if body.kind not in {"temporary", "persistent", "external"}:
            raise HTTPException(422, "kind must be temporary/persistent/external")
        with platform() as service:
            return _data(service.workspaces.attach(body.path, kind=body.kind))

    @app.post("/api/workspaces/{workspace_id}/status")
    def workspace_status(workspace_id: str, body: WorkspaceStatusInput):
        with platform() as service:
            return _data(service.workspaces.set_status(workspace_id, body.status))

    @app.post("/api/workspaces/{workspace_id}/recycle")
    def recycle(workspace_id: str, body: RecycleInput):
        with platform() as service:
            return service.workspaces.recycle(workspace_id, dry_run=body.dry_run)

    @app.get("/api/workspaces/{workspace_id}/changes")
    def workspace_changes(workspace_id: str):
        with platform() as service:
            result = service.git(workspace_id).status()
        if not result["available"]:
            code = result["error"]["code"]
            return {"status": "not_repository" if code == "not_repository" else "unavailable",
                    "files": [], "truncated": False, "untracked": "not_enumerated",
                    "reason": f"Git status unavailable ({code})"}
        rows = result["tracked_changes"]
        files = [{"path": row["path"], "index_status": row["status"][0], "worktree_status": row["status"][1],
                  **({"previous_path": row["original_path"]} if "original_path" in row else {})}
                 for row in rows[:500]]
        return {"status": "available", "files": files, "head": result["head"], "branch": result["branch"],
                "truncated": result["truncated"] or len(rows) > 500, "untracked": result["untracked"]}

    @app.get("/api/workspaces/{workspace_id}/changes/diff")
    def workspace_diff(workspace_id: str, path: str = Query(min_length=1, max_length=4096)):
        from .git_integration import GitError
        with platform() as service:
            try:
                result = service.git(workspace_id).diff(path)
            except GitError as exc:
                raise HTTPException(400, {"message": "Cannot read the read-only diff; inspect relative path, file type and budget", "code": exc.code}) from exc
        return {"status": "binary" if result["binary"] else "available", "path": result["path"],
                "text": result["patch"] or "", "truncated": result["truncated"],
                "basis": result["comparison"], "reason": result.get("reason"),
                "instruction_priority": result["instruction_priority"]}

    @app.get("/api/workspaces/{workspace_id}/cleanup")
    def cleanup_status(workspace_id: str):
        with platform() as service:
            return service.cleanup_status(workspace_id)

    @app.post("/api/workspaces/{workspace_id}/cleanup/schedule", status_code=201)
    def schedule_cleanup(workspace_id: str, body: CleanupScheduleInput):
        with platform() as service:
            return service.schedule_cleanup(workspace_id, **body.model_dump())

    @app.get("/api/workspaces/{workspace_id}/map/maintenance")
    def map_maintenance(workspace_id: str):
        with platform() as service:
            return service.map_maintenance_status(workspace_id)

    @app.post("/api/workspaces/{workspace_id}/map/schedule", status_code=201)
    def schedule_map(workspace_id: str, body: MapScheduleInput):
        with platform() as service:
            return service.schedule_map(workspace_id, interval_seconds=body.interval_seconds, enabled=body.enabled)

    @app.get("/api/tasks")
    def tasks(workspace_id: str):
        with platform() as service:
            service.workspaces.get(workspace_id)
            return {"tasks": _data(service.tasks.list(workspace_id))}

    @app.post("/api/tasks", status_code=201)
    def create_task(body: TaskInput):
        with platform() as service:
            return _data(service.create_task(body.workspace_id, body.goal, context=body.context,
                                             constraints=body.constraints, acceptance=body.acceptance,
                                             role_id=body.role_id))

    @app.get("/api/tasks/{task_id}/runs")
    def runs(task_id: str):
        with platform() as service:
            service.tasks.get(task_id)
            return {"runs": _data(service.tasks.runs(task_id))}

    @app.post("/api/tasks/{task_id}/runs")
    def run(task_id: str, body: RunInput):
        with platform() as service:
            options = {key: getattr(body, key) for key in ("execution_mode", "channel")
                       if getattr(body, key) is not None}
            return _data(service.run(task_id, body.runtime, model=body.model, timeout=body.timeout,
                                     session_id=body.session_id, access=body.access, terminal=body.terminal, **options))

    @app.post("/api/tasks/{task_id}/complete")
    def complete(task_id: str, body: CompletionInput):
        with platform() as service:
            return _data(service.complete_task(task_id, body.evidence))

    @app.post("/api/runs/{run_id}/cancel")
    def cancel(run_id: str):
        with platform() as service:
            cancelled = service.cancel(run_id)
            if not cancelled:
                raise HTTPException(409, "This process owns no cancellable active Runtime; cancellation success cannot be invented")
            return {"run_id": run_id, "cancel_requested": True}

    @app.get("/api/runtimes")
    def runtimes():
        with platform() as service:
            discovered = service.runtime_capabilities()
            return {"runtimes": [{**row, "id": row["runtime"], "available": row["installed"],
                                  "reason": row.get("detail"),
                                  "capabilities": {key: value for key, value in row.items() if key not in {"runtime", "installed", "detail"}}}
                                 for row in discovered]}

    @app.post("/api/workspaces/{workspace_id}/map/understand")
    def understand_map(workspace_id: str, body: SemanticAnalysisInput):
        from .intelligence_models import SemanticBudget
        from .intelligence_service import SemanticMapConflict, semantic_service

        budget = SemanticBudget(max_sub_calls=body.max_sub_calls, max_request_bytes=8000,
                                max_response_bytes=16000, call_timeout_seconds=body.timeout)
        # As in CLI, consume synchronously within this request thread; never transfer SQLite connections across threads.
        with platform() as service:
            try:
                return asyncio.run(semantic_service(
                    service, workspace_id, body.sub_runtime, body.super_runtime,
                    body.sub_model, body.super_model, execute=body.execute, refresh=body.refresh,
                    timeout=body.timeout, access=body.access, budget=budget))
            except SemanticMapConflict as exc:
                return JSONResponse({"detail": str(exc), "code": "semantic_conflict",
                                     "automatic_retry": False, "document": exc.document}, status_code=409)

    @app.get("/api/workspaces/{workspace_id}/map")
    def project_map(workspace_id: str):
        with platform() as service:
            service.workspaces.get(workspace_id)
            result = service.project_map(workspace_id)
            if result is None:
                raise HTTPException(404, "No project map yet; run a structure scan. Missing maps do not block tasks")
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
                    raise ValueError("Task does not belong to this workspace")
            return service.events(workspace_id, task_id=task_id, after=after, limit=limit)

    @app.get("/api/events")
    def events(workspace_id: str, task_id: str | None = None,
               after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=1000)):
        return {"events": read_events(workspace_id, task_id, after, limit)}

    @app.get("/api/events/stream")
    async def stream(request: Request, workspace_id: str, task_id: str | None = None,
                     after: int = Query(0, ge=0), once: bool = False):
        # Validate identity/query before sending HTTP200; never retain SQLite connections across yield.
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
        with platform() as service:
            engine = service.context(workspace_id=workspace_id)
            records = engine.search(engine.workspace_scope(workspace_id), q, limit=limit)
            return {"records": records, "retrieval": {"vector": engine.vector_status}}

    def workspace_memory(service, workspace_id, memory_id):
        from .context import ContextEngine
        engine = ContextEngine(service.store)
        scope = engine.workspace_scope(workspace_id)
        try:
            record = engine.get(scope, memory_id)
        except ValueError as exc:
            raise HTTPException(404, "Workspace memory is absent, stale or not editable") from exc
        if record["scope"] != "workspace" or record["owner_id"] != workspace_id:
            raise HTTPException(404, "Workspace memory is absent, stale or not editable")
        return engine, scope

    @app.post("/api/workspaces/{workspace_id}/memory/index")
    def memory_index(workspace_id: str, body: MemoryIndexInput):
        if context_index is None:
            raise HTTPException(409, "Host has no local vector index configured; default SQLite FTS5 remains available")
        if len(set(body.record_ids)) != len(body.record_ids):
            raise ValueError("Memory IDs must be unique")
        with platform() as service:
            # Validate the whole current-workspace batch before model calls; never index global/private task memories.
            for record_id in body.record_ids:
                workspace_memory(service, workspace_id, record_id)
            engine = service.context(workspace_id=workspace_id)
            try:
                return context_index.index(service.store, engine.workspace_scope(workspace_id), body.record_ids)
            except Exception as exc:
                # Retain SQLite content and FTS; do not expose local paths from model/index errors to clients.
                raise HTTPException(503, "Local vector indexing failed; SQLite memory/FTS5 retained. Inspect host model/index configuration") from exc

    @app.post("/api/workspaces/{workspace_id}/memory", status_code=201)
    def memory_write(workspace_id: str, body: MemoryWriteInput):
        from .context import ContextEngine
        with platform() as service:
            engine = ContextEngine(service.store)
            return engine.write(engine.workspace_scope(workspace_id), **body.model_dump())

    @app.patch("/api/workspaces/{workspace_id}/memory/{memory_id}")
    def memory_update(workspace_id: str, memory_id: str, body: MemoryUpdateInput):
        values = body.model_dump(exclude_unset=True, exclude_none=True)
        if not values:
            raise ValueError("Explicitly provide updated content or source")
        with platform() as service:
            engine, scope = workspace_memory(service, workspace_id, memory_id)
            return engine.update(scope, memory_id, **values)

    @app.post("/api/workspaces/{workspace_id}/memory/{memory_id}/invalidate")
    def memory_invalidate(workspace_id: str, memory_id: str):
        with platform() as service:
            engine, scope = workspace_memory(service, workspace_id, memory_id)
            return engine.invalidate(scope, memory_id)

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
            if body.run.session_id is not None or body.run.terminal:
                raise HTTPException(422, "Automation creates new Tasks without restoring other sessions or automatically opening interactive terminals")
            config = {**body.task.model_dump(exclude={"workspace_id"}, exclude_none=True), **body.run.model_dump(exclude={"session_id", "terminal"})}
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

    def terminal_call(task_id: str, run_id: str, operation: str, **arguments):
        with platform() as service:
            service.tasks.get(task_id)
            if service.tasks.get_run(run_id).task_id != task_id:
                raise PermissionError("Run does not belong to the selected Task")
            return getattr(service, operation)(run_id, **arguments)

    @app.post("/api/tasks/{task_id}/runs/{run_id}/recover")
    def recover_run(task_id: str, run_id: str, body: RecoverInput):
        # Share CLI recover: reject while this service owns the run; never kill/replay processes, only mark orphan Runs Unknown.
        return _data(terminal_call(task_id, run_id, "recover", owner_stopped=body.owner_stopped))

    @app.get("/api/tasks/{task_id}/runs/{run_id}/logs")
    def run_logs(task_id: str, run_id: str, stream: Literal["stdout", "stderr"] = "stdout",
                 offset: int = Query(0, ge=0, lt=2**63), limit: int = Query(32768, ge=1, le=65536)):
        try:
            return terminal_call(task_id, run_id, "run_logs", stream=stream, offset=offset, limit=limit)
        except PermissionError as exc:
            raise HTTPException(403, "Unauthorized Run log or log is not an independent regular file") from exc
        except OSError as exc:
            raise HTTPException(409, "Cannot safely read this Run log; inspect the host log file") from exc

    @app.get("/api/tasks/{task_id}/runs/{run_id}/terminal")
    def terminal_capabilities(task_id: str, run_id: str):
        return terminal_call(task_id, run_id, "terminal_capabilities")

    @app.websocket("/api/tasks/{task_id}/runs/{run_id}/terminal")
    async def terminal_socket(socket: WebSocket, task_id: str, run_id: str):
        # Browser sessions use HttpOnly cookies and independent first-frame nonces; legacy Bearer first frames remain compatible, never in URLs.
        try:
            if socket.url.hostname not in _LOCAL or socket.url.query:
                raise ValueError("Terminal requires explicit local Host and accepts no URL parameters")
            origin = _origin(socket.headers.get("origin", ""))
            scheme = "https" if socket.url.scheme == "wss" else "http"
            own = _origin(str(socket.url.replace(scheme=scheme, path="/", query="")))
            if origin != own and origin not in permitted_origins:
                raise ValueError("Terminal Origin is not allowed")
        except ValueError:
            await socket.close(code=1008)
            return
        await socket.accept()
        send_lock = asyncio.Lock()

        async def send(message):
            async with send_lock:
                await socket.send_json(message)

        async def receive():
            frame = await socket.receive()
            if frame["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(frame.get("code", 1000))
            raw = frame.get("text")
            if raw is None or len(raw.encode("utf-8")) > 65_536:
                raise ValueError("Terminal requires JSON text frames within 64 KiB")
            document = json.loads(raw)
            if not isinstance(document, dict):
                raise ValueError("Terminal frame must be a JSON object")
            return document

        tasks = []
        try:
            auth = await asyncio.wait_for(receive(), timeout=5)
            provided = auth.get("token")
            if isinstance(provided, str) and provided:
                authenticated = hmac.compare_digest(provided.encode(), access_token.encode())
            else:
                authenticated = provided in (None, "") and browser_sessions.authenticated(
                    socket, session=auth.get("session"), websocket=True)
            if (auth.get("type") != "auth" or auth.keys() - {"type", "token", "session", "offset"}
                    or not authenticated):
                await socket.close(code=1008)
                return
            cursor = auth.get("offset", 0)
            if type(cursor) is not int or not 0 <= cursor < 2**63:
                raise ValueError("Terminal offset must be a nonnegative byte offset")
            capabilities = await asyncio.to_thread(terminal_call, task_id, run_id, "terminal_capabilities")
            if not capabilities.get("terminal"):
                raise NotImplementedError("This Run did not explicitly enable native PTY; arbitrary Shell access is forbidden")
            await send({"type": "ready", "run_id": run_id, "task_id": task_id,
                        "capabilities": capabilities, "offset": cursor})

            async def output():
                nonlocal cursor
                while True:
                    chunk = await asyncio.to_thread(terminal_call, task_id, run_id, "terminal_read",
                                                    offset=cursor, limit=32_768)
                    if chunk["data"]:
                        cursor = chunk["next_offset"]
                        await send({"type": "output", **chunk})
                    if chunk["eof"]:
                        await send({"type": "eof", "offset": cursor})
                        return
                    if not chunk["data"]:
                        await asyncio.sleep(0.1)

            async def input_messages():
                while True:
                    message = await receive()
                    kind = message.get("type")
                    if kind == "input" and not message.keys() - {"type", "data", "encoding"}:
                        data = message.get("data")
                        if not isinstance(data, str):
                            raise ValueError("Terminal input.data must be a string")
                        encoding = message.get("encoding", "utf-8")
                        if encoding == "base64":
                            data = base64.b64decode(data, validate=True)
                        elif encoding != "utf-8":
                            raise ValueError("Terminal input accepts utf-8 or base64 only")
                        requested = len(data.encode("utf-8") if isinstance(data, str) else data)
                        written = await asyncio.to_thread(terminal_call, task_id, run_id, "run_send", data=data)
                        await send({"type": "input_ack", "requested": requested, "written": written,
                                    "complete": written == requested, "automatic_retry": False})
                    elif kind == "resize" and not message.keys() - {"type", "rows", "cols"}:
                        rows, cols = message.get("rows"), message.get("cols")
                        if any(type(value) is not int or not 1 <= value <= 1000 for value in (rows, cols)):
                            raise ValueError("Terminal rows/cols must be integers from 1 to 1000")
                        resized = await asyncio.to_thread(terminal_call, task_id, run_id, "run_resize",
                                                          rows=rows, cols=cols)
                        await send({"type": "resize_ack", "resized": resized, "rows": rows, "cols": cols})
                    else:
                        raise ValueError("Terminal supports input/resize only; disconnection does not cancel the Run")

            tasks = [asyncio.create_task(output()), asyncio.create_task(input_messages())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
            await socket.close(code=1000)
        except WebSocketDisconnect:
            pass
        except (ValueError, OSError, NotImplementedError, asyncio.TimeoutError, binascii.Error) as exc:
            await send({"type": "error", "code": "unsupported" if isinstance(exc, NotImplementedError) else "terminal_error",
                        "detail": str(exc) or "Terminal authentication timed out", "automatic_retry": False})
            await socket.close(code=1008)
        finally:
            # Clean this transport connection only; never cancel, replay or reopen the native Run.
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    @app.get("/api/plugins")
    def plugin_list():
        manager = plugins()
        return {"plugins": manager.list(), "profile": manager.profile()}

    @app.get("/api/plugins/marketplace")
    def plugin_marketplace():
        from .plugins.deployment import REQUIRED_PERMISSIONS, marketplace
        return {"plugins": [entry | {"deployment_permissions": sorted(REQUIRED_PERMISSIONS)}
                            for entry in marketplace().entries()]}

    @app.post("/api/plugins/{plugin_id}/deploy", status_code=201)
    def plugin_deploy(plugin_id: str, body: PluginDeployInput):
        from .plugins.deployment import deploy, marketplace
        return deploy(plugins(), marketplace(), plugin_id, granted_permissions=body.granted_permissions,
                      start_service=body.start_service)

    @app.get("/api/plugins/{plugin_id}/native-channels")
    def plugin_native_channels(plugin_id: str):
        from .plugin_targets import describe_native, TargetCatalogError
        try:
            return describe_native(plugins(), plugin_id)
        except TargetCatalogError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.get("/api/plugins/{plugin_id}/execution-targets")
    def plugin_execution_targets(plugin_id: str):
        from .plugin_targets import describe, TargetCatalogError
        try:
            return describe(plugins(), plugin_id)
        except TargetCatalogError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @app.post("/api/plugins/{plugin_id}/upgrade")
    def plugin_upgrade(plugin_id: str, body: PluginUpgradeInput):
        from .plugins.deployment import upgrade, marketplace
        return upgrade(plugins(), marketplace(), plugin_id, granted_permissions=body.granted_permissions,
                       version=body.version, revision=body.revision)

    @app.post("/api/plugins/{plugin_id}/activate")
    def plugin_activate(plugin_id: str, body: PluginActivateInput):
        from .plugins.deployment import activate
        return activate(plugins(), plugin_id, body.version, granted_permissions=body.granted_permissions)

    @app.post("/api/plugins/{plugin_id}/service/{action}")
    def plugin_service(plugin_id: str, action: Literal["on", "off", "status"]):
        from .plugins.deployment import control_service
        return control_service(plugins(), plugin_id, action)

    @app.post("/api/plugins/install-directory", status_code=201)
    def plugin_install_directory(body: PluginDirectoryInput):
        return plugins().install_directory(body.path)

    @app.post("/api/plugins/install-github", status_code=201)
    def plugin_install_github(body: PluginGitHubInput):
        return plugins().install_github(body.repository, body.revision, subdirectory=body.subdirectory)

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
            "model_management": {"enabled": False, "reason": "Production model configuration is neither read nor modified; public model catalog is not connected to this API yet"},
            "model_requirements": {"enabled": True, "reason": "Capability recommendations only; no account selection, model calls or replay"},
            "semantic_analysis": {"enabled": True, "reason": "Explicit Sub/Super Runtime selection and bounded budgets; no default execution, account selection or automatic replay"},
            "memory_management": {"enabled": True, "reason": "Explicit writes/updates/invalidation within the current Workspace only; no permanent deletion or higher instruction priority"},
            "web_workbench": app.state.web_workbench,
            "automation_management": {"enabled": True, "reason": "Persistent queue with explicit tick; disabled by default, without a background daemon"},
            "client_capabilities": {"enabled": True, "reason": "Bounded read-only Skills/Hooks discovery; integration writes reuse explicit producers and do not prove current-session loading"},
            "plugin_management": {"enabled": find_spec("packaging") is not None, "reason": "Declarative plugin management; third-party processes remain Unsupported without an OS sandbox"},
            "interactive_terminal": {"enabled": True, "reason": "Explicit PTY-capable Runtime selection; Task/Run-authorized WebSocket without arbitrary Shell creation; disconnection neither cancels nor replays"},
        })
        return {"capabilities": declared}

    from .web_assets import install_workbench
    app.state.web_workbench = install_workbench(app)
    return app
