"""Trusted-host explicit organization indexing reaches actual HTTP consumers, without models/downloads/external services."""
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app
from test_organization_retrieval import ExistingIndexFixture


def test_host_organization_index_reaches_http_memories_and_question_without_scope_leaks(tmp_path):
    home = tmp_path / 'state'
    project = tmp_path / 'project'
    project.mkdir()
    backend = ExistingIndexFixture()
    with Platform(home, organization_index=backend) as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create('Organization vector HTTP consumption', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Current responsibility')
        other_role = service.create_role(org.id, 'Another responsibility')
        foreign_org = service.create('External organization', workspace_id=workspace.id)
        foreign_role = service.create_role(foreign_org.id, 'External responsibility')
        memory = service.remember(org.id, 'role', role.id, '成交滑点来自订单簿深度', 'fixture:observed')
        other_memory = service.remember(org.id, 'role', other_role.id, '另一角色滑点秘密', 'fixture:private-role')
        foreign_memory = service.remember(foreign_org.id, 'role', foreign_role.id, '外部组织滑点秘密', 'fixture:private-org')
        for organization_id, owner_id, record in (
            (org.id, role.id, memory),
            (org.id, other_role.id, other_memory),
            (foreign_org.id, foreign_role.id, foreign_memory),
        ):
            assert service.memory_retrieval.index(organization_id, 'role', owner_id, [record.id])['indexed'] == 1

    token = 'organization-vector-http-test-only'
    options = {'base_url': 'http://127.0.0.1:8765', 'headers': {'Authorization': 'Bearer ' + token}}
    path = f'/api/organizations/{org.id}/memories'
    query = {'scope': 'role', 'owner_id': role.id, 'q': 'execution friction'}
    # Same SQLite/index contents still default to FTS5 without trusted-host index selection.
    with TestClient(create_app(home, token=token), **options) as client:
        lexical = client.get(path, params=query)
        assert lexical.status_code == 200 and lexical.json()['memories'] == []

    # Even forged vector ownership/organization tags cannot bypass current SQLite truth.
    backend.client.ignore_filters = True
    for record in (other_memory, foreign_memory):
        backend.client.points[backend._point_id(record.id)].payload.update(
            organization_id=org.id, owner_id=role.id)
    with TestClient(create_app(home, token=token, organization_index=backend), **options) as client:
        semantic = client.get(path, params=query)
        assert semantic.status_code == 200
        assert [item['id'] for item in semantic.json()['memories']] == [memory.id]
        denied = client.get(path, params=query | {'owner_id': foreign_role.id})
        assert denied.status_code == 400
        answer = client.post(f'/api/organizations/{org.id}/intake', json={
            'content': 'execution friction', 'request_id': 'host-vector-question',
            'intent': 'question', 'role_id': role.id, 'workspace_id': workspace.id,
        })
        assert answer.status_code == 201
        response = answer.json()['response']
        assert response['status'] == 'knowledge' and response['instruction_priority'] == 'data_only'
        assert response['knowledge'] == [{'id': memory.id, 'content': memory.content, 'source': memory.source}]
        assert client.get(f'/api/organizations/{org.id}/snapshot').json()['tasks'] == []
    assert ['execution friction'] in backend.embedder.calls
    assert backend.client.last_filter is not None
