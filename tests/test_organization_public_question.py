"""Human questions consume public organization knowledge without extra tasks/private-scope expansion."""
import json

import pytest

from praxismesh.sdk import Platform

QUERY = 'Public retrieval marker'


@pytest.fixture
def world(tmp_path):
    with Platform(tmp_path / 'state') as platform:
        projects = [tmp_path / name for name in ('first', 'second')]
        for project in projects:
            project.mkdir()
        first, second = [platform.workspaces.attach(project) for project in projects]
        service = platform.organization
        org = service.create('Public knowledge connection', workspace_id=first.id)
        service.link_workspace(org.id, second.id)
        role = service.create_role(org.id, 'Research responsibility')
        sibling = service.create_role(org.id, 'Other responsibility')
        task = service.create_task(role.id, first.id, 'Preserve original work', ['Actual artifacts exist'])
        agent = service.register(org.id, first.id, 'manual')
        yield platform, org, role, sibling, first, second, task, agent


def ask(world, identity='public-question', *, workspace=True, question_kind='knowledge'):
    platform, org, role, _, first, _, _, agent = world
    selected = {'schema': 'agentos.organization-route/1', 'intent': 'question',
                'role_id': role.id, 'workspace_id': first.id if workspace else None,
                'task_id': None, 'ambiguous': False, 'query': QUERY,
                'question_kind': question_kind}
    return platform.organization_router(resolver=lambda payload: selected).receive(
        org.id, QUERY, identity, received_by=agent.id)


@pytest.mark.parametrize('scope', ['organization', 'workspace', 'role'])
def test_known_public_fact_answers_without_new_task_or_notification(world, scope):
    platform, org, role, _, first, _, task, _ = world
    owner = {'organization': org.id, 'workspace': first.id, 'role': role.id}[scope]
    memory = platform.organization.remember(org.id, scope, owner,
                                             QUERY + ': public fact from explicit provenance', source='Verify records')
    result = ask(world)
    assert result['error'] is None
    assert result['response']['status'] == 'knowledge'
    assert result['response']['knowledge'] == [{
        'id': memory.id, 'content': memory.content, 'source': memory.source,
    }]
    assert result['response']['instruction_priority'] == 'data_only'
    assert [item['id'] for item in platform.organization.queue(role.id)] == [task.id]
    assert platform.organization.inbox(role.id) == []
    with Platform(platform.store.home) as reopened:
        saved = reopened.organization_router().response(result['input']['id'])
        assert saved['response'] == result['response']
        assert reopened.tasks.get(task.id).status == 'ready'


def test_public_scopes_merge_without_private_sibling_invalid_or_instruction_records(world):
    platform, org, role, sibling, first, second, task, agent = world
    service = platform.organization
    records = [service.remember(org.id, scope, owner, QUERY + '：' + scope, source='Public source')
               for scope, owner in [('role', role.id), ('workspace', first.id),
                                    ('organization', org.id)]]
    excluded = []
    for scope, owner in [('role', sibling.id), ('workspace', second.id),
                         ('task', task.id), ('agent', agent.id)]:
        excluded.append(service.remember(org.id, scope, owner, QUERY + ': private or other-scope content', source='No cross-scope access'))
    for kind in ('instruction', 'constraint'):
        excluded.append(service.remember(org.id, 'organization', org.id,
                                          QUERY + ': formal constraint, not a knowledge answer', source='Human', kind=kind))
    invalid = service.remember(org.id, 'organization', org.id, QUERY + ': revoked fact', source='Invalidated source')
    service.invalidate_memory(org.id, invalid.id)
    excluded.append(invalid)
    result = ask(world)
    assert result['response']['status'] == 'knowledge'
    assert [item['id'] for item in result['response']['knowledge']] == [item.id for item in records]
    serialized = json.dumps(result)
    assert all(item.id not in serialized for item in excluded)
    assert result['response']['instruction_priority'] == 'data_only'
    assert len(service.queue(role.id)) == 1


def test_unspecified_workspace_does_not_guess_receivers_project_or_search_other_projects(world):
    platform, org, role, _, first, second, _, _ = world
    service = platform.organization
    public = service.remember(org.id, 'organization', org.id, QUERY + ': organization-public conclusion', source='Public source')
    for workspace in (first, second):
        service.remember(org.id, 'workspace', workspace.id, QUERY + ': environment-scoped fact', source='Project records')
    result = ask(world, workspace=False)
    assert result['response']['status'] == 'knowledge'
    assert [item['id'] for item in result['response']['knowledge']] == [public.id]
    assert result['input']['workspace_id'] is None
    assert len(service.queue(role.id)) == 1


def test_other_organization_shared_workspace_cannot_supply_answer(world):
    platform, _, role, _, first, _, _, _ = world
    service = platform.organization
    foreign = service.create('Another organization in same environment', workspace_id=first.id)
    secret = service.remember(foreign.id, 'workspace', first.id, QUERY + ': another organization’s information', source='Another organization')
    result = ask(world)
    assert result['response']['status'] == 'assistance_requested'
    assert result['response']['knowledge'] == []
    assert secret.id not in json.dumps(result)
    assert secret.content not in json.dumps(result, ensure_ascii=False)
    assert len(service.queue(role.id)) == 2


def test_status_question_never_searches_memory_or_creates_work(world, monkeypatch):
    platform, _, role, *_ = world
    monkeypatch.setattr(platform.organization, 'memories',
                        lambda *args, **kwargs: pytest.fail('Status queries do not retrieve knowledge'))
    result = ask(world, question_kind='status')
    assert result['response']['status'] == 'state'
    assert result['response']['knowledge'] == []
    assert len(platform.organization.queue(role.id)) == 1


def test_shared_fact_does_not_replace_requested_professional_judgment(world):
    platform, org, role, *_ = world
    fact = platform.organization.remember(org.id, 'organization', org.id,
                                          QUERY + ': background fact is not specialist judgment', source='Verify records')
    result = ask(world, question_kind='judgment')
    assert result['response']['status'] == 'assistance_requested'
    assert [item['id'] for item in result['response']['knowledge']] == [fact.id]
    assert len(platform.organization.queue(role.id)) == 2


def test_http_question_consumes_same_public_knowledge_without_new_work(world):
    from fastapi.testclient import TestClient

    from praxismesh.server import create_app

    platform, org, role, _, first, _, task, _ = world
    memory = platform.organization.remember(org.id, 'workspace', first.id, QUERY, source='Public environment records')
    token = 'public-question-local-test'
    with TestClient(create_app(platform.store.home, token=token),
                    base_url='http://127.0.0.1:8765',
                    headers={'Authorization': 'Bearer ' + token}) as client:
        result = client.post(f'/api/organizations/{org.id}/interact', json={
            'content': QUERY, 'request_id': 'http-public-question', 'intent': 'question',
            'role_id': role.id, 'workspace_id': first.id,
        })
        assert result.status_code == 201, result.text
        output = result.json()
        assert output['routing_error'] is None
        assert output['response']['status'] == 'knowledge'
        assert output['response']['knowledge'][0]['id'] == memory.id
        saved = client.get(f'/api/organizations/{org.id}/intake/{output["id"]}')
        assert saved.status_code == 200, saved.text
        assert saved.json()['response'] == output['response']
    assert [item['id'] for item in platform.organization.queue(role.id)] == [task.id]


def test_public_knowledge_reply_preserves_existing_hundred_record_budget(world):
    platform, org, role, _, first, *_ = world
    role_memories = [platform.organization.remember(org.id, 'role', role.id,
                                                    QUERY + str(number), source='Role knowledge')
                     for number in range(100)]
    platform.organization.remember(org.id, 'workspace', first.id, QUERY, source='Environment knowledge')
    result = ask(world)
    assert result['response']['status'] == 'knowledge'
    assert len(result['response']['knowledge']) == 100
    assert {item['id'] for item in result['response']['knowledge']} == {item.id for item in role_memories}
    assert len(platform.organization.queue(role.id)) == 1
