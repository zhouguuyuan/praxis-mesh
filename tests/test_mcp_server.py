"""Official MCP memory/stdio protocol checks using synthetic Runtimes, never models."""
import asyncio
from contextlib import nullcontext
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

import praxismesh.mcp_server as mcp_module
from praxismesh.context import ContextEngine
from praxismesh.mcp_server import create_server, main
from praxismesh.orchestration import ModelProfile, RuntimeBinding
from praxismesh.runtime import ClaudeCodeRuntime, ProcessRuntime
from praxismesh.sdk import Platform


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


@pytest.mark.parametrize("mode", ["default", "vector", "degraded"])
def test_memory_vector_uses_host_platform_index_without_exposing_private_scopes(scoped, mode):
    calls = []
    class Index:
        closed = False
        def for_scope(self, store, scope):
            assert scope.workspace_id == scoped["workspace"].id and scope.task_id is None
            class Search:
                def search(self, query, limit):
                    calls.append(query)
                    if mode == "degraded":
                        raise RuntimeError("synthetic vector failure")
                    # Deliberately return out-of-scope candidates; actual ContextEngine must filter again.
                    return [row[0] for row in store.connection.execute("SELECT id FROM contexts")]
            return Search()
        def close(self):
            self.closed = True
    index = Index()
    server = create_server(scoped["home"], workspace_id=scoped["workspace"].id, task_id=scoped["task"].id,
                           context_index=None if mode == "default" else index)
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            capabilities = await session.call_tool("capabilities_get", {})
            assert capabilities.structuredContent["context_index_configured"] is (mode != "default")
            query = "needle" if mode == "degraded" else "not-a-lexical-match"
            result = await session.call_tool("memory_search", {"query": query})
            assert not result.isError
            payload = result.structuredContent
            assert [row["content"] for row in payload["records"]] == ([] if mode == "default" else ["needle shared knowledge"])
            assert payload["retrieval"]["vector"]["status"] == {"default":"not_configured", "vector":"available", "degraded":"degraded"}[mode]
            if mode == "degraded":
                assert payload["retrieval"]["vector"]["fallback"] == "sqlite_fts5"
            tools = (await session.list_tools()).tools
            schema = next(tool.inputSchema for tool in tools if tool.name == "memory_search")
            assert set(schema["properties"]) == {"query", "limit"}
            assert not {"memory_write", "task_run"} & {tool.name for tool in tools}
    asyncio.run(check())
    assert bool(calls) is (mode != "default") and not index.closed  # The host closes borrowed resources.


def test_host_vector_index_also_reaches_actual_adaptive_runtime_thread(tmp_path):
    home, source, workspace, task = execution_scope(tmp_path)
    with Platform(home) as api:
        engine = api.context(workspace_id=workspace.id)
        record = engine.write(engine.workspace_scope(workspace.id), "cobalt ledger violet", source="synthetic")
    searches = []
    class Index:
        def for_scope(self, store, scope):
            class Search:
                def search(self, query, limit):
                    searches.append((scope.task_id, threading.get_ident()))
                    return [record["id"]]
            return Search()
    script = tmp_path / "vector-native.py"
    script.write_text('import sys\nfrom pathlib import Path\nprompt=sys.stdin.read()\nassert "cobalt ledger violet" in prompt and "available" in prompt\nPath("artifact.txt").write_text("verified")\nprint(\'{"type":"result","subtype":"success","is_error":false}\')\n')
    class Synthetic(ClaudeCodeRuntime):
        def command(self, request):
            return [sys.executable, "-I", str(script)]
    def factory(name, home, **options):
        return Synthetic(home, executable=sys.executable)
    server = create_server(home, workspace_id=workspace.id, task_id=task.id, enable_execution=True,
        runtime_factory=factory, context_index=Index(), routing_bindings={"sub": RuntimeBinding("claude-code", options={"timeout":5})})
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            result = await session.call_tool("memory_search", {"query":"not-a-lexical-match"})
            assert result.structuredContent["records"][0]["id"] == record["id"]
            result = await session.call_tool("task_run_adaptive", {"features":{"complexity":"low", "risk":"low"}})
            assert not result.isError and result.structuredContent["status"] == "succeeded"
    asyncio.run(check())
    assert (source / "artifact.txt").read_text() == "verified"
    assert [task_id for task_id, _ in searches] == [None, task.id]
    assert len({thread_id for _, thread_id in searches}) == 2
    with Platform(home) as api:
        assert len(api.tasks.runs(task.id)) == 1 and api.tasks.get(task.id).status == "awaiting_acceptance"


def test_workspace_only_server_has_no_task_or_run_tools(scoped):
    server = create_server(scoped["home"], workspace_id=scoped["workspace"].id)
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            names = {tool.name for tool in (await session.list_tools()).tools}
            assert not {"task_get","run_get","runs_list","task_run","run_cancel","route_propose","task_run_adaptive"} & names
            events = await session.call_tool("events_read", {})
            assert all(row["task_id"] is None for row in events.structuredContent["events"])
            content = json.dumps(events.structuredContent)
            assert "selected goal" not in content and "private sibling goal" not in content
    asyncio.run(check())


def test_invalid_scope_and_execution_settings_are_rejected(scoped):
    with pytest.raises(PermissionError, match="does not belong"):
        create_server(scoped["home"], workspace_id=scoped["other_workspace"].id, task_id=scoped["task"].id)
    with pytest.raises(ValueError, match="explicit Task"):
        create_server(scoped["home"], workspace_id=scoped["workspace"].id, enable_execution=True)
    with pytest.raises(ValueError, match="explicit bool"):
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


@pytest.mark.parametrize("tool_name", ["task_run", "task_run_adaptive"])
def test_read_and_explicit_cancel_remain_available_during_execution(tmp_path, tool_name):
    home, _, workspace, task = execution_scope(tmp_path)
    script = tmp_path / "slow-synthetic.py"
    script.write_text('import sys,time\nsys.stdin.read()\nprint(\'{"type":"system","session_id":"mcp-test-session"}\',flush=True)\ntime.sleep(30)\n')
    server = create_server(home, workspace_id=workspace.id, task_id=task.id,
                           enable_execution=True, runtime_factory=synthetic_factory(script),
                           routing_bindings={"sub": RuntimeBinding("mcp-synthetic", options={"timeout": 5})})
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            arguments = {"features": {"complexity": "low"}} if tool_name == "task_run_adaptive" else {"runtime":"mcp-synthetic","timeout":5}
            running = asyncio.create_task(session.call_tool(tool_name, arguments))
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
            duplicate = await session.call_tool(tool_name, arguments)
            assert duplicate.isError  # Concurrent duplicates must not queue and start after this execution.
            cancelled = await session.call_tool("run_cancel", {"run_id":run_id})
            assert not cancelled.isError and cancelled.structuredContent["result"] is True
            result = await asyncio.wait_for(running, timeout=5)
            assert not result.isError and result.structuredContent["status"] == "cancelled"
    asyncio.run(check())


def test_real_stdio_session_uses_official_protocol_and_same_state(scoped, tmp_path):
    bootstrap = tmp_path / "mcp-bootstrap.py"
    source_root = Path(__file__).resolve().parents[1]
    bootstrap.write_text(f"import sys\nsys.path.insert(0,{str(source_root)!r})\nfrom praxismesh.mcp_server import main\nraise SystemExit(main())\n")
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
    with pytest.raises(RuntimeError, match="optional official"):
        create_server(scoped["home"], workspace_id=scoped["workspace"].id)


@pytest.mark.parametrize("execution,configured,expected", [
    (False, True, False), (True, False, False), (True, True, True),
])
def test_adaptive_registration_requires_both_host_switch_and_bindings(scoped, execution, configured, expected):
    server = create_server(scoped["home"], workspace_id=scoped["workspace"].id,
                           task_id=scoped["task"].id, enable_execution=execution,
                           routing_bindings={"sub": RuntimeBinding("synthetic")} if configured else None)
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            tools = (await session.list_tools()).tools
            assert ("task_run_adaptive" in {tool.name for tool in tools}) is expected
            assert set(next(tool.inputSchema for tool in tools if tool.name == "route_propose")["properties"]) == {"features"}
            if expected:
                assert set(next(tool.inputSchema for tool in tools if tool.name == "task_run_adaptive")["properties"]) == {"features"}
            capabilities = await session.call_tool("capabilities_get", {})
            assert capabilities.structuredContent["adaptive_execution_enabled"] is expected
    asyncio.run(check())


def test_route_preview_is_readonly_even_when_task_has_run(scoped):
    def forbidden_factory(*args, **kwargs):
        pytest.fail("Recommendations must not initialize a Runtime")
    server = create_server(scoped["home"], workspace_id=scoped["workspace"].id,
                           task_id=scoped["task"].id, runtime_factory=forbidden_factory,
                           routing_profiles=[ModelProfile("public-sub", "sub", availability="available")])
    with Platform(scoped["home"]) as api:
        before = api.events(scoped["workspace"].id, task_id=scoped["task"].id)
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            result = await session.call_tool("route_propose", {"features": {"complexity": "low"}})
            assert not result.isError
            assert result.structuredContent["requirement"]["tier"] == "sub"
            assert result.structuredContent["matches"][0]["profile_id"] == "public-sub"
            assert result.structuredContent["served_model"] is None
            assert result.structuredContent["cost_usd"] is None
    asyncio.run(check())
    with Platform(scoped["home"]) as api:
        assert api.events(scoped["workspace"].id, task_id=scoped["task"].id) == before


@pytest.mark.parametrize("complexity,tier", [("low", "sub"), ("high", "super")])
def test_adaptive_dispatch_consumes_host_snapshot_once_and_persists_real_run(tmp_path, complexity, tier):
    home, source, workspace, task = execution_scope(tmp_path)
    script = tmp_path / "adaptive-synthetic.py"
    script.write_text('import sys\nfrom pathlib import Path\nsys.stdin.read()\nPath("artifact.txt").write_text(sys.argv[1])\nprint(\'{"type":"result","subtype":"success","is_error":false}\')\n')
    calls = []
    class Synthetic(ClaudeCodeRuntime):
        def command(self, request):
            return [sys.executable, "-I", str(script), request.model]
    def factory(name, home, **options):
        calls.append(name)
        return Synthetic(home, executable=sys.executable)
    bindings = {level: RuntimeBinding(level + "-runtime", model=level + "-model", options={"timeout": 5})
                for level in ("sub", "super")}
    server = create_server(home, workspace_id=workspace.id, task_id=task.id,
                           enable_execution=True, runtime_factory=factory, routing_bindings=bindings)
    bindings[tier].options["timeout"] = 0
    bindings.clear()
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            # Only the first concurrent request in this service sees a Task without a Run.
            results = await asyncio.gather(*(
                session.call_tool("task_run_adaptive", {"features": {"complexity": complexity}})
                for _ in range(2)
            ))
            assert sum(not result.isError for result in results) == 1
            result = next(result for result in results if not result.isError)
            assert result.structuredContent["task_id"] == task.id
            assert result.structuredContent["runtime"] == tier + "-runtime"
            assert result.structuredContent["status"] == "succeeded"
            fetched = await session.call_tool("run_get", {"run_id": result.structuredContent["id"]})
            assert fetched.structuredContent == result.structuredContent
    asyncio.run(check())
    assert calls == [tier + "-runtime"]
    assert (source / "artifact.txt").read_text() == tier + "-model"
    with Platform(home) as api:
        assert len(api.tasks.runs(task.id)) == 1
        assert api.tasks.get(task.id).status == "awaiting_acceptance"
        routed = [row for row in api.events(workspace.id, task_id=task.id) if row["kind"] == "route.dispatched"]
        assert len(routed) == 1 and routed[0]["run_id"] == api.tasks.runs(task.id)[0].id


@pytest.mark.parametrize("status,started", [("blocked", True), ("unknown", None), ("succeeded", True), ("blocked", False)])
def test_persisted_run_facts_cannot_be_removed_by_model_features(tmp_path, status, started):
    home, _, workspace, task = execution_scope(tmp_path)
    with Platform(home) as api:
        run = api.tasks.create_run(task.id, "previous-native")
        api.tasks.finish_run(run.id, status, {"native_started": started, "error": {"code": "permission_required"}})
    def forbidden_factory(*args, **kwargs):
        pytest.fail("Existing Runs must not be replayed across channels through adaptive MCP")
    server = create_server(home, workspace_id=workspace.id, task_id=task.id,
                           enable_execution=True, runtime_factory=forbidden_factory,
                           routing_bindings={"super": RuntimeBinding("different-channel")})
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            for features in ({"complexity": "high"}, {"complexity": "high", "history": []}):
                denied = await session.call_tool("task_run_adaptive", {"features": features})
                assert denied.isError
            preview = await session.call_tool("route_propose", {"features": {"complexity": "high"}})
            assert not preview.isError and preview.structuredContent["requirement"]["tier"] == "super"
    asyncio.run(check())
    with Platform(home) as api:
        assert [row.id for row in api.tasks.runs(task.id)] == [run.id]


@pytest.mark.parametrize("extra", [
    {"history": []}, {"allow_upgrade": True}, {"bindings": {"super": {"runtime": "other"}}},
    {"profiles": []}, {"enable_execution": True}, {"executable": "other"},
])
def test_model_features_cannot_override_host_controls(tmp_path, extra):
    home, _, workspace, task = execution_scope(tmp_path)
    def forbidden_factory(*args, **kwargs):
        pytest.fail("Invalid model requirements must not execute")
    server = create_server(home, workspace_id=workspace.id, task_id=task.id,
                           enable_execution=True, runtime_factory=forbidden_factory,
                           routing_bindings={"sub": RuntimeBinding("host-target")})
    async def check():
        async with create_connected_server_and_client_session(server) as session:
            result = await session.call_tool("task_run_adaptive", {"features": {"complexity": "low", **extra}})
            assert result.isError
    asyncio.run(check())
    with Platform(home) as api:
        assert api.tasks.runs(task.id) == []


def test_adaptive_real_stdio_loads_host_json_and_executes_synthetic_native(tmp_path):
    home, source, workspace, task = execution_scope(tmp_path)
    binary = tmp_path / "bin"
    binary.mkdir()
    native = binary / "claude"
    native.write_text(f'#!{sys.executable}\n' + 'import sys\nfrom pathlib import Path\nsys.stdin.read()\nPath("artifact.txt").write_text("stdio adaptive fixture")\nprint(\'{"type":"result","subtype":"success","is_error":false}\')\n')
    native.chmod(0o700)
    bindings = tmp_path / "bindings.json"
    bindings.write_text(json.dumps({"sub": {"runtime": "claude-code", "profile_id": "fixture-sub", "options": {"timeout": 5}}}))
    profiles = tmp_path / "profiles.json"
    profiles.write_text(json.dumps([{"id": "fixture-sub", "tier": "sub", "availability": "available"}]))
    bootstrap = tmp_path / "mcp-bootstrap.py"
    source_root = Path(__file__).resolve().parents[1]
    bootstrap.write_text(f"import sys\nsys.path.insert(0,{str(source_root)!r})\nfrom praxismesh.mcp_server import main\nraise SystemExit(main())\n")
    args = ["-I", str(bootstrap), "--data-home", str(home), "--workspace-id", workspace.id,
            "--task-id", task.id, "--enable-execution", "--routing-bindings", str(bindings), "--routing-profiles", str(profiles)]
    async def check():
        params = StdioServerParameters(command=sys.executable, args=args,
                                       env={"PATH": str(binary) + os.pathsep + os.environ.get("PATH", "")})
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                preview = await session.call_tool("route_propose", {"features": {"complexity": "low"}})
                assert not preview.isError and preview.structuredContent["matches"][0]["profile_id"] == "fixture-sub"
                result = await session.call_tool("task_run_adaptive", {"features": {"complexity": "low"}})
                assert not result.isError and result.structuredContent["status"] == "succeeded"
                assert result.structuredContent["task_id"] == task.id
                repeated = await session.call_tool("task_run_adaptive", {"features": {"complexity": "high"}})
                assert repeated.isError
    asyncio.run(check())
    assert (source / "artifact.txt").read_text() == "stdio adaptive fixture"
    with Platform(home) as api:
        assert len(api.tasks.runs(task.id)) == 1
        assert api.tasks.get(task.id).status == "awaiting_acceptance"


@pytest.mark.parametrize("guarded", [False, True])
def test_two_servers_delayed_factory_reproduces_old_race_and_task_lock_prevents_it(tmp_path, monkeypatch, guarded):
    home, _, workspace, task = execution_scope(tmp_path)
    if not guarded:
        # Remove only the new cross-instance guard; retain real Core/local locks to reproduce the old race.
        monkeypatch.setattr(mcp_module, "_task_execution_lock", lambda *args: nullcontext())
    entered, release = threading.Event(), threading.Event()
    calls = []
    script = tmp_path / "native.py"
    script.write_text('import sys\nsys.stdin.read()\nprint(\'{"type":"result","subtype":"success","is_error":false}\')\n')
    class Synthetic(ClaudeCodeRuntime):
        def command(self, request):
            calls.append(request.run_id)
            return [sys.executable, "-I", str(script)]
    def factory_a(name, home, **options):
        return Synthetic(home, executable=sys.executable)
    def factory_b(name, home, **options):
        entered.set()  # After freshness check, before Core create_run.
        if not release.wait(5):
            raise RuntimeError("Test barrier was not released before the deadline")
        return factory_a(name, home, **options)
    options = dict(workspace_id=workspace.id, task_id=task.id, enable_execution=True,
                   routing_bindings={"sub": RuntimeBinding("claude-code", options={"timeout": 5})})
    server_a = create_server(home, runtime_factory=factory_a, **options)
    server_b = create_server(home, runtime_factory=factory_b, **options)
    async def check():
        async with create_connected_server_and_client_session(server_a) as a:
            async with create_connected_server_and_client_session(server_b) as b:
                pending = asyncio.create_task(b.call_tool("task_run_adaptive", {"features": {}}))
                try:
                    assert await asyncio.to_thread(entered.wait, 3)
                    result_a = await a.call_tool("task_run_adaptive", {"features": {}})
                    if not guarded:
                        assert not result_a.isError  # A finished; Task is awaiting_acceptance.
                    else:
                        assert result_a.isError and not calls  # Reject immediately without waiting for B.
                finally:
                    release.set()
                result_b = await asyncio.wait_for(pending, 5)
                assert not result_b.isError
                retry = await a.call_tool("task_run_adaptive", {"features": {"complexity": "high"}})
                assert retry.isError  # After unlock, reread existing Core Runs rather than replaying with another tier.
    asyncio.run(check())
    with Platform(home) as api:
        runs = api.tasks.runs(task.id)
        assert len(runs) == len(calls) == (1 if guarded else 2)
        assert all(run.status == "succeeded" for run in runs)


def test_two_real_stdio_processes_share_nonqueued_task_execution_lock(tmp_path):
    home, _, workspace, task = execution_scope(tmp_path)
    entered, release, native_calls = (tmp_path / name for name in ("entered", "release", "native-calls"))
    native = tmp_path / "native.py"
    native.write_text('import sys\nfrom pathlib import Path\nsys.stdin.read()\nwith Path(sys.argv[1]).open("a") as stream: stream.write("started\\n")\nprint(\'{"type":"result","subtype":"success","is_error":false}\')\n')
    source_root = Path(__file__).resolve().parents[1]
    bootstrap = tmp_path / "server.py"
    bootstrap.write_text(f'''import sys,time
from pathlib import Path
sys.path.insert(0,{str(source_root)!r})
from praxismesh.mcp_server import create_server
from praxismesh.orchestration import RuntimeBinding
from praxismesh.runtime import ClaudeCodeRuntime
class Synthetic(ClaudeCodeRuntime):
    def command(self, request):
        return [sys.executable,"-I",{str(native)!r},{str(native_calls)!r}]
def factory(name,home,**options):
    if sys.argv[1]=="delayed":
        Path({str(entered)!r}).write_text("entered")
        deadline=time.monotonic()+5
        while not Path({str(release)!r}).exists():
            if time.monotonic()>deadline: raise RuntimeError("barrier timeout")
            time.sleep(0.01)
    return Synthetic(home,executable=sys.executable)
server=create_server({str(home)!r},workspace_id={workspace.id!r},task_id={task.id!r},
    enable_execution=True,runtime_factory=factory,
    routing_bindings={{"sub":RuntimeBinding("claude-code",options={{"timeout":5}})}})
server.run(transport="stdio")
''')
    async def check():
        params_a = StdioServerParameters(command=sys.executable, args=["-I", str(bootstrap), "immediate"])
        params_b = StdioServerParameters(command=sys.executable, args=["-I", str(bootstrap), "delayed"])
        async with stdio_client(params_a) as (read_a, write_a), stdio_client(params_b) as (read_b, write_b):
            async with ClientSession(read_a, write_a) as a, ClientSession(read_b, write_b) as b:
                await a.initialize()
                await b.initialize()
                pending = asyncio.create_task(b.call_tool("task_run_adaptive", {"features": {}}))
                try:
                    deadline = time.monotonic() + 4
                    while not entered.exists() and time.monotonic() < deadline:
                        await asyncio.sleep(0.02)
                    assert entered.exists()
                    result_a = await a.call_tool("task_run_adaptive", {"features": {}})
                    assert result_a.isError and not native_calls.exists()
                    listed = await a.call_tool("runs_list", {})
                    assert not listed.isError  # Execution locks do not block other services’ construction or reads.
                finally:
                    release.write_text("release")
                result_b = await asyncio.wait_for(pending, 5)
                assert not result_b.isError and result_b.structuredContent["status"] == "succeeded"
                retry = await a.call_tool("task_run_adaptive", {"features": {}})
                assert retry.isError
    asyncio.run(check())
    assert native_calls.read_text().splitlines() == ["started"]
    with Platform(home) as api:
        assert len(api.tasks.runs(task.id)) == 1


@pytest.mark.parametrize("content,flag", [
    ('{"sub":{"runtime":"claude-code","options":{"executable":"forbidden"}}}', "--routing-bindings"),
    ('{"sub":{"runtime":"claude-code","options":{"agent_command":["forbidden"]}}}', "--routing-bindings"),
    ('{"deterministic":{"callback":"forbidden"}}', "--routing-bindings"),
    ('{"sub":{"runtime":"claude-code","allow_upgrade":true}}', "--routing-bindings"),
    ('{"sub":null}', "--routing-bindings"),
    ('{}', "--routing-profiles"),
    ('[null]', "--routing-profiles"),
    ('[{}]', "--routing-profiles"),
    ('invalid JSON', "--routing-bindings"),
    (' ' * (1024 * 1024 + 1), "--routing-bindings"),
])
def test_host_json_fails_actionably_before_server_or_runtime(tmp_path, capsys, content, flag):
    config = tmp_path / "config.json"
    config.write_text(content)
    home = tmp_path / "unused-state"
    assert main(["--data-home", str(home), "--workspace-id", "not-opened", flag, str(config)]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err
    assert not home.exists()
