"""Controlled file publication checks appointment/actual conflicts before writes, without models."""
import os

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def work(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    with Platform(tmp_path / 'state') as platform:
        service = platform.organization
        now = [1000.0]
        service.clock = lambda: now[0]
        workspace = platform.workspaces.attach(root, kind='persistent')
        organization = service.create('File-writing organization', workspace_id=workspace.id)
        role = service.create_role(organization.id, 'Project')
        agent = service.register(organization.id, workspace.id, 'manual')
        appointment = service.acquire(agent.id, role.id, ttl=10)
        task = service.create_task(role.id, workspace.id, 'Preserve files/progress', ('Content recoverable',))
        execution = service.claim(appointment.id, appointment.token, task.id)
        service.checkpoint(execution.id, appointment.token, {'artifacts': ['Existing artifacts']})
        yield platform, service, root, workspace, organization, role, appointment, execution, now


@pytest.mark.parametrize('existing', [False, True])
@pytest.mark.parametrize('after_expiry', [0, 1])
def test_expiry_during_fsync_rejects_publication_and_allows_takeover(work, monkeypatch, existing, after_expiry):
    platform, service, root, workspace, organization, role, appointment, execution, now = work
    target = root / 'result.txt'
    version, expected = 0, None
    if existing:
        service.write_file(execution.id, appointment.token, 'result.txt', 'Existing user artifacts')
        version, expected = 1, 'Existing user artifacts'
    previous = [dict(row) for row in platform.store.connection.execute('SELECT * FROM resource_writes')]
    events = platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='resource.written'").fetchone()[0]
    fsync = os.fsync
    calls = []

    def expire_after_sync(fd):
        fsync(fd)
        calls.append(fd)
        now[0] = appointment.expires_at + after_expiry

    with monkeypatch.context() as patch:
        patch.setattr(os, 'fsync', expire_after_sync)
        with pytest.raises(PermissionError, match='fencing token expired'):
            service.write_file(execution.id, appointment.token, 'result.txt', 'Expired execution must not publish',
                               expected_content=expected, expected_version=version)
    assert len(calls) == 1
    if existing:
        assert target.read_text() == expected
    else:
        assert not target.exists()
    assert list(root.glob('.praxismesh-write-*')) == []
    assert [dict(row) for row in platform.store.connection.execute('SELECT * FROM resource_writes')] == previous
    assert platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='resource.written'").fetchone()[0] == events

    # Reopen actual SQLite; successor inherits Task/checkpoint without replaying prior writes.
    with Platform(platform.store.home) as restarted:
        successor = restarted.organization
        successor.clock = lambda: now[0]
        agent = successor.register(organization.id, workspace.id, 'manual')
        lease = successor.acquire(agent.id, role.id)
        resumed = successor.claim(lease.id, lease.token, execution.task_id)
        assert lease.token > appointment.token
        assert resumed.checkpoint == {'artifacts': ['Existing artifacts']}
        assert restarted.tasks.get(execution.task_id).owner_role_id == role.id
        assert successor.write_file(resumed.id, lease.token, 'result.txt', 'Successor merged',
                                    expected_content=expected, expected_version=version)['version'] == version + 1
        assert target.read_text() == 'Successor merged'
        with pytest.raises(PermissionError):
            successor.write_file(execution.id, appointment.token, 'late.txt', 'Expired write')
        assert not (root / 'late.txt').exists()


@pytest.mark.parametrize('change', ['create', 'edit', 'delete', 'symlink', 'dangling_symlink'])
def test_file_changed_during_fsync_is_not_overwritten(work, monkeypatch, tmp_path, change):
    platform, service, root, _, _, _, appointment, execution, _ = work
    target = root / 'result.txt'
    expected, version = None, 0
    if change in {'edit', 'delete'}:
        service.write_file(execution.id, appointment.token, 'result.txt', 'Existing artifacts')
        expected, version = 'Existing artifacts', 1
    outside = tmp_path / 'outside.txt'
    if change == 'symlink':
        outside.write_text('External user file')
    writes = [dict(row) for row in platform.store.connection.execute('SELECT * FROM resource_writes')]
    events = platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='resource.written'").fetchone()[0]
    fsync = os.fsync

    def change_after_sync(fd):
        fsync(fd)
        if change in {'create', 'edit'}:
            target.write_text('User’s newly saved edits')
        elif change == 'delete':
            target.unlink()
        else:
            target.symlink_to(outside)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'fsync', change_after_sync)
        with pytest.raises((ValueError, PermissionError)):
            service.write_file(execution.id, appointment.token, 'result.txt', 'Never overwrite new edits',
                               expected_content=expected, expected_version=version)
    if change in {'create', 'edit'}:
        assert target.read_text() == 'User’s newly saved edits'
    elif change == 'delete':
        assert not target.exists()
    else:
        assert target.is_symlink() and target.readlink() == outside
        if change == 'symlink':
            assert outside.read_text() == 'External user file'
        else:
            assert not outside.exists()
    assert list(root.glob('.praxismesh-write-*')) == []
    assert [dict(row) for row in platform.store.connection.execute('SELECT * FROM resource_writes')] == writes
    assert platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='resource.written'").fetchone()[0] == events
    assert service.get_execution(execution.id).status == 'running'

    # Conflict rejects this submission only; after human resolution the current appointee may merge explicitly.
    if change in {'create', 'edit'}:
        expected = target.read_text()
    else:
        if target.is_symlink():
            target.unlink()
        expected = None
    merged = service.write_file(execution.id, appointment.token, 'result.txt', 'Explicitly merged artifact',
                                expected_content=expected, expected_version=version)
    assert merged['version'] == version + 1
    assert target.read_text() == 'Explicitly merged artifact'


def test_slow_write_with_valid_lease_still_publishes(work, monkeypatch):
    platform, service, root, _, _, _, appointment, execution, now = work
    fsync = os.fsync

    def sync_before_expiry(fd):
        fsync(fd)
        now[0] = appointment.expires_at - 1

    monkeypatch.setattr(os, 'fsync', sync_before_expiry)
    result = service.write_file(execution.id, appointment.token, 'result.txt', 'still has active appointments')
    assert result['version'] == 1
    assert (root / 'result.txt').read_text() == 'still has active appointments'
    assert list(root.glob('.praxismesh-write-*')) == []
    assert platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='resource.written'").fetchone()[0] == 1
