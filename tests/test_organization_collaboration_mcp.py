"""Official MCP sessions verify requests grant no recruitment/cross-role claiming authority."""
import asyncio
import json

import pytest

pytest.importorskip('mcp')
from mcp.shared.memory import create_connected_server_and_client_session

from praxismesh.organization_mcp import create_server
from praxismesh.sdk import Platform


def test_bound_mcp_request_real_reply_and_revocation(tmp_path):
    home = tmp_path / 'state'
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(home) as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('MCP collaboration', workspace_id=workspace.id)
        source = service.create_role(org.id, 'Developer')
        target = service.create_role(org.id, 'Specialist')
        task = service.create_task(source.id, workspace.id, 'source private goal', ['Delivery'], context='source private secret')
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, source.id)
        execution = service.claim(lease.id, lease.token, task.id)

    def server(enabled):
        return create_server(home, workspace_id=workspace.id, role_id=source.id,
                             execution_id=execution.id, token=lease.token, enable_execution=enabled)

    async def check():
        async with create_connected_server_and_client_session(server(False)) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert not {'organization_request', 'organization_request_result'} & names
        async with create_connected_server_and_client_session(server(True)) as client:
            tools = (await client.list_tools()).tools
            schemas = {tool.name: tool.inputSchema.get('properties', {}) for tool in tools}
            assert set(schemas['organization_request']) == {'target_role_id', 'content', 'request_id', 'mode'}
            assert set(schemas['organization_request_result']) == {'request_id'}
            assert not any('register' in tool.name or 'acquire' in tool.name or 'claim' in tool.name for tool in tools)
            arguments = {'target_role_id': target.id, 'content': 'Only this question is shareable', 'request_id': 'mcp-1'}
            first = await client.call_tool('organization_request', arguments)
            assert not first.isError
            result = first.structuredContent
            assert result['status'] == 'requested' and result['native_permissions_changed'] is False
            repeated = await client.call_tool('organization_request', arguments)
            assert not repeated.isError and repeated.structuredContent['message_id'] == result['message_id']
            # Official FastMCP ignores unknown fields; they cannot replace host-bound identity/generation.
            forged = await client.call_tool('organization_request', {**arguments, 'token': 999, 'execution_id': 'foreign'})
            assert not forged.isError
            assert forged.structuredContent['source_task_id'] == task.id
            assert forged.structuredContent['message_id'] == result['message_id']
            with Platform(home) as platform:
                service = platform.organization
                target_task = service.tasks.get(result['target_task_id'])
                assert 'source private' not in json.dumps(target_task.__dict__)
                specialist = service.register(org.id, workspace.id, 'manual')
                specialist_lease = service.acquire(specialist.id, target.id)
                specialist_execution = service.claim(specialist_lease.id, specialist_lease.token, target_task.id)
                reply = service.reply(specialist_execution.id, specialist_lease.token, result['message_id'], 'Actual specialist reply: source experiment-1')
            answered = await client.call_tool('organization_request_result', {'request_id': 'mcp-1'})
            assert not answered.isError and answered.structuredContent['status'] == 'answered'
            assert answered.structuredContent['replies'][0]['id'] == reply.id
            assert answered.structuredContent['replies'][0]['content'] == reply.content
            with Platform(home) as platform:
                platform.organization.revoke(lease.id)
            assert (await client.call_tool('organization_request_result', {'request_id': 'mcp-1'})).isError
            assert (await client.call_tool('organization_request', {**arguments, 'request_id': 'after-revoke'})).isError
    asyncio.run(check())
