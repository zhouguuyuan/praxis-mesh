"""Directive scope persists independently of recipient appointments/retrieval rank."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def scoped(tmp_path):
    with Platform(tmp_path / 'state') as platform:
        service = platform.organization
        roots = [tmp_path / name for name in ('first', 'second')]
        for root in roots:
            root.mkdir()
        workspaces = [platform.workspaces.attach(root) for root in roots]
        org = service.create('Explicit directive scope', workspace_id=workspaces[0].id)
        service.link_workspace(org.id, workspaces[1].id)
        roles = [service.create_role(org.id, name, capacity=2) for name in ('Research', 'Development')]
        tasks = {(role.id, workspace.id): service.create_task(role.id, workspace.id, 'Scope validation', ['pass'])
                 for role in roles for workspace in workspaces}
        yield platform, service, org, workspaces, roles, tasks


def context(service, org, role, task):
    agent = service.register(org.id, task.workspace_id, 'manual')
    appointment = service.acquire(agent.id, role.id)
    execution = service.claim(appointment.id, appointment.token, task.id)
    result = service.build_context(execution.id, appointment.token)
    service.finish(execution.id, appointment.token, 'done', {'pass': 'This test checks actual directive ownership'})
    service.release(appointment.id, appointment.token)
    return result


@pytest.mark.parametrize('entry', ['intake', 'resolve', 'router'])
@pytest.mark.parametrize('role_specific', [False, True])
def test_scoped_directive_only_loads_for_its_workspace_and_role(scoped, entry, role_specific):
    platform, service, org, workspaces, roles, tasks = scoped
    options = {'workspace_id': workspaces[0].id}
    if role_specific:
        options['role_id'] = roles[0].id
    if entry == 'intake':
        record = service.intake(org.id, 'Affect explicit environment only', 'scope', intent='directive', **options)
    elif entry == 'resolve':
        raw = service.intake(org.id, 'Affect explicit environment only', 'scope')
        record = service.resolve_intake(raw['id'], 'directive', **options)
    else:
        record = platform.organization_router().receive(
            org.id, 'Affect explicit environment only', 'scope', intent='directive', **options)['input']
    assert record['workspace_id'] == workspaces[0].id
    with Platform(platform.store.home) as reopened:
        restored = reopened.organization.get_directive(record['id'])
        assert restored['workspace_id'] == workspaces[0].id
        for role in roles:
            for workspace in workspaces:
                built = context(reopened.organization, org, role, tasks[(role.id, workspace.id)])
                expected = workspace == workspaces[0] and (not role_specific or role == roles[0])
                assert [item['id'] for item in built['directives']] == ([record['id']] if expected else [])


@pytest.mark.parametrize('intent', ['task', 'question'])
def test_receiver_role_does_not_resolve_ambiguous_work(scoped, intent):
    _, service, org, workspaces, roles, _ = scoped
    receiver = service.register(org.id, workspaces[0].id, 'manual')
    service.acquire(receiver.id, roles[0].id)
    record = service.intake(org.id, 'Ownership unresolved', intent, intent=intent, received_by=receiver.id)
    assert record['status'] == 'unresolved' and record['role_id'] is None and record['task_id'] is None
    assert service.inbox(roles[0].id) == []


def test_explicit_organization_directive_is_not_limited_by_receiver(scoped):
    _, service, org, workspaces, roles, tasks = scoped
    receiver = service.register(org.id, workspaces[0].id, 'manual')
    service.acquire(receiver.id, roles[0].id)
    record = service.intake(org.id, 'Organization retains actual errors', 'global', intent='directive', received_by=receiver.id)
    assert record['role_id'] is None and record['workspace_id'] is None
    built = context(service, org, roles[1], tasks[(roles[1].id, workspaces[1].id)])
    assert [item['id'] for item in built['directives']] == [record['id']]


def test_explicit_intake_workspace_survives_resolution_without_broadening(scoped):
    _, service, org, workspaces, roles, tasks = scoped
    raw = service.intake(org.id, 'Preserve original scope first', 'deferred', workspace_id=workspaces[0].id)
    with pytest.raises(ValueError, match='scope|Workspace'):
        service.resolve_intake(raw['id'], 'directive', role_id=roles[0].id, workspace_id=workspaces[1].id)
    assert service.get_directive(raw['id'])['status'] == 'unresolved'
    record = service.resolve_intake(raw['id'], 'directive', role_id=roles[0].id)
    assert record['workspace_id'] == workspaces[0].id
    assert service.resolve_intake(raw['id'], 'directive', role_id=roles[0].id)['workspace_id'] == workspaces[0].id
    with pytest.raises(ValueError, match='scope|Workspace'):
        service.resolve_intake(raw['id'], 'directive', role_id=roles[0].id, workspace_id=workspaces[1].id)
    built = context(service, org, roles[0], tasks[(roles[0].id, workspaces[1].id)])
    assert built['directives'] == []


def test_task_scope_derives_workspace_and_rejects_mismatch(scoped):
    _, service, org, workspaces, roles, tasks = scoped
    task = tasks[(roles[0].id, workspaces[0].id)]
    raw = service.intake(org.id, 'Only this task', 'task-scope')
    with pytest.raises(ValueError):
        service.resolve_intake(raw['id'], 'directive', task_id=task.id, workspace_id=workspaces[1].id)
    assert service.get_directive(raw['id'])['status'] == 'unresolved'
    record = service.resolve_intake(raw['id'], 'directive', task_id=task.id)
    assert record['workspace_id'] == task.workspace_id and record['role_id'] == task.owner_role_id
    assert service.resolve_intake(raw['id'], 'directive', role_id=roles[0].id)['task_id'] == task.id


def test_foreign_workspace_is_rejected_without_partially_activating_input(scoped, tmp_path):
    platform, service, org, _, roles, _ = scoped
    root = tmp_path / 'foreign'
    root.mkdir()
    foreign = platform.workspaces.attach(root)
    with pytest.raises(ValueError):
        service.intake(org.id, 'Must not expand to external environments', 'foreign-intake', intent='directive', workspace_id=foreign.id)
    raw = service.intake(org.id, 'Must not cross organization environments', 'foreign-resolve')
    with pytest.raises(ValueError):
        service.resolve_intake(raw['id'], 'directive', role_id=roles[0].id, workspace_id=foreign.id)
    assert service.get_directive(raw['id'])['status'] == 'unresolved'
    assert service.inbox(roles[0].id) == []


def test_v6_upgrade_is_atomic_and_preserves_legacy_scope_without_guessing(scoped):
    platform, service, org, _, roles, _ = scoped
    original = service.intake(org.id, 'Legacy explicit Role constraint', 'legacy', intent='directive', role_id=roles[0].id)
    with platform.store.transaction() as db:
        columns = {row[1] for row in db.execute('PRAGMA table_info(directives)')}
        if 'workspace_id' in columns:
            db.execute('ALTER TABLE directives DROP COLUMN workspace_id')
        db.execute('PRAGMA user_version=6')

    def reopen(_):
        with Platform(platform.store.home) as restored:
            row = restored.organization.get_directive(original['id'])
            assert restored.store.connection.execute('PRAGMA user_version').fetchone()[0] == 7
            assert row['workspace_id'] is None and row['role_id'] == roles[0].id
            assert row['content'] == original['content']
            assert restored.store.connection.execute('PRAGMA foreign_key_check').fetchall() == []
            return row['id']

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert set(executor.map(reopen, range(2))) == {original['id']}
