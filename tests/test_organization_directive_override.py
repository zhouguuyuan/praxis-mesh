"""Replacement points to active directives and retains history, not pointer-swapped continuity."""
import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def organization(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    with Platform(tmp_path / 'state') as platform:
        workspace = platform.workspaces.attach(root)
        service = platform.organization
        org = service.create('Directive update', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Generalist')
        yield platform, service, workspace, org, role


def directive(service, workspace, org, role, key):
    return service.intake(org.id, key, key, intent='directive', role_id=role.id, workspace_id=workspace.id)


@pytest.mark.parametrize('intent', [None, 'discussion', 'question', 'task'])
def test_non_directive_replacement_does_not_revoke_real_instruction(organization, intent):
    platform, service, workspace, org, role = organization
    previous = directive(service, workspace, org, role, 'Old constraint')
    candidate = service.intake(org.id, 'Not an active long-term directive', 'candidate', intent=intent,
                               role_id=role.id, workspace_id=workspace.id)
    with pytest.raises(ValueError, match='active.*directive'):
        service.override_directive(previous['id'], candidate['id'])
    assert service.get_directive(previous['id'])['status'] == 'active'
    assert service.get_directive(candidate['id'])['supersedes'] is None
    assert platform.store.connection.execute(
        "SELECT count(*) FROM directive_records WHERE directive_id=? AND action='revoked'", (previous['id'],)).fetchone()[0] == 0


def test_revoked_replacement_is_not_a_valid_successor(organization):
    _, service, workspace, org, role = organization
    previous = directive(service, workspace, org, role, 'Still-active old constraint')
    candidate = directive(service, workspace, org, role, 'Revoked candidate')
    service.override_directive(candidate['id'])
    with pytest.raises(ValueError, match='active.*directive'):
        service.override_directive(previous['id'], candidate['id'])
    assert service.get_directive(previous['id'])['status'] == 'active'


def test_replacement_cannot_erase_an_existing_predecessor(organization):
    platform, service, workspace, org, role = organization
    first = directive(service, workspace, org, role, 'First constraint')
    other = directive(service, workspace, org, role, 'Another independent constraint')
    successor = directive(service, workspace, org, role, 'Explicitly replace first')
    service.override_directive(first['id'], successor['id'])
    with pytest.raises(ValueError, match='historical relationships cannot be overwritten'):
        service.override_directive(other['id'], successor['id'])
    assert service.get_directive(successor['id'])['supersedes'] == first['id']
    assert service.get_directive(other['id'])['status'] == 'active'
    with Platform(platform.store.home) as reopened:
        assert reopened.organization.get_directive(successor['id'])['supersedes'] == first['id']


def test_repeated_revoke_is_idempotent_and_new_context_loads_actual_successor(organization):
    platform, service, workspace, org, role = organization
    previous = directive(service, workspace, org, role, 'Constraint to replace')
    successor = directive(service, workspace, org, role, 'New constraint')
    first = service.override_directive(previous['id'], successor['id'])
    second = service.override_directive(previous['id'], successor['id'])
    assert first == second
    assert platform.store.connection.execute(
        "SELECT count(*) FROM directive_records WHERE directive_id=? AND action='revoked'", (previous['id'],)).fetchone()[0] == 1
    task = service.create_task(role.id, workspace.id, 'Check actual loading', ['pass'])
    agent = service.register(org.id, workspace.id, 'manual')
    appointment = service.acquire(agent.id, role.id)
    execution = service.claim(appointment.id, appointment.token, task.id)
    assert [item['id'] for item in service.build_context(execution.id, appointment.token)['directives']] == [successor['id']]
    service.override_directive(successor['id'])
    service.override_directive(successor['id'])
    assert platform.store.connection.execute(
        "SELECT count(*) FROM directive_records WHERE directive_id=? AND action='revoked'", (successor['id'],)).fetchone()[0] == 1
    assert service.build_context(execution.id, appointment.token)['directives'] == []


def test_http_invalid_successor_is_rejected_without_losing_old_constraint(organization):
    pytest.importorskip('fastapi')
    from fastapi.testclient import TestClient
    from praxismesh.server import create_app

    platform, service, workspace, org, role = organization
    previous = directive(service, workspace, org, role, 'HTTP old constraint')
    discussion = service.intake(org.id, 'Discussion only', 'discussion', intent='discussion')
    with TestClient(create_app(platform.store.home, token='override-local-test'),
                    base_url='http://127.0.0.1:8765',
                    headers={'Authorization': 'Bearer override-local-test'}) as client:
        response = client.post(f"/api/directives/{previous['id']}/override", json={'replacement_id': discussion['id']})
        assert response.status_code == 400
    assert service.get_directive(previous['id'])['status'] == 'active'
