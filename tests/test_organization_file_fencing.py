"""受控文件发布前检查任职与真实文件冲突；不调用模型。"""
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
        organization = service.create('文件写入组织', workspace_id=workspace.id)
        role = service.create_role(organization.id, '工程')
        agent = service.register(organization.id, workspace.id, 'manual')
        appointment = service.acquire(agent.id, role.id, ttl=10)
        task = service.create_task(role.id, workspace.id, '保留文件与进度', ('内容可恢复',))
        execution = service.claim(appointment.id, appointment.token, task.id)
        service.checkpoint(execution.id, appointment.token, {'artifacts': ['已有成果']})
        yield platform, service, root, workspace, organization, role, appointment, execution, now


@pytest.mark.parametrize('existing', [False, True])
@pytest.mark.parametrize('after_expiry', [0, 1])
def test_expiry_during_fsync_rejects_publication_and_allows_takeover(work, monkeypatch, existing, after_expiry):
    platform, service, root, workspace, organization, role, appointment, execution, now = work
    target = root / 'result.txt'
    version, expected = 0, None
    if existing:
        service.write_file(execution.id, appointment.token, 'result.txt', '已有用户成果')
        version, expected = 1, '已有用户成果'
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
        with pytest.raises(PermissionError, match='任职已失效'):
            service.write_file(execution.id, appointment.token, 'result.txt', '失效执行不应发布',
                               expected_content=expected, expected_version=version)
    assert len(calls) == 1
    if existing:
        assert target.read_text() == expected
    else:
        assert not target.exists()
    assert list(root.glob('.praxismesh-write-*')) == []
    assert [dict(row) for row in platform.store.connection.execute('SELECT * FROM resource_writes')] == previous
    assert platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='resource.written'").fetchone()[0] == events

    # 实际重开 SQLite 后，继任者继承同一任务与检查点，而非重放旧写入。
    with Platform(platform.store.home) as restarted:
        successor = restarted.organization
        successor.clock = lambda: now[0]
        agent = successor.register(organization.id, workspace.id, 'manual')
        lease = successor.acquire(agent.id, role.id)
        resumed = successor.claim(lease.id, lease.token, execution.task_id)
        assert lease.token > appointment.token
        assert resumed.checkpoint == {'artifacts': ['已有成果']}
        assert restarted.tasks.get(execution.task_id).owner_role_id == role.id
        assert successor.write_file(resumed.id, lease.token, 'result.txt', '继任者已合并',
                                    expected_content=expected, expected_version=version)['version'] == version + 1
        assert target.read_text() == '继任者已合并'
        with pytest.raises(PermissionError):
            successor.write_file(execution.id, appointment.token, 'late.txt', '过期写入')
        assert not (root / 'late.txt').exists()


@pytest.mark.parametrize('change', ['create', 'edit', 'delete', 'symlink', 'dangling_symlink'])
def test_file_changed_during_fsync_is_not_overwritten(work, monkeypatch, tmp_path, change):
    platform, service, root, _, _, _, appointment, execution, _ = work
    target = root / 'result.txt'
    expected, version = None, 0
    if change in {'edit', 'delete'}:
        service.write_file(execution.id, appointment.token, 'result.txt', '已有成果')
        expected, version = '已有成果', 1
    outside = tmp_path / 'outside.txt'
    if change == 'symlink':
        outside.write_text('外部用户文件')
    writes = [dict(row) for row in platform.store.connection.execute('SELECT * FROM resource_writes')]
    events = platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='resource.written'").fetchone()[0]
    fsync = os.fsync

    def change_after_sync(fd):
        fsync(fd)
        if change in {'create', 'edit'}:
            target.write_text('用户刚保存的修改')
        elif change == 'delete':
            target.unlink()
        else:
            target.symlink_to(outside)

    with monkeypatch.context() as patch:
        patch.setattr(os, 'fsync', change_after_sync)
        with pytest.raises((ValueError, PermissionError)):
            service.write_file(execution.id, appointment.token, 'result.txt', '不能覆盖新修改',
                               expected_content=expected, expected_version=version)
    if change in {'create', 'edit'}:
        assert target.read_text() == '用户刚保存的修改'
    elif change == 'delete':
        assert not target.exists()
    else:
        assert target.is_symlink() and target.readlink() == outside
        if change == 'symlink':
            assert outside.read_text() == '外部用户文件'
        else:
            assert not outside.exists()
    assert list(root.glob('.praxismesh-write-*')) == []
    assert [dict(row) for row in platform.store.connection.execute('SELECT * FROM resource_writes')] == writes
    assert platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='resource.written'").fetchone()[0] == events
    assert service.get_execution(execution.id).status == 'running'

    # 冲突仅拒绝本次提交；人类保留或移除冲突后，当前任职可显式合并。
    if change in {'create', 'edit'}:
        expected = target.read_text()
    else:
        if target.is_symlink():
            target.unlink()
        expected = None
    merged = service.write_file(execution.id, appointment.token, 'result.txt', '显式合并后的成果',
                                expected_content=expected, expected_version=version)
    assert merged['version'] == version + 1
    assert target.read_text() == '显式合并后的成果'


def test_slow_write_with_valid_lease_still_publishes(work, monkeypatch):
    platform, service, root, _, _, _, appointment, execution, now = work
    fsync = os.fsync

    def sync_before_expiry(fd):
        fsync(fd)
        now[0] = appointment.expires_at - 1

    monkeypatch.setattr(os, 'fsync', sync_before_expiry)
    result = service.write_file(execution.id, appointment.token, 'result.txt', '仍有有效任职')
    assert result['version'] == 1
    assert (root / 'result.txt').read_text() == '仍有有效任职'
    assert list(root.glob('.praxismesh-write-*')) == []
    assert platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='resource.written'").fetchone()[0] == 1
