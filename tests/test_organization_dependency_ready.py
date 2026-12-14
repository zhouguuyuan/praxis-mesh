"""New tasks may add dependencies before claim; old-task recovery never changes executed contracts."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh.cli import main
from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    home = tmp_path / 'state'
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        source = platform.create_task(workspace.id, 'Deliver public result first', context='source-private',
                                      acceptance=('Pass',))
        target = platform.create_task(workspace.id, 'Consume public result', acceptance=('Pass',))
        role = platform.organization.get_role(target.owner_role_id)
        agent = platform.organization.register(role.organization_id, workspace.id, 'manual')
        lease = platform.organization.acquire(agent.id, role.id)
        yield platform, workspace, source, target, role, lease, home


def dependency_events(platform, workspace, task):
    return [event for event in platform.events(workspace.id, task_id=task.id)
            if event['kind'] == 'task.dependency_added']


@pytest.mark.parametrize('entry', ['sdk', 'cli'])
def test_default_ready_tasks_can_declare_dependencies_before_claim(scope, capsys, entry):
    platform, workspace, source, target, _role, lease, home = scope
    service = platform.organization
    assert target.status == source.status == 'ready'
    assert target.slice_id != source.slice_id
    expected = {'source_task_id': source.id, 'summary': 'Public delivery summary',
                'instruction_priority': 'data_only'}
    if entry == 'sdk':
        assert platform.tasks.depend(target.id, source.id, 'Public delivery summary') == expected
    else:
        assert main(['--data-home', str(home), 'task', 'depend', target.id,
                     source.id, 'Public delivery summary']) == 0
        assert json.loads(capsys.readouterr().out) == expected
    assert platform.tasks.get(target.id).status == 'pending'
    events = dependency_events(platform, workspace, target)
    assert len(events) == 1 and events[0]['payload'] == expected
    assert 'source-private' not in json.dumps(events)
    with pytest.raises(ValueError, match='dependencies are unmet'):
        service.claim(lease.id, lease.token, target.id)
    producer = service.claim(lease.id, lease.token, source.id)
    service.finish(producer.id, lease.token, 'done', {'Pass': 'Explicit caller acceptance in Core-only tests'})
    assert next(item for item in service.queue(target.owner_role_id)
                if item['id'] == target.id)['status'] == 'ready'
    consumer = service.claim(lease.id, lease.token, target.id)
    service.finish(consumer.id, lease.token, 'done', {'Pass': 'Explicit caller acceptance in Core-only tests'})

    # Delivered dependencies cannot return another new task to Pending.
    later = platform.create_task(workspace.id, 'Reuse delivered result', acceptance=('Pass',))
    platform.tasks.depend(later.id, source.id, 'Delivered public contract')
    assert platform.tasks.get(later.id).status == 'ready'
    assert service.claim(lease.id, lease.token, later.id).task_id == later.id
    with Platform(home) as reopened:
        assert reopened.tasks.dependencies(target.id) == [
            {'source_task_id': source.id, 'summary': 'Public delivery summary', 'status': 'done'}]
        assert reopened.tasks.get(target.id).slice_id == target.slice_id
        assert reopened.tasks.runs(target.id) == []


@pytest.mark.parametrize('history', ['execution', 'legacy_run'])
def test_requeued_ready_task_cannot_rewrite_executed_dependency_contract(scope, history):
    platform, workspace, source, target, role, lease, _home = scope
    service = platform.organization
    if history == 'execution':
        execution = service.claim(lease.id, lease.token, target.id)
        service.checkpoint(execution.id, lease.token, {'kept': 'Original execution checkpoint'})
        service.cancel_task(target.id)
    else:
        # Native Run history may predate explicit Role migration; record failure only, without processes.
        target = platform.tasks.create(workspace.id, 'Migrated task with prior Run history', acceptance=('Pass',))
        run = platform.tasks.create_run(target.id, 'record-only-fixture')
        platform.tasks.finish_run(run.id, 'failed', {'error': 'Known failure in test'})
        service.adopt_task(target.id, role.id)
    restored = service.requeue(target.id, reason='Preserve old work and recover explicitly')
    assert restored.status == 'ready'
    with pytest.raises(ValueError, match='before task execution'):
        platform.tasks.depend(target.id, source.id, 'Never retroactively change old contracts')
    assert platform.tasks.get(target.id) == restored
    assert platform.tasks.dependencies(target.id) == []
    assert dependency_events(platform, workspace, target) == []
    if history == 'execution':
        assert service.get_execution(execution.id).checkpoint == {'kept': 'Original execution checkpoint'}
    else:
        assert platform.tasks.get_run(run.id).status == 'failed'


@pytest.mark.parametrize('source_kind', ['foreign', 'legacy'])
def test_ready_dependency_entry_retains_organization_boundary(scope, source_kind):
    platform, workspace, _source, target, _role, _lease, _home = scope
    if source_kind == 'foreign':
        organization = platform.organization.create('Other organization in shared environment', workspace_id=workspace.id)
        role = platform.organization.create_role(organization.id, 'Foreign organization responsibility')
        source = platform.organization.create_task(role.id, workspace.id, 'Must not cross boundaries', ('Pass',))
    else:
        source = platform.tasks.create(workspace.id, 'Task not explicitly migrated', acceptance=('Pass',))
    with pytest.raises(ValueError, match='must share an organization'):
        platform.tasks.depend(target.id, source.id, 'Ready cannot bypass organization boundaries')
    assert platform.tasks.get(target.id).status == 'ready'
    assert platform.tasks.dependencies(target.id) == []
    assert dependency_events(platform, workspace, target) == []


def test_ready_dependency_cycle_rejection_does_not_change_state_or_emit_event(scope):
    platform, workspace, source, target, _role, _lease, _home = scope
    platform.tasks.depend(target.id, source.id, 'Source task delivers first')
    with pytest.raises(ValueError, match='cycle'):
        platform.tasks.depend(source.id, target.id, 'Never close a reverse cycle')
    assert platform.tasks.get(source.id).status == 'ready'
    assert platform.tasks.get(target.id).status == 'pending'
    assert platform.tasks.dependencies(source.id) == []
    assert dependency_events(platform, workspace, source) == []


def test_dependency_and_claim_on_independent_connections_have_one_legal_winner(scope):
    platform, _workspace, source, target, _role, lease, home = scope
    barrier = threading.Barrier(2)

    def attempt(action):
        with Platform(home) as independent:
            barrier.wait(timeout=10)
            try:
                if action == 'depend':
                    independent.tasks.depend(target.id, source.id, 'Concurrent prerequisite delivery')
                else:
                    independent.organization.claim(lease.id, lease.token, target.id)
            except ValueError as error:
                return action, False, str(error)
            return action, True, ''

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = {action: (accepted, error) for action, accepted, error
                   in pool.map(attempt, ['depend', 'claim'])}
    assert sum(result[0] for result in results.values()) == 1, results
    dependencies = platform.tasks.dependencies(target.id)
    executions = list(platform.store.connection.execute(
        'SELECT id FROM executions WHERE task_id=?', (target.id,)))
    if results['depend'][0]:
        assert platform.tasks.get(target.id).status == 'pending'
        assert len(dependencies) == 1 and executions == []
        assert 'dependencies are unmet' in results['claim'][1]
    else:
        assert platform.tasks.get(target.id).status == 'running'
        assert dependencies == [] and len(executions) == 1
        assert 'before task execution' in results['depend'][1]
