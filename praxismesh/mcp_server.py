"""官方 MCP SDK 的 stdio 薄适配；固定 Workspace/Task，默认只读。"""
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
    # 只提供跨 MCP 实例互斥，不记录任务状态；不能删除锁文件以免分裂 inode。
    directory = home / "mcp-execution-locks"
    directory.mkdir(mode=0o700, exist_ok=True)
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        descriptor = os.open(quote(task_id, safe="") + ".lock",
                             os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                             0o600, dir_fd=directory_fd)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError("MCP 执行锁必须是普通文件")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("当前 Task 已有另一 MCP 执行调用；不排队或跨服务重放") from exc
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)
    finally:
        os.close(directory_fd)


def _features(values):
    # 模型提供需求，不提供执行历史、升级批准或宿主绑定。
    if not isinstance(values, dict) or "history" in values:
        raise ValueError("features 必须是需求对象，不能提交 history；执行事实以当前 Task 的 Run 为准")
    try:
        return TaskFeatures(**values)
    except (TypeError, ValueError) as exc:
        raise ValueError("features 不符合 TaskFeatures 需求契约") from exc


def _read_json(path):
    with Path(path).open("rb") as stream:
        content = stream.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ValueError("宿主路由 JSON 不能超过 1 MiB")
    return json.loads(content)


def _routing_files(bindings_path=None, profiles_path=None):
    """只读显式宿主快照，不导入代码、可执行文件或生产配置。"""
    bindings = None
    if bindings_path is not None:
        raw = _read_json(bindings_path)
        if not isinstance(raw, dict) or set(raw) - {"sub", "super"}:
            raise ValueError("bindings 必须是 sub/super 到 RuntimeBinding 的对象")
        bindings = {}
        allowed_options = {"timeout", "access", "config", "gateway_url", "agent", "account"}
        for tier, item in raw.items():
            if not isinstance(item, dict):
                raise ValueError("binding 必须是对象")
            options = item.get("options", {})
            if not isinstance(options, dict) or set(options) - allowed_options:
                raise ValueError("MCP bindings 不接受 executable/callable/任意 Runtime 参数")
            try:
                bindings[tier] = RuntimeBinding(**item)
            except TypeError as exc:
                raise ValueError("binding 不符合 RuntimeBinding 契约") from exc
    profiles = ()
    if profiles_path is not None:
        raw = _read_json(profiles_path)
        if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
            raise ValueError("profiles 必须是公开 ModelProfile 对象数组")
        try:
            profiles = tuple(ModelProfile(**item) for item in raw)
        except TypeError as exc:
            raise ValueError("profile 不符合 ModelProfile 契约") from exc
    return bindings, profiles


def create_server(home=None, *, workspace_id: str, task_id: str | None = None,
                  enable_execution=False, runtime_factory=None,
                  routing_bindings: Mapping[str, RuntimeBinding] | None = None,
                  routing_profiles: Sequence[ModelProfile] = (), context_index=None):
    """可选 SDK 在此按需加载，不成为 Core 导入前提。"""
    if type(enable_execution) is not bool:
        raise ValueError("enable_execution 必须是明确 bool，默认 False")
    if enable_execution and not task_id:
        raise ValueError("执行模式必须明确选择 Task，不能成为任意工作空间的执行入口")
    if routing_bindings is not None and (
        not isinstance(routing_bindings, Mapping)
        or set(routing_bindings) - {"sub", "super"}
        or any(not isinstance(item, RuntimeBinding) for item in routing_bindings.values())
    ):
        raise ValueError("routing_bindings 只能是宿主的 sub/super RuntimeBinding 映射")
    # 固定启动快照；工具参数不能覆写绑定或公开目录。
    bindings = {tier: RuntimeBinding(item.runtime, item.model, item.profile_id, item.options)
                for tier, item in (routing_bindings or {}).items()}
    profiles = tuple(routing_profiles)
    if any(not isinstance(item, ModelProfile) for item in profiles):
        raise ValueError("routing_profiles 只能包含公开 ModelProfile")
    profiles = tuple(ModelProfile(**item.to_dict()) for item in profiles)
    propose(TaskFeatures(), profiles=profiles, transport="native")
    execution_lock = threading.Lock()
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError("MCP 需要官方可选依赖：安装项目的 mcp extra；不会自动安装或联网") from exc
    with Platform(home) as platform:
        platform.workspaces.get(workspace_id)
        if task_id is not None:
            task = platform.tasks.get(task_id)
            if task.workspace_id != workspace_id:
                raise PermissionError("选定 Task 不属于选定 Workspace")
        resolved_home = platform.store.home

    server = FastMCP("PraxisMesh Workspace")

    def platform():
        # 每次调用拥有自己的 SQLite connection，执行线程不复用主线程连接。
        return Platform(resolved_home, runtime_factory=runtime_factory, context_index=context_index)

    def execute_run(operation, *, fresh=False):
        # 不排队：否则普通 task_run 的并发重复请求可能在前次结束后才启动。
        if not execution_lock.acquire(blocking=False):
            raise ValueError("本服务已有执行调用；请读取现有 Run，不排队或自动重放")
        try:
            with _task_execution_lock(resolved_home, task_id), platform() as api:
                if fresh and api.tasks.runs(task_id):
                    raise ValueError("当前 Task 已有 Run；请先 runs_list/run_get 核实，由宿主显式恢复，不跨通道重放")
                return asdict(operation(api))
        finally:
            execution_lock.release()

    def scoped_run(api, run_id):
        run = api.tasks.get_run(run_id)
        if task_id is None or run.task_id != task_id:
            raise PermissionError("Run 不属于本 MCP 服务预先选定的 Task")
        return run

    @server.tool()
    async def workspace_get() -> dict[str, Any]:
        """读取预先选定的 Workspace；不枚举其他工作空间。"""
        with platform() as api:
            return asdict(api.workspaces.get(workspace_id))

    @server.tool()
    async def events_read(after: int = 0, limit: int = 100) -> dict[str, Any]:
        """读取当前作用域事件；未选 Task 时仅返回 Workspace 公共事件。"""
        with platform() as api:
            return {"events": api.events(workspace_id, task_id=task_id, after=after, limit=limit)}

    @server.tool()
    async def project_map_get() -> dict[str, Any]:
        """读取已有地图；缺失或过时保持原状态，不触发扫描或模型。"""
        with platform() as api:
            document = api.project_map(workspace_id)
            return {"map": document, "status": "missing" if document is None else document.get("status", "unknown")}

    @server.tool()
    async def memory_search(query: str, limit: int = 10) -> dict[str, Any]:
        """只检索当前 Workspace 和全局共享知识，不开放 Task/Session 私有记忆。"""
        with platform() as api:
            engine = api.context(workspace_id=workspace_id)
            return {"records": engine.search(engine.workspace_scope(workspace_id), query, limit=limit),
                    "data_only": True, "scope": "workspace_shared",
                    "retrieval": {"vector": engine.vector_status}}

    @server.tool()
    async def capabilities_get() -> dict[str, Any]:
        """报告本服务实际边界，不把已安装命令冒充实机验收。"""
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
            """只建议当前 Task，不执行、授权、写事件或查询网关。

            features 可含 complexity/risk（low|medium|high）、deterministic（bool）、
            required_capabilities（字符串数组）、context_tokens、budget_usd、
            estimated_input_tokens、estimated_output_tokens；省略值采用 TaskFeatures 默认值。
            不接收 history 或宿主配置；未知价格和 served_model 保持未知。
            """
            with platform() as api:
                api.tasks.get(task_id)
            return propose(_features(features), profiles=profiles, transport="native").to_dict()

        @server.tool()
        async def task_get() -> dict[str, Any]:
            """读取预先选定的 Task；不接受其他 Task ID。"""
            with platform() as api:
                return asdict(api.tasks.get(task_id))

        @server.tool()
        async def runs_list() -> dict[str, Any]:
            """只列出当前 Task 的 Run，不列出其他任务运行。"""
            with platform() as api:
                return {"runs": [asdict(run) for run in api.tasks.runs(task_id)]}

        @server.tool()
        async def run_get(run_id: str) -> dict[str, Any]:
            """读取当前 Task 内的指定 Run，拒绝跨任务读取。"""
            with platform() as api:
                return asdict(scoped_run(api, run_id))

    if enable_execution:
        @server.tool()
        async def task_run(runtime: str = "claude-code", model: str | None = None,
                           timeout: float = 600, session_id: str | None = None,
                           idempotency_key: str | None = None) -> dict[str, Any]:
            """明确执行当前 Task；仍走 Platform.run 和原生审批，不重试、不自动验收。"""
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout 必须是有限正数")
            # 不阻塞 stdio 事件循环，其他读取／明确 run_cancel 请求仍可处理。
            return await asyncio.to_thread(execute_run, lambda api: api.run(
                task_id, runtime, model=model, timeout=timeout, session_id=session_id,
                idempotency_key=idempotency_key))

        if bindings:
            @server.tool()
            async def task_run_adaptive(features: dict[str, Any],
                                        idempotency_key: str | None = None) -> dict[str, Any]:
                """对尚无 Run 的固定 Task 一次派工；只消费宿主绑定，不接受历史或升级批准。"""
                requirements = _features(features)
                if idempotency_key is not None:
                    raise ValueError("adaptive execution 暂不接受幂等键；请使用固定 Runtime 的 task_run")
                return await asyncio.to_thread(execute_run, lambda api: api.run_adaptive(
                    task_id, requirements, bindings=bindings, profiles=profiles,
                    transport="native", allow_upgrade=False), fresh=True)

        @server.tool()
        async def run_cancel(run_id: str, idempotency_key: str | None = None) -> dict[str, Any]:
            """明确取消当前 Task 的 Run；不根据历史 PID 杀进程。"""
            with platform() as api:
                scoped_run(api, run_id)
                return {"result": api.cancel(run_id, idempotency_key=idempotency_key)}

    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="PraxisMesh MCP stdio；默认只读、固定作用域")
    parser.add_argument("--data-home")
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--task-id")
    parser.add_argument("--enable-execution", action="store_true")
    parser.add_argument("--routing-bindings", type=Path)
    parser.add_argument("--routing-profiles", type=Path)
    parser.add_argument("--context-model", type=Path, help="可信本地 BGE-M3 ONNX 目录；不下载，须同时指定 --context-index")
    parser.add_argument("--context-index", type=Path, help="已有本地 Qdrant 索引目录；不自动索引记忆")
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
