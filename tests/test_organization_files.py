"""Organization directory declarations retain actual Role/Memory truth; batch imports cannot partially commit."""
import sqlite3
import threading
import tomllib
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh.organization_files import OrganizationFiles
from praxismesh.organization_role_files import RoleFiles
from praxismesh.sdk import Platform


@pytest.fixture
def setup(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'state') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        files = OrganizationFiles(platform.organization)
        directory = tmp_path / 'organization'
        files.template(directory, name='Persistent organization')
        RoleFiles.template(directory / 'roles' / 'research', name='Research')
        with (directory / 'organization.toml').open('a', encoding='utf-8') as stream:
            stream.write('\n[[roles]]\ndirectory = "roles/research"\n')
        (directory / 'roles' / 'generalist' / 'instructions.md').write_text('Preserve existing deliverables.\n', encoding='utf-8')
        (directory / 'roles' / 'research' / 'instructions.md').write_text('Check data leakage before research.\n', encoding='utf-8')
        yield platform, workspace, files, directory


def test_import_restart_and_role_context_reuse_same_objects(setup):
    platform, workspace, files, directory = setup
    first = files.apply(directory, workspace_id=workspace.id)
    org_id = first['organization']['id']
    roles = {entry['role']['name']: entry['role']['id'] for entry in first['roles']}
    assert first['native_permissions_changed'] is False and first['changed'] is True
    assert platform.organization.agents(org_id) == []
    assert platform.tasks.list(workspace.id) == []
    with Platform(platform.store.home) as reopened:
        second = OrganizationFiles(reopened.organization).apply(directory)
        assert second['organization']['id'] == org_id and second['changed'] is False
        assert {entry['role']['id'] for entry in second['roles']} == set(roles.values())
        assert reopened.organization.list(workspace.id)[0].id == org_id
        selected = reopened.organization_lifecycle.start(platform.workspaces.get(workspace.id).root, 'manual',
                                                         org_id=org_id, human_role_id=roles['Research'])
        assert selected.appointment.role_id == roles['Research'] and selected.execution is None
        task = reopened.organization.create_task(roles['Research'], workspace.id, 'Inherited directive', ['Checked'])
        execution = reopened.organization.claim(selected.appointment.id, selected.appointment.token, task.id)
        context = reopened.organization.build_context(execution.id, selected.appointment.token)
        assert [item['content'] for item in context['instructions']] == ['Check data leakage before research.\n']


def test_omitted_role_is_retained_and_readding_preserves_identity(setup):
    platform, workspace, files, directory = setup
    first = files.apply(directory, workspace_id=workspace.id)
    research = first['roles'][1]['role']['id']
    task = platform.organization.create_task(research, workspace.id, 'Continuing responsibility', ['Checked'])
    manifest = directory / 'organization.toml'
    full = manifest.read_text(encoding='utf-8')
    manifest.write_text(full.replace('\n[[roles]]\ndirectory = "roles/research"\n', ''), encoding='utf-8')
    reduced = files.apply(directory)
    assert reduced['retained_role_ids'] == [research]
    assert platform.organization.get_role(research).status == 'active'
    assert platform.tasks.get(task.id).owner_role_id == research
    assert platform.organization.memories(first['organization']['id'], 'role', research)[0].content == 'Check data leakage before research.\n'
    manifest.write_text(full, encoding='utf-8')
    restored = files.apply(directory)
    assert restored['roles'][1]['role']['id'] == research
    assert len(platform.organization.roles(first['organization']['id'])) == 2


def test_same_named_roles_from_another_directory_are_not_implicitly_overwritten(setup, tmp_path):
    platform, _, files, directory = setup
    first = files.apply(directory)
    another = tmp_path / 'another'
    files.template(another, name='No partial rename')
    with pytest.raises(ValueError, match='Role name exists'):
        files.apply(another, organization_id=first['organization']['id'])
    assert platform.organization.get(first['organization']['id']).name == 'Persistent organization'
    assert len(platform.organization.roles(first['organization']['id'])) == 2


def test_explicit_existing_role_binding_is_scoped_to_organization(setup):
    platform, _, files, directory = setup
    service = platform.organization
    org = service.create('Existing organization')
    role = service.create_role(org.id, 'Generalist')
    manifest = directory / 'organization.toml'
    manifest.write_text(manifest.read_text(encoding='utf-8').replace('directory = "roles/generalist"',
                        f'directory = "roles/generalist"\nrole_id = "{role.id}"'), encoding='utf-8')
    imported = files.apply(directory, organization_id=org.id)
    assert imported['roles'][0]['role']['id'] == role.id
    other = service.create('External organization')
    with pytest.raises(ValueError, match='same organization'):
        files.apply(directory, organization_id=other.id)
    assert service.get(other.id).name == 'External organization' and service.roles(other.id) == []


def test_existing_source_binding_cannot_be_silently_repointed(setup):
    platform, _, files, directory = setup
    first = files.apply(directory)
    target = platform.organization.create_role(first['organization']['id'], 'No identity substitution')
    manifest = directory / 'organization.toml'
    manifest.write_text(manifest.read_text(encoding='utf-8').replace('directory = "roles/generalist"',
                        f'directory = "roles/generalist"\nrole_id = "{target.id}"'), encoding='utf-8')
    with pytest.raises(ValueError, match='migrate responsibilities'):
        files.apply(directory)
    assert platform.organization.get_role(target.id).name == 'No identity substitution'


def test_two_roles_cannot_target_same_existing_identity(setup):
    platform, _, files, directory = setup
    org = platform.organization.create('Original name')
    role = platform.organization.create_role(org.id, 'Existing responsibility')
    manifest = directory / 'organization.toml'
    body = manifest.read_text(encoding='utf-8')
    body = body.replace('directory = "roles/generalist"', f'directory = "roles/generalist"\nrole_id = "{role.id}"')
    body = body.replace('directory = "roles/research"', f'directory = "roles/research"\nrole_id = "{role.id}"')
    manifest.write_text(body, encoding='utf-8')
    with pytest.raises(ValueError, match='one Role'):
        files.apply(directory, organization_id=org.id)
    assert platform.organization.get(org.id).name == 'Original name'
    assert platform.organization.get_role(role.id).name == 'Existing responsibility'


def test_late_memory_failure_rolls_back_complete_organization(setup):
    platform, _, files, directory = setup
    event_count = platform.store.connection.execute('SELECT count(*) FROM events').fetchone()[0]
    platform.store.connection.execute("CREATE TEMP TRIGGER reject_late BEFORE INSERT ON organization_memories "
                                      "WHEN NEW.content LIKE 'Check data leakage before research.%' BEGIN SELECT RAISE(ABORT,'late failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match='late failure'):
        files.apply(directory)
    for table in ('organizations', 'roles', 'role_details', 'organization_memories', 'organization_memory_fts'):
        assert platform.store.connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
    assert platform.store.connection.execute('SELECT count(*) FROM events').fetchone()[0] == event_count


def test_late_active_appointment_conflict_rolls_back_earlier_role_updates(setup):
    platform, workspace, files, directory = setup
    first = files.apply(directory, workspace_id=workspace.id)
    org_id = first['organization']['id']
    role_id = first['roles'][1]['role']['id']
    service = platform.organization
    actor = service.register(org_id, workspace.id, 'manual')
    lease = service.acquire(actor.id, role_id)
    original_memories = [dict(row) for row in platform.store.connection.execute('SELECT * FROM organization_memories')]
    manifest = directory / 'organization.toml'
    manifest.write_text(manifest.read_text(encoding='utf-8').replace('Persistent organization', 'No partial commit'), encoding='utf-8')
    (directory / 'roles' / 'generalist' / 'instructions.md').write_text('Must not become effective early', encoding='utf-8')
    research = directory / 'roles' / 'research' / 'role.toml'
    research.write_text(research.read_text(encoding='utf-8').replace('requirements = []', 'requirements = ["missing"]'), encoding='utf-8')
    with pytest.raises(ValueError, match='New capability requirements'):
        files.apply(directory)
    assert service.get(org_id).name == 'Persistent organization'
    assert [dict(row) for row in platform.store.connection.execute('SELECT * FROM organization_memories')] == original_memories
    assert service.get_appointment(lease.id).status == 'active'


@pytest.mark.parametrize('path', ['../escape', '/tmp/role', 'roles/../escape', 'roles/nested/research', 'roles//research'])
def test_role_path_escape_or_alias_rejected_before_writes(setup, path):
    platform, _, files, directory = setup
    manifest = directory / 'organization.toml'
    manifest.write_text(manifest.read_text(encoding='utf-8').replace('roles/generalist', path), encoding='utf-8')
    with pytest.raises(ValueError, match='Role directory'):
        files.apply(directory)
    assert platform.organization.list() == []


def test_symlinked_roles_directory_and_invalid_late_file_rejected(setup):
    platform, _, files, directory = setup
    (directory / 'roles' / 'research' / 'instructions.md').write_bytes(b'\xff')
    with pytest.raises(ValueError, match='UTF-8'):
        files.apply(directory)
    assert platform.organization.list() == []
    (directory / 'roles').rename(directory / 'actual-roles')
    (directory / 'roles').symlink_to(directory / 'actual-roles', target_is_directory=True)
    with pytest.raises(ValueError, match='symbolic link'):
        files.apply(directory)
    assert platform.organization.list() == []


def test_ambiguous_source_and_archived_organization_require_explicit_choice(setup):
    platform, _, files, directory = setup
    first = files.apply(directory)
    other = platform.organization.create('Second organization')
    second = files.apply(directory, organization_id=other.id)
    assert second['organization']['id'] == other.id
    with pytest.raises(ValueError, match='multiple organizations'):
        files.apply(directory)
    platform.organization_evolution.archive(first['organization']['id'])
    with pytest.raises(ValueError, match='archived'):
        files.apply(directory, organization_id=first['organization']['id'])
    assert platform.organization.get(first['organization']['id']).status == 'archived'


def test_concurrent_imports_share_one_organization_and_role_set(setup):
    platform, _, _, directory = setup
    barrier = threading.Barrier(2)

    def apply():
        with Platform(platform.store.home) as independent:
            barrier.wait(timeout=10)
            return OrganizationFiles(independent.organization).apply(directory)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: apply(), range(2)))
    assert results[0]['organization']['id'] == results[1]['organization']['id']
    assert {entry['role']['id'] for entry in results[0]['roles']} == {entry['role']['id'] for entry in results[1]['roles']}
    assert len(platform.organization.list()) == 1
    assert platform.store.connection.execute('SELECT count(*) FROM roles').fetchone()[0] == 2
    assert platform.store.connection.execute('SELECT count(*) FROM organization_memories').fetchone()[0] == 2


@pytest.mark.parametrize('mutation', [
    'schema', 'organization-fields', 'role-fields', 'duplicate-path', 'duplicate-name',
    'empty', 'too-many', 'role-type', 'organization-type',
])
def test_manifest_rejects_invalid_declarations_before_writes(setup, mutation):
    platform, _, files, directory = setup
    manifest = directory / 'organization.toml'
    body = manifest.read_text(encoding='utf-8')
    if mutation == 'schema':
        body = body.replace('agentos.organization/1', 'agentos.organization/2')
    elif mutation == 'organization-fields':
        body = body.replace('kind = "persistent"', 'kind = "persistent"\npermissions = ["all"]')
    elif mutation == 'role-fields':
        body += 'command = "must-not-run"\n'
    elif mutation == 'duplicate-path':
        body += '\n[[roles]]\ndirectory = "roles/generalist"\n'
    elif mutation == 'duplicate-name':
        role = directory / 'roles' / 'research' / 'role.toml'
        role.write_text(role.read_text(encoding='utf-8').replace('Research', 'Generalist'), encoding='utf-8')
    elif mutation == 'empty':
        body = 'schema = "agentos.organization/1"\nroles = []\n[organization]\nname = "Empty manifest"\n'
    elif mutation == 'too-many':
        body += '\n[[roles]]\ndirectory = "roles/research"\n' * 100
    elif mutation == 'role-type':
        body = 'schema = "agentos.organization/1"\nroles = "all"\n[organization]\nname = "Invalid type"\n'
    else:
        body = 'schema = "agentos.organization/1"\norganization = "automatic"\nroles = [{}]\n'
    manifest.write_text(body, encoding='utf-8')
    with pytest.raises(ValueError):
        files.apply(directory)
    assert platform.organization.list() == []
    assert platform.store.connection.execute('SELECT count(*) FROM roles').fetchone()[0] == 0


def test_template_refuses_existing_directory_and_uses_no_runtime_configuration(tmp_path):
    directory = tmp_path / 'org'
    first = OrganizationFiles.template(directory, name='Organization "Name" 🧪', kind='temporary')
    assert first['applied'] is False
    before = (directory / 'organization.toml').read_bytes()
    with pytest.raises(FileExistsError):
        OrganizationFiles.template(directory)
    assert (directory / 'organization.toml').read_bytes() == before
    assert 'model' not in before.decode() and 'permission' not in before.decode()
    assert first['native_permissions_changed'] is False
    assert tomllib.loads(before.decode())['organization']['name'] == 'Organization "Name" 🧪'
