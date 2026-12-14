"""Role-task dependency scopes agree at creation/incremental entry, preserving legacy compatibility."""
import json

import pytest
from fastapi.testclient import TestClient

from praxismesh.cli import main
from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    home = tmp_path / 'state'
    with Platform(home) as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('Current organization', workspace_id=workspace.id)
        foreign_org = service.create('Another organization', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Delivery')
        peer = service.create_role(org.id, 'Prerequisite responsibility')
        foreign_role = service.create_role(foreign_org.id, 'Other organization responsibility')
        base = service.create_task(role.id, workspace.id, 'Existing prerequisite work', ('Pass',))
        target = service.create_task(role.id, workspace.id, 'Persistent Role work', ('Pass',), dependencies=(base.id,))
        local = service.create_task(peer.id, workspace.id, 'Same-organization cross-role prerequisite', ('Pass',))
        foreign = service.create_task(foreign_role.id, workspace.id, 'Foreign organization work', ('Pass',))
        legacy = platform.tasks.create(workspace.id, 'Unmigrated work', acceptance=('Pass',))
        yield {'platform': platform, 'service': service, 'workspace': workspace, 'role': role,
               'base': base, 'target': target, 'local': local, 'foreign': foreign,
               'legacy': legacy, 'home': home}


@pytest.mark.parametrize('source', ['foreign', 'legacy'])
@pytest.mark.parametrize('entry', ['sdk', 'cli'])
def test_formal_target_rejects_dependency_outside_its_organization(scope, capsys, source, entry):
    platform = scope['platform']
    target, dependency = scope['target'], scope[source]
    if entry == 'sdk':
        with pytest.raises(ValueError, match='must share an organization'):
            platform.tasks.depend(target.id, dependency.id, 'Must not cross organization ownership')
    else:
        code = main(['--data-home', str(scope['home']), 'task', 'depend', target.id,
                     dependency.id, 'Must not cross organization ownership'])
        captured = capsys.readouterr()
        assert code == 2, captured.out or captured.err
        assert 'must share an organization' in json.loads(captured.err)['error']['message']
        assert not captured.out
    assert [item['source_task_id'] for item in platform.tasks.dependencies(target.id)] == [scope['base'].id]
    assert platform.tasks.get(target.id).status == 'pending'
    assert not any(event['kind'] == 'task.dependency_added' for event in
                   platform.events(scope['workspace'].id, task_id=target.id))


def test_same_organization_cross_role_dependency_keeps_public_contract(scope):
    platform = scope['platform']
    added = platform.tasks.depend(scope['target'].id, scope['local'].id, 'Public delivery contract')
    assert added == {'source_task_id': scope['local'].id, 'summary': 'Public delivery contract',
                     'instruction_priority': 'data_only'}
    assert {item['source_task_id'] for item in platform.tasks.dependencies(scope['target'].id)} == {
        scope['base'].id, scope['local'].id}


def test_legacy_target_retains_explicit_dependency_compatibility(scope):
    platform = scope['platform']
    legacy = scope['legacy']
    other = platform.tasks.create(scope['workspace'].id, 'Another legacy task', acceptance=('Pass',))
    platform.tasks.depend(legacy.id, other.id, 'Preserve legacy task dependencies')
    platform.tasks.depend(legacy.id, scope['base'].id, 'Explicitly reference an owned deliverable')
    assert {item['source_task_id'] for item in platform.tasks.dependencies(legacy.id)} == {
        other.id, scope['base'].id}


def test_organization_check_does_not_weaken_dependency_cycle_detection(scope):
    downstream = scope['service'].create_task(scope['role'].id, scope['workspace'].id,
                                               'Follow-up to dependency target', ('Pass',),
                                               dependencies=(scope['target'].id,))
    with pytest.raises(ValueError, match='cycle'):
        scope['platform'].tasks.depend(scope['target'].id, downstream.id, 'Never close a reverse cycle')
    assert len(scope['platform'].tasks.dependencies(scope['target'].id)) == 1


def test_http_creation_matches_incremental_dependency_organization_boundary(scope):
    token = 'dependency-scope-test-only'
    with TestClient(create_app(scope['home'], token=token), base_url='http://127.0.0.1',
                    headers={'Authorization': 'Bearer ' + token}) as client:
        response = client.post(f"/api/roles/{scope['role'].id}/tasks", json={
            'workspace_id': scope['workspace'].id, 'goal': 'Cannot create cross-organization dependencies',
            'acceptance': ['Pass'], 'dependencies': [scope['foreign'].id],
        })
        assert response.status_code == 400, response.text
        assert 'Task dependencies must belong to the same organization' in response.json()['detail']


@pytest.mark.parametrize('source', ['foreign', 'legacy'])
def test_adoption_cannot_import_dependencies_outside_the_selected_organization(scope, source):
    platform = scope['platform']
    target = platform.tasks.create(scope['workspace'].id, 'Explicitly migrate legacy target', acceptance=('Pass',))
    dependency = scope[source]
    platform.tasks.depend(target.id, dependency.id, 'Preserve existing dependency records')
    with pytest.raises(ValueError, match='Migrated task dependencies must belong to the same organization'):
        scope['service'].adopt_task(target.id, scope['role'].id)
    assert platform.tasks.get(target.id).owner_role_id is None
    assert [item['source_task_id'] for item in platform.tasks.dependencies(target.id)] == [dependency.id]
    assert not any(event['kind'] == 'task.adopted' for event in
                   platform.events(scope['workspace'].id, task_id=target.id))


def test_adopt_dependencies_before_target_preserves_legacy_task_and_contract(scope):
    platform = scope['platform']
    source = scope['legacy']
    target = platform.tasks.create(scope['workspace'].id, 'Explicit migration in dependency order', acceptance=('Pass',))
    platform.tasks.depend(target.id, source.id, 'Original public summary')
    adopted_source = scope['service'].adopt_task(source.id, scope['role'].id)
    adopted_target = scope['service'].adopt_task(target.id, scope['role'].id)
    assert adopted_source.id == source.id and adopted_source.status == 'ready'
    assert adopted_target.id == target.id and adopted_target.status == 'pending'
    assert adopted_target.owner_role_id == scope['role'].id
    assert platform.tasks.dependencies(target.id) == [
        {'source_task_id': source.id, 'summary': 'Original public summary', 'status': 'ready'}]
    assert scope['service'].agents(scope['role'].organization_id) == []
    assert platform.tasks.runs(target.id) == platform.tasks.runs(source.id) == []
