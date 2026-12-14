"""Actual HTTP requests/Role replies share Task/Message truth."""
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


def test_http_request_reply_scope_and_stale_token(tmp_path):
    home = tmp_path / 'state'
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(home) as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('HTTP collaboration', workspace_id=workspace.id)
        source = service.create_role(org.id, 'Developer')
        target = service.create_role(org.id, 'Specialist')
        task = service.create_task(source.id, workspace.id, 'Private origin goal', ['Delivery'], context='Private origin context')
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, source.id)
        execution = service.claim(lease.id, lease.token, task.id)
    app = create_app(home, token='local-collaboration-fixture')
    with TestClient(app, base_url='http://127.0.0.1:8765', headers={'Authorization': 'Bearer local-collaboration-fixture'}) as client:
        endpoint = f'/api/executions/{execution.id}/requests'
        arguments = {'token': lease.token, 'target_role_id': target.id, 'content': 'Share only this question', 'request_id': 'http-1'}
        response = client.post(endpoint, json=arguments)
        assert response.status_code == 201, response.text
        requested = response.json()
        assert requested['status'] == 'requested' and requested['native_permissions_changed'] is False
        repeated = client.post(endpoint, json=arguments)
        assert repeated.status_code == 201 and repeated.json()['message_id'] == requested['message_id']
        conflict = client.post(endpoint, json={**arguments, 'content': 'Another question'})
        assert conflict.status_code == 400
        forbidden_field = client.post(endpoint, json={**arguments, 'agent_id': 'forged'})
        assert forbidden_field.status_code == 422
        result_body = {'token': lease.token, 'request_id': 'http-1'}
        pending = client.post(endpoint + '/result', json=result_body)
        assert pending.status_code == 200 and pending.json()['replies'] == []
        with Platform(home) as platform:
            service = platform.organization
            specialist = service.register(org.id, workspace.id, 'manual')
            target_lease = service.acquire(specialist.id, target.id)
            target_execution = service.claim(target_lease.id, target_lease.token, requested['target_task_id'])
        reply_body = {'token': target_lease.token, 'message_id': requested['message_id'], 'content': 'Actual HTTP specialist reply'}
        reply = client.post(f'/api/executions/{target_execution.id}/reply', json=reply_body)
        assert reply.status_code == 201, reply.text
        answered = client.post(endpoint + '/result', json=result_body)
        assert answered.status_code == 200 and answered.json()['status'] == 'answered'
        assert answered.json()['replies'][0]['id'] == reply.json()['id']
        assert answered.json()['replies'][0]['content'] == reply_body['content']
        with Platform(home) as platform:
            assert platform.tasks.get(task.id).owner_role_id == source.id
            assert len(platform.organization.queue(target.id)) == 1
            platform.organization.revoke(lease.id)
        assert client.post(endpoint, json={**arguments, 'request_id': 'stale'}).status_code == 403
        assert client.post(endpoint + '/result', json=result_body).status_code == 403
        with Platform(home) as platform:
            assert len(platform.organization.queue(target.id)) == 1
