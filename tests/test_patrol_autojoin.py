"""从正式任务到各宿主实际消费：不调用手工 schedule/add/watch。"""
import asyncio
import json
import subprocess
import sys
import time

import pytest

from praxismesh.organization_collaboration import OrganizationCollaboration
from praxismesh.sdk import Platform


@pytest.fixture
def plan(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    with Platform(tmp_path / 'db') as api:
        org = api.organization
        workspace = api.workspaces.attach(root)
        oid = org.create('plan', workspace_id=workspace.id).id
        planner = org.create_role(oid, 'planner')
        part = dict(role_id=org.create_role(oid, 'dev').id, goal='private', acceptance=['ok'])
        task = org.create_task(planner.id, workspace.id, 'plan', ['ok'])
        yield api, root, task, part


def start(api, root, task_id, *, headed=True):
    role = api.organization.get_role(api.tasks.get(task_id).owner_role_id)
    return api.organization_lifecycle.start(root, 'interactive', org_id=role.organization_id,
                                            human_task_id=task_id, capabilities=['headed-super'] if headed else []).execution


def test_two_claims_auto_listen_and_renew_while_busy(plan, monkeypatch):
    api, root, task, part = plan
    from praxismesh import patrol_host
    monkeypatch.setattr(patrol_host, '_RENEW_SECONDS', .02)
    received = []

    async def wake(message):
        received.append(message)
        return True

    async def scenario(other):
        lock = asyncio.Lock()
        async with (api.patrol.host(turn_lock=lock, wake=wake) as planner,
                    other.patrol.host(turn_lock=asyncio.Lock(), wake=wake) as dev):
            async with lock:
                first = start(api, root, task.id)
                assert first.patrol['delivery'] == 'watch'
                await asyncio.sleep(.03)
                assert not received and planner.watch_status == 'running'
                result = api.patrol.decompose(first.id, first.token, 'batch', [part])
                child = start(other, root, result['members'][0])
                assert child.patrol['delivery'] == 'watch'
                # 缩短剩余租期，证明监听中的宿主会续租，和调度器时钟无关。
                api.organization.heartbeat(first.appointment_id, first.token, ttl=5)
                other.organization.create_subtask(child.id, child.token, key='one', goal='x', acceptance=['x'])
                other.organization.fail_subtask(child.id, child.token, 'one', {'reason': 'test'})
                assert api.automation().tick(callback='task_patrol')[0]['state'] == 'dispatched'
                while not received:
                    await asyncio.sleep(.02)
                assert received[0]['execution_id'] == child.id
                assert received[0]['action'] == 'review_receipts'
                while api.organization.get_appointment(first.appointment_id).expires_at < time.time() + 30:
                    await asyncio.sleep(.02)
                assert api.patrol.status(task.id)['unread'] == 1
            while api.patrol.status(task.id)['unread']:
                await asyncio.sleep(.02)
            assert len(received) == 2 and received[1]['kind'] == 'planner.progress'
            assert all(m['protocol'] == 'praxismesh.patrol.v1' for m in received)
            assert 'private' not in json.dumps(received)
        assert planner.watch_status == dev.watch_status == 'stopped'

    with Platform(api.store.home) as other:
        asyncio.run(asyncio.wait_for(scenario(other), 5))


def test_atomic_scope_and_nested_collaboration_respects_pause(plan):
    api, root, task, part = plan
    s = api.organization
    first = start(api, root, task.id)
    split = api.patrol.decompose
    other = s.create('other', workspace_id=task.workspace_id)
    foreign = s.create_role(other.id, 'other')
    with pytest.raises(ValueError, match='同一组织'):
        split(first.id, first.token, 'one', [part, dict(part, role_id=foreign.id)])
    assert not s.queue(part['role_id']) and not s.queue(foreign.id)
    with pytest.raises(ValueError):
        api.patrol.status(task.id)
    result = split(first.id, first.token, 'one', [part])
    assert split(first.id, first.token, 'one', [part]) == result
    with pytest.raises(ValueError, match='request_id'):
        split(first.id, first.token, 'one', [dict(part, goal='different')])
    job = api.patrol.status(task.id)['job']
    assert job['enabled'] and job['interval_seconds'] == 600
    api.automation().set_enabled(job['id'], False)
    member = start(api, root, result['members'][0])
    target = s.create_role(s.get_role(part['role_id']).organization_id, 'review')
    request = OrganizationCollaboration(s).request
    request(member.id, member.token, target.id, 'help', 'info')
    accepted = request(member.id, member.token, target.id, 'part', 'work', mode='collaboration')
    status = api.patrol.status(task.id)
    assert not status['job']['enabled'] and set(status['members']) == {*result['members'], accepted['target_task_id']}
    s.release(member.appointment_id, member.token)
    with pytest.raises(PermissionError):
        split(member.id, member.token, 'old', [part])
    unheaded = start(api, root, result['members'][0], headed=False)
    assert not hasattr(unheaded, 'patrol')
    with pytest.raises(PermissionError):
        split(unheaded.id, unheaded.token, 'headless', [part])


def test_large_plan_acp_preview_and_member_takeover(plan):
    from praxismesh.patrol import _wake_payload
    api, root, task, part = plan
    planner = start(api, root, task.id)
    ids = api.patrol.decompose(planner.id, planner.token, 'initial', [part] * 12)['members']
    with pytest.raises(ValueError, match='前置任务'):
        api.patrol.decompose(planner.id, planner.token, 'outside', [dict(part, dependencies=['unrelated'])])
    api.patrol.decompose(planner.id, planner.token, 'review', [dict(part, dependencies=[ids[0]])])
    worker = start(api, root, ids[-1])
    s = api.organization
    s.create_subtask(worker.id, worker.token, key='a', goal='check', acceptance=['ok'])
    s.fail_subtask(worker.id, worker.token, 'a', {'reason': 'test'})
    assert api.automation().tick(callback='task_patrol')[0]['state'] == 'dispatched'
    message = api.patrol.wait(planner.id, planner.token, timeout=0)['message']
    preview = _wake_payload(message)
    assert preview['omitted'] == {'members': 11, 'issues': 0} and len(message['members']) == 13
    assert any(row['task_id'] == ids[-1] for row in preview['members'])
    old = api.patrol.wait(worker.id, worker.token, timeout=0)['message']
    assert old['kind'] == 'leaf_attention'
    s.release(worker.appointment_id, worker.token)
    new = start(api, root, ids[-1])
    assert api.patrol.wait(new.id, new.token, timeout=0)['message'] is None
    with pytest.raises(ValueError):
        api.patrol.ack(new.id, new.token, old['id'])


def test_claim_protocol_http_mcp_cli_and_context(plan, tmp_path):
    from fastapi.testclient import TestClient
    from praxismesh.server import create_app
    from praxismesh.organization_mcp import create_server
    pytest.importorskip('mcp')
    api, root, task, part = plan
    with TestClient(create_app(api.store.home, token='test-token'), base_url='http://127.0.0.1:8765',
                    headers={'Authorization': 'Bearer test-token'}) as client:
        response = client.post('/api/organization-lifecycle/start', json={
            'cwd': str(root), 'runtime': 'test', 'human_task_id': task.id, 'capabilities': ['headed-super']})
        assert response.status_code == 201, response.text
        execution = response.json()['execution']
        identity, token, inbox = execution['id'], execution['token'], execution['patrol']
        args = {'token': token, 'timeout': 0, 'listening': inbox['listening']}
        assert client.post(inbox['wait'], json=args).json()['message'] is None
        payload = dict(request_id='phase1', parts=[part])
        response = client.post(f'/api/executions/{identity}/decompose', json=dict(payload, token=token))
        assert response.status_code == 200, response.text
        server = create_server(api.store.home, workspace_id=task.workspace_id, role_id=task.owner_role_id,
                               execution_id=identity, token=token, enable_execution=True)
        _, replay = asyncio.run(server.call_tool('task_decompose', payload))
        assert replay == response.json()
        path = tmp_path / 'parts.json'
        path.write_text(json.dumps([part]))
        cli = subprocess.check_output([sys.executable, '-m', 'praxismesh', '--data-home', str(api.store.home),
            'org', 'execution', 'decompose', identity, str(token), '--request-id', 'phase1', '--parts', str(path)])
        assert json.loads(cli) == replay
        assert api.automation().tick(callback='task_patrol')[0]['state'] == 'dispatched'
        message = client.post(inbox['wait'], json=args).json()['message']
        assert message['progress']['total'] == 1
        assert api.organization.build_context(identity, token)['patrol']['message'] == message
        assert client.post(inbox['ack'], json={'token': token, 'message_id': message['id']}).status_code == 200
        assert api.organization.build_context(identity, token)['patrol']['message'] is None
