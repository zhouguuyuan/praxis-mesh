"""Official MCP consumption of organization Core; local fixtures are not production-model or permission acceptance."""
import asyncio
import json
from pathlib import Path
import sys
import time

import pytest

pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from praxismesh.organization_mcp import create_server
from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.fixture
def scoped(tmp_path):
    home = tmp_path / "data"
    source, other_source = tmp_path / "source", tmp_path / "other"
    source.mkdir()
    other_source.mkdir()
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(source)
        other = platform.workspaces.attach(other_source)
        service = platform.organization
        organization = service.create("fixture", workspace_id=workspace.id)
        service.link_workspace(organization.id, other.id)
        role = service.create_role(organization.id, "Research")
        other_role = service.create_role(organization.id, "Other")
        task = service.create_task(role.id, workspace.id, "selected public goal", ("artifact exists",), context="selected task context")
        sibling = service.create_task(role.id, workspace.id, "sibling public goal", ("pass",), context="sibling context secret")
        foreign = service.create_task(role.id, other.id, "other workspace secret", ("pass",), context="foreign private context")
        service.remember(organization.id, "workspace", workspace.id, "needle workspace public", "fixture")
        service.remember(organization.id, "role", role.id, "needle role public", "fixture")
        service.remember(organization.id, "workspace", other.id, "needle foreign private", "fixture")
        service.remember(organization.id, "task", sibling.id, "needle sibling private", "fixture")
        service.send(organization.id, role.id, "role public notification")
        service.send(organization.id, role.id, "selected slice message", task_id=task.id, slice_id=task.slice_id)
        service.send(organization.id, role.id, "sibling slice secret", task_id=sibling.id, slice_id=sibling.slice_id)
        service.send(organization.id, role.id, "foreign task message secret", task_id=foreign.id)
        agent = service.register(organization.id, workspace.id, "claude-code")
        appointment = service.acquire(agent.id, role.id)
        execution = service.claim(appointment.id, appointment.token, task_id=task.id)
    return {"home": home, "source": source, "workspace": workspace, "other": other,
            "org": organization, "role": role, "other_role": other_role, "task": task,
            "agent": agent, "appointment": appointment, "execution": execution}


def server_for(scoped, **options):
    return create_server(scoped["home"], workspace_id=scoped["workspace"].id,
                         role_id=scoped["role"].id, **options)


def test_readonly_role_server_has_no_membership_or_mutation_tools(scoped):
    server = server_for(scoped)

    async def check():
        async with create_connected_server_and_client_session(server) as session:
            tools = (await session.list_tools()).tools
            names = {tool.name for tool in tools}
            assert {"capabilities_get", "organization_get", "role_queue", "role_inbox", "memory_search", "project_map_get"} <= names
            assert not {"execution_checkpoint", "execution_run", "effect_prepare", "execution_finish", "context_get"} & names
            assert not any("acquire" in name or "register" in name or "claim" in name for name in names)
            capabilities = await session.call_tool("capabilities_get", {})
            assert not capabilities.isError
            assert not capabilities.structuredContent["execution_enabled"]
            assert capabilities.structuredContent["native_permissions_changed"] is False
            schemas = {tool.name: tool.inputSchema.get("properties", {}) for tool in tools}
            assert not {"role_id", "workspace_id", "agent_id", "execution_id", "token"} & set().union(*[set(value) for value in schemas.values()])
    asyncio.run(check())


def test_role_reads_filter_other_workspace_and_private_task_slices(scoped):
    server = server_for(scoped)

    async def check():
        async with create_connected_server_and_client_session(server) as session:
            snapshots = []
            for name, arguments in (("organization_get", {}), ("role_queue", {}), ("role_inbox", {}),
                                    ("memory_search", {"query": "needle"}), ("project_map_get", {})):
                result = await session.call_tool(name, arguments)
                assert not result.isError
                snapshots.append(result.structuredContent)
            encoded = json.dumps(snapshots)
            assert "sibling context secret" not in encoded
            assert "sibling slice secret" not in encoded
            assert "other workspace secret" not in encoded
            assert "foreign task message secret" not in encoded
            assert "needle foreign private" not in encoded and "needle sibling private" not in encoded
            assert "selected slice message" not in encoded
            assert "role public notification" in encoded
            queue = snapshots[1]["tasks"]
            assert len(queue) == 2 and all("context" not in item and "constraints" not in item for item in queue)
            assert snapshots[4] == {"map": None, "status": "missing"}
    asyncio.run(check())


def test_host_organization_index_reaches_existing_memory_tool_without_scope_expansion(scoped):
    from types import SimpleNamespace
    from praxismesh.vectors import QdrantMemoryIndex

    # Deterministic client/embedder checks wiring/visibility, not actual model or Qdrant acceptance.
    stored = {}

    def upsert(collection, *, points: list, wait):
        assert collection == "mcp-fixture" and wait is True
        stored.update({point.id: point for point in points})

    def query_points(collection, *, query, limit, with_payload, query_filter):
        assert collection == "mcp-fixture" and query == [1.0, 0.0] and with_payload
        # Ignore filters deliberately; organization service must validate current SQLite ownership against private-memory leakage.
        return SimpleNamespace(points=list(stored.values())[:limit])

    class Index:
        _point_id = QdrantMemoryIndex._point_id

    index = Index()
    index.collection, index.dimension, index.model_id = "mcp-fixture", 2, "deterministic-mcp-only"
    index.embedder = SimpleNamespace(encode=lambda texts: [[1.0, 0.0] for _ in texts])
    index.client = SimpleNamespace(upsert=upsert, query_points=query_points)
    index.models = SimpleNamespace(PointStruct=SimpleNamespace, Filter=SimpleNamespace,
                                   FieldCondition=SimpleNamespace, MatchValue=SimpleNamespace)
    with Platform(scoped["home"], organization_index=index) as platform:
        service = platform.organization
        public = service.remember(scoped["org"].id, "role", scoped["role"].id,
                                  "Execution slippage comes from order-book depth", "fixture:order-book")
        foreign = service.remember(scoped["org"].id, "role", scoped["other_role"].id,
                                   "Private knowledge belonging to another Role", "fixture:other-role")
        private = service.remember(scoped["org"].id, "task", scoped["task"].id,
                                   "Task-private knowledge unavailable without Execution binding", "fixture:private-task")
        for memory in (public, foreign, private):
            service.memory_retrieval.index(scoped["org"].id, memory.scope, memory.owner_id, [memory.id])
    default = server_for(scoped)
    configured = server_for(scoped, organization_index=index)

    async def check():
        async with create_connected_server_and_client_session(default) as session:
            old_tools = {tool.name for tool in (await session.list_tools()).tools}
            lexical = await session.call_tool("memory_search", {"query": "execution friction"})
            assert not lexical.isError and lexical.structuredContent["records"] == []
        async with create_connected_server_and_client_session(configured) as session:
            tools = (await session.list_tools()).tools
            assert {tool.name for tool in tools} == old_tools
            schema = next(tool.inputSchema for tool in tools if tool.name == "memory_search")
            assert set(schema.get("properties", {})) == {"query", "limit"}
            result = await session.call_tool("memory_search", {"query": "execution friction"})
            assert not result.isError
            records = result.structuredContent["records"]
            assert [item["id"] for item in records] == [public.id]
            assert records[0]["content"] == public.content and records[0]["source"] == public.source
            assert result.structuredContent["data_only"] is True
            assert foreign.id not in json.dumps(records) and private.id not in json.dumps(records)
    asyncio.run(check())


def test_readonly_queue_does_not_refresh_persisted_task_state(scoped):
    with Platform(scoped["home"]) as platform:
        child = platform.organization.create_task(scoped["role"].id, scoped["workspace"].id,
                    "dependency child", ("child done",), dependencies=(scoped["task"].id,))
        assert child.status == "pending"
        artifact = scoped["source"] / "prerequisite.txt"
        artifact.write_text("verified prerequisite fixture")
        assert artifact.read_text() == "verified prerequisite fixture"
        platform.organization.finish(scoped["execution"].id, scoped["appointment"].token, "done",
                                     {"artifact exists": "prerequisite.txt: read the actual fixture artifact"})
        assert platform.tasks.get(child.id).status == "pending"
    server = server_for(scoped)

    async def check():
        async with create_connected_server_and_client_session(server) as session:
            result = await session.call_tool("role_queue", {})
            assert not result.isError
            assert child.id in {item["id"] for item in result.structuredContent["tasks"]}
    asyncio.run(check())
    with Platform(scoped["home"]) as platform:
        assert platform.tasks.get(child.id).status == "pending"


def test_execution_requires_host_binding_and_cannot_choose_other_role(scoped):
    with pytest.raises(ValueError, match="host-bound"):
        server_for(scoped, enable_execution=True)
    with pytest.raises(ValueError, match="both"):
        server_for(scoped, execution_id=scoped["execution"].id)
    with pytest.raises(ValueError, match="explicit bool"):
        server_for(scoped, enable_execution="true")
    with pytest.raises(PermissionError, match="does not belong"):
        create_server(scoped["home"], workspace_id=scoped["workspace"].id,
                      role_id=scoped["other_role"].id, execution_id=scoped["execution"].id,
                      token=scoped["appointment"].token, enable_execution=True)
    with pytest.raises(PermissionError, match="does not belong"):
        create_server(scoped["home"], workspace_id=scoped["other"].id,
                      role_id=scoped["role"].id, execution_id=scoped["execution"].id,
                      token=scoped["appointment"].token, enable_execution=True)
    with pytest.raises(ValueError, match="override"):
        server_for(scoped, runtime_options={"runtime": "other-runtime"})


def test_bound_execution_mutates_only_its_task_and_rejects_revoked_token(scoped):
    server = server_for(scoped, execution_id=scoped["execution"].id,
                        token=scoped["appointment"].token, enable_execution=True)

    async def check():
        async with create_connected_server_and_client_session(server) as session:
            context = await session.call_tool("context_get", {})
            assert not context.isError
            encoded = json.dumps(context.structuredContent)
            assert "selected task context" in encoded and "selected slice message" in encoded
            assert "sibling slice secret" not in encoded and "foreign task message secret" not in encoded
            checkpoint = await session.call_tool("execution_checkpoint", {"data": {"artifacts": ["partial.txt"]}})
            assert checkpoint.structuredContent["task_id"] == scoped["task"].id
            assert checkpoint.structuredContent["checkpoint"]["artifacts"] == ["partial.txt"]
            with Platform(scoped["home"]) as platform:
                platform.organization.revoke(scoped["appointment"].id)
            stale = await session.call_tool("execution_checkpoint", {"data": {"overwrite": True}})
            assert stale.isError
            assert (await session.call_tool("context_get", {})).isError
    asyncio.run(check())
    with Platform(scoped["home"]) as platform:
        assert platform.organization.get_execution(scoped["execution"].id).checkpoint == {"artifacts": ["partial.txt"]}
        assert len(platform.organization.agents(scoped["org"].id)) == 1


def test_message_reply_uses_bound_agent_and_fences_private_scope(scoped):
    body = "\n    Read and handled this slice’s request\n        Preserve code indentation\n \n"
    with Platform(scoped["home"]) as platform:
        service = platform.organization
        request = service.send(scoped["org"].id, scoped["role"].id, "Actual service request in this slice",
                               kind="request", mode="service", task_id=scoped["task"].id,
                               slice_id=scoped["task"].slice_id)
        public = service.send(scoped["org"].id, scoped["role"].id, "Public message that must not receive slice-private replies")
        others = [platform.tasks.get(item["id"]) for item in service.queue(scoped["role"].id, refresh=False)
                  if item["id"] != scoped["task"].id]
        forbidden = [service.send(scoped["org"].id, scoped["role"].id, "Private request in another environment or slice",
                                 kind="request", task_id=task.id, slice_id=task.slice_id) for task in others]
        other_task = service.create_task(scoped["other_role"].id, scoped["workspace"].id,
                                         "other role task", ("pass",))
        forbidden.append(service.send(scoped["org"].id, scoped["other_role"].id, "Private request belonging to another Role",
                                      kind="request", task_id=other_task.id, slice_id=other_task.slice_id))
    binding = {"execution_id": scoped["execution"].id, "token": scoped["appointment"].token}
    readonly = server_for(scoped, **binding)
    server = server_for(scoped, **binding, enable_execution=True)

    async def check():
        async with create_connected_server_and_client_session(readonly) as session:
            assert "message_reply" not in {tool.name for tool in (await session.list_tools()).tools}
        async with create_connected_server_and_client_session(server) as session:
            tools = (await session.list_tools()).tools
            schema = next(tool.inputSchema for tool in tools if tool.name == "message_reply")
            assert set(schema.get("properties", {})) == {"message_id", "content"}
            result = await session.call_tool("message_reply", {"message_id": request.id, "content": body})
            assert not result.isError
            reply = result.structuredContent
            assert reply["content"] == body
            assert reply["sender"] == scoped["agent"].id
            assert reply["role_id"] == scoped["role"].id and reply["task_id"] == scoped["task"].id
            assert reply["slice_id"] == scoped["task"].slice_id
            assert reply["reply_to"] == request.id and reply["kind"] == "reply" and reply["mode"] == "service"
            for message in [public, *forbidden]:
                refused = await session.call_tool("message_reply", {"message_id": message.id, "content": "Slice-private content that must not leak"})
                assert refused.isError
                assert "Private request in another environment or slice" not in str(refused.content)
            with Platform(scoped["home"]) as platform:
                platform.organization.revoke(scoped["appointment"].id)
            assert (await session.call_tool("message_reply", {"message_id": request.id, "content": "Old generations cannot reply"})).isError
    asyncio.run(check())
    with Platform(scoped["home"]) as platform:
        inbox = platform.organization.inbox(scoped["role"].id, slice_id=scoped["task"].slice_id)
        assert next(message for message in inbox if message.id == request.id).status == "handled"
        replies = [message for message in inbox if message.reply_to == request.id]
        assert len(replies) == 1 and replies[0].content == body
        assert len(platform.organization.agents(scoped["org"].id)) == 1


def test_effect_unknown_is_not_replayed_and_done_requires_actual_evidence(scoped):
    server = server_for(scoped, execution_id=scoped["execution"].id,
                        token=scoped["appointment"].token, enable_execution=True)

    async def check():
        async with create_connected_server_and_client_session(server) as session:
            intent = {"operation_key": "local-effect-1", "description": "Local synthetic side effect"}
            prepared = await session.call_tool("effect_prepare", intent)
            assert prepared.structuredContent["status"] == "unknown"
            assert (await session.call_tool("effect_prepare", intent)).isError
            assert (await session.call_tool("execution_finish", {"status": "done"})).isError
            artifact = scoped["source"] / "effect.txt"
            artifact.write_text("actual local result")
            resolved = await session.call_tool("effect_resolve", {"operation_key": "local-effect-1", "status": "applied",
                                                                        "evidence": {"read_back": artifact.read_text()}})
            assert resolved.structuredContent["status"] == "applied"
            finished = await session.call_tool("execution_finish", {"status": "done", "evidence": {"artifact exists": "effect.txt: read the actual result"}})
            assert not finished.isError and finished.structuredContent["status"] == "done"
    asyncio.run(check())


def test_explicit_mcp_run_uses_registered_runtime_without_automatic_replay(scoped, tmp_path):
    script = tmp_path / "fixture-cli"
    script.write_text('#!' + sys.executable + '\nimport sys,json,pathlib\nsys.stdin.read()\n'
                      'pathlib.Path("delivered.txt").write_text("MCP actual local artifact")\n'
                      'print(json.dumps({"type":"result","subtype":"success","is_error":False,"result":"done"}))\n')
    script.chmod(0o700)
    factory = lambda name, home, **options: ClaudeCodeRuntime(home, executable=str(script))
    server = server_for(scoped, execution_id=scoped["execution"].id, token=scoped["appointment"].token,
                        enable_execution=True, runtime_factory=factory)

    async def check():
        async with create_connected_server_and_client_session(server) as session:
            tools = (await session.list_tools()).tools
            schema = next(tool.inputSchema for tool in tools if tool.name == "execution_run")
            assert set(schema.get("properties", {})) == {"timeout"}
            result = await session.call_tool("execution_run", {"timeout": 5})
            assert not result.isError and result.structuredContent["status"] == "succeeded"
            assert (await session.call_tool("execution_run", {"timeout": 5})).isError
    asyncio.run(check())
    assert (scoped["source"] / "delivered.txt").read_text() == "MCP actual local artifact"
    with Platform(scoped["home"]) as platform:
        assert len(platform.tasks.runs(scoped["task"].id)) == 1
        assert platform.tasks.get(scoped["task"].id).status == "running"


def test_mcp_keeps_scoped_read_and_cancel_available_during_native_wait(scoped, tmp_path):
    script = tmp_path / "waiting-cli"
    script.write_text('#!' + sys.executable + '\nimport sys,time\nsys.stdin.read()\n'
                      'print(\'{"type":"system","session_id":"waiting-fixture"}\',flush=True)\ntime.sleep(30)\n')
    script.chmod(0o700)
    factory = lambda name, home, **options: ClaudeCodeRuntime(home, executable=str(script))
    server = server_for(scoped, execution_id=scoped["execution"].id, token=scoped["appointment"].token,
                        enable_execution=True, runtime_factory=factory)

    async def check():
        async with create_connected_server_and_client_session(server) as session:
            running = asyncio.create_task(session.call_tool("execution_run", {"timeout": 10}))
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    state = await session.call_tool("execution_get", {})
                    run_id = state.structuredContent["run_id"]
                    if run_id:
                        with Platform(scoped["home"]) as platform:
                            if platform.tasks.get_run(run_id).status == "running":
                                break
                    await asyncio.sleep(0.02)
                else:
                    pytest.fail("Local fixture did not enter actual running state")
                assert (await session.call_tool("execution_run", {"timeout": 10})).isError
                cancelled = await session.call_tool("execution_cancel", {})
                assert not cancelled.isError and cancelled.structuredContent["cancelled"] is True
                result = await asyncio.wait_for(running, timeout=5)
                assert not result.isError and result.structuredContent["status"] == "cancelled"
            finally:
                if not running.done():
                    await session.call_tool("execution_cancel", {})
                    await asyncio.wait_for(running, timeout=10)
    asyncio.run(check())


def test_cli_stdio_server_preserves_protocol_and_readonly_scope(scoped):
    parameters = StdioServerParameters(command=sys.executable, args=["-m", "praxismesh", "--data-home", str(scoped["home"]),
                "org", "mcp", "--workspace-id", scoped["workspace"].id, "--role-id", scoped["role"].id],
                env={"PYTHONPATH": str(Path(__file__).resolve().parents[1])})

    async def check():
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool("capabilities_get", {})
                assert not result.isError
                assert result.structuredContent["role_id"] == scoped["role"].id
                assert not result.structuredContent["execution_enabled"]
                assert "execution_run" not in {tool.name for tool in (await session.list_tools()).tools}
    asyncio.run(check())
