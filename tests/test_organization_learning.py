"""Execution experience enters existing Role Memory with program-enforced generations/sources/version chains."""
import sqlite3

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def setup(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'state') as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create('Continuous learning', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Research')
        task = service.create_task(role.id, workspace.id, 'Observe experiment', ['Checked'])
        actor = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(actor.id, role.id)
        execution = service.claim(lease.id, lease.token, task.id)
        yield platform, org, role, task, lease, execution


def test_learning_is_retrievable_after_restart_and_successor_update(setup):
    platform, org, role, task, lease, execution = setup
    service = platform.organization
    instruction = service.remember(org.id, 'role', role.id, 'Keep unknown when evidence is insufficient', 'human', kind='instruction')
    knowledge = service.learn(execution.id, lease.token, 'Biased experiment sample needs a separate-period control.')
    assert knowledge.scope == 'role' and knowledge.owner_id == role.id
    assert knowledge.kind == 'knowledge' and knowledge.source == 'execution:' + execution.id
    repeated = service.learn(execution.id, lease.token, knowledge.content)
    assert repeated.id == knowledge.id
    assert [m.id for m in service.memories(org.id, 'role', role.id, query='Biased experiment sample')] == [knowledge.id]
    context = service.build_context(execution.id, lease.token)
    assert [m['id'] for m in context['instructions']] == [instruction.id]
    assert knowledge.content not in str(context['instructions'])
    event = platform.events(task.workspace_id, task_id=task.id)[-1]
    assert event['kind'] == 'role.knowledge_learned'
    assert event['payload']['memory_id'] == knowledge.id and event['payload']['agent_id'] == execution.agent_id
    assert event['payload']['data_only'] is True
    service.release(lease.id, lease.token)
    with Platform(platform.store.home) as reopened:
        service = reopened.organization
        assert service.get_role(role.id).status == 'active'
        assert service.memories(org.id, 'role', role.id, query='Biased experiment sample')[0].id == knowledge.id
        actor = service.register(org.id, task.workspace_id, 'manual')
        next_lease = service.acquire(actor.id, role.id)
        successor = service.claim(next_lease.id, next_lease.token, task.id)
        updated = service.learn(successor.id, next_lease.token, 'Biased experiment sample confirmed by separate-period controls.', supersedes=knowledge.id)
        assert updated.supersedes == knowledge.id and updated.source == 'execution:' + successor.id
        assert service.learn(successor.id, next_lease.token, updated.content, supersedes=knowledge.id).id == updated.id
        with pytest.raises(ValueError, match='invalid'):
            service.learn(successor.id, next_lease.token, 'Never branch from an old version', supersedes=knowledge.id)
        assert [m.id for m in service.memories(org.id, 'role', role.id, query='Biased experiment sample')] == [updated.id]


@pytest.mark.parametrize(('kind', 'source'), [
    ('knowledge', 'human'), ('knowledge', 'role-file:/trusted/knowledge.md'),
    ('knowledge', 'execution:pretend'),
    ('instruction', 'execution:some-execution'), ('constraint', 'execution:some-execution'),
])
def test_runtime_cannot_replace_human_file_or_instruction_memory(setup, kind, source):
    platform, org, role, _, lease, execution = setup
    service = platform.organization
    protected = service.remember(org.id, 'role', role.id, 'Protected content', source, kind=kind)
    with pytest.raises(ValueError, match='cannot be replaced'):
        service.learn(execution.id, lease.token, 'cannot be overwritten', supersedes=protected.id)
    assert service.memories(org.id, 'role', role.id)[0].id == protected.id
    assert service._row('organization_memories', protected.id)['valid'] == 1


@pytest.mark.parametrize('scope', ['other-role', 'other-organization', 'task', 'agent'])
def test_runtime_cannot_replace_foreign_owner_knowledge(setup, scope):
    platform, org, role, task, lease, execution = setup
    service = platform.organization
    memory_org, memory_scope, owner = org.id, 'role', role.id
    if scope == 'other-role':
        owner = service.create_role(org.id, 'Other').id
    elif scope == 'other-organization':
        memory_org = service.create('Other Organization').id
        owner = service.create_role(memory_org, 'Other').id
    elif scope == 'task':
        memory_scope, owner = 'task', task.id
    else:
        memory_scope, owner = 'agent', execution.agent_id
    if memory_scope == 'role':
        service.link_workspace(memory_org, task.workspace_id)
        other_task = service.create_task(owner, task.workspace_id, 'Other Role experience', ['Verified'])
        actor = service.register(memory_org, task.workspace_id, 'manual')
        other_lease = service.acquire(actor.id, owner)
        other_execution = service.claim(other_lease.id, other_lease.token, other_task.id)
        protected = service.learn(other_execution.id, other_lease.token, 'Other-owner knowledge')
    else:
        protected = service.remember(memory_org, memory_scope, owner, 'Other-owner knowledge', 'execution:previous')
    with pytest.raises(ValueError, match='same memory ownership|cannot be replaced'):
        service.learn(execution.id, lease.token, 'Out-of-scope update', supersedes=protected.id)
    assert service._row('organization_memories', protected.id)['valid'] == 1
    assert service.memories(org.id, 'role', role.id) == []


@pytest.mark.parametrize('change', ['revoke', 'release', 'expiry', 'old-token', 'finished'])
def test_stale_execution_cannot_learn_even_by_replaying_existing_content(setup, change):
    platform, org, role, _, lease, execution = setup
    service = platform.organization
    original = service.learn(execution.id, lease.token, 'Deduplication cannot bypass appointment validation')
    token = lease.token
    if change == 'revoke':
        service.revoke(lease.id)
    elif change == 'release':
        service.release(lease.id, token)
    elif change == 'expiry':
        service.clock = lambda: lease.expires_at
    elif change == 'old-token':
        token += 1
    else:
        service.finish(execution.id, token, 'interrupted')
    with pytest.raises(PermissionError):
        service.learn(execution.id, token, original.content)
    assert [m.id for m in service.memories(org.id, 'role', role.id)] == [original.id]


@pytest.mark.parametrize('content', ['', '   ', None, 'a' * 64001])
def test_empty_or_oversized_knowledge_is_not_persisted(setup, content):
    platform, org, role, _, lease, execution = setup
    with pytest.raises(ValueError):
        platform.organization.learn(execution.id, lease.token, content)
    assert platform.organization.memories(org.id, 'role', role.id) == []


def test_fencing_and_memory_write_share_one_sqlite_write_transaction(setup, monkeypatch):
    platform, org, role, _, lease, execution = setup
    service = platform.organization
    remember = service._remember
    with Platform(platform.store.home) as independent:
        independent.store.connection.execute('PRAGMA busy_timeout=0')

        def checked(db, *args):
            assert db.in_transaction
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                independent.organization.revoke(lease.id)
            return remember(db, *args)

        monkeypatch.setattr(service, '_remember', checked)
        learned = service.learn(execution.id, lease.token, 'Write and appointment generation remain atomic')
        independent.organization.revoke(lease.id)
    with pytest.raises(PermissionError):
        service.learn(execution.id, lease.token, learned.content)
    assert [m.id for m in service.memories(org.id, 'role', role.id)] == [learned.id]


def test_source_label_alone_cannot_claim_native_learning_provenance(setup):
    platform, org, role, _, lease, execution = setup
    service = platform.organization
    manual = service.remember(org.id, 'role', role.id, 'Human record with same execution source', 'execution:' + execution.id)
    learned = service.learn(execution.id, lease.token, manual.content)
    assert learned.id != manual.id
    with pytest.raises(ValueError, match='cannot be replaced'):
        service.learn(execution.id, lease.token, 'Never impersonate native provenance to overwrite human records', supersedes=manual.id)
    assert service._row('organization_memories', manual.id)['valid'] == 1


def test_event_failure_rolls_back_memory_replacement_and_fts(setup):
    platform, org, role, _, lease, execution = setup
    service = platform.organization
    original = service.learn(execution.id, lease.token, 'Original verifiable experience')
    platform.store.connection.execute("CREATE TEMP TRIGGER reject_learning_event BEFORE INSERT ON events "
                                      "WHEN NEW.kind='role.knowledge_learned' BEGIN SELECT RAISE(ABORT,'event failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match='event failure'):
        service.learn(execution.id, lease.token, 'Never partially commit new experience', supersedes=original.id)
    assert [m.id for m in service.memories(org.id, 'role', role.id)] == [original.id]
    assert platform.store.connection.execute('SELECT count(*) FROM organization_memory_fts').fetchone()[0] == 1
    assert service.memories(org.id, 'role', role.id, query='Never partially commit') == []
