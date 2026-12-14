"""Organization queries respect explicit Workspace/Task, excluding other-environment work."""
import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.fixture
def world(tmp_path):
    with Platform(tmp_path / 'state') as platform:
        projects = [tmp_path / name for name in ('first', 'second')]
        for project in projects:
            project.mkdir()
        first, second = [platform.workspaces.attach(project) for project in projects]
        service = platform.organization
        org = service.create('Multi-workspace organization', workspace_id=first.id)
        service.link_workspace(org.id, second.id)
        role = service.create_role(org.id, 'Ongoing research')
        first_task = service.create_task(role.id, first.id, 'First environment goal', ['Reach a conclusion'])
        second_task = service.create_task(role.id, second.id, 'Second environment goal', ['Reach a conclusion'])
        yield platform, org, role, first, second, first_task, second_task


def status_route(role_id, workspace_id=None, task_id=None):
    return {'schema': 'agentos.organization-route/1', 'intent': 'question',
            'role_id': role_id, 'workspace_id': workspace_id, 'task_id': task_id,
            'ambiguous': False, 'question_kind': 'status'}


@pytest.mark.parametrize('scope', ['workspace', 'task', 'organization'])
def test_question_task_state_matches_resolved_scope(world, scope):
    platform, org, role, first, _, first_task, second_task = world
    selected = status_route(role.id,
                            workspace_id=first.id if scope == 'workspace' else None,
                            task_id=first_task.id if scope == 'task' else None)
    result = platform.organization_router(resolver=lambda payload: selected).receive(
        org.id, 'What is the work progress within the selected scope?', 'state-' + scope)
    expected = {first_task.id, second_task.id} if scope == 'organization' else {first_task.id}
    assert result['error'] is None
    assert result['response']['status'] == 'state'
    assert {task['id'] for task in result['response']['tasks']} == expected
    assert result['response']['tasks_truncated'] is False
    assert result['response']['runtime_liveness'] == 'not_probed'
    assert platform.organization.inbox(role.id) == []
    assert len(platform.organization.queue(role.id)) == 2


def test_workspace_filter_precedes_task_limit(world):
    platform, org, role, first, second, first_task, _ = world
    for number in range(101):
        platform.organization.create_task(role.id, second.id, f'Priority work in another environment {number}',
                                          ['Reach a conclusion'], priority=100)
    selected = status_route(role.id, workspace_id=first.id)
    result = platform.organization_router(resolver=lambda payload: selected).receive(
        org.id, 'Query first environment only', 'bounded-state',
        role_id=role.id, workspace_id=first.id)
    assert result['error'] is None
    assert [task['id'] for task in result['response']['tasks']] == [first_task.id]
    assert result['response']['tasks_truncated'] is False


def test_http_question_persists_only_selected_workspace_state(world):
    platform, org, role, first, _, first_task, second_task = world
    token = 'local-question-scope-test'
    selected = status_route(role.id, workspace_id=first.id)
    app = create_app(platform.store.home, token=token,
                     organization_resolver=lambda payload: selected)
    with TestClient(app, base_url='http://127.0.0.1:8765',
                    headers={'Authorization': 'Bearer ' + token}) as client:
        result = client.post(f'/api/organizations/{org.id}/interact', json={
            'content': 'What is the progress in the first environment?', 'request_id': 'http-scope',
            'workspace_id': first.id, 'role_id': role.id,
        })
        assert result.status_code == 201, result.text
        body = result.json()
        assert body['routing_error'] is None
        assert body['response']['status'] == 'state'
        assert [task['id'] for task in body['response']['tasks']] == [first_task.id]
        assert second_task.id not in result.text
        saved = client.get(f'/api/organizations/{org.id}/intake/{body["id"]}')
        assert saved.status_code == 200, saved.text
        assert saved.json()['response'] == body['response']
    with Platform(platform.store.home) as reopened:
        saved = reopened.organization_router().response(body['id'])
        assert [task['id'] for task in saved['response']['tasks']] == [first_task.id]
        assert reopened.tasks.get(second_task.id).status == 'ready'
