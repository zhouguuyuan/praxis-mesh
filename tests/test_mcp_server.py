"""官方 MCP 协议内存／stdio 测试；只执行合成 Runtime，不调用模型。"""
import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from agentos.context import ContextEngine
from agentos.mcp_server import create_server
from agentos.runtime import ProcessRuntime
from agentos.sdk import Platform


@pytest.fixture
def scoped(tmp_path):
    home = tmp_path / "state"
    source = tmp_path / "source"
    source.mkdir()
    other_source = tmp_path / "other-source"
    other_source.mkdir()
    with Platform(home) as api:
        workspace = api.workspaces.attach(source)
        other_workspace = api.workspaces.attach(other_source)
        selected = api.tasks.create(workspace.id, "selected goal", acceptance=["selected acceptance"])
        sibling = api.tasks.create(workspace.id, "private sibling goal", acceptance=["private"], slice_id=selected.slice_id)
        other = api.tasks.create(other_workspace.id, "other workspace private goal", acceptance=["private"])
        selected_run = api.tasks.create_run(selected.id, "synthetic")
        sibling_run = api.tasks.create_run(sibling.id, "synthetic")
        other_run = api.tasks.create_run(other.id, "synthetic")
        memory = ContextEngine(api.store)
        shared = memory.write(memory.workspace_scope(workspace.id), "needle shared knowledge", source="synthetic")
        memory.write(memory.scope_for_run(selected_run.id), "needle selected private", source="synthetic", target="task")
        memory.write(memory.scope_for_run(sibling_run.id), "needle sibling private", source="synthetic", target="task")
        memory.write(memory.workspace_scope(other_workspace.id), "needle other workspace private", source="synthetic")
    return {"home":home,"source":source,"workspace":workspace,"other_workspace":other_workspace,
            "task":selected,"run":selected_run,"sibling_run":sibling_run,"other_run":other_run,
            "shared_memory":shared}


def test_default_tools_are_readonly_fixed_scope_and_do_not_print(scoped, capsys):
    server = create_server(scoped["home"], workspace_id=scoped["workspace"].id, task_id=scoped["task"].id)
    assert capsys.readouterr().out == ""
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            tools = (await session.list_tools()).tools
            names = {tool.name for tool in tools}
            assert {"workspace_get","task_get","runs_list","run_get","memory_search","events_read","project_map_get"} <= names
            assert not {"task_run","run_cancel","task_create","memory_write"} & names
            task = await session.call_tool("task_get", {})
            assert not task.isError and task.structuredContent["id"] == scoped["task"].id
            assert task.structuredContent["goal"] == "selected goal"
            runs = await session.call_tool("runs_list", {})
            assert [run["id"] for run in runs.structuredContent["runs"]] == [scoped["run"].id]
            schema = next(tool.inputSchema for tool in tools if tool.name == "memory_search")
            assert set(schema["properties"]) == {"query","limit"}
            capabilities = await session.call_tool("capabilities_get", {})
            assert capabilities.structuredContent["execution_enabled"] is False
            assert capabilities.structuredContent["transport"] == "stdio"
    asyncio.run(check())


def test_memory_and_events_never_return_other_task_or_workspace_contents(scoped):
    server = create_server(scoped["home"], workspace_id=scoped["workspace"].id, task_id=scoped["task"].id)
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            result = await session.call_tool("memory_search", {"query":"needle"})
            assert not result.isError
            assert [row["content"] for row in result.structuredContent["records"]] == ["needle shared knowledge"]
            assert result.structuredContent["data_only"] is True
            for forbidden in (scoped["sibling_run"], scoped["other_run"]):
                denied = await session.call_tool("run_get", {"run_id":forbidden.id})
                assert denied.isError
                assert "private" not in json.dumps([part.model_dump() for part in denied.content])
            events = await session.call_tool("events_read", {})
            encoded = json.dumps(events.structuredContent)
            assert "private sibling goal" not in encoded and "other workspace private goal" not in encoded
            map_result = await session.call_tool("project_map_get", {})
            assert map_result.structuredContent == {"map":None,"status":"missing"}
    asyncio.run(check())


def test_workspace_only_server_has_no_task_or_run_tools(scoped):
    server = create_server(scoped["home"], workspace_id=scoped["workspace"].id)
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            names = {tool.name for tool in (await session.list_tools()).tools}
            assert not {"task_get","run_get","runs_list","task_run","run_cancel"} & names
            events = await session.call_tool("events_read", {})
            assert all(row["task_id"] is None for row in events.structuredContent["events"])
            content = json.dumps(events.structuredContent)
            assert "selected goal" not in content and "private sibling goal" not in content
    asyncio.run(check())


def test_invalid_scope_and_execution_settings_are_rejected(scoped):
    with pytest.raises(PermissionError, match="不属于"):
        create_server(scoped["home"], workspace_id=scoped["other_workspace"].id, task_id=scoped["task"].id)
    with pytest.raises(ValueError, match="选择 Task"):
        create_server(scoped["home"], workspace_id=scoped["workspace"].id, enable_execution=True)
    with pytest.raises(ValueError, match="明确 bool"):
        create_server(scoped["home"], workspace_id=scoped["workspace"].id, enable_execution="false")


def synthetic_factory(script):
    class SyntheticRuntime(ProcessRuntime):
        name = "mcp-synthetic"
        def command(self, request):
            return [sys.executable, "-I", str(script)]
    def factory(name, home, **options):
        return SyntheticRuntime(home, executable=sys.executable)
    return factory


def execution_scope(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with Platform(tmp_path / "state") as api:
        workspace = api.workspaces.attach(source)
        task = api.tasks.create(workspace.id, "synthetic MCP task", acceptance=["artifact exists"])
    return tmp_path / "state", source, workspace, task


def test_explicit_execution_calls_same_platform_and_does_not_complete_task(tmp_path):
    home, source, workspace, task = execution_scope(tmp_path)
    script = tmp_path / "synthetic.py"
    script.write_text('import sys\nfrom pathlib import Path\nsys.stdin.read()\nPath("artifact.txt").write_text("MCP synthetic output")\nprint(\'{"type":"result","subtype":"success","is_error":false}\')\n')
    server = create_server(home, workspace_id=workspace.id, task_id=task.id,
                           enable_execution=True, runtime_factory=synthetic_factory(script))
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            names = {tool.name for tool in (await session.list_tools()).tools}
            assert {"task_run","run_cancel"} <= names
            result = await session.call_tool("task_run", {"runtime":"mcp-synthetic","timeout":5})
            assert not result.isError and result.structuredContent["task_id"] == task.id
            run_id = result.structuredContent["id"]
            fetched = await session.call_tool("run_get", {"run_id":run_id})
            assert fetched.structuredContent["id"] == run_id
    asyncio.run(check())
    assert (source / "artifact.txt").read_text() == "MCP synthetic output"
    with Platform(home) as api:
        assert api.tasks.get(task.id).status != "succeeded"
        assert len(api.tasks.runs(task.id)) == 1


def test_read_and_explicit_cancel_remain_available_during_execution(tmp_path):
    home, _, workspace, task = execution_scope(tmp_path)
    script = tmp_path / "slow-synthetic.py"
    script.write_text('import sys,time\nsys.stdin.read()\nprint(\'{"type":"system","session_id":"mcp-test-session"}\',flush=True)\ntime.sleep(30)\n')
    server = create_server(home, workspace_id=workspace.id, task_id=task.id,
                           enable_execution=True, runtime_factory=synthetic_factory(script))
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            running = asyncio.create_task(session.call_tool("task_run", {"runtime":"mcp-synthetic","timeout":5}))
            deadline = time.monotonic() + 4
            run_id = None
            while time.monotonic() < deadline:
                listed = await session.call_tool("runs_list", {})
                current = [row for row in listed.structuredContent["runs"] if row["status"] == "running"]
                if current:
                    run_id = current[0]["id"]
                    break
                await asyncio.sleep(0.03)
            assert run_id is not None
            cancelled = await session.call_tool("run_cancel", {"run_id":run_id})
            assert not cancelled.isError and cancelled.structuredContent["result"] is True
            result = await asyncio.wait_for(running, timeout=5)
            assert not result.isError and result.structuredContent["status"] == "cancelled"
    asyncio.run(check())


def test_real_stdio_session_uses_official_protocol_and_same_state(scoped, tmp_path):
    bootstrap = tmp_path / "mcp-bootstrap.py"
    source_root = Path(__file__).resolve().parents[1] / "src"
    bootstrap.write_text(f"import sys\nsys.path.insert(0,{str(source_root)!r})\nfrom agentos.mcp_server import main\nraise SystemExit(main())\n")
    args = ["-I",str(bootstrap),"--data-home",str(scoped["home"]),"--workspace-id",scoped["workspace"].id,
            "--task-id",scoped["task"].id]
    with Platform(scoped["home"]) as api:
        expected_workspace = asdict(api.workspaces.get(scoped["workspace"].id))
    async def check():
        params = StdioServerParameters(command=sys.executable, args=args)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert "task_run" not in {tool.name for tool in tools}
                result = await session.call_tool("task_get", {})
                assert not result.isError and result.structuredContent["id"] == scoped["task"].id
                workspace = await session.call_tool("workspace_get", {})
                assert workspace.structuredContent == expected_workspace
    asyncio.run(check())
    invalid = subprocess.run([sys.executable,"-I",str(bootstrap),"--data-home",str(scoped["home"]),
                              "--workspace-id",scoped["workspace"].id,"--enable-execution"],
                             text=True,capture_output=True,timeout=5)
    assert invalid.returncode == 2 and invalid.stdout == ""
    assert "Task" in invalid.stderr


def test_missing_optional_sdk_is_actionable_and_not_auto_installed(scoped, monkeypatch):
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", None)
    with pytest.raises(RuntimeError, match="官方可选依赖"):
        create_server(scoped["home"], workspace_id=scoped["workspace"].id)
