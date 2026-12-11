"""跨角色请求通过真实 CLI stdio 重启继续消费，不能复活已撤任执行。"""
import asyncio
import sys
from pathlib import Path

import pytest

from agentos.sdk import Platform

mcp = pytest.importorskip('mcp')
stdio_client = pytest.importorskip('mcp.client.stdio').stdio_client


def test_collaboration_survives_stdio_restart_and_fences_revoked_source(tmp_path):
    home = tmp_path / 'state'
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(home) as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('真实协议协作', workspace_id=workspace.id)
        source = service.create_role(org.id, '交付')
        target = service.create_role(org.id, '专业支持')
        task = service.create_task(source.id, workspace.id, '来源职责工作', ('核实交付',))
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, source.id)
        execution = service.claim(lease.id, lease.token, task.id)

    parameters = mcp.StdioServerParameters(command=sys.executable, args=[
        '-m', 'agentos', '--data-home', str(home), 'org', 'mcp',
        '--workspace-id', workspace.id, '--role-id', source.id,
        '--execution-id', execution.id, '--token', str(lease.token), '--enable-execution',
    ], env={'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')})
    arguments = {'target_role_id': target.id, 'content': '只共享此专业问题',
                 'request_id': 'stdio-restart-request', 'mode': 'assistance'}

    async def check():
        async with stdio_client(parameters) as (read, write), mcp.ClientSession(read, write) as client:
            await client.initialize()
            first = await client.call_tool('organization_request', arguments)
            assert not first.isError
            requested = first.structuredContent
            assert requested['status'] == 'requested'
            assert requested['source_task_id'] == task.id

        # 真实 stdio 服务器已经退出。新进程必须消费 SQLite，而非前一服务的缓存。
        async with stdio_client(parameters) as (read, write), mcp.ClientSession(read, write) as client:
            await client.initialize()
            duplicate = await client.call_tool('organization_request', arguments)
            assert not duplicate.isError
            assert duplicate.structuredContent['message_id'] == requested['message_id']
            assert duplicate.structuredContent['target_task_id'] == requested['target_task_id']
            with Platform(home) as platform:
                service = platform.organization
                specialist = service.register(org.id, workspace.id, 'manual')
                appointment = service.acquire(specialist.id, target.id)
                actual = service.claim(appointment.id, appointment.token, requested['target_task_id'])
                reply = service.reply(actual.id, appointment.token, requested['message_id'], '专业结果：已核实本地记录')
            answered = await client.call_tool('organization_request_result', {'request_id': arguments['request_id']})
            assert not answered.isError
            assert answered.structuredContent['status'] == 'answered'
            assert answered.structuredContent['replies'][0]['id'] == reply.id
            assert answered.structuredContent['replies'][0]['content'] == reply.content

            with Platform(home) as platform:
                platform.organization.revoke(lease.id)
            rejected = await client.call_tool('organization_request', {**arguments, 'request_id': 'after-revoke'})
            assert rejected.isError
            assert (await client.call_tool('organization_request_result',
                                           {'request_id': arguments['request_id']})).isError
        return requested

    requested = asyncio.run(check())
    with Platform(home) as platform:
        assert [item['id'] for item in platform.organization.queue(target.id)] == [requested['target_task_id']]
        assert platform.tasks.get(task.id).status == 'interrupted'
        assert platform.tasks.runs(task.id) == []
        assert platform.tasks.runs(requested['target_task_id']) == []
