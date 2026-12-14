"""Role evolution migrates responsibilities in actual SQLite while preserving identity, progress, directives and knowledge."""
from copy import deepcopy
import json

import pytest

from praxismesh.organization_evolution import OrganizationEvolution
from praxismesh.sdk import Platform


@pytest.fixture
def world(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    source = project / 'valuable.txt'
    source.write_text('User deliverable; do not delete')
    with Platform(tmp_path / 'state') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        service = platform.organization
        org = service.create('Persistent organization', workspace_id=workspace.id)
        first = service.create_role(org.id, 'Research', purpose='Continuing research')
        second = service.create_role(org.id, 'Delivery', purpose='Continuing delivery')
        evolution = OrganizationEvolution(service)
        yield platform, service, evolution, org, workspace, first, second, source


def task(service, role, workspace, goal='Preserve task identity'):
    return service.create_task(role.id, workspace.id, goal, acceptance=('Deliverables retained',))


def test_merge_migrates_work_instructions_knowledge_messages_and_progress(world):
    platform, service, evolution, org, workspace, first, second, _ = world
    original = task(service, first, workspace)
    dependency = task(service, second, workspace, 'Independent domain task')
    memory = service.remember(org.id, 'role', first.id, 'Stable regional knowledge', 'experiment:001')
    directive = service.intake(org.id, 'Prioritize stability from now on', 'human-1', intent='directive', role_id=first.id)
    message = service.send(org.id, first.id, 'Read during takeover', task_id=original.id, slice_id=original.slice_id)
    agent = service.register(org.id, workspace.id, 'fixture-runtime')
    appointment = service.acquire(agent.id, first.id)
    execution = service.claim(appointment.id, appointment.token, original.id)
    service.checkpoint(execution.id, appointment.token, {'artifacts': ['partial.py'], 'next': 'Continue existing deliverables'})
    result = evolution.merge([first.id, second.id], 'Stream', purpose='End-to-end responsibility')
    merged = result['role']
    assert result['cleanup_unknown'] == 0
    assert service.get_role(first.id).status == 'archived'
    assert service.get_role(second.id).status == 'archived'
    assert platform.tasks.get(original.id).owner_role_id == merged.id
    assert platform.tasks.get(dependency.id).owner_role_id == merged.id
    assert platform.tasks.get(original.id).progress['artifacts'] == ['partial.py']
    assert service.get_execution(execution.id).status == 'interrupted'
    inherited = service.memories(org.id, 'role', merged.id)
    assert [(item.id, item.source) for item in inherited] == [(memory.id, 'experiment:001')]
    assert any(item.id == message.id for item in service.inbox(merged.id, original.slice_id))
    row = platform.store.connection.execute('SELECT role_id,content FROM directives WHERE id=?', (directive['id'],)).fetchone()
    assert row['role_id'] == merged.id and row['content'] == 'Prioritize stability from now on'
    history = platform.store.connection.execute("SELECT detail_json FROM directive_records WHERE directive_id=? AND action='role_transferred'", (directive['id'],)).fetchone()
    assert json.loads(history[0]) == {'source_role_id': first.id, 'target_role_id': merged.id}
    with pytest.raises(PermissionError):
        service.checkpoint(execution.id, appointment.token, {'overwrite': True})
    current = service.acquire(agent.id, merged.id)
    resumed = service.claim(current.id, current.token, original.id)
    assert resumed.checkpoint['next'] == 'Continue existing deliverables'


def test_split_requires_explicit_complete_record_assignment_without_broadcast(world):
    platform, service, evolution, org, workspace, first, _, _ = world
    left = task(service, first, workspace, 'Research task')
    right = task(service, first, workspace, 'Execution task')
    left_memory = service.remember(org.id, 'role', first.id, 'Research knowledge', 'research:001')
    right_memory = service.remember(org.id, 'role', first.id, 'Execution knowledge', 'execution:001')
    directive = service.intake(org.id, 'Avoid research overfitting', 'human-2', intent='directive', role_id=first.id)
    message = service.send(org.id, first.id, 'Execution contract', task_id=right.id, slice_id=right.slice_id)
    mapping = {identity: 'Research Split' for identities in evolution.inventory(first.id).values() for identity in identities}
    mapping.update({right.id: 'Execution Split', right_memory.id: 'Execution Split', message.id: 'Execution Split'})
    assert mapping[left.id] == mapping[left_memory.id] == mapping[directive['id']] == 'Research Split'
    result = evolution.split(first.id, [{'name': 'Research Split'}, {'name': 'Execution Split'}], mapping)
    roles = {role.name: role for role in result['roles']}
    assert platform.tasks.get(left.id).owner_role_id == roles['Research Split'].id
    assert platform.tasks.get(right.id).owner_role_id == roles['Execution Split'].id
    assert [item.id for item in service.memories(org.id, 'role', roles['Research Split'].id)] == [left_memory.id]
    assert [item.id for item in service.memories(org.id, 'role', roles['Execution Split'].id)] == [right_memory.id]
    assert not service.memories(org.id, 'role', first.id)
    assert [item.id for item in service.inbox(roles['Execution Split'].id, right.slice_id)] == [message.id]
    assert service.get_role(first.id).status == 'archived'


def test_split_conflicting_task_message_assignment_rolls_back_everything(world):
    platform, service, evolution, org, workspace, first, _, _ = world
    original = task(service, first, workspace)
    message = service.send(org.id, first.id, 'Follow the task only', task_id=original.id, slice_id=original.slice_id)
    agent = service.register(org.id, workspace.id, 'fixture-runtime')
    appointment = service.acquire(agent.id, first.id)
    before = len(service.roles(org.id))
    with pytest.raises(ValueError, match='must follow task ownership'):
        evolution.split(first.id, [{'name': 'A'}, {'name': 'B'}], {original.id: 'A', message.id: 'B'})
    assert len(service.roles(org.id)) == before
    assert service.get_role(first.id).status == 'active'
    assert platform.tasks.get(original.id).owner_role_id == first.id
    assert service.heartbeat(appointment.id, appointment.token).status == 'active'


def test_split_missing_knowledge_cannot_archive_source(world):
    _, service, evolution, org, workspace, first, _, _ = world
    original = task(service, first, workspace)
    memory = service.remember(org.id, 'role', first.id, 'Knowledge must not be omitted', 'knowledge:001')
    with pytest.raises(ValueError, match='exactly cover'):
        evolution.split(first.id, [{'name': 'A'}, {'name': 'B'}], {original.id: 'A'})
    assert service.get_role(first.id).status == 'active'
    assert [item.id for item in service.memories(org.id, 'role', first.id)] == [memory.id]


def test_merge_unknown_internal_resources_fences_old_writer_and_blocks_takeover(world):
    _, service, evolution, org, workspace, first, second, _ = world
    original = task(service, first, workspace)
    agent = service.register(org.id, workspace.id, 'fixture-runtime')
    appointment = service.acquire(agent.id, first.id)
    execution = service.claim(appointment.id, appointment.token, original.id)
    internal = service.internal(execution.id, appointment.token, 'native-child')
    merged = evolution.merge([first.id, second.id], 'Stream')
    assert merged['cleanup_unknown'] == 1
    assert service.get_execution(execution.id).cleanup == 'unknown'
    with pytest.raises(PermissionError):
        service.finish_internal(internal['id'], appointment.token, {'done': True})
    replacement = service.register(org.id, workspace.id, 'fixture-runtime')
    new_appointment = service.acquire(replacement.id, merged['role'].id)
    with pytest.raises(ValueError, match='old resources remain uncleaned'):
        service.claim(new_appointment.id, new_appointment.token, original.id)


def test_resize_preserves_current_seats_and_does_not_evict_arbitrarily(world):
    _, service, evolution, org, workspace, first, _, _ = world
    one = service.register(org.id, workspace.id, 'fixture-runtime')
    two = service.register(org.id, workspace.id, 'fixture-runtime')
    original = service.acquire(one.id, first.id)
    assert evolution.resize(first.id, 2).capacity == 2
    additional = service.acquire(two.id, first.id)
    with pytest.raises(ValueError, match='explicitly revoke'):
        evolution.resize(first.id, 1)
    assert service.heartbeat(original.id, original.token).status == 'active'
    assert service.heartbeat(additional.id, additional.token).status == 'active'
    service.release(additional.id, additional.token)
    assert evolution.resize(first.id, 1).capacity == 1


@pytest.mark.parametrize('kind', ['temporary', 'persistent'])
def test_archive_organization_keeps_tasks_memory_and_source_and_stops_appointments(world, kind):
    platform, service, evolution, _, workspace, _, _, source = world
    org = service.create('Archived organization ' + kind, kind=kind, workspace_id=workspace.id)
    role = service.create_role(org.id, 'Owner')
    original = task(service, role, workspace)
    memory = service.remember(org.id, 'role', role.id, 'Long-term knowledge', 'knowledge:001')
    agent = service.register(org.id, workspace.id, 'fixture-runtime')
    appointment = service.acquire(agent.id, role.id)
    execution = service.claim(appointment.id, appointment.token, original.id)
    result = evolution.archive(org.id)
    assert result['organization'].status == 'archived'
    assert result['source_deleted'] is False and result['work_deleted'] is False
    assert source.read_text() == 'User deliverable; do not delete'
    assert platform.tasks.get(original.id).status == 'interrupted'
    assert service.get_execution(execution.id).status == 'interrupted'
    assert service.memories(org.id, 'role', role.id)[0].id == memory.id
    with pytest.raises(PermissionError):
        service.heartbeat(appointment.id, appointment.token)
    with pytest.raises(ValueError, match='archived'):
        service.acquire(agent.id, role.id)


def test_merge_cross_organization_or_duplicate_names_does_not_revoke_valid_seats(world):
    _, service, evolution, _, workspace, first, second, _ = world
    other_org = service.create('Other organization', workspace_id=workspace.id)
    other_role = service.create_role(other_org.id, 'Other')
    with pytest.raises(ValueError, match='same organization'):
        evolution.merge([first.id, other_role.id], 'New')
    org = service.get_role(first.id).organization_id
    agent = service.register(org, workspace.id, 'fixture-runtime')
    appointment = service.acquire(agent.id, first.id)
    with pytest.raises(ValueError, match='already exists'):
        evolution.merge([first.id, second.id], second.name)
    assert service.heartbeat(appointment.id, appointment.token).status == 'active'


def test_transfer_inherits_capability_requirements_and_existing_knowledge(world):
    platform, service, evolution, org, workspace, first, second, _ = world
    protected = service.create_role(org.id, 'Specialist', requirements=('mathematics',))
    original = task(service, protected, workspace)
    inherited = service.remember(org.id, 'role', protected.id, 'Specialist knowledge', 'math:001')
    existing = service.remember(org.id, 'role', second.id, 'Delivery knowledge', 'delivery:001')
    result = evolution.transfer(protected.id, second.id)
    assert result['role'].requirements == ('mathematics',)
    assert platform.tasks.get(original.id).owner_role_id == second.id
    assert {item.id for item in service.memories(org.id, 'role', second.id)} == {inherited.id, existing.id}
    agent = service.register(org.id, workspace.id, 'fixture-runtime')
    with pytest.raises(ValueError, match='capabilities do not meet role requirements'):
        service.acquire(agent.id, second.id)
    assert service.get_role(first.id).status == 'active'


def test_evolution_preserves_full_role_definitions_and_requires_explicit_split_boundaries(world):
    _, service, evolution, _, _, first, second, _ = world
    service.configure_role(first.id, responsibilities=('feature-research',), authority=('research-method',), scope=('research',), interfaces=('experiment-results',))
    service.configure_role(second.id, responsibilities=('delivery',), authority=('delivery-design',), scope=('src',), interfaces=('runtime-service',))
    merged = evolution.merge([first.id, second.id], 'Combined')['role']
    assert merged.responsibilities == ('delivery', 'feature-research')
    assert merged.authority == ('delivery-design', 'research-method')
    assert merged.scope == ('research', 'src')
    assert merged.interfaces == ('experiment-results', 'runtime-service')
    with pytest.raises(ValueError, match='must explicitly define'):
        evolution.split(merged.id, [{'name': 'A'}, {'name': 'B'}], {})
    assert service.get_role(merged.id).status == 'active'
    result = evolution.split(merged.id, [
        {'name': 'Research Again', 'responsibilities': ['feature-research'], 'authority': ['research-method'], 'scope': ['research'], 'interfaces': ['experiment-results']},
        {'name': 'Delivery Again', 'responsibilities': ['delivery'], 'authority': ['delivery-design'], 'scope': ['src'], 'interfaces': ['runtime-service']},
    ], {})
    roles = {role.name: role for role in result['roles']}
    assert roles['Research Again'].authority == ('research-method',)
    assert roles['Delivery Again'].authority == ('delivery-design',)
    assert service.get_role(merged.id).authority == ('delivery-design', 'research-method')


def test_metrics_suggestions_use_real_records_without_automatic_reorganization(world):
    platform, service, evolution, org, workspace, first, _, _ = world
    original = task(service, first, workspace)
    service.send(org.id, first.id, 'Interface requires collaboration', mode='collaboration')
    before = platform.store.connection.execute('SELECT count(*) FROM events').fetchone()[0]
    metrics = evolution.metrics(org.id)
    role = next(item for item in metrics['roles'] if item['role_id'] == first.id)
    assert role['tasks'] == {'ready': 1}
    assert role['incoming_messages'] == {'collaboration': 1}
    assert role['execution_outcomes'] == {}
    assert metrics['cost'] is None and metrics['cost_status'] == 'not_measured'
    suggestions = evolution.suggest(org.id)
    assert {item['kind'] for item in suggestions['suggestions']} == {'assign_vacant_role', 'inspect_service_boundary'}
    assert suggestions['automatic_changes'] is False
    assert platform.store.connection.execute('SELECT count(*) FROM events').fetchone()[0] == before
    assert platform.tasks.get(original.id).owner_role_id == first.id


def semantic_map_fixture(platform, workspace):
    """Scan an actual temporary project and attach clearly labeled model-output fixtures without executing models."""
    from pathlib import Path
    root = Path(workspace.root)
    for folder in ('research', 'execution'):
        (root / folder).mkdir()
        (root / folder / 'module.py').write_text('def work():\n    return 1\n')
    document = platform.scan(workspace.id)
    document['semantic'].update(model_understanding='analyzed', global_architecture={'input_revision': 'synthetic-semantic-fixture'}, areas=[{
        'id': 'area_stream', 'name': 'Strategy Value Stream', 'responsibility': 'Continuing responsibility for research and execution value streams',
        'region_ids': [row['id'] for row in document['physical']['regions']],
        'source_paths': [row['path'] for row in document['physical']['files']],
        'evidence': 'model_inference', 'runtime_verified': False,
    }])
    with platform.store.transaction() as db:
        db.execute('UPDATE project_maps SET payload_json=? WHERE workspace_id=?', (json.dumps(document), workspace.id))
    return document


def test_role_proposals_consume_persisted_semantic_value_stream_not_directories(world):
    platform, service, evolution, org, workspace, _, _, _ = world
    document = semantic_map_fixture(platform, workspace)
    before = len(service.roles(org.id))
    plan = evolution.propose_roles(org.id, workspace.id)
    assert plan['status'] == 'proposed'
    assert plan['needs_human_confirmation'] is True and plan['automatic_changes'] is False
    assert len(document['physical']['regions']) >= 2
    assert len(plan['proposals']) == 1
    proposal = plan['proposals'][0]
    assert proposal['evidence'] == 'model_inference'
    assert len(proposal['source_refs']['region_ids']) >= 2
    assert proposal['source_refs']['area_ids'] == ['area_stream']
    assert len(service.roles(org.id)) == before
    with pytest.raises(ValueError, match='explicit'):
        evolution.apply_role_proposals(org.id, workspace.id, plan['proposals'])
    with pytest.raises(ValueError, match='explicit'):
        evolution.apply_role_proposals(org.id, workspace.id, plan['proposals'], confirmed=1)
    result = evolution.apply_role_proposals(org.id, workspace.id, plan['proposals'], confirmed=True)
    assert len(result['roles']) == 1 and result['automatic_changes'] is False
    role = result['roles'][0]
    assert role.responsibilities == ('Continuing responsibility for research and execution value streams',)
    assert set(role.scope) == {row['path'] for row in document['physical']['files']}
    assert role.authority == ()


def test_role_proposals_without_semantics_remain_unknown_and_minimal(world):
    platform, service, evolution, org, workspace, _, _, _ = world
    platform.scan(workspace.id)
    plan = evolution.propose_roles(org.id, workspace.id)
    assert plan['status'] == 'unknown'
    assert len(plan['proposals']) == 1
    proposal = plan['proposals'][0]
    assert proposal['name'] == 'Generalist' and proposal['evidence'] == 'unknown'
    assert proposal['source_refs']['area_ids'] == []
    assert proposal['scope'] == []
    assert proposal['needs_human_confirmation'] is True
    result = evolution.apply_role_proposals(org.id, workspace.id, plan['proposals'], confirmed=True)
    assert result['roles'][0].name == 'Generalist'
    assert len(service.roles(org.id)) == 3


def test_role_proposal_apply_rejects_foreign_stale_sources_and_rolls_back_entire_batch(world):
    platform, service, evolution, org, workspace, first, _, _ = world
    document = semantic_map_fixture(platform, workspace)
    proposal = evolution.propose_roles(org.id, workspace.id)['proposals'][0]
    foreign = deepcopy(proposal)
    foreign['source_refs']['workspace_id'] = 'another-workspace'
    with pytest.raises(ValueError, match='provenance'):
        evolution.apply_role_proposals(org.id, workspace.id, [foreign], confirmed=True)
    another = service.create('Another organization', workspace_id=workspace.id)
    with pytest.raises(ValueError, match='provenance'):
        evolution.apply_role_proposals(another.id, workspace.id, [proposal], confirmed=True)
    valid = deepcopy(proposal)
    valid['name'] = 'Must Roll Back'
    conflicting = deepcopy(proposal)
    conflicting['name'] = first.name
    with pytest.raises(ValueError, match='already exists'):
        evolution.apply_role_proposals(org.id, workspace.id, [valid, conflicting], confirmed=True)
    assert len(service.roles(org.id)) == 2
    # Semantic responsibility changes invalidate prior proposals even when file revision/generation time remain unchanged.
    document['semantic']['areas'][0]['responsibility'] = 'New responsibility awaiting human confirmation'
    with platform.store.transaction() as db:
        db.execute('UPDATE project_maps SET payload_json=? WHERE workspace_id=?', (json.dumps(document), workspace.id))
    with pytest.raises(ValueError, match='stale'):
        evolution.apply_role_proposals(org.id, workspace.id, [proposal], confirmed=True)
    assert len(service.roles(org.id)) == 2


def test_evolution_fences_switching_reservations_and_counts_them_for_capacity(world):
    _, service, evolution, org, workspace, first, second, _ = world
    evolution.resize(second.id, 2)
    agent = service.register(org.id, workspace.id, 'fixture-runtime')
    appointment = service.acquire(agent.id, first.id)
    original = task(service, first, workspace)
    execution = service.claim(appointment.id, appointment.token, original.id)
    service.internal(execution.id, appointment.token, 'unknown-child')
    switching = service.switch(agent.id, second.id)
    assert switching.status == 'switching'
    other = service.register(org.id, workspace.id, 'fixture-runtime')
    active = service.acquire(other.id, second.id)
    target_metrics = next(item for item in evolution.metrics(org.id)['roles'] if item['role_id'] == second.id)
    assert target_metrics['active_appointments'] == 1
    assert target_metrics['reserved_appointments'] == 1
    with pytest.raises(ValueError, match='explicitly revoke'):
        evolution.resize(second.id, 1)
    merged = evolution.merge([first.id, second.id], 'After Switch')
    assert merged['cleanup_unknown'] == 1
    assert service.get_appointment(switching.id).status == 'revoked'
    assert service.get_appointment(active.id).status == 'revoked'
    assert service.get_execution(execution.id).cleanup == 'unknown'
    with pytest.raises(PermissionError):
        service.heartbeat(switching.id, switching.token)
