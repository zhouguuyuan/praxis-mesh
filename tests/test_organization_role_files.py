"""Role files become responsibilities/memory through actual SQLite; files own no tasks/appointments."""
import os
import sqlite3
import tomllib

import pytest

from praxismesh.organization_role_files import RoleFiles
from praxismesh.sdk import Platform


@pytest.fixture
def setup(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'state') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        organization = platform.organization.create('File-defined responsibility', workspace_id=workspace.id)
        files = RoleFiles(platform.organization)
        directory = tmp_path / 'research'
        files.template(directory, name='Research')
        (directory / 'instructions.md').write_text('Check data leakage before all research.\n', encoding='utf-8')
        (directory / 'knowledge' / 'result.md').write_text('Existing research findings.\n', encoding='utf-8')
        yield platform, workspace, organization, files, directory


def replace_manifest(directory, before, after):
    manifest = directory / 'role.toml'
    manifest.write_text(manifest.read_text(encoding='utf-8').replace(before, after), encoding='utf-8')


def test_import_context_and_restart_keep_role_without_agents(setup):
    platform, workspace, organization, files, directory = setup
    replace_manifest(directory, 'responsibilities = []', 'responsibilities = ["Continuing research", "Experimental validation"]')
    result = files.apply(organization.id, directory)
    role = result['role']
    assert role['responsibilities'] == ('Continuing research', 'Experimental validation')
    assert result['native_permissions_changed'] is False
    assert len(result['memory_ids']) == 2
    assert platform.organization.agents(organization.id) == []
    assert platform.tasks.list(workspace.id) == []
    with Platform(platform.store.home) as reopened:
        service = reopened.organization
        assert service.get_role(role['id']).name == 'Research'
        assert service.agents(organization.id) == []
        agent = service.register(organization.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, role['id'])
        task = service.create_task(role['id'], workspace.id, 'Inherited responsibility', ['Results inspected'])
        execution = service.claim(lease.id, lease.token, task.id)
        context = service.build_context(execution.id, lease.token)
        assert [item['content'] for item in context['instructions']] == ['Check data leakage before all research.\n']
        knowledge = service.memories(organization.id, 'role', role['id'], query='Existing research')
        assert knowledge[0].content == 'Existing research findings.\n'
        assert knowledge[0].source == 'role-file:' + str(directory / 'knowledge' / 'result.md')


def test_repeated_import_is_idempotent_even_with_fixed_clock(setup):
    platform, _, organization, files, directory = setup
    platform.organization.clock = lambda: 1000.0
    first = files.apply(organization.id, directory)
    second = files.apply(organization.id, directory, role_id=first['role']['id'])
    assert first['changed'] is True and second['changed'] is False
    assert second['memory_ids'] == first['memory_ids']
    assert second['invalidated_memory_ids'] == []
    assert platform.store.connection.execute('SELECT count(*) FROM organization_memories').fetchone()[0] == 2
    with pytest.raises(ValueError, match='role_id'):
        files.apply(organization.id, directory)
    assert len(platform.organization.roles(organization.id)) == 1


def test_explicit_update_preserves_tasks_and_unrelated_memory(setup):
    platform, workspace, organization, files, directory = setup
    first = files.apply(organization.id, directory)
    role_id = first['role']['id']
    task = platform.organization.create_task(role_id, workspace.id, 'Preserve work', ['Verified'])
    manual = platform.organization.remember(organization.id, 'role', role_id, 'Manual constraint', 'human', kind='constraint')
    (directory / 'instructions.md').write_text('Updated formal directive.\n', encoding='utf-8')
    (directory / 'knowledge' / 'result.md').unlink()
    result = files.apply(organization.id, directory, role_id=role_id)
    assert result['changed'] is True
    assert set(result['invalidated_memory_ids']) == set(first['memory_ids'])
    current = platform.organization.memories(organization.id, 'role', role_id)
    assert {memory.content for memory in current} == {'Updated formal directive.\n', 'Manual constraint'}
    replacement = next(memory for memory in current if memory.id != manual.id)
    assert replacement.supersedes in first['memory_ids']
    assert platform.tasks.get(task.id).owner_role_id == role_id
    assert platform.organization.memories(organization.id, 'role', role_id, query='Existing research') == []
    (directory / 'instructions.md').unlink()
    cleared = files.apply(organization.id, directory, role_id=role_id)
    assert cleared['invalidated_memory_ids'] == [replacement.id]
    assert [memory.id for memory in platform.organization.memories(organization.id, 'role', role_id)] == [manual.id]


@pytest.mark.parametrize('extra', ['model = "auto"', 'command = "sh script"', 'permissions = ["all"]', 'unknown = true'])
def test_unknown_fields_cannot_become_execution_configuration(setup, extra):
    platform, _, organization, files, directory = setup
    with (directory / 'role.toml').open('a', encoding='utf-8') as stream:
        stream.write(extra + '\n')
    with pytest.raises(ValueError, match='native permissions'):
        files.apply(organization.id, directory)
    assert platform.organization.roles(organization.id) == []


@pytest.mark.parametrize('path', ['role.toml', 'instructions.md', 'knowledge/result.md', 'knowledge'])
def test_symlink_inputs_rejected_before_database_writes(setup, tmp_path, path):
    platform, _, organization, files, directory = setup
    target = directory / path
    if target.is_dir():
        (target / 'result.md').unlink()
        target.rmdir()
        outside = tmp_path / 'outside-knowledge'
        outside.mkdir()
    else:
        outside = tmp_path / 'outside.md'
        outside.write_text(target.read_text(encoding='utf-8'), encoding='utf-8')
        target.unlink()
    target.symlink_to(outside)
    with pytest.raises(ValueError, match='symbolic link'):
        files.apply(organization.id, directory)
    assert platform.organization.roles(organization.id) == []
    assert platform.store.connection.execute('SELECT count(*) FROM organization_memories').fetchone()[0] == 0


def test_fifo_is_rejected_without_blocking(setup):
    platform, _, organization, files, directory = setup
    target = directory / 'instructions.md'
    target.unlink()
    os.mkfifo(target)
    with pytest.raises(ValueError, match='regular'):
        files.apply(organization.id, directory)
    assert platform.organization.roles(organization.id) == []


def test_invalid_late_knowledge_does_not_partially_apply(setup):
    platform, _, organization, files, directory = setup
    (directory / 'knowledge' / 'zz-invalid.md').write_bytes(b'\xff')
    with pytest.raises(ValueError, match='UTF-8'):
        files.apply(organization.id, directory)
    assert platform.organization.roles(organization.id) == []
    assert platform.store.connection.execute('SELECT count(*) FROM organization_memories').fetchone()[0] == 0


def test_active_appointment_requirements_and_capacity_cannot_be_broken(setup):
    platform, workspace, organization, files, directory = setup
    first = files.apply(organization.id, directory)
    role_id = first['role']['id']
    agent = platform.organization.register(organization.id, workspace.id, 'manual')
    platform.organization.acquire(agent.id, role_id)
    replace_manifest(directory, 'requirements = []', 'requirements = ["missing-capability"]')
    (directory / 'instructions.md').write_text('No partial application', encoding='utf-8')
    with pytest.raises(ValueError, match='New capability requirements'):
        files.apply(organization.id, directory, role_id=role_id)
    assert platform.organization.get_role(role_id).requirements == ()
    assert {memory.id for memory in platform.organization.memories(organization.id, 'role', role_id)} == set(first['memory_ids'])
    replace_manifest(directory, 'requirements = ["missing-capability"]', 'requirements = []')
    platform.organization_evolution.resize(role_id, 2)
    another = platform.organization.register(organization.id, workspace.id, 'manual')
    platform.organization.acquire(another.id, role_id)
    with pytest.raises(ValueError, match='Shrinking'):
        files.apply(organization.id, directory, role_id=role_id)
    assert platform.organization.get_role(role_id).capacity == 2


def test_cross_organization_or_archived_update_rejected(setup):
    platform, _, organization, files, directory = setup
    first = files.apply(organization.id, directory)
    other = platform.organization.create('Other organization')
    with pytest.raises(ValueError, match='same organization'):
        files.apply(other.id, directory, role_id=first['role']['id'])
    platform.organization.archive_role(first['role']['id'])
    with pytest.raises(ValueError, match='active Role'):
        files.apply(organization.id, directory, role_id=first['role']['id'])


@pytest.mark.parametrize('content', ['schema="wrong"\n[role]\nname="R"', 'schema="agentos.role/1"\n[role]\nname="R"\ncapacity=true',
                                  'schema="agentos.role/1"\n[role]\nname="R"\nrequirements="python"'])
def test_invalid_schema_and_types_rejected(setup, content):
    platform, _, organization, files, directory = setup
    (directory / 'role.toml').write_text(content, encoding='utf-8')
    with pytest.raises(ValueError):
        files.apply(organization.id, directory)
    assert platform.organization.roles(organization.id) == []


@pytest.mark.parametrize('kind', ['single_file', 'knowledge_count', 'total_size'])
def test_input_budgets_rejected_before_mutation(setup, kind):
    platform, _, organization, files, directory = setup
    if kind == 'single_file':
        (directory / 'instructions.md').write_text('x' * 256_001, encoding='utf-8')
    elif kind == 'knowledge_count':
        for index in range(101):
            (directory / 'knowledge' / f'item-{index}.md').write_text('Knowledge', encoding='utf-8')
    else:
        for index in range(5):
            (directory / 'knowledge' / f'item-{index}.md').write_text('x' * 210_000, encoding='utf-8')
    with pytest.raises(ValueError, match='exceed|most'):
        files.apply(organization.id, directory)
    assert platform.organization.roles(organization.id) == []


def test_database_failure_rolls_back_role_memories_and_fts(setup):
    platform, _, organization, files, directory = setup
    platform.store.connection.execute("CREATE TEMP TRIGGER reject_knowledge BEFORE INSERT ON organization_memories "
                                      "WHEN NEW.kind='knowledge' BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match='fixture failure'):
        files.apply(organization.id, directory)
    for table in ('roles', 'role_details', 'organization_memories', 'organization_memory_fts'):
        assert platform.store.connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0


def test_template_does_not_overwrite_user_directory_and_roundtrips_unicode(tmp_path):
    directory = tmp_path / 'role'
    result = RoleFiles.template(directory, name='Research "Role" 🧪')
    assert result['applied'] is False
    assert tomllib.loads((directory / 'role.toml').read_text(encoding='utf-8'))['role']['name'] == 'Research "Role" 🧪'
    before = (directory / 'role.toml').read_bytes()
    with pytest.raises(FileExistsError):
        RoleFiles.template(directory)
    assert (directory / 'role.toml').read_bytes() == before
