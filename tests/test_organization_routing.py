"""Real temporary SQLite checks persist-first routing boundaries and cross-connection idempotency, without external models."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Lock

import pytest

from praxismesh.organization_routing import OrganizationRouter, ServiceRegistry
from praxismesh.sdk import Platform


@pytest.fixture
def organization(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'data') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        service = platform.organization
        org = service.create('Organization intake test', workspace_id=workspace.id)
        developer = service.create_role(org.id, 'Developer')
        researcher = service.create_role(org.id, 'Researcher', purpose='Research out-of-sample stability')
        agent = service.register(org.id, workspace.id, 'manual')
        service.acquire(agent.id, developer.id)
        yield platform, org, workspace, developer, researcher, agent


def route(intent, role_id=None, workspace_id=None, task_id=None, **extra):
    return {'schema': 'agentos.organization-route/1', 'intent': intent,
            'role_id': role_id, 'workspace_id': workspace_id,
            'task_id': task_id, 'ambiguous': False, **extra}


def test_unconfigured_semantics_preserves_original_without_making_work(organization):
    platform, org, _, _, researcher, agent = organization
    output = OrganizationRouter(platform.organization).receive(
        org.id, 'I think this structure is somewhat complex', 'uncertain', received_by=agent.id)
    assert output['status'] == 'unresolved'
    assert output['input']['content'] == 'I think this structure is somewhat complex'
    assert output['input']['received_by'] == agent.id
    assert platform.organization.queue(researcher.id) == []
    assert output['native_permissions_changed'] is False


def test_semantic_routing_persists_before_call_and_ignores_receivers_role(organization):
    platform, org, workspace, _, researcher, agent = organization
    calls = []

    def resolver(payload):
        records = platform.store.connection.execute('SELECT content FROM directives').fetchall()
        assert [row[0] for row in records] == ['Prioritize feature-stability research in future']
        assert payload['content'] == records[0][0]
        assert payload['output_schema']['additionalProperties'] is False
        calls.append(payload)
        return json.dumps(route('directive', researcher.id), ensure_ascii=False)

    router = OrganizationRouter(platform.organization, resolver)
    first = router.receive(org.id, 'Prioritize feature-stability research in future', 'directive', received_by=agent.id)
    second = router.receive(org.id, 'Prioritize feature-stability research in future', 'directive', received_by=agent.id)
    assert first == second
    assert len(calls) == 1
    assert first['input']['role_id'] == researcher.id
    assert len(platform.organization.inbox(researcher.id)) == 1
    task = platform.organization.create_task(researcher.id, workspace.id, 'Research', ['Reach a conclusion'])
    other = platform.organization.register(org.id, workspace.id, 'manual')
    appointment = platform.organization.acquire(other.id, researcher.id)
    execution = platform.organization.claim(appointment.id, appointment.token, task_id=task.id)
    context = platform.organization.build_context(execution.id, appointment.token)
    assert [item['content'] for item in context['directives']] == ['Prioritize feature-stability research in future']


@pytest.mark.parametrize('invalid', [
    'not json', '[]', '{"intent":"task","intent":"directive"}',
    {'intent': 'directive'},
    route('directive', ambiguous=True),
    route('directive', ambiguous='false'),
    route('directive', authority='administrator'),
    route('directive', arguments=[]),
    route('directive', query='x' * 401),
])
def test_invalid_or_ambiguous_semantics_remains_unresolved(organization, invalid):
    platform, org, _, _, researcher, _ = organization
    calls = []
    router = OrganizationRouter(platform.organization, lambda payload: calls.append(payload) or invalid)
    output = router.receive(org.id, 'Ownership is still unclear', 'uncertain')
    again = router.receive(org.id, 'Ownership is still unclear', 'uncertain')
    assert output == again
    assert output['status'] == 'unresolved'
    assert len(calls) == 1
    assert platform.organization.inbox(researcher.id) == []


def test_explicit_task_is_created_once_without_resolver(organization):
    platform, org, workspace, _, researcher, _ = organization
    router = OrganizationRouter(platform.organization, lambda payload: pytest.fail('Explicit intent makes no model call'))
    first = router.receive(org.id, 'Conduct research', 'task', intent='task', role_id=researcher.id, workspace_id=workspace.id)
    second = router.receive(org.id, 'Conduct research', 'task', intent='task', role_id=researcher.id, workspace_id=workspace.id)
    assert first == second
    tasks = platform.organization.queue(researcher.id)
    assert len(tasks) == 1 and first['input']['task_id'] == tasks[0]['id']
    with pytest.raises(ValueError):
        router.receive(org.id, 'Change to another goal', 'task', intent='task', role_id=researcher.id, workspace_id=workspace.id)
    with pytest.raises(ValueError):
        router.receive(org.id, 'Conduct research', 'task', intent='directive', role_id=researcher.id, workspace_id=workspace.id)


def test_question_uses_existing_knowledge_without_assistance(organization):
    platform, org, _, _, researcher, _ = organization
    memory = platform.organization.remember(org.id, 'role', researcher.id, 'Out-of-sample degradation is caused by data leakage', source='Verified experiment')
    router = OrganizationRouter(platform.organization, lambda payload: route('question', researcher.id, query='Data leakage'))
    result = router.receive(org.id, 'Why did out-of-sample performance degrade?', 'question')
    assert result['response']['status'] == 'knowledge'
    assert result['response']['knowledge'][0]['id'] == memory.id
    assert result['response']['appointments'] == []
    assert result['response']['runtime_liveness'] == 'not_probed'
    assert platform.organization.inbox(researcher.id) == []


def test_unknown_professional_question_is_queued_once_for_vacant_role(organization):
    platform, org, _, _, researcher, agent = organization
    router = OrganizationRouter(platform.organization)
    first = router.receive(org.id, 'Why is out-of-sample performance poor?', 'question', received_by=agent.id,
                           intent='question', role_id=researcher.id)
    second = router.receive(org.id, 'Why is out-of-sample performance poor?', 'question', received_by=agent.id,
                            intent='question', role_id=researcher.id)
    assert first == second
    assert first['response']['status'] == 'assistance_requested'
    task = platform.tasks.get(first['response']['task_id'])
    messages = platform.organization.inbox(researcher.id, slice_id=task.slice_id)
    assert len(messages) == 1
    assert messages[0].mode == 'assistance'
    assert messages[0].id == first['response']['message_id']
    assert messages[0].slice_id == task.slice_id


def test_registered_service_works_without_role_agent_and_never_replays(organization):
    platform, org, _, _, researcher, _ = organization
    services = ServiceRegistry()
    calls = []
    services.register(org.id, researcher.id, 'experiment-status', lambda args: calls.append(args) or {'status': 'ready'})
    router = OrganizationRouter(platform.organization,
                                lambda payload: route('question', researcher.id, service='experiment-status', arguments={'experiment': 'A'}),
                                services=services)
    first = router.receive(org.id, 'Is the experiment ready?', 'service')
    second = router.receive(org.id, 'Is the experiment ready?', 'service')
    assert first == second
    assert first['response']['output'] == {'status': 'ready'}
    assert calls == [{'experiment': 'A'}]
    assert platform.organization.inbox(researcher.id) == []


def test_model_routing_cannot_authorize_mutating_service(organization):
    platform, org, _, _, researcher, _ = organization
    services = ServiceRegistry()
    calls = []
    services.register(org.id, researcher.id, 'publish', lambda args: calls.append(args), read_only=False)
    router = OrganizationRouter(platform.organization,
                                lambda payload: route('question', researcher.id, service='publish'), services=services)
    with pytest.raises(PermissionError):
        router.receive(org.id, 'Publish', 'write')
    result = router.receive(org.id, 'Publish', 'write')
    assert result['error']['error_type'] == 'PermissionError'
    assert calls == []
    assert platform.organization.inbox(researcher.id) == []


def test_cross_organization_role_and_task_are_not_retrieved(organization):
    platform, org, workspace, _, researcher, _ = organization
    other = platform.organization.create('Another organization', workspace_id=workspace.id)
    foreign_role = platform.organization.create_role(other.id, 'Private')
    task = platform.organization.create_task(foreign_role.id, workspace.id, 'Secret goal', ['Preserve privacy'])
    router = OrganizationRouter(platform.organization, lambda payload: route('question', researcher.id, task_id=task.id))
    result = router.receive(org.id, 'Query tasks elsewhere', 'foreign')
    assert result['status'] == 'unresolved'
    assert result['response'] is None
    assert 'Secret goal' not in json.dumps(result, ensure_ascii=False)
    assert platform.organization.inbox(researcher.id) == []


def test_task_identity_derives_correct_role_without_changing_ownership(organization):
    platform, org, workspace, _, researcher, _ = organization
    task = platform.organization.create_task(researcher.id, workspace.id, 'Research in progress', ['Reach a conclusion'])
    router = OrganizationRouter(platform.organization, lambda payload: route('question', task_id=task.id))
    result = router.receive(org.id, 'How is this task going?', 'task-state')
    assert result['input']['task_id'] == task.id
    assert result['input']['role_id'] == researcher.id
    assert result['response']['tasks'] == [{'id': task.id, 'goal': task.goal, 'status': 'ready', 'priority': 0}]
    assert len(platform.organization.queue(researcher.id)) == 1
    worker = platform.organization.register(org.id, workspace.id, 'manual')
    appointment = platform.organization.acquire(worker.id, researcher.id)
    execution = platform.organization.claim(appointment.id, appointment.token, task_id=task.id)
    platform.organization.finish(execution.id, appointment.token, 'done',
                                 evidence={task.acceptance[0]: 'Test acceptance claim without a question reply'})
    # Completion without an actual reply must never invent an answer.
    assert router.response(result['input']['id'])['response']['status'] == 'assistance_requested'


def test_organization_directive_and_discussion_do_not_create_tasks(organization):
    platform, org, workspace, _, researcher, _ = organization
    router = OrganizationRouter(platform.organization)
    directive = router.receive(org.id, 'All research must address data leakage', 'org-rule', intent='directive')
    discussion = router.receive(org.id, 'Is this design too complex?', 'discussion', intent='discussion')
    assert directive['status'] == discussion['status'] == 'active'
    assert directive['input']['role_id'] is None
    assert platform.organization.queue(researcher.id) == []
    agent = platform.organization.register(org.id, workspace.id, 'manual')
    appointment = platform.organization.acquire(agent.id, researcher.id)
    task = platform.organization.create_task(researcher.id, workspace.id, 'Research', ['Conclusion'])
    execution = platform.organization.claim(appointment.id, appointment.token, task_id=task.id)
    context = platform.organization.build_context(execution.id, appointment.token)
    assert [item['id'] for item in context['directives']] == [directive['input']['id']]


def test_resolver_permission_denial_is_not_retried_or_leaked(organization):
    platform, org, _, _, researcher, _ = organization
    calls = []

    def denied(payload):
        calls.append(payload)
        raise PermissionError('private credential in provider error')

    router = OrganizationRouter(platform.organization, denied)
    with pytest.raises(PermissionError):
        router.receive(org.id, 'Semantic understanding required', 'denied')
    result = router.receive(org.id, 'Semantic understanding required', 'denied')
    assert result['status'] == 'unresolved'
    assert len(calls) == 1
    assert 'private credential' not in json.dumps(result)
    assert platform.organization.inbox(researcher.id) == []


def test_two_connections_route_one_input_without_duplicate_tasks(organization):
    platform, org, workspace, _, researcher, _ = organization
    home = platform.store.home
    calls, lock = [], Lock()

    def run(_):
        with Platform(home) as local:
            def resolver(payload):
                with lock:
                    calls.append(payload)
                return route('task', researcher.id, workspace.id)
            return OrganizationRouter(local.organization, resolver).receive(org.id, 'One-shot research goal', 'concurrent')

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run, range(2)))
    assert len({item['input']['id'] for item in results}) == 1
    assert len(calls) == 1
    tasks = platform.organization.queue(researcher.id)
    assert len(tasks) == 1
    assert platform.organization.inbox(researcher.id) == []
    messages = platform.organization.inbox(researcher.id, slice_id=tasks[0]['slice_id'])
    assert len(messages) == 1 and messages[0].task_id == tasks[0]['id']


@pytest.mark.parametrize('reserved', [False, True])
def test_status_question_returns_observed_state_without_specialist(organization, reserved):
    platform, org, workspace, _, researcher, _ = organization
    task = platform.organization.create_task(researcher.id, workspace.id, 'Queued goal', ['Produce a result'])
    if reserved:
        waiting = platform.organization.register(org.id, workspace.id, 'manual')
        appointment = platform.organization.acquire(waiting.id, researcher.id)
        with platform.store.transaction() as db:
            db.execute("UPDATE appointments SET status='switching' WHERE id=?", (appointment.id,))
    router = OrganizationRouter(platform.organization, lambda payload: route('question', researcher.id, question_kind='status'))
    output = router.receive(org.id, 'Current progress?', 'state')
    assert output['response']['status'] == 'state'
    assert output['response']['tasks'][0]['id'] == task.id
    assert output['response']['appointments'] == []
    reservations = output['response']['reserved_appointments']
    assert len(reservations) == int(reserved)
    if reserved:
        assert reservations[0]['agent_id'] == waiting.id
        assert reservations[0]['status'] == 'switching'
    assert platform.organization.inbox(researcher.id) == []


class RoutingRuntimeFixture:
    """Synthetic platform-wiring receipts, not proof of real models, subprocesses or read-only isolation."""

    def __init__(self, service, receipt, captured):
        self.service, self.receipt, self.captured = service, receipt, captured

    def capabilities(self):
        return {}

    def start(self, request):
        assert self.service.store.connection.execute('SELECT count(*) FROM directives').fetchone()[0] == 1
        assert request.access == 'read-only'
        self.captured.append(request)

    def resume(self, request):
        pytest.fail('Semantic routing must not implicitly resume sessions')

    def events(self, run_id):
        from praxismesh.runtime.process import RuntimeEvent
        if self.receipt is not None:
            yield RuntimeEvent('agent.turn_ended', self.receipt)

    def wait(self, run_id):
        from praxismesh.runtime.process import ProcessResult
        return ProcessResult(run_id, 0, 'fixture-session', '', '', '')

    def cancel(self, run_id):
        return False

    def close(self):
        pass


def runtime_router(organization, receipt, received_by=None):
    from praxismesh.organization_routing import RuntimeResolver
    platform, org, workspace, _, _, _ = organization
    captured = []
    with Platform(platform.store.home, runtime_factory=lambda name, home, **options: RoutingRuntimeFixture(platform.organization, receipt, captured)) as local:
        resolver = RuntimeResolver(local, workspace.id, 'claude-code', execute=True)
        result = OrganizationRouter(local.organization, resolver).receive(org.id, 'Interpret this input', 'runtime', received_by=received_by)
    return result, captured


def test_runtime_resolver_uses_existing_platform_and_preserves_unknown_provenance(organization):
    platform, _, _, developer, researcher, agent = organization
    receipt = {'type': 'result', 'subtype': 'success', 'is_error': False, 'permission_denials': [],
               'result': json.dumps(route('directive', researcher.id)), 'usage': {'input_tokens': 13}}
    result, captured = runtime_router(organization, receipt, received_by=agent.id)
    assert len(captured) == 1
    assert result['input']['role_id'] == researcher.id
    assert result['runtime']['parent_agent_id'] == agent.id
    assert result['runtime']['parent_role_id'] == developer.id
    assert result['runtime']['parent_appointment_id']
    assert result['runtime']['parent_execution_id'] is None
    assert result['runtime']['usage'] == {'input_tokens': 13}
    assert result['runtime']['served_model'] is None
    assert result['runtime']['requested_model'] is None
    task_id = result['runtime']['task_id']
    assert platform.tasks.get(task_id).status == 'awaiting_acceptance'
    assert platform.tasks.get_run(result['runtime']['run_id']).status == 'succeeded'


@pytest.mark.parametrize('receipt', [None,
    {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'not json'},
    {'type': 'result', 'subtype': 'error', 'is_error': True, 'result': '{}'},
])
def test_runtime_resolver_rejects_unknown_failed_or_invalid_output(organization, receipt):
    platform, _, _, _, researcher, _ = organization
    result, captured = runtime_router(organization, receipt)
    assert len(captured) == 1
    assert result['status'] == 'unresolved'
    assert result['error'] is not None
    assert result['runtime']['run_id']
    assert platform.organization.inbox(researcher.id) == []


def test_runtime_resolver_requires_execution_approval_without_creating_task(organization):
    from praxismesh.organization_routing import RuntimeResolver
    platform, org, workspace, _, _, _ = organization
    before = len(platform.tasks.list(workspace.id))
    with pytest.raises(PermissionError):
        RuntimeResolver(platform, workspace.id, 'claude-code')
    with pytest.raises(ValueError):
        RuntimeResolver(platform, workspace.id, 'claude-code', execute=True, runtime_options={'access': 'read-write'})
    with pytest.raises(ValueError):
        RuntimeResolver(platform, workspace.id, '', execute=True)
    assert len(platform.tasks.list(workspace.id)) == before
    assert OrganizationRouter(platform.organization).receive(org.id, 'Model calls are not approved', 'offline')['runtime'] is None


def test_parent_appointment_is_fenced_in_formal_resolution_transaction(organization, monkeypatch):
    from praxismesh.organization_routing import RuntimeResolver
    platform, org, workspace, _, researcher, agent = organization
    receipt = {'type': 'result', 'subtype': 'success', 'is_error': False,
               'result': json.dumps(route('directive', researcher.id))}
    with Platform(platform.store.home, runtime_factory=lambda name, home, **options: RoutingRuntimeFixture(platform.organization, receipt, [])) as local:
        resolve = local.organization.resolve_intake

        def lose_parent_between_parse_and_commit(identity, intent, **kwargs):
            assert kwargs['parent_appointment_id']
            local.organization.revoke(kwargs['parent_appointment_id'])
            return resolve(identity, intent, **kwargs)

        monkeypatch.setattr(local.organization, 'resolve_intake', lose_parent_between_parse_and_commit)
        resolver = RuntimeResolver(local, workspace.id, 'claude-code', execute=True)
        with pytest.raises(PermissionError):
            local.organization_router(resolver=resolver).receive(org.id, 'Formal cross-Role directive', 'fenced', received_by=agent.id)
    raw = platform.store.connection.execute("SELECT status FROM directives WHERE request_id='fenced'").fetchone()
    assert raw[0] == 'unresolved'
    assert platform.organization.inbox(researcher.id) == []


def test_unanswered_question_becomes_claimable_role_work_and_receives_sourced_reply(organization):
    platform, org, workspace, developer, _, receiver = organization
    service = platform.organization
    expert = service.create_role(org.id, 'Specialist assistance', requirements=('research',))
    question = platform.organization_router().receive(
        org.id, 'How should out-of-sample degradation be investigated?', 'professional-work', received_by=receiver.id,
        intent='question', role_id=expert.id,
    )
    assert question['response']['status'] == 'assistance_requested'
    task_id = question['response']['task_id']
    assert task_id and platform.tasks.get(task_id).owner_role_id == expert.id
    assert service.queue(expert.id)[0]['status'] == 'ready'
    selection = platform.organization_lifecycle.start(
        workspace.root, 'codex', org_id=org.id, capabilities=('research',),
    )
    assert selection.appointment.role_id == expert.id
    assert selection.execution.task_id == task_id
    assert platform.tasks.runs(task_id) == []  # Startup/claiming is not a model call.
    source = platform.store.home / 'research-fixture.txt'
    source.write_text('Test material: inspect temporal-split boundaries before deciding whether more model complexity is needed.')
    answer = source.read_text()
    assert 'temporal-split' in answer
    request_id = question['response']['message_id']
    with pytest.raises(PermissionError):
        service.reply(selection.execution.id, selection.execution.token - 1, request_id, 'Invalid generations cannot reply')
    foreign_role = service.send(org.id, developer.id, 'Request belonging to another Role', kind='request')
    foreign_slice = service.send(org.id, expert.id, 'Request belonging to another task slice', kind='request', slice_id='other-slice')
    for inaccessible in (foreign_role, foreign_slice):
        with pytest.raises(PermissionError):
            service.reply(selection.execution.id, selection.execution.token, inaccessible.id, 'Cross-boundary replies forbidden')
    assert next(item for item in service.inbox(expert.id, slice_id=platform.tasks.get(task_id).slice_id) if item.id == request_id).status == 'unread'
    reply = service.reply(selection.execution.id, selection.execution.token,
                          request_id, answer + ' Source:' + str(source))
    parent = next(item for item in service.inbox(expert.id, slice_id=platform.tasks.get(task_id).slice_id) if item.id == request_id)
    assert parent.status == 'handled'
    assert reply.reply_to == request_id
    task = platform.tasks.get(task_id)
    service.finish(selection.execution.id, selection.execution.token, 'done',
                   evidence={task.acceptance[0]: 'Read source material and saved a specialist reply ' + reply.id})
    assert platform.tasks.get(task_id).status == 'done'
    again = platform.organization_router().receive(
        org.id, 'How should out-of-sample degradation be investigated?', 'professional-work', received_by=receiver.id,
        intent='question', role_id=expert.id,
    )
    assert again['response']['task_id'] == task_id
    assert again['response']['status'] == 'answered'
    assert again['response']['replies'][0]['id'] == reply.id
    assert again['response']['replies'][0]['content'] == answer + ' Source:' + str(source)
    assert again['response']['replies'][0]['sender'] == selection.agent.id
    assert platform.organization_router().response(question['input']['id']) == again
    assert len(service.queue(expert.id)) == 1


def test_professional_question_with_ambiguous_workspace_preserves_assignment_need(organization):
    platform, org, workspace, _, researcher, _ = organization
    second_project = platform.store.home.parent / 'second-project'
    second_project.mkdir()
    second = platform.workspaces.attach(second_project)
    platform.organization.link_workspace(org.id, second.id)
    question = platform.organization_router().receive(
        org.id, 'Provide professional judgment', 'ambiguous-environment', intent='question', role_id=researcher.id,
    )
    assert question['response']['status'] == 'needs_assignment'
    assert question['response']['task_id'] is None
    assert question['input']['content'] == 'Provide professional judgment'
    assert platform.organization.queue(researcher.id) == []
    assert len(platform.organization.inbox(researcher.id)) == 1


@pytest.mark.parametrize('change', [
    {'targets': []}, {'targets': None},
    {'targets': [{'role_id': None, 'content': 'must not broadcast'}]},
    {'targets': [{'role_id': 'role-a', 'content': ' ', 'task_id': None}]},
    {'targets': [{'role_id': 'role-a', 'content': 'Content', 'authority': 'all'}]},
    {'targets': [{'role_id': 'role-a', 'content': 'Content', 'task_id': 12}]},
    {'targets': [{'role_id': 'role-a', 'content': 'A'}, {'role_id': 'role-a', 'content': 'B'}]},
    {'role_id': 'role-a'}, {'task_id': 'task-a'},
    {'intent': 'task'}, {'intent': 'question'}, {'service': 'unexpected'},
])
def test_multi_role_directive_rejects_invalid_scope_without_global_fallback(organization, change):
    platform, org, _, _, researcher, _ = organization
    resolved = route('directive', targets=[{'role_id': researcher.id, 'content': 'Explicit Role clause'}])
    resolved.update(change)
    router = OrganizationRouter(platform.organization, lambda payload: resolved)
    result = router.receive(org.id, 'Only selected responsibilities, never global broadcast', 'invalid-targets')
    assert result['status'] == 'unresolved'
    assert result['error']['phase'] == 'intent_resolution'
    assert result['input']['content'] == 'Only selected responsibilities, never global broadcast'
    assert platform.organization.inbox(researcher.id) == []


def test_multi_role_directive_parser_preserves_scoped_content_and_normalizes_optional_task():
    from praxismesh.organization_routing import _route
    body = '  Preserve Role-clause whitespace\n'
    result = _route(route('directive', targets=[{'role_id': 'role-a', 'content': body}]))
    assert result['role_id'] is None
    assert result['targets'] == [{'role_id': 'role-a', 'task_id': None, 'content': body}]


def test_assistance_producer_rechecks_parent_fence_after_formal_classification(organization, monkeypatch):
    from praxismesh.organization_routing import RuntimeResolver
    platform, org, workspace, _, researcher, agent = organization
    receipt = {'type': 'result', 'subtype': 'success', 'is_error': False,
               'result': json.dumps(route('question', researcher.id))}
    with Platform(platform.store.home, runtime_factory=lambda name, home, **options: RoutingRuntimeFixture(platform.organization, receipt, [])) as local:
        resolve = local.organization.resolve_intake

        def lose_parent_after_classification(identity, intent, **kwargs):
            result = resolve(identity, intent, **kwargs)
            local.organization.revoke(kwargs['parent_appointment_id'])
            return result

        monkeypatch.setattr(local.organization, 'resolve_intake', lose_parent_after_classification)
        resolver = RuntimeResolver(local, workspace.id, 'claude-code', execute=True)
        with pytest.raises(PermissionError):
            local.organization_router(resolver=resolver).receive(
                org.id, 'No specialist-work execution authority yet', 'assistance-fenced', received_by=agent.id)
    assert platform.organization.queue(researcher.id) == []
    assert platform.organization.inbox(researcher.id) == []
    record = platform.store.connection.execute(
        "SELECT id,content FROM directives WHERE request_id='assistance-fenced'").fetchone()
    assert record['content'] == 'No specialist-work execution authority yet'
    assert platform.organization_router().response(record['id'])['error']['phase'] == 'answer'


def test_one_original_directive_targets_two_roles_without_broadcast_and_revokes_together(organization):
    platform, org, workspace, developer, researcher, receiver = organization
    service = platform.organization
    unrelated = service.create_role(org.id, 'Unrelated Role')
    original = '  Developers preserve interface compatibility; researchers prioritize data leakage. No global instruction for other Roles.\n'
    targets = [{'role_id': developer.id, 'content': '  Preserve interface compatibility\n'},
               {'role_id': researcher.id, 'content': 'Prioritize data leakage checks'}]
    router = platform.organization_router()
    first = router.receive(org.id, original, 'two-roles', received_by=receiver.id,
                           intent='directive', targets=targets)
    assert first['status'] == 'active'
    assert first['input']['content'] == original
    assert {item['role_id'] for item in first['input']['targets']} == {developer.id, researcher.id}
    assert platform.store.connection.execute('SELECT COUNT(*) FROM directives').fetchone()[0] == 1
    assert len(service.inbox(developer.id)) == len(service.inbox(researcher.id)) == 1
    assert service.inbox(unrelated.id) == []
    assert all(service.queue(role.id) == [] for role in (developer, researcher, unrelated))
    assert router.receive(org.id, original, 'two-roles', received_by=receiver.id,
                          intent='directive', targets=targets) == first
    with pytest.raises(ValueError):
        router.receive(org.id, original, 'two-roles', received_by=receiver.id,
                       intent='directive', targets=targets[:1])
    executions = []
    for role in (developer, researcher, unrelated):
        task = service.create_task(role.id, workspace.id, 'Read current Role context', ['Load applicable instructions only'])
        if role.id == developer.id:
            row = platform.store.connection.execute('SELECT id FROM appointments WHERE agent_id=?', (receiver.id,)).fetchone()
            appointment = service.get_appointment(row[0])
        else:
            worker = service.register(org.id, workspace.id, 'manual')
            appointment = service.acquire(worker.id, role.id)
        execution = service.claim(appointment.id, appointment.token, task_id=task.id)
        directives = service.build_context(execution.id, appointment.token)['directives']
        expected = next((item['content'] for item in targets if item['role_id'] == role.id), None)
        assert [item['content'] for item in directives] == ([] if expected is None else [expected])
        assert all(item['id'] == first['input']['id'] and item['target_id'] for item in directives)
        executions.append((execution, appointment.token))
    service.override_directive(first['input']['id'])
    for execution, token in executions:
        assert service.build_context(execution.id, token)['directives'] == []
    global_rule = router.receive(org.id, 'Explicit organization-global instruction', 'global-rule', intent='directive')
    for execution, token in executions:
        assert [item['id'] for item in service.build_context(execution.id, token)['directives']] == [global_rule['input']['id']]


def test_multi_role_semantics_resolves_one_original_with_explicit_responsibility_bodies(organization):
    platform, org, _, developer, researcher, _ = organization
    targets = [{'role_id': developer.id, 'content': 'Maintain compatible interfaces'},
               {'role_id': researcher.id, 'content': 'Verify out-of-sample evidence'}]
    router = OrganizationRouter(platform.organization, lambda payload: route('directive', targets=targets))
    result = router.receive(org.id, 'Development maintains compatibility; research verifies evidence', 'semantic-targets')
    assert result['status'] == 'active'
    assert [item['content'] for item in result['response']['targets']] == [item['content'] for item in targets]
    assert platform.store.connection.execute('SELECT COUNT(*) FROM directives').fetchone()[0] == 1


def test_multi_role_resolution_rejects_foreign_target_atomically(organization):
    platform, org, workspace, developer, _, _ = organization
    service = platform.organization
    other = service.create('Other organization', workspace_id=workspace.id)
    foreign = service.create_role(other.id, 'Role that must not receive the original text')
    raw = service.intake(org.id, 'Cross-organization broadcast forbidden', 'foreign-target')
    with pytest.raises(ValueError):
        service.resolve_intake(raw['id'], 'directive', targets=[
            {'role_id': developer.id, 'content': 'Allowed clause'},
            {'role_id': foreign.id, 'content': 'Forbidden cross-organization clause'},
        ])
    assert service.get_directive(raw['id'])['status'] == 'unresolved'
    assert service.get_directive(raw['id'])['targets'] == []
    assert service.inbox(developer.id) == service.inbox(foreign.id) == []
