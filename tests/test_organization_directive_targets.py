"""明确多职责条款的真实 SQLite 作用域、迁移与失效保护；不调用模型。"""
from pathlib import Path

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def scoped(tmp_path):
    source = tmp_path / 'project'
    source.mkdir()
    with Platform(tmp_path / 'data') as platform:
        workspace = platform.workspaces.attach(source)
        service = platform.organization
        org = service.create('明确职责范围', workspace_id=workspace.id)
        a = service.create_role(org.id, 'A', capacity=2)
        b = service.create_role(org.id, 'B', capacity=2)
        yield platform, service, org, workspace, a, b


def test_v5_upgrade_preserves_original_directive_and_does_not_guess_targets(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    home = tmp_path / 'data'
    original = '  旧版本的职责指令\n'
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(source)
        org = platform.organization.create('原有组织', workspace_id=workspace.id)
        role = platform.organization.create_role(org.id, '原职责')
        record = platform.organization.intake(org.id, original, 'old-id', intent='directive', role_id=role.id)
        platform.store.connection.execute('DROP TABLE directive_targets')
        platform.store.connection.execute('PRAGMA user_version=5')
    with Platform(home) as upgraded:
        assert upgraded.store.connection.execute('PRAGMA user_version').fetchone()[0] == 7
        restored = upgraded.organization.get_directive(record['id'])
        assert restored['content'] == original
        assert restored['role_id'] == role.id and restored['status'] == 'active'
        assert restored['targets'] == []
        assert upgraded.store.connection.execute('SELECT COUNT(*) FROM directives').fetchone()[0] == 1
        assert upgraded.store.connection.execute('SELECT COUNT(*) FROM directive_targets').fetchone()[0] == 0
        task = upgraded.organization.create_task(role.id, workspace.id, '检查旧指令', ['指令保留'])
        agent = upgraded.organization.register(org.id, workspace.id, 'manual')
        appointment = upgraded.organization.acquire(agent.id, role.id)
        execution = upgraded.organization.claim(appointment.id, appointment.token, task_id=task.id)
        assert [item['content'] for item in upgraded.organization.build_context(execution.id, appointment.token)['directives']] == [original]


def test_targets_match_task_and_explicit_workspace_without_leaking_to_other_work(scoped):
    platform, service, org, workspace, a, b = scoped
    other_source = Path(workspace.root).parent / 'other-project'
    other_source.mkdir()
    other = platform.workspaces.attach(other_source)
    service.link_workspace(org.id, other.id)
    tasks = {(role.id, environment.id): service.create_task(role.id, environment.id, '检查边界', ['作用域正确'])
             for role in (a, b) for environment in (workspace, other)}
    selected = tasks[(a.id, workspace.id)]
    record = platform.organization_router().receive(
        org.id, 'A仅本任务使用条款，B仅本环境使用条款', 'specific-scopes', intent='directive',
        workspace_id=workspace.id, targets=[
            {'role_id': a.id, 'task_id': selected.id, 'content': '仅当前任务'},
            {'role_id': b.id, 'content': '仅当前工作环境'},
        ],
    )
    assert record['status'] == 'active'
    for role in (a, b):
        for environment in (workspace, other):
            task = tasks[(role.id, environment.id)]
            worker = service.register(org.id, environment.id, 'manual')
            appointment = service.acquire(worker.id, role.id)
            execution = service.claim(appointment.id, appointment.token, task_id=task.id)
            directives = service.build_context(execution.id, appointment.token)['directives']
            expected = [] if environment.id != workspace.id else ['仅当前任务' if role.id == a.id else '仅当前工作环境']
            assert [item['content'] for item in directives] == expected
    message = service.inbox(a.id, slice_id=selected.slice_id)[0]
    assert message.task_id == selected.id and message.slice_id == selected.slice_id
    with Platform(platform.store.home) as reopened:
        restored = reopened.organization.get_directive(record['input']['id'])
        assert restored['targets'] == record['input']['targets']


def test_reassignment_moves_only_task_target_and_active_targets_block_archive(scoped):
    platform, service, org, workspace, a, b = scoped
    replacement = service.create_role(org.id, '接替任务的职责')
    task = service.create_task(a.id, workspace.id, '待分配工作', ['交付'])
    original = 'A执行任务约束，B保留持续职责约束'
    result = platform.organization_router().receive(
        org.id, original, 'reassign-target', intent='directive', targets=[
            {'role_id': a.id, 'task_id': task.id, 'content': '任务约束'},
            {'role_id': b.id, 'content': '持续职责约束'},
        ],
    )
    target_ids = [item['id'] for item in result['input']['targets']]
    with pytest.raises(ValueError, match='指令'):
        service.archive_role(b.id)
    service.reassign_task(task.id, replacement.id)
    current = service.get_directive(result['input']['id'])
    assert current['content'] == original
    assert [item['id'] for item in current['targets']] == target_ids
    assert [item['role_id'] for item in current['targets']] == [replacement.id, b.id]
    assert service.archive_role(a.id).status == 'archived'
    assert service.get_role(b.id).status == 'active'


def test_old_parent_cannot_commit_any_target_after_revocation(scoped):
    platform, service, org, workspace, a, b = scoped
    agent = service.register(org.id, workspace.id, 'manual')
    appointment = service.acquire(agent.id, a.id)
    record = service.intake(org.id, '失效父任职不能投递新约束', 'stale-parent')
    service.revoke(appointment.id)
    with pytest.raises(PermissionError):
        service.resolve_intake(record['id'], 'directive', targets=[
            {'role_id': a.id, 'content': '甲的职责'}, {'role_id': b.id, 'content': '乙的职责'},
        ], parent_appointment_id=appointment.id, parent_token=appointment.token)
    assert service.get_directive(record['id'])['status'] == 'unresolved'
    assert service.get_directive(record['id'])['targets'] == []
    assert service.inbox(a.id) == service.inbox(b.id) == []
