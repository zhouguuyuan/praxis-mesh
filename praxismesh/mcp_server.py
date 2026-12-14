"""Thin official MCP SDK stdio adapter; fixed Workspace/Task and read-only by default."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import json
import math
import os
from pathlib import Path
import stat
import sys
import threading
from typing import Any, Mapping, Sequence
from urllib.parse import quote

from .orchestration import ModelProfile, RuntimeBinding, TaskFeatures, propose
from .sdk import Platform


@contextmanager
def _task_execution_lock(home, task_id):
    # Cross-instance MCP exclusion only, not task storage; never delete lock files and split inode ownership.
    directory = home / "mcp-execution-locks"
    directory.mkdir(mode=0o700, exist_ok=True)
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        descriptor = os.open(quote(task_id, safe="") + ".lock",
                             os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                             0o600, dir_fd=directory_fd)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError("MCP execution lock must be a regular file")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("Another MCP execution call owns this Task; no queue or cross-service replay") from exc
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)
    finally:
        os.close(directory_fd)


def _features(values):
    # Models supply requirements, not execution history, upgrade approval or host bindings.
    if not isinstance(values, dict) or "history" in values:
        raise ValueError("features must be a requirements object without history; current Task Runs define execution facts")
    try:
        return TaskFeatures(**values)
    except (TypeError, ValueError) as exc:
        raise ValueError("features violate the TaskFeatures requirements contract") from exc


def _read_json(path):
    with Path(path).open("rb") as stream:
        content = stream.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ValueError("Host routing JSON must not exceed 1 MiB")
    return json.loads(content)


def _routing_files(bindings_path=None, profiles_path=None):
    """Read explicit host snapshots only; import no code, executables or production configuration."""
    bindings = None
    if bindings_path is not None:
        raw = _read_json(bindings_path)
        if not isinstance(raw, dict) or set(raw) - {"sub", "super"}:
            raise ValueError("bindings must map sub/super to RuntimeBinding objects")
        bindings = {}
        allowed_options = {"timeout", "access", "config", "gateway_url", "agent", "account"}
        for tier, item in raw.items():
            if not isinstance(item, dict):
                raise ValueError("binding must be an object")
            options = item.get("options", {})
            if not isinstance(options, dict) or set(options) - allowed_options:
                raise ValueError("MCP bindings reject executable/callable/arbitrary Runtime parameters")
            try:
                bindings[tier] = RuntimeBinding(**item)
            except TypeError as exc:
                raise ValueError("binding violates the RuntimeBinding contract") from exc
    profiles = ()
    if profiles_path is not None:
        raw = _read_json(profiles_path)
        if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
            raise ValueError("profiles must be an array of public ModelProfile objects")
        try:
            profiles = tuple(ModelProfile(**item) for item in raw)
        except TypeError as exc:
            raise ValueError("profile violates the ModelProfile contract") from exc
    return bindings, profiles


def create_server(home=None, *, workspace_id: str, task_id: str | None = None,
                  enable_execution=False, runtime_factory=None,
                  routing_bindings: Mapping[str, RuntimeBinding] | None = None,
                  routing_profiles: Sequence[ModelProfile] = (), context_index=None):
    """Load optional SDKs on demand without making them Core import prerequisites."""
    if type(enable_execution) is not bool:
        raise ValueError("enable_execution must be an explicit bool, default False")
    if enable_execution and not task_id:
        raise ValueError("Execution mode requires an explicit Task, not arbitrary Workspace execution")
    if routing_bindings is not None and (
        not isinstance(routing_bindings, Mapping)
        or set(routing_bindings) - {"sub", "super"}
        or any(not isinstance(item, RuntimeBinding) for item in routing_bindings.values())
    ):
        raise ValueError("routing_bindings must be a host-provided sub/super RuntimeBinding mapping")
    # Fixed startup snapshot; tool arguments cannot overwrite bindings or public catalogs.
    bindings = {tier: RuntimeBinding(item.runtime, item.model, item.profile_id, item.options)
                for tier, item in (routing_bindings or {}).items()}
    profiles = tuple(routing_profiles)
    if any(not isinstance(item, ModelProfile) for item in profiles):
        raise ValueError("routing_profiles may contain public ModelProfile objects only")
    profiles = tuple(ModelProfile(**item.to_dict()) for item in profiles)
    propose(TaskFeatures(), profiles=profiles, transport="native")
    execution_lock = threading.Lock()
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError("MCP requires the optional official mcp extra; no automatic installation or network access") from exc
    with Platform(home) as platform:
        platform.workspaces.get(workspace_id)
        if task_id is not None:
            task = platform.tasks.get(task_id)
            if task.workspace_id != workspace_id:
                raise PermissionError("Selected Task does not belong to selected Workspace")
        resolved_home = platform.store.home

    server = FastMCP("PraxisMesh Workspace")

    def platform():
        # Each call owns its SQLite connection; execution threads never reuse the main thread’s connection.
        return Platform(resolved_home, runtime_factory=runtime_factory, context_index=context_index)

    def execute_run(operation, *, fresh=False):
        # Do not queue: duplicate task_run calls could otherwise start after the first finishes.
        if not execution_lock.acquire(blocking=False):
            raise ValueError("This service already has an execution call; read its Run instead of queuing or replaying")
        try:
            with _task_execution_lock(resolved_home, task_id), platform() as api:
                if fresh and api.tasks.runs(task_id):
                    raise ValueError("Current Task already has a Run; inspect runs_list/run_get and let the host explicitly resume, without cross-channel replay")
                return asdict(operation(api))
        finally:
            execution_lock.release()

    def scoped_run(api, run_id):
        run = api.tasks.get_run(run_id)
        if task_id is None or run.task_id != task_id:
            raise PermissionError("Run does not belong to this MCP service’s preselected Task")
        return run

    @server.tool()
    async def workspace_get() -> dict[str, Any]:
        """Read the preselected Workspace without enumerating other workspaces."""
        with platform() as api:
            return asdict(api.workspaces.get(workspace_id))

    @server.tool()
    async def events_read(after: int = 0, limit: int = 100) -> dict[str, Any]:
        """Read scoped events; without a selected Task, return public Workspace events only."""
        with platform() as api:
            return {"events": api.events(workspace_id, task_id=task_id, after=after, limit=limit)}

    @server.tool()
    async def project_map_get() -> dict[str, Any]:
        """Read existing maps, retaining missing/stale state without scans or models."""
        with platform() as api:
            document = api.project_map(workspace_id)
            return {"map": document, "status": "missing" if document is None else document.get("status", "unknown")}

    @server.tool()
    async def memory_search(query: str, limit: int = 10) -> dict[str, Any]:
        """Search current Workspace and globally shared knowledge only, not Task/Session-private memory."""
        with platform() as api:
            engine = api.context(workspace_id=workspace_id)
            return {"records": engine.search(engine.workspace_scope(workspace_id), query, limit=limit),
                    "data_only": True, "scope": "workspace_shared",
                    "retrieval": {"vector": engine.vector_status}}

    @server.tool()
    async def capabilities_get() -> dict[str, Any]:
        """Report actual service boundaries without presenting installed commands as runtime acceptance."""
        return {"workspace_id": workspace_id, "task_id": task_id,
                "execution_enabled": enable_execution,
                "adaptive_execution_enabled": enable_execution and bool(bindings),
                "transport": "stdio", "private_memory_access": False,
                "context_index_configured": context_index is not None,
                "request_cancellation_stops_runtime": False,
                "scope_boundary": "trusted_local_client_not_os_sandbox"}

    if task_id is not None:
        @server.tool()
        async def route_propose(features: dict[str, Any]) -> dict[str, Any]:
            """Recommend for the current Task only; no execution, authorization, event writes or gateway queries.

            features may contain complexity/risk (low|medium|high), deterministic (bool),
            required_capabilities (string array), context_tokens, budget_usd,
            estimated_input_tokens and estimated_output_tokens; omitted values use TaskFeatures defaults.
            Reject history and host configuration; unknown prices and served_model remain unknown.
            """
            with platform() as api:
                api.tasks.get(task_id)
            return propose(_features(features), profiles=profiles, transport="native").to_dict()

        @server.tool()
        async def task_get() -> dict[str, Any]:
            """Read the preselected Task, never other Task IDs."""
            with platform() as api:
                return asdict(api.tasks.get(task_id))

        @server.tool()
        async def runs_list() -> dict[str, Any]:
            """List Runs for the current Task only."""
            with platform() as api:
                return {"runs": [asdict(run) for run in api.tasks.runs(task_id)]}

        @server.tool()
        async def run_get(run_id: str) -> dict[str, Any]:
            """Read a selected Run within the current Task; reject cross-task reads."""
            with platform() as api:
                return asdict(scoped_run(api, run_id))

    if enable_execution:
        @server.tool()
        async def task_run(runtime: str = "claude-code", model: str | None = None,
                           timeout: float = 600, session_id: str | None = None) -> dict[str, Any]:
            """Explicitly execute the current Task through Platform.run and native approvals, without retries or automatic acceptance."""
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout must be finite and positive")
            # Keep stdio responsive to reads and explicit run_cancel requests while execution runs.
            return await asyncio.to_thread(execute_run, lambda api: api.run(
                task_id, runtime, model=model, timeout=timeout, session_id=session_id))

        if bindings:
            @server.tool()
            async def task_run_adaptive(features: dict[str, Any]) -> dict[str, Any]:
                """Dispatch once for the fixed Task with no prior Run; consume host bindings, never history or upgrade approval."""
                requirements = _features(features)
                return await asyncio.to_thread(execute_run, lambda api: api.run_adaptive(
                    task_id, requirements, bindings=bindings, profiles=profiles,
                    transport="native", allow_upgrade=False), fresh=True)

        @server.tool()
        async def run_cancel(run_id: str) -> dict[str, Any]:
            """Explicitly cancel the current Task’s Run; never kill from historical PIDs."""
            with platform() as api:
                scoped_run(api, run_id)
                return {"result": api.cancel(run_id)}

    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="PraxisMesh MCP stdio; fixed scope and read-only by default")
    parser.add_argument("--data-home")
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--task-id")
    parser.add_argument("--enable-execution", action="store_true")
    parser.add_argument("--routing-bindings", type=Path)
    parser.add_argument("--routing-profiles", type=Path)
    parser.add_argument("--context-model", type=Path, help="Trusted local BGE-M3 ONNX directory; no downloads, requires --context-index")
    parser.add_argument("--context-index", type=Path, help="Existing local Qdrant index directory; no automatic memory indexing")
    args = parser.parse_args(argv)
    try:
        bindings, profiles = _routing_files(args.routing_bindings, args.routing_profiles)
        from .context_host import open_context_index
        with open_context_index(model_path=args.context_model, index_path=args.context_index) as index:
            server = create_server(args.data_home, workspace_id=args.workspace_id,
                                   task_id=args.task_id, enable_execution=args.enable_execution,
                                   routing_bindings=bindings, routing_profiles=profiles, context_index=index)
            server.run(transport="stdio")
        return 0
    except (RuntimeError, ValueError, OSError, ImportError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
