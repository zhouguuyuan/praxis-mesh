"""Native retrieval consumes five Memory tiers; private tiers require valid host-bound Execution."""
import asyncio
import sqlite3

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from praxismesh.organization import OrganizationService
from praxismesh.organization_mcp import create_server
from praxismesh.sdk import Platform


@pytest.fixture
def setup(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    home = tmp_path / 'state'
    with Platform(home) as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('Five-tier retrieval', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Research')
        task = service.create_task(role.id, workspace.id, 'Retrieve own knowledge', ['Checked'])
        actor = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(actor.id, role.id, ttl=300)
        execution = service.claim(lease.id, lease.token, task.id)
        scopes = [('organization', org.id), ('workspace', workspace.id), ('role', role.id),
                  ('task', task.id), ('agent', actor.id)]
        visible = [service.remember(org.id, scope, owner, f'scopefixture own-{scope}', 'human')
                   for scope, owner in scopes]
        other_task = service.create_task(role.id, workspace.id, 'Other task', ['Checked'])
        other_actor = service.register(org.id, workspace.id, 'manual')
        other_role = service.create_role(org.id, 'Other')
        for scope, owner in [('task', other_task.id), ('agent', other_actor.id), ('role', other_role.id)]:
            service.remember(org.id, scope, owner, f'scopefixture forbidden-{scope}', 'human')
    return home, workspace, role, task, lease, execution, visible, other_task, other_actor


def server(setup, *, bound):
    home, workspace, role, _, lease, execution, *_ = setup
    binding = {'execution_id': execution.id, 'token': lease.token} if bound else {}
    return create_server(home, workspace_id=workspace.id, role_id=role.id, **binding)


@pytest.mark.parametrize('bound', [False, True])
def test_only_fixed_active_execution_can_search_its_private_memories(setup, bound):
    *_, memories, other_task, other_actor = setup

    async def check():
        async with create_connected_server_and_client_session(server(setup, bound=bound)) as client:
            tools = (await client.list_tools()).tools
            schema = next(tool.inputSchema for tool in tools if tool.name == 'memory_search')
            assert set(schema['properties']) == {'query', 'limit'}
            result = await client.call_tool('memory_search', {
                'query': 'scopefixture', 'scope': 'task', 'owner_id': other_task.id,
                'agent_id': other_actor.id, 'task_id': other_task.id, 'execution_id': 'foreign',
            })
            assert not result.isError
            data = result.structuredContent
            assert data['data_only'] is True
            expected = memories if bound else memories[:3]
            assert {item['id'] for item in data['records']} == {item.id for item in expected}
            assert data['scope'] == ('organization_workspace_role_task_agent_bound' if bound
                                     else 'organization_workspace_role_public')
            assert 'forbidden' not in str(data)
    asyncio.run(check())


@pytest.mark.parametrize('change', ['revoke', 'finish'])
def test_bound_private_search_rechecks_fencing_on_every_request(setup, change):
    home, _, _, _, lease, execution, *_ = setup
    fixed = server(setup, bound=True)

    async def check():
        async with create_connected_server_and_client_session(fixed) as client:
            assert not (await client.call_tool('memory_search', {'query': 'scopefixture'})).isError
            with Platform(home) as platform:
                if change == 'revoke':
                    platform.organization.revoke(lease.id)
                else:
                    platform.organization.finish(execution.id, lease.token, 'interrupted')
            denied = await client.call_tool('memory_search', {'query': 'scopefixture'})
            assert denied.isError
            assert 'own-task' not in str(denied) and 'own-agent' not in str(denied)
    asyncio.run(check())


def test_private_fencing_and_read_are_in_same_transaction(setup, monkeypatch):
    home, _, _, _, lease, _, *_ = setup
    fixed = server(setup, bound=True)
    original = OrganizationService.memories
    checked = []
    with Platform(home) as independent:
        independent.store.connection.execute('PRAGMA busy_timeout=0')

        def memories(service, org_id, scope, owner_id, query=''):
            if scope in {'task', 'agent'}:
                assert service.store.connection.in_transaction
                with pytest.raises(sqlite3.OperationalError, match='locked'):
                    independent.organization.revoke(lease.id)
                checked.append(scope)
            return original(service, org_id, scope, owner_id, query)

        monkeypatch.setattr(OrganizationService, 'memories', memories)

        async def check():
            async with create_connected_server_and_client_session(fixed) as client:
                result = await client.call_tool('memory_search', {'query': 'scopefixture'})
                assert not result.isError
                assert len(result.structuredContent['records']) == 5
        asyncio.run(check())
        assert checked == ['task', 'agent']
        independent.organization.revoke(lease.id)
