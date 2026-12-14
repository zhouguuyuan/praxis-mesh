"""Official in-memory MCP verifies fixed-Role knowledge writes, not general memory-management authority."""
import asyncio

from mcp.shared.memory import create_connected_server_and_client_session

from praxismesh.organization_mcp import create_server
from praxismesh.sdk import Platform


def test_execution_tool_cannot_select_role_kind_source_or_override_human_memory(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    home = tmp_path / 'state'
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create('Native knowledge loop', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Research')
        foreign = service.create_role(org.id, 'Private')
        task = service.create_task(role.id, workspace.id, 'Check results', ['Verified'])
        actor = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(actor.id, role.id)
        execution = service.claim(lease.id, lease.token, task.id)
        instruction = service.remember(org.id, 'role', role.id, 'Must retain unknown', 'human', kind='instruction')
        human_fact = service.remember(org.id, 'role', role.id, 'Immutable human knowledge', 'human')

    def server(enabled):
        return create_server(home, workspace_id=workspace.id, role_id=role.id,
                             execution_id=execution.id, token=lease.token, enable_execution=enabled)

    async def check():
        async with create_connected_server_and_client_session(server(False)) as client:
            assert 'role_knowledge_remember' not in {tool.name for tool in (await client.list_tools()).tools}
        async with create_connected_server_and_client_session(server(True)) as client:
            tools = (await client.list_tools()).tools
            schema = next(tool.inputSchema for tool in tools if tool.name == 'role_knowledge_remember')
            assert set(schema['properties']) == {'content', 'supersedes'}
            # FastMCP ignores extra fields; bound Execution still determines every actual identity/memory kind.
            result = await client.call_tool('role_knowledge_remember', {
                'content': 'Experiment knowledge must retain sample provenance.', 'role_id': foreign.id, 'kind': 'instruction',
                'source': 'human', 'token': 999, 'execution_id': 'foreign',
            })
            assert not result.isError
            learned = result.structuredContent
            assert learned['data_only'] is True and learned['native_permissions_changed'] is False
            memory = learned['memory']
            assert memory['owner_id'] == role.id and memory['kind'] == 'knowledge'
            assert memory['source'] == 'execution:' + execution.id
            for protected in (instruction, human_fact):
                denied = await client.call_tool('role_knowledge_remember', {'content': 'cannot be overwritten', 'supersedes': protected.id})
                assert denied.isError
            updated = await client.call_tool('role_knowledge_remember', {
                'content': 'Experiment knowledge: sample provenance verified.', 'supersedes': memory['id'],
            })
            assert not updated.isError
            updated_id = updated.structuredContent['memory']['id']
            queried = await client.call_tool('memory_search', {'query': 'Experiment knowledge'})
            assert not queried.isError and queried.structuredContent['data_only'] is True
            assert [record['id'] for record in queried.structuredContent['records']] == [updated_id]
            context = await client.call_tool('context_get', {})
            assert [item['id'] for item in context.structuredContent['instructions']] == [instruction.id]
            with Platform(home) as platform:
                assert platform.organization.memories(org.id, 'role', foreign.id) == []
                platform.organization.revoke(lease.id)
            denied = await client.call_tool('role_knowledge_remember', {'content': 'No writes after revocation'})
            assert denied.isError
    asyncio.run(check())
