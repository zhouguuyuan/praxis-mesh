"""Actual SQLite scope/migration/invalidation of explicit multi-role clauses, without models."""
from pathlib import Path

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def scoped(tmp_path):
    source = tmp_path / 'project'
    source.mkdir()
    with Platform(tmp_path / 'data') as platform:
        workspace = platform.workspaces.attach(source)
        service = platform.organization
        org = service.create('Explicit Role scope', workspace_id=workspace.id)
        a = service.create_role(org.id, 'A', capacity=2)
        b = service.create_role(org.id, 'B', capacity=2)
        yield platform, service, org, workspace, a, b


def test_v5_upgrade_preserves_original_directive_and_does_not_guess_targets(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    home = tmp_path / 'data'
    original = '  Legacy Role directive\n'
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(source)
        org = platform.organization.create('Original organization', workspace_id=workspace.id)
        role = platform.organization.create_role(org.id, 'Original responsibility')
        record = platform.organization.intake(org.id, original, 'old-id', intent='directive', role_id=role.id)
        platform.store.connection.execute('DROP TABLE directive_targets')
        platform.store.connection.execute('PRAGMA user_version=5')
    with Platform(home) as upgraded:
        assert upgraded.store.connection.execute('PRAGMA user_version').fetchone()[0] == 7
        restored = upgraded.organization.get_directive(record['id'])
        assert restored['content'] == original
        assert restored['role_id'] == role.id and restored['status'] == 'active'
        assert restored['targets'] == []
        assert upgraded.store.connection.execute('SELECT COUNT(*) FROM directives').fetchone()[0] == 1
        assert upgraded.store.connection.execute('SELECT COUNT(*) FROM directive_targets').fetchone()[0] == 0
        task = upgraded.organization.create_task(role.id, workspace.id, 'Check old directive', ['Directive retained'])
        agent = upgraded.organization.register(org.id, workspace.id, 'manual')
        appointment = upgraded.organization.acquire(agent.id, role.id)
        execution = upgraded.organization.claim(appointment.id, appointment.token, task_id=task.id)
        assert [item['content'] for item in upgraded.organization.build_context(execution.id, appointment.token)['directives']] == [original]


def test_targets_match_task_and_explicit_workspace_without_leaking_to_other_work(scoped):
    platform, service, org, workspace, a, b = scoped
    other_source = Path(workspace.root).parent / 'other-project'
    other_source.mkdir()
    other = platform.workspaces.attach(other_source)
    service.link_workspace(org.id, other.id)
    tasks = {(role.id, environment.id): service.create_task(role.id, environment.id, 'Check boundaries', ['Correct scope'])
             for role in (a, b) for environment in (workspace, other)}
    selected = tasks[(a.id, workspace.id)]
    record = platform.organization_router().receive(
        org.id, 'A task-only clause, B environment-only clause', 'specific-scopes', intent='directive',
        workspace_id=workspace.id, targets=[
            {'role_id': a.id, 'task_id': selected.id, 'content': 'Current task only'},
            {'role_id': b.id, 'content': 'Current working environment only'},
        ],
    )
    assert record['status'] == 'active'
    for role in (a, b):
        for environment in (workspace, other):
            task = tasks[(role.id, environment.id)]
            worker = service.register(org.id, environment.id, 'manual')
            appointment = service.acquire(worker.id, role.id)
            execution = service.claim(appointment.id, appointment.token, task_id=task.id)
            directives = service.build_context(execution.id, appointment.token)['directives']
            expected = [] if environment.id != workspace.id else ['Current task only' if role.id == a.id else 'Current working environment only']
            assert [item['content'] for item in directives] == expected
    message = service.inbox(a.id, slice_id=selected.slice_id)[0]
    assert message.task_id == selected.id and message.slice_id == selected.slice_id
    with Platform(platform.store.home) as reopened:
        restored = reopened.organization.get_directive(record['input']['id'])
        assert restored['targets'] == record['input']['targets']


def test_reassignment_moves_only_task_target_and_active_targets_block_archive(scoped):
    platform, service, org, workspace, a, b = scoped
    replacement = service.create_role(org.id, 'Task successor Role')
    task = service.create_task(a.id, workspace.id, 'Unassigned work', ['Delivery'])
    original = 'A executes task constraints, B retains ongoing Role constraints'
    result = platform.organization_router().receive(
        org.id, original, 'reassign-target', intent='directive', targets=[
            {'role_id': a.id, 'task_id': task.id, 'content': 'Task constraint'},
            {'role_id': b.id, 'content': 'Ongoing Role constraint'},
        ],
    )
    target_ids = [item['id'] for item in result['input']['targets']]
    with pytest.raises(ValueError, match='directive'):
        service.archive_role(b.id)
    service.reassign_task(task.id, replacement.id)
    current = service.get_directive(result['input']['id'])
    assert current['content'] == original
    assert [item['id'] for item in current['targets']] == target_ids
    assert [item['role_id'] for item in current['targets']] == [replacement.id, b.id]
    assert service.archive_role(a.id).status == 'archived'
    assert service.get_role(b.id).status == 'active'


def test_old_parent_cannot_commit_any_target_after_revocation(scoped):
    platform, service, org, workspace, a, b = scoped
    agent = service.register(org.id, workspace.id, 'manual')
    appointment = service.acquire(agent.id, a.id)
    record = service.intake(org.id, 'Expired parent appointment cannot deliver new constraints', 'stale-parent')
    service.revoke(appointment.id)
    with pytest.raises(PermissionError):
        service.resolve_intake(record['id'], 'directive', targets=[
            {'role_id': a.id, 'content': 'Role A'}, {'role_id': b.id, 'content': 'Role B'},
        ], parent_appointment_id=appointment.id, parent_token=appointment.token)
    assert service.get_directive(record['id'])['status'] == 'unresolved'
    assert service.get_directive(record['id'])['targets'] == []
    assert service.inbox(a.id) == service.inbox(b.id) == []
