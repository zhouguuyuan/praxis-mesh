"""官方 MCP 内存会话验证固定职责知识写入，不开放通用记忆管理权限。"""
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
        org = service.create('原生知识闭环', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Research')
        foreign = service.create_role(org.id, 'Private')
        task = service.create_task(role.id, workspace.id, '检查结果', ['已验证'])
        actor = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(actor.id, role.id)
        execution = service.claim(lease.id, lease.token, task.id)
        instruction = service.remember(org.id, 'role', role.id, '必须保留未知', 'human', kind='instruction')
        human_fact = service.remember(org.id, 'role', role.id, '不可改写的人工知识', 'human')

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
            # FastMCP 忽略额外字段；所有真实身份和记忆类型仍由绑定 Execution 决定。
            result = await client.call_tool('role_knowledge_remember', {
                'content': '实验知识需要保留样本来源。', 'role_id': foreign.id, 'kind': 'instruction',
                'source': 'human', 'token': 999, 'execution_id': 'foreign',
            })
            assert not result.isError
            learned = result.structuredContent
            assert learned['data_only'] is True and learned['native_permissions_changed'] is False
            memory = learned['memory']
            assert memory['owner_id'] == role.id and memory['kind'] == 'knowledge'
            assert memory['source'] == 'execution:' + execution.id
            for protected in (instruction, human_fact):
                denied = await client.call_tool('role_knowledge_remember', {'content': '不能覆盖', 'supersedes': protected.id})
                assert denied.isError
            updated = await client.call_tool('role_knowledge_remember', {
                'content': '实验知识：样本来源已核对。', 'supersedes': memory['id'],
            })
            assert not updated.isError
            updated_id = updated.structuredContent['memory']['id']
            queried = await client.call_tool('memory_search', {'query': '实验知识'})
            assert not queried.isError and queried.structuredContent['data_only'] is True
            assert [record['id'] for record in queried.structuredContent['records']] == [updated_id]
            context = await client.call_tool('context_get', {})
            assert [item['id'] for item in context.structuredContent['instructions']] == [instruction.id]
            with Platform(home) as platform:
                assert platform.organization.memories(org.id, 'role', foreign.id) == []
                platform.organization.revoke(lease.id)
            denied = await client.call_tool('role_knowledge_remember', {'content': '撤任后不能再保存'})
            assert denied.isError
    asyncio.run(check())
