"""HTTP／CLI 必须消费同一任务片消息归属，不依赖用户手填 Slice ID。"""
import json

from fastapi.testclient import TestClient

from praxismesh.cli import main
from praxismesh.sdk import Platform
from praxismesh.server import create_app


def setup(home, project):
    project.mkdir()
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create('消息入口', workspace_id=workspace.id)
        role = service.create_role(org.id, '工程')
        tasks = [service.create_task(role.id, workspace.id, goal, ['交付'])
                 for goal in ('被选任务', '其他任务')]
    return org, role, tasks


def test_http_task_message_is_private_and_available_in_its_slice(tmp_path):
    home = tmp_path / 'state'
    org, role, (task, sibling) = setup(home, tmp_path / 'project')
    with TestClient(create_app(home, token='local-message-test'),
                    base_url='http://127.0.0.1:8765',
                    headers={'Authorization': 'Bearer local-message-test'}) as client:
        response = client.post(f'/api/organizations/{org.id}/messages', json={
            'role_id': role.id, 'task_id': task.id, 'content': '任务私有请求',
            'kind': 'request', 'mode': 'assistance',
        })
        assert response.status_code == 201, response.text
        message = response.json()
        assert message['slice_id'] == task.slice_id
        path = f'/api/roles/{role.id}/inbox'
        assert client.get(path).json()['messages'] == []
        assert client.get(path, params={'slice_id': sibling.slice_id}).json()['messages'] == []
        own = client.get(path, params={'slice_id': task.slice_id}).json()['messages']
        assert [item['id'] for item in own] == [message['id']]
        invalid = client.post(f'/api/organizations/{org.id}/messages', json={
            'role_id': role.id, 'task_id': task.id, 'content': '错误任务片', 'slice_id': sibling.slice_id,
        })
        assert invalid.status_code == 403
        assert client.get(path, params={'slice_id': ''}).status_code == 422
    with Platform(home) as reopened:
        assert reopened.organization.inbox(role.id) == []
        assert reopened.organization.inbox(role.id, task.slice_id)[0].id == message['id']


def test_cli_send_derives_task_slice_and_reopens_it_safely(tmp_path, capsys):
    home = tmp_path / 'state'
    org, role, (task, sibling) = setup(home, tmp_path / 'project')

    def invoke(*args):
        assert main(['--data-home', str(home), *args]) == 0
        output = capsys.readouterr()
        assert not output.err
        return json.loads(output.out)

    sent = invoke('org', 'message', 'send', org.id, role.id, 'CLI任务消息', '--task-id', task.id)
    assert sent['slice_id'] == task.slice_id
    assert invoke('org', 'message', 'inbox', role.id) == []
    assert invoke('org', 'message', 'inbox', role.id, '--slice-id', sibling.slice_id) == []
    selected = invoke('org', 'message', 'inbox', role.id, '--slice-id', task.slice_id)
    assert [item['id'] for item in selected] == [sent['id']]
