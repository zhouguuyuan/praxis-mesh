"""Multi-role clauses preserve original text/identity/task scope during evolution, without parent broadcasts."""
import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def world(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    with Platform(tmp_path / 'state') as platform:
        workspace = platform.workspaces.attach(root)
        service = platform.organization
        org = service.create('Directive evolution test', workspace_id=workspace.id)
        left = service.create_role(org.id, 'Research')
        right = service.create_role(org.id, 'Delivery')
        yield platform, service, workspace, org, left, right


def directive(world, *, task_id=None, extra=False):
    _, service, workspace, org, left, right = world
    raw = '  Human text: research retains evidence; delivery preserves compatibility.\n  Never broadcast the whole paragraph to every Role.\n'
    original = service.intake(org.id, raw, 'single-original')
    targets = [{'role_id': left.id, 'content': '  research retains evidence\n', 'task_id': task_id},
               {'role_id': right.id, 'content': 'delivery preserves compatibility'}]
    if extra:
        targets.append({'role_id': left.id, 'content': 'Long-term research principle'})
    resolved = service.resolve_intake(original['id'], 'directive', targets=targets, workspace_id=workspace.id)
    return raw, resolved


def context(world, role, task=None):
    _, service, workspace, org, _, _ = world
    agent = service.register(org.id, workspace.id, 'manual')
    lease = service.acquire(agent.id, role.id)
    task = task or service.create_task(role.id, workspace.id, 'Inherit current responsibility', ['Human acceptance'])
    execution = service.claim(lease.id, lease.token, task.id)
    return service.build_context(execution.id, lease.token)


def test_inventory_lists_only_owned_targets_and_preserves_legacy_shape(world):
    platform, service, _, org, left, right = world
    assert set(platform.organization_evolution.inventory(left.id)) == {'tasks', 'memories', 'directives', 'messages'}
    legacy = service.intake(org.id, 'Legacy single-role directive', 'legacy', intent='directive', role_id=left.id)
    _, original = directive(world)
    inventory = platform.organization_evolution.inventory(left.id)
    assert inventory['directives'] == [legacy['id']]
    assert inventory['directive_targets'] == [original['targets'][0]['id']]
    assert original['id'] not in inventory['directives']
    assert original['targets'][1]['id'] not in inventory['directive_targets']
    assert platform.organization_evolution.inventory(right.id)['directive_targets'] == [original['targets'][1]['id']]


def test_transfer_moves_only_one_branch_and_actual_context_inherits_that_clause(world):
    platform, service, workspace, org, left, right = world
    task = service.create_task(left.id, workspace.id, 'Ongoing research work', ['Human acceptance'])
    raw, original = directive(world, task_id=task.id)
    target = service.create_role(org.id, 'Successor Role')
    legacy = service.intake(org.id, 'Original single-role principle', 'legacy', intent='directive', role_id=left.id)
    platform.organization_evolution.transfer(left.id, target.id)
    current = service.get_directive(original['id'])
    assert current['content'] == raw and current['role_id'] is None
    assert [item['id'] for item in current['targets']] == [item['id'] for item in original['targets']]
    assert [item['role_id'] for item in current['targets']] == [target.id, right.id]
    assert service.get_directive(legacy['id'])['role_id'] == target.id
    inherited = context(world, target, task)['directives']
    assert {item['content'] for item in inherited} == {'  research retains evidence\n', 'Original single-role principle'}
    assert [item['content'] for item in context(world, right)['directives']] == ['delivery preserves compatibility']
    assert platform.store.connection.execute('SELECT count(*) FROM directives WHERE id=?', (original['id'],)).fetchone()[0] == 1
    audit = platform.store.connection.execute("SELECT detail_json FROM directive_records WHERE directive_id=? AND action='target_role_transferred'", (original['id'],)).fetchall()
    assert len(audit) == 1 and original['targets'][0]['id'] in audit[0][0]


def test_merge_keeps_both_distinct_clauses_under_one_original(world):
    platform, service, _, _, left, right = world
    raw, original = directive(world)
    merged = platform.organization_evolution.merge([left.id, right.id], 'Unified value stream')['role']
    current = service.get_directive(original['id'])
    assert current['content'] == raw
    assert [item['id'] for item in current['targets']] == [item['id'] for item in original['targets']]
    assert {item['role_id'] for item in current['targets']} == {merged.id}
    loaded = context(world, merged)['directives']
    assert len(loaded) == 2 and {item['id'] for item in loaded} == {original['id']}
    assert {item['target_id'] for item in loaded} == {item['id'] for item in original['targets']}
    assert {item['content'] for item in loaded} == {item['content'] for item in original['targets']}
    assert all(item['content'] != raw for item in loaded)


def test_split_requires_every_target_and_task_bound_clause_follows_task_atomically(world):
    platform, service, workspace, org, left, right = world
    task = service.create_task(left.id, workspace.id, 'Scoped research', ['Human acceptance'])
    _, original = directive(world, task_id=task.id, extra=True)
    lease_agent = service.register(org.id, workspace.id, 'manual')
    lease = service.acquire(lease_agent.id, left.id)
    evolution = platform.organization_evolution
    inventory = evolution.inventory(left.id)
    parts = [{'name': 'Task research'}, {'name': 'Long-term research'}]
    mapping = {identity: 'Task research' for identities in inventory.values() for identity in identities}
    scoped, shared = original['targets'][0]['id'], original['targets'][2]['id']
    with pytest.raises(ValueError, match='exactly cover'):
        evolution.split(left.id, parts, {key: value for key, value in mapping.items() if key != shared})
    service.heartbeat(lease.id, lease.token)
    mapping[scoped] = 'Long-term research'
    with pytest.raises(ValueError, match='must follow task ownership'):
        evolution.split(left.id, parts, mapping)
    assert service.get_role(left.id).status == 'active'
    assert {role.name for role in service.roles(org.id)} == {'Research', 'Delivery'}
    service.heartbeat(lease.id, lease.token)
    mapping[scoped], mapping[shared] = 'Task research', 'Long-term research'
    split = evolution.split(left.id, parts, mapping)
    roles = {role.name: role for role in split['roles']}
    current = service.get_directive(original['id'])
    assert [item['role_id'] for item in current['targets']] == [roles['Task research'].id, right.id, roles['Long-term research'].id]
    with pytest.raises(PermissionError):
        service.heartbeat(lease.id, lease.token)
    assert [item['content'] for item in context(world, roles['Task research'], task)['directives']] == ['  research retains evidence\n']
    assert [item['content'] for item in context(world, roles['Long-term research'])['directives']] == ['Long-term research principle']
    assert [item['content'] for item in context(world, right)['directives']] == ['delivery preserves compatibility']


def test_archive_revokes_effective_targets_without_deleting_original_or_history(world):
    platform, service, _, org, left, _ = world
    raw, original = directive(world)
    legacy = service.intake(org.id, 'Legacy single-role principle', 'legacy', intent='directive', role_id=left.id)
    target_ids = [item['id'] for item in original['targets']]
    platform.organization_evolution.archive(org.id)
    current = service.get_directive(original['id'])
    assert current['content'] == raw and current['status'] == 'revoked'
    assert [item['id'] for item in current['targets']] == target_ids
    assert service.get_directive(legacy['id'])['status'] == 'revoked'
    assert platform.store.connection.execute("SELECT count(*) FROM directive_targets t JOIN directives d ON d.id=t.directive_id WHERE d.organization_id=? AND d.status IN ('active','unresolved')", (org.id,)).fetchone()[0] == 0
    assert platform.store.connection.execute("SELECT count(*) FROM directive_records WHERE directive_id=? AND action='organization_archived'", (original['id'],)).fetchone()[0] == 1
    assert platform.organization_evolution.inventory(left.id).get('directive_targets', []) == []
