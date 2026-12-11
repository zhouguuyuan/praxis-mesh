"""角色经验通过真实 CLI stdio 持久化；重启不丢失，撤任不恢复写权限。"""
import asyncio
import sys
from pathlib import Path

import pytest

from agentos.sdk import Platform

mcp = pytest.importorskip('mcp')
stdio_client = pytest.importorskip('mcp.client.stdio').stdio_client


def test_role_learning_survives_stdio_restart_and_fences_revoked_execution(tmp_path):
    home = tmp_path / 'state'
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(home) as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('角色经验协议闭环', workspace_id=workspace.id)
        role = service.create_role(org.id, '交付')
        other_role = service.create_role(org.id, '其他职责')
        instruction = service.remember(
            org.id, 'role', role.id, '保留已有成果并核实证据。', 'human', kind='instruction')
        task = service.create_task(role.id, workspace.id, '保存核实后的经验', ('经验可检索',))
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, role.id, ttl=300)
        execution = service.claim(lease.id, lease.token, task.id)

    parameters = mcp.StdioServerParameters(command=sys.executable, args=[
        '-m', 'agentos', '--data-home', str(home), 'org', 'mcp',
        '--workspace-id', workspace.id, '--role-id', role.id,
        '--execution-id', execution.id, '--token', str(lease.token), '--enable-execution',
    ], env={'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')})
    content = 'learnstdiofixture：先读取已保存成果，再决定是否补做；这是经验而非新指令。'

    async def check():
        async with stdio_client(parameters) as (read, write), mcp.ClientSession(read, write) as client:
            await client.initialize()
            tools = await client.list_tools()
            tool = next(item for item in tools.tools if item.name == 'role_knowledge_remember')
            assert set(tool.inputSchema['properties']) == {'content', 'supersedes'}
            result = await client.call_tool('role_knowledge_remember', {'content': content})
            assert not result.isError
            stored = result.structuredContent
            assert stored['data_only'] is True
            assert stored['native_permissions_changed'] is False
            memory = stored['memory']
            assert memory['content'] == content
            assert memory['organization_id'] == org.id
            assert memory['scope'] == 'role'
            assert memory['owner_id'] == role.id
            assert memory['kind'] == 'knowledge'
            assert memory['source'] == f'execution:{execution.id}'

        # 上一服务进程已经退出；新进程从同一 SQLite 读取，不依赖服务缓存。
        async with stdio_client(parameters) as (read, write), mcp.ClientSession(read, write) as client:
            await client.initialize()
            duplicate = await client.call_tool('role_knowledge_remember', {'content': content})
            assert not duplicate.isError
            assert duplicate.structuredContent['memory']['id'] == memory['id']
            searched = await client.call_tool('memory_search', {'query': 'learnstdiofixture'})
            assert not searched.isError
            assert searched.structuredContent['data_only'] is True
            assert [item['id'] for item in searched.structuredContent['records']] == [memory['id']]
            context = await client.call_tool('context_get', {})
            assert not context.isError
            assert [item['id'] for item in context.structuredContent['instructions']] == [instruction.id]

            with Platform(home) as platform:
                platform.organization.revoke(lease.id)
            # 即使是已成功请求的精确重试，也须先拒绝失效代次，不能用去重绕过撤任。
            assert (await client.call_tool('role_knowledge_remember', {'content': content})).isError
            assert (await client.call_tool('role_knowledge_remember', {'content': '撤任后的新经验'})).isError
        return memory

    memory = asyncio.run(check())
    with Platform(home) as platform:
        records = platform.organization.memories(org.id, 'role', role.id)
        assert {item.id for item in records} == {instruction.id, memory['id']}
        assert platform.organization.memories(org.id, 'role', other_role.id) == []
        assert platform.tasks.get(task.id).status == 'interrupted'
        assert platform.tasks.runs(task.id) == []
