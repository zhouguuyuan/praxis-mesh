"""官方 MCP SDK 的 stdio 薄适配；固定 Workspace/Task，默认只读。"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
import math
import sys
from typing import Any

from .context import ContextEngine
from .sdk import Platform


def create_server(home=None, *, workspace_id: str, task_id: str | None = None,
                  enable_execution=False, runtime_factory=None):
    """可选 SDK 在此按需加载，不成为 Core 导入前提。"""
    if type(enable_execution) is not bool:
        raise ValueError("enable_execution 必须是明确 bool，默认 False")
    if enable_execution and not task_id:
        raise ValueError("执行模式必须明确选择 Task，不能成为任意工作空间的执行入口")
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

    server = FastMCP("AgentOS Workspace")

    def platform():
        # 每次调用拥有自己的 SQLite connection，执行线程不复用主线程连接。
        return Platform(resolved_home, runtime_factory=runtime_factory)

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
            engine = ContextEngine(api.store)
            return {"records": engine.search(engine.workspace_scope(workspace_id), query, limit=limit),
                    "data_only": True, "scope": "workspace_shared"}

    @server.tool()
    async def capabilities_get() -> dict[str, Any]:
        """报告本服务实际边界，不把已安装命令冒充实机验收。"""
        return {"workspace_id": workspace_id, "task_id": task_id,
                "execution_enabled": enable_execution,
                "transport": "stdio", "private_memory_access": False,
                "request_cancellation_stops_runtime": False,
                "scope_boundary": "trusted_local_client_not_os_sandbox"}

    if task_id is not None:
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
                           timeout: float = 600, session_id: str | None = None) -> dict[str, Any]:
            """明确执行当前 Task；仍走 Platform.run 和原生审批，不重试、不自动验收。"""
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("timeout 必须是有限正数")
            def execute():
                with platform() as api:
                    return asdict(api.run(task_id, runtime, model=model, timeout=timeout, session_id=session_id))
            # 不阻塞 stdio 事件循环，其他读取／明确 run_cancel 请求仍可处理。
            return await asyncio.to_thread(execute)

        @server.tool()
        async def run_cancel(run_id: str) -> dict[str, Any]:
            """明确取消当前 Task 的 Run；不根据历史 PID 杀进程。"""
            with platform() as api:
                scoped_run(api, run_id)
                return {"result": api.cancel(run_id)}

    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="AgentOS MCP stdio；默认只读、固定作用域")
    parser.add_argument("--data-home")
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--task-id")
    parser.add_argument("--enable-execution", action="store_true")
    args = parser.parse_args(argv)
    try:
        server = create_server(args.data_home, workspace_id=args.workspace_id,
                               task_id=args.task_id, enable_execution=args.enable_execution)
        server.run(transport="stdio")
        return 0
    except (RuntimeError, ValueError, PermissionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
