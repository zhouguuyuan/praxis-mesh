"""HTTP 多职责指令消费同一原文和规范目标；只用临时本机状态。"""
import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.fixture
def scoped(tmp_path):
    home = tmp_path / 'state'
    source = tmp_path / 'project'
    source.mkdir()
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(source)
        service = platform.organization
        org = service.create('HTTP明确职责', workspace_id=workspace.id)
        roles = [service.create_role(org.id, name) for name in ('开发', '研究', '未选职责')]
        foreign = service.create('其他组织', workspace_id=workspace.id)
        other_role = service.create_role(foreign.id, '其他组织职责')
    token = 'directive-targets-http-fixture'
    with TestClient(create_app(home, token=token), base_url='http://127.0.0.1:8765',
                    headers={'Authorization': 'Bearer ' + token}) as client:
        yield client, home, workspace, org, roles, other_role


def test_http_multitarget_intake_has_one_original_and_precise_context(scoped):
    client, home, workspace, org, roles, _ = scoped
    original = '  开发保持兼容，研究检查数据泄漏；其他职责不接收。\n'
    targets = [{'role_id': roles[0].id, 'content': '  保持兼容\n'},
               {'role_id': roles[1].id, 'content': '检查数据泄漏'}]
    body = {'content': original, 'request_id': 'http-targets', 'intent': 'directive', 'targets': targets}
    path = f'/api/organizations/{org.id}/interact'
    response = client.post(path, json=body)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result['status'] == 'active' and result['content'] == original
    assert [item['content'] for item in result['targets']] == [item['content'] for item in targets]
    assert client.post(path, json=body).json()['id'] == result['id']
    snapshot = client.get(f'/api/organizations/{org.id}/snapshot').json()
    assert len(snapshot['directives']) == 1
    assert snapshot['directives'][0]['targets'] == result['targets']
    assert {item['role_id'] for item in snapshot['messages']} == {role.id for role in roles[:2]}
    assert snapshot['tasks'] == [] and snapshot['agents'] == []
    with Platform(home) as platform:
        service = platform.organization
        for role in roles:
            task = service.create_task(role.id, workspace.id, '读取实际HTTP指令', ['仅消费本职责内容'])
            worker = service.register(org.id, workspace.id, 'manual')
            appointment = service.acquire(worker.id, role.id)
            execution = service.claim(appointment.id, appointment.token, task_id=task.id)
            current = service.build_context(execution.id, appointment.token)['directives']
            assert [item['content'] for item in current] == [item['content'] for item in targets if item['role_id'] == role.id]
            assert platform.tasks.runs(task.id) == []
    assert client.get(f'/api/organizations/{org.id}/intake/{result["id"]}').json()['targets'] == result['targets']


def test_http_targets_reject_empty_and_foreign_scope_without_global_fallback(scoped):
    client, home, _, org, roles, foreign = scoped
    path = f'/api/organizations/{org.id}/interact'
    empty = client.post(path, json={'content': '不能广播', 'request_id': 'empty', 'intent': 'directive', 'targets': []})
    assert empty.status_code == 422
    attempted = client.post(path, json={
        'content': '跨组织目标必须保持待确认', 'request_id': 'foreign', 'intent': 'directive',
        'targets': [{'role_id': roles[0].id, 'content': '本组织子条款'},
                    {'role_id': foreign.id, 'content': '禁止跨域'}],
    })
    assert attempted.status_code == 201
    record = attempted.json()
    assert record['status'] == 'unresolved' and record['targets'] == []
    assert record['routing_error']['phase'] == 'target_validation'
    assert '其他组织职责' not in attempted.text
    resolved = client.post(f'/api/directives/{record["id"]}/resolve', json={
        'intent': 'directive', 'targets': [{'role_id': roles[1].id, 'content': '人类明确修正后的职责条款'}],
    })
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()['targets'][0]['role_id'] == roles[1].id
    current = client.get(f'/api/organizations/{org.id}/intake/{record["id"]}').json()
    assert current['status'] == 'active' and current['routing_error'] is None
    assert current['response']['status'] == 'recorded'
    with Platform(home) as platform:
        assert platform.organization.inbox(roles[0].id) == []
        assert platform.organization.inbox(foreign.id) == []
        assert len(platform.organization.inbox(roles[1].id)) == 1
        assert platform.store.connection.execute('SELECT COUNT(*) FROM directives').fetchone()[0] == 1
