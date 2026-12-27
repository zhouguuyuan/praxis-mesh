"""真实组织、定时调度和客户端收件；只使用临时数据库及本地合成 Agent。"""
import asyncio
import json
import sys
import time

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def group(tmp_path):
    with Platform(tmp_path / 'state') as p:
        root = tmp_path / 'workspace'
        root.mkdir()
        workspace = p.workspaces.attach(root)
        s = p.organization
        org = s.create('test', workspace_id=workspace.id)

        def claim(name, headed=True):
            role = s.create_role(org.id, name)
            agent = s.register(org.id, workspace.id, name, capabilities=['headed-super'] if headed else [])
            lease = s.acquire(agent.id, role.id)
            task = s.create_task(role.id, workspace.id, 'secret-' + name, ['checked'])
            return s.claim(lease.id, lease.token, task.id)

        yield p, claim('planner'), claim('member'), claim


def tick(p, offset=0):
    clock = time.time() + offset
    triggers = p.automation(clock=lambda: clock).tick(callback='task_patrol')
    assert len(triggers) == 1 and triggers[0]['state'] == 'dispatched', triggers
    return triggers[0]


def read(p, execution):
    return p.patrol.wait(execution.id, execution.token, timeout=0)['message']


def test_schedule_fenced_delivery_acceptance_and_stop(group):
    p, boss, member, claim = group
    s = p.organization
    patrol = p.patrol
    side = claim('side')
    no_ui = claim('no-ui', False)
    patrol.schedule(boss.task_id, [member.task_id], enabled=True, interval_seconds=2)
    with pytest.raises(ValueError):
        patrol.schedule(side.task_id, [member.task_id])
    with pytest.raises(PermissionError):
        read(p, side)
    patrol.add(boss.task_id, [no_ui.task_id])
    with pytest.raises(PermissionError):
        read(p, no_ui)
    leaf = dict(goal='private leaf', acceptance=['private check'])
    s.create_subtask(member.id, member.token, key='one', **leaf)
    s.fail_subtask(member.id, member.token, 'one', {'reason': 'secret-receipt'})
    first = tick(p)
    mail = read(p, boss)
    with Platform(p.store.home) as client:
        notice = read(client, member)
        assert notice['kind'] == 'leaf_attention' and notice['leaf_counts'] == {'failed': 1}
        assert 'secret' not in json.dumps([mail, notice]) and side.task_id not in json.dumps(mail)
        with pytest.raises(ValueError):
            client.patrol.ack(member.id, member.token, mail['id'])
        client.patrol.ack(member.id, member.token, notice['id'])
    assert tick(p, 2)['run_id'] == first['run_id']
    assert not read(p, member) and read(p, boss) == mail
    s.create_subtask(member.id, member.token, key='two', replaces='one', **leaf)
    s.finish(no_ui.id, no_ui.token, 'done', {'checked': 'fixture checked'})
    tick(p, 4)
    assert read(p, member) is None
    assert read(p, boss)['progress'] == {'completed': 1, 'total': 2, 'completion_rate': 0.5}
    with pytest.raises(ValueError):
        patrol.ack(boss.id, boss.token, mail['id'])
    s.release(member.appointment_id, member.token)
    with pytest.raises(PermissionError):
        read(p, member)
    s.finish(boss.id, boss.token, 'done', {'checked': 'fixture checked'})
    tick(p, 6)
    closed = patrol.status(boss.task_id)
    assert not closed['job']['enabled'] and not closed['unread']


def test_default_patrol_only_runs_again_after_ten_minutes(group):
    p, boss, member, _ = group
    job = p.patrol.schedule(boss.task_id, [member.task_id], enabled=True)['job']
    start = job['next_due_at']
    for seconds, expected in ((0, 1), (60, 0), (599, 0), (600, 1)):
        triggers = p.automation(clock=lambda: start + seconds).tick(callback='task_patrol')
        assert len(triggers) == expected
        assert all(t['state'] == 'dispatched' for t in triggers)


def test_not_for_bound_runtime_or_other_organization(group):
    p, boss, member, _ = group
    workspace = p.tasks.get(boss.task_id).workspace_id
    other = p.organization.create('other', workspace_id=workspace)
    role = p.organization.create_role(other.id, 'other')
    side = p.organization.create_task(role.id, workspace, 'side', ['ok'])
    with pytest.raises(ValueError):
        p.patrol.schedule(boss.task_id, [side.id])
    p.patrol.schedule(boss.task_id, [member.task_id], enabled=True)
    p.tasks.create_run(boss.task_id, 'planner', execution_id=boss.id, token=boss.token)
    tick(p)
    with pytest.raises(PermissionError):
        read(p, boss)


def test_http_and_mcp_share_pending_notice(group):
    from fastapi.testclient import TestClient
    from praxismesh.server import create_app
    from praxismesh.organization_mcp import create_server
    pytest.importorskip('mcp')
    p, boss, member, _ = group
    with TestClient(create_app(p.store.home, token='test-token'), base_url='http://127.0.0.1:8765',
                    headers={'Authorization': 'Bearer test-token'}) as client:
        path = '/api/patrol/' + boss.task_id
        payload = {'members': [member.task_id], 'enabled': True}
        response = client.post(path + '/schedule', json=payload)
        assert response.status_code == 201
        assert response.json()['job']['interval_seconds'] == 600
        tick(p)
        assert client.get(path).json()['unread'] == 1
        box = '/api/executions/' + boss.id + '/patrol/'
        assert client.post(box + 'wait', json={'token': boss.token + 1, 'timeout': 0}).status_code == 403
        msg = client.post(box + 'wait', json={'token': boss.token, 'timeout': 0}).json()['message']
        assert msg['kind'] == 'planner.progress'
        task = p.tasks.get(boss.task_id)
        server = create_server(p.store.home, workspace_id=task.workspace_id, role_id=task.owner_role_id,
                               execution_id=boss.id, token=boss.token, enable_execution=True)

        async def consume():
            tools = {tool.name: tool for tool in await server.list_tools()}
            assert not tools['patrol_inbox'].inputSchema['properties'] and 'patrol_send' not in tools
            _, result = await server.call_tool('patrol_inbox', {})
            assert result['message'] == msg
            await server.call_tool('patrol_ack', {'message_id': msg['id']})

        asyncio.run(consume())
        assert client.get(path).json()['unread'] == 0


def test_busy_host_rechecks_before_waking_and_keeps_rejected_unread(group):
    p, boss, member, _ = group
    p.patrol.schedule(boss.task_id, [member.task_id], enabled=True, interval_seconds=1)
    tick(p)
    initial = read(p, boss)
    received = []

    async def scenario():
        lock = asyncio.Lock()

        async def reject(notice):
            received.append(notice)
            return False

        async with lock:
            watcher = asyncio.create_task(p.patrol.watch(boss.id, boss.token, turn_lock=lock, wake=reject))
            await asyncio.sleep(0)
            assert not received
            p.organization.checkpoint(member.id, member.token, {'stage': 'secret'})
            tick(p, 1)
        with pytest.raises(RuntimeError, match='未确认'):
            await asyncio.wait_for(watcher, 2)

    asyncio.run(scenario())
    assert received == [read(p, boss)] and received[0]['id'] != initial['id']


def test_actual_acp_session_wakes_after_tick_only(group, tmp_path):
    acp = pytest.importorskip('acp')
    p, previous, member, _ = group
    org = p.organization
    org.release(previous.appointment_id, previous.token)
    role = p.tasks.get(member.task_id).owner_role_id
    script = tmp_path / 'agent.py'
    script.write_text('''import asyncio
from pathlib import Path
from acp import Agent, run_agent, InitializeResponse, NewSessionResponse, PromptResponse
class Echo(Agent):
    async def initialize(self, protocol_version, **kwargs):
        return InitializeResponse(protocol_version=protocol_version)
    async def new_session(self, cwd, **kwargs):
        return NewSessionResponse(session_id="live-ui")
    async def prompt(self, session_id, prompt, **kwargs):
        assert session_id == "live-ui"
        Path("received").write_text(prompt[0].text)
        return PromptResponse(stop_reason="end_turn")
asyncio.run(run_agent(Echo()))
''')

    async def run():
        import os
        class Host(acp.Client):
            pass
        async with acp.spawn_agent_process(Host(), sys.executable, str(script), cwd=str(tmp_path),
                                           env={'PYTHONPATH': os.environ.get('PYTHONPATH', '')}) as (conn, _):
            await conn.initialize(protocol_version=acp.PROTOCOL_VERSION)
            session = await conn.new_session(cwd=str(tmp_path), mcp_servers=[])
            async with p.patrol.host(turn_lock=asyncio.Lock(), connection=conn, session_id=session.session_id) as host:
                lease = org.acquire(previous.agent_id, p.tasks.get(previous.task_id).owner_role_id)
                boss = org.claim(lease.id, lease.token, previous.task_id)
                assert host.execution_id == boss.id
                p.patrol.decompose(boss.id, boss.token, 'first', [dict(role_id=role, goal='next', acceptance=['ok'])])
                await asyncio.sleep(0)
                assert not (tmp_path / 'received').exists()
                tick(p)
                expected = read(p, boss)
                while read(p, boss):
                    if host.watch_task.done():
                        await host.watch_task
                    await asyncio.sleep(.05)
                assert json.loads((tmp_path / 'received').read_text().splitlines()[-1]) == expected
            assert host.watch_status == 'stopped'

    asyncio.run(asyncio.wait_for(run(), 10))
