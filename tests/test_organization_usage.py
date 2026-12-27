"""Receipt-derived resource ownership: synthetic field tests and actual local subprocess consumption."""
import json
import sys

import pytest

from praxismesh.core.store import encode
from praxismesh.organization_usage import organization_usage
from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.fixture
def world(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    with Platform(tmp_path / 'state') as platform:
        workspace = platform.workspaces.attach(root)
        service = platform.organization
        org = service.create('Synthetic resource receipt test', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Ongoing responsibility')
        agent = service.register(org.id, workspace.id, 'claude-code', model='requested-not-served')
        yield platform, service, workspace, org, role, agent


def recorded(world, receipt, *, task=None, internal=None, included=False):
    """Persist field-test receipts only, not claims of model/business acceptance."""
    platform, service, workspace, _, role, agent = world
    lease = service.acquire(agent.id, role.id)
    task = task or service.create_task(role.id, workspace.id, 'Synthetic receipt scope verification', ['Actual business acceptance not performed'])
    execution = service.claim(lease.id, lease.token, task.id)
    run = platform.tasks.create_run(task.id, 'claude-code', execution_id=execution.id, token=lease.token)
    if internal is not None:
        child = service.internal(execution.id, lease.token, 'synthetic-child-' + run.id)
        value = {'receipt': internal}
        if included:
            value['included_in_run_id'] = run.id
        service.finish_internal(child['id'], lease.token, value)
    platform.tasks.finish_run(run.id, 'unknown', {'receipt': receipt}, session_id=receipt.get('session_id'))
    with platform.store.transaction() as db:
        db.execute("UPDATE executions SET cleanup='confirmed' WHERE id=?", (execution.id,))
    service.release(lease.id, lease.token)
    return task, execution, run


def test_canonical_token_fields_win_over_mixed_camelcase_aliases(world):
    _, service, _, org, _, _ = world
    recorded(world, {'usage': {'input_tokens': 10, 'inputTokens': 7,
                              'output_tokens': 3, 'outputTokens': 5}})
    usage = organization_usage(service, org.id)
    assert usage['reported_tokens'] == {'input_tokens': 10, 'output_tokens': 3}


def test_independent_receipts_attribute_internal_work_without_registering_agents(world):
    platform, service, _, org, role, agent = world
    task, _, _ = recorded(world, {'cost_usd': 1.25, 'usage': {'input_tokens': 10, 'output_tokens': 4}},
                          internal={'cost_usd': 0.5, 'usage': {'input_tokens': 3, 'output_tokens': 2}})
    events = platform.store.connection.execute('SELECT count(*) FROM events').fetchone()[0]
    metrics = platform.organization_evolution.metrics(org.id)
    usage = metrics['usage']
    assert metrics['cost'] == 1.75 and usage['cost_usd'] == 1.75
    assert usage['reported_tokens'] == {'input_tokens': 13, 'output_tokens': 6}
    assert usage['billing_verified'] is False
    assert usage['agents'][0]['agent_id'] == agent.id
    assert usage['roles'][0]['role_id'] == role.id
    assert usage['tasks'][0]['task_id'] == task.id
    assert all(row['agent_id'] == agent.id and row['role_id'] == role.id for row in usage['receipts'])
    assert all(row['served_model'] is None and row['requested_model'] is None for row in usage['receipts'])
    assert len(service.agents(org.id)) == 1
    assert platform.store.connection.execute('SELECT count(*) FROM events').fetchone()[0] == events
    assert json.loads(json.dumps(usage)) == usage


def test_missing_usage_and_cost_are_not_free_and_acp_context_is_not_token_spend(world):
    platform, _, _, org, _, _ = world
    assert platform.organization_evolution.metrics(org.id)['cost'] is None
    recorded(world, {'usage': {'used': 123, 'size': 200000, 'cost': {'amount': 4, 'currency': 'EUR'}}},
             internal={'usage': None})
    usage = organization_usage(world[1], org.id)
    assert usage['cost_usd'] is None and usage['reported_cost_usd'] is None
    assert usage['cost_status'] == 'not_measured'
    assert usage['missing_cost_receipts'] == 2
    assert usage['reported_tokens'] == {} and usage['token_status'] == 'not_measured'


def test_seatmux_reported_total_thought_and_cache_fields_are_preserved_without_inference(world):
    # Field shapes follow actual native receipts; values are synthetic, not copied sessions/business data.
    reported = {'input_tokens': 10, 'output_tokens': 3, 'total_tokens': 99,
                'thought_tokens': 2, 'cached_read_tokens': 80, 'cached_write_tokens': 0}
    recorded(world, {'usage': reported})
    usage = world[0].organization_evolution.metrics(world[3].id)['usage']
    assert usage['reported_tokens'] == reported
    assert usage['receipts'][0]['usage'] == reported
    assert usage['cost_usd'] is None and usage['reported_cost_usd'] is None
    assert usage['cost_status'] == 'not_measured' and usage['billing_verified'] is False
    for key in ('agents', 'roles', 'tasks'):
        assert usage[key][0]['reported_tokens'] == reported


def test_parent_native_tree_and_internal_overlap_remains_unknown(world):
    recorded(world, {'session_id': 'native', 'total_cost_usd': 2,
                     'modelUsage': {'model': {'inputTokens': 100, 'outputTokens': 20}},
                     'usage': {'input_tokens': 80, 'output_tokens': 12}},
             internal={'cost_usd': 0.4, 'usage': {'input_tokens': 20, 'output_tokens': 8}})
    usage = organization_usage(world[1], world[3].id)
    assert usage['cost_usd'] is None and usage['cost_status'] == 'partial'
    assert usage['reported_cost_usd'] == 2
    assert usage['reported_tokens'] == {'input_tokens': 100, 'output_tokens': 20}
    assert usage['token_status'] == 'partial'
    child = next(row for row in usage['receipts'] if row['source'] == 'internal')
    assert child['cost_usd'] == 0.4 and child['cost_contribution_usd'] is None
    assert 'cost_overlap_unknown' in child['issues'] and 'token_overlap_unknown' in child['issues']


def test_explicit_inclusive_parent_does_not_double_count_native_child(world):
    recorded(world, {'session_id': 'native', 'total_cost_usd': 2,
                     'modelUsage': {'model': {'inputTokens': 100, 'outputTokens': 20}}},
             internal={'cost_usd': 0.4, 'usage': {'input_tokens': 20, 'output_tokens': 8}}, included=True)
    usage = organization_usage(world[1], world[3].id)
    assert usage['cost_usd'] == 2 and usage['reported_tokens']['input_tokens'] == 100
    assert usage['cost_kind'] == 'client_estimate' and usage['billing_verified'] is False
    child = next(row for row in usage['receipts'] if row['source'] == 'internal')
    assert child['cost_usd'] == 0.4 and child['cost_contribution_usd'] == 0


def test_resumed_cumulative_session_uses_deltas_and_historical_appointment(world):
    platform, service, _, org, first_role, agent = world
    task, _, _ = recorded(world, {'session_id': 'resumed', 'total_cost_usd': 2,
                                  'modelUsage': {'model': {'inputTokens': 100, 'outputTokens': 20}}})
    target = service.create_role(org.id, 'New responsibility')
    platform.organization_evolution.transfer(first_role.id, target.id)
    current_world = (*world[:4], target, agent)
    recorded(current_world, {'session_id': 'resumed', 'total_cost_usd': 3,
                             'modelUsage': {'model': {'inputTokens': 150, 'outputTokens': 30}}}, task=task)
    usage = platform.organization_evolution.metrics(org.id)['usage']
    assert usage['cost_usd'] == 3 and usage['reported_tokens']['input_tokens'] == 150
    roles = {row['role_id']: row for row in usage['roles']}
    assert roles[first_role.id]['cost_usd'] == 2 and roles[target.id]['cost_usd'] == 1
    assert roles[first_role.id]['reported_tokens']['input_tokens'] == 100
    assert roles[target.id]['reported_tokens']['input_tokens'] == 50
    assert service.get_role(first_role.id).status == 'archived'
    assert platform.tasks.get(task.id).owner_role_id == target.id
    assert usage['tasks'][0]['cost_usd'] == 3


@pytest.mark.parametrize('value', [None, True, -1, float('inf'), float('nan'), '1.2'])
def test_invalid_cost_never_becomes_money(world, value):
    recorded(world, {'cost_usd': value, 'usage': {'input_tokens': True, 'output_tokens': -1}})
    usage = organization_usage(world[1], world[3].id)
    assert usage['cost_usd'] is None and usage['reported_tokens'] == {}


def test_cumulative_reset_or_error_zero_is_explicitly_incomplete(world):
    task, _, _ = recorded(world, {'session_id': 'reset', 'total_cost_usd': 2})
    recorded(world, {'session_id': 'reset', 'total_cost_usd': 1}, task=task)
    recorded(world, {'session_id': 'reset', 'total_cost_usd': 0, 'is_error': True}, task=task)
    usage = organization_usage(world[1], world[3].id)
    assert usage['cost_usd'] is None and usage['reported_cost_usd'] == 2
    issues = [issue for row in usage['receipts'] for issue in row['issues']]
    assert 'cumulative_cost_reset' in issues and 'error_receipt_zero_cost' in issues


def test_missing_cumulative_baseline_does_not_charge_earlier_work_to_successor(world):
    task, _, _ = recorded(world, {'session_id': 'gap', 'usage': {'input_tokens': 10}})
    recorded(world, {'session_id': 'gap', 'total_cost_usd': 2,
                     'modelUsage': {'model': {'inputTokens': 30}}}, task=task)
    usage = organization_usage(world[1], world[3].id)
    assert usage['cost_usd'] is None and usage['reported_cost_usd'] is None
    assert usage['reported_tokens'] == {'input_tokens': 10} and usage['token_status'] == 'partial'
    last = usage['receipts'][-1]
    assert last['cost_usd'] == 2 and last['cost_contribution_usd'] is None
    assert 'cumulative_cost_baseline_missing' in last['issues']
    assert 'cumulative_token_baseline_missing' in last['issues']


def test_adopted_legacy_cost_stays_unattributed_and_only_new_delta_belongs_to_role(world):
    platform, service, workspace, org, role, agent = world
    old_task = platform.tasks.create(workspace.id, 'Task with unknown historical identity', acceptance=['Human acceptance'])
    old_run = platform.tasks.create_run(old_task.id, 'claude-code')
    platform.tasks.finish_run(old_run.id, 'unknown', {'receipt': {'session_id': 'legacy', 'total_cost_usd': 2}},
                              session_id='legacy')
    service.adopt_task(old_task.id, role.id)
    recorded(world, {'session_id': 'legacy', 'total_cost_usd': 3}, task=old_task)
    usage = organization_usage(service, org.id)
    assert usage['cost_usd'] == 3
    historical = next(row for row in usage['receipts'] if row['run_id'] == old_run.id)
    assert historical['source'] == 'legacy_run' and historical['agent_id'] is None and historical['role_id'] is None
    roles = {row['role_id']: row for row in usage['roles']}
    assert roles[None]['cost_usd'] == 2 and roles[role.id]['cost_usd'] == 1
    assert next(row for row in usage['agents'] if row['agent_id'] == agent.id)['cost_usd'] == 1


def test_routing_operational_run_has_real_parent_and_is_deduplicated(world):
    platform, service, workspace, org, role, agent = world
    lease = service.acquire(agent.id, role.id)
    task = service.create_task(role.id, workspace.id, 'Parent task', ['Human acceptance'])
    execution = service.claim(lease.id, lease.token, task.id)
    tracking = platform.tasks.create(workspace.id, 'Synthetic semantic call', acceptance=['Semantic quality unverified'])
    run = platform.tasks.create_run(tracking.id, 'codex')
    platform.tasks.finish_run(run.id, 'unknown', {'receipt': {'cost_usd': 0.2, 'usage': {'input_tokens': 7}}})
    input_record = service.intake(org.id, 'Preserve original wording', 'usage-provenance')
    detail = {'task_id': tracking.id, 'run_id': run.id, 'parent_agent_id': agent.id,
              'parent_appointment_id': lease.id, 'parent_execution_id': execution.id}
    with platform.store.transaction() as db:
        for _ in range(2):
            db.execute("INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,'routing_runtime',?,?)",
                       (input_record['id'], encode(detail), service.clock()))
    usage = organization_usage(service, org.id)
    assert usage['receipt_count'] == 1 and usage['cost_usd'] == 0.2
    assert usage['receipts'][0]['task_id'] == task.id
    assert usage['agents'][0]['agent_id'] == agent.id and usage['roles'][0]['role_id'] == role.id
    other = service.create('Isolated organization', workspace_id=workspace.id)
    assert organization_usage(service, other.id)['receipt_count'] == 0


def test_real_local_runtime_receipt_flows_through_execution_to_metrics(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    native = tmp_path / 'synthetic-native'
    receipt = {'type': 'result', 'subtype': 'success', 'is_error': False,
               'session_id': 'real-process-test-only', 'total_cost_usd': 1.5,
               'modelUsage': {'synthetic-model': {'inputTokens': 12, 'outputTokens': 4}},
               'usage': {'input_tokens': 10, 'output_tokens': 3}}
    native.write_text('#!' + sys.executable + '\nimport json,sys\nfrom pathlib import Path\n'
                      'sys.stdin.read()\nPath("artifact.txt").write_text("preserved")\n'
                      'print(json.dumps(' + repr(receipt) + '),flush=True)\n')
    native.chmod(0o700)
    def factory(name, home, **options):
        return ClaudeCodeRuntime(home, executable=str(native))
    with Platform(tmp_path / 'state', runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(root)
        service = platform.organization
        org = service.create('Actual process, synthetic protocol', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Original responsibility')
        agent = service.register(org.id, workspace.id, 'claude-code', model='requested-only')
        lease = service.acquire(agent.id, role.id)
        task = service.create_task(role.id, workspace.id, 'Retain actual files', ['Human acceptance has not happened'])
        execution = service.claim(lease.id, lease.token, task.id)
        run = platform.run_execution(execution.id, lease.token)
        assert run.status == 'succeeded' and (root / 'artifact.txt').read_text() == 'preserved'
        service.switch(agent.id, service.create_role(org.id, 'Next responsibility').id)
        usage = platform.organization_evolution.metrics(org.id)['usage']
        assert usage['cost_usd'] == 1.5 and usage['reported_tokens'] == {'input_tokens': 12, 'output_tokens': 4}
        assert usage['agents'][0]['agent_id'] == agent.id and usage['roles'][0]['role_id'] == role.id
        assert usage['tasks'][0]['task_id'] == task.id and usage['receipts'][0]['run_id'] == run.id
        assert usage['receipts'][0]['served_model'] is None and usage['billing_verified'] is False
        assert platform.tasks.get(task.id).status != 'done'
        home, org_id = platform.store.home, org.id
    with Platform(home) as reopened:
        assert reopened.organization_evolution.metrics(org_id)['usage']['cost_usd'] == 1.5
        assert (root / 'artifact.txt').read_text() == 'preserved'
