"""组织核心的真实 SQLite/文件系统验收，不调用模型。"""
import os
import sqlite3

import pytest

from praxismesh.core.store import _SCHEMA
from praxismesh.sdk import Platform


@pytest.fixture
def organization(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()
    with Platform(tmp_path / 'state') as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(root)
        org = service.create('组织', workspace_id=workspace.id)
        role = service.create_role(org.id, '工程')
        agent = service.register(org.id, workspace.id, 'codex')
        appointment = service.acquire(agent.id, role.id)
        yield platform, service, workspace, org, role, agent, appointment


def test_dependencies_human_priority_and_evidenced_completion(organization):
    p, s, w, o, r, a, lease = organization
    dependency = s.create_task(r.id, w.id, '依赖', ('交付',))
    child = s.create_task(r.id, w.id, '依赖之后', ('交付',), dependencies=(dependency.id,), priority=100)
    human = s.create_task(r.id, w.id, '人类指定', ('交付',), human=True, priority=-10)
    execution = s.claim(lease.id, lease.token)
    assert execution.task_id == human.id
    with pytest.raises(ValueError):
        s.finish(execution.id, lease.token, 'done', {})
    s.finish(execution.id, lease.token, 'done', {'交付': '实际产物'})
    execution = s.claim(lease.id, lease.token)
    assert execution.task_id == dependency.id
    s.finish(execution.id, lease.token, 'done', {'交付': '实际产物'})
    assert s.claim(lease.id, lease.token).task_id == child.id
    with pytest.raises(PermissionError):
        p.tasks.create_run(child.id, 'codex')
    with pytest.raises(PermissionError):
        p.tasks.complete(child.id, {'交付': '绕过token'})


def test_file_writes_are_separate_from_appointment_and_task_claim(organization):
    p, s, w, o, r, a, lease = organization
    task = s.create_task(r.id, w.id, '写文件', ('交付',))
    execution = s.claim(lease.id, lease.token)
    second_role = s.create_role(o.id, '文档')
    second_agent = s.register(o.id, w.id, 'codex')
    second_lease = s.acquire(second_agent.id, second_role.id)
    s.create_task(second_role.id, w.id, '并发写', ('交付',))
    second = s.claim(second_lease.id, second_lease.token)
    assert s.write_file(execution.id, lease.token, 'result.txt', 'first')['version'] == 1
    with pytest.raises(ValueError, match='版本冲突'):
        s.write_file(second.id, second_lease.token, 'result.txt', 'lost', expected_content='first')
    assert s.write_file(second.id, second_lease.token, 'result.txt', 'merged', expected_content='first', expected_version=1)['version'] == 2
    from pathlib import Path
    path = Path(w.root) / 'result.txt'
    path.write_text('用户未提交内容')
    with pytest.raises(ValueError, match='实际文件内容'):
        s.write_file(execution.id, lease.token, 'result.txt', 'overwrite', expected_content='merged', expected_version=2)
    with pytest.raises(PermissionError):
        s.write_file(execution.id, lease.token, '../escape', 'bad')
    s.release(lease.id, lease.token)
    with pytest.raises(PermissionError):
        s.write_resource(execution.id, lease.token, 'record', 'stale')
    assert path.read_text() == '用户未提交内容'
    assert p.tasks.get(task.id).owner_role_id == r.id


def test_external_effects_recovered_without_blind_replay(organization):
    p, s, w, o, r, a, lease = organization
    task = s.create_task(r.id, w.id, '外部动作', ('交付',))
    execution = s.claim(lease.id, lease.token)
    s.checkpoint(execution.id, lease.token, {'artifact': '已有成果'})
    s.prepare_effect(execution.id, lease.token, 'publish-1', '已授权但结果待核实的外部发布')
    s.release(lease.id, lease.token)
    new_lease = s.acquire(a.id, r.id)
    resumed = s.claim(new_lease.id, new_lease.token, task.id)
    assert resumed.checkpoint == {'artifact': '已有成果'}
    with pytest.raises(ValueError, match='状态未知'):
        s.prepare_effect(resumed.id, new_lease.token, 'publish-1', '禁止盲重放')
    with pytest.raises(ValueError, match='状态未知'):
        s.finish(resumed.id, new_lease.token, 'done', {'交付': '尚未核实'})
    s.resolve_effect(resumed.id, new_lease.token, 'publish-1', 'applied', {'remote_receipt': '已查实际状态'})
    assert s.prepare_effect(resumed.id, new_lease.token, 'publish-1', '去重')['status'] == 'applied'
    s.finish(resumed.id, new_lease.token, 'done', {'交付': '外部真实查询收据'})


def test_internal_executors_cannot_acquire_organization_identity(organization):
    p, s, w, o, r, a, lease = organization
    task = s.create_task(r.id, w.id, '内部工作', ('交付',))
    execution = s.claim(lease.id, lease.token)
    internal = s.internal(execution.id, lease.token, 'native-child-1')
    assert [agent.id for agent in s.agents(o.id)] == [a.id]
    with pytest.raises(ValueError):
        s.acquire(internal['id'], r.id)
    with pytest.raises(ValueError, match='内部执行者'):
        s.finish(execution.id, lease.token, 'done', {'交付': '还有子进程'})
    s.release(lease.id, lease.token)
    assert s.get_execution(execution.id).cleanup == 'unknown'
    with pytest.raises(ValueError, match='资源'):
        s.acquire(a.id, r.id)
    s.confirm_cleanup(execution.id, owner_stopped=True, evidence={'native_session': '宿主已核实子资源停止'})
    new_lease = s.acquire(a.id, r.id)
    assert s.claim(new_lease.id, new_lease.token).task_id == task.id
    with pytest.raises(PermissionError):
        s.finish_internal(internal['id'], lease.token, {'late': True})


def test_five_layer_constraints_and_memory_provenance(organization):
    p, s, w, o, r, a, lease = organization
    task = s.create_task(r.id, w.id, '长期工作', ('交付',))
    execution = s.claim(lease.id, lease.token)
    for scope, owner in [('organization', o.id), ('workspace', w.id), ('role', r.id), ('task', task.id), ('agent', a.id)]:
        s.remember(o.id, scope, owner, '必须保留-' + scope, 'human', kind='constraint')
    knowledge = s.remember(o.id, 'role', r.id, 'SQLite concurrency reference', 'test:source')
    replacement = s.remember(o.id, 'role', r.id, 'SQLite lease reference', 'test:new', supersedes=knowledge.id)
    assert [m.id for m in s.memories(o.id, 'role', r.id, 'SQLite')] == [replacement.id]
    context = s.build_context(execution.id, lease.token)
    assert {m['scope'] for m in context['instructions']} == {'organization', 'workspace', 'role', 'task', 'agent'}
    assert all(m['kind'] != 'knowledge' for m in context['instructions'])
    assert s.invalidate_memory(replacement.id).valid == 0
    assert s.memories(o.id, 'role', r.id, 'SQLite') == []


def test_intake_deduplicates_routes_and_does_not_promote_questions(organization):
    p, s, w, o, r, a, lease = organization
    raw = s.intake(o.id, '请保留全部源码', 'req-1', received_by=a.id)
    assert raw['status'] == 'unresolved'
    resolved = s.resolve_intake(raw['id'], 'directive', r.id)
    assert s.intake(o.id, '请保留全部源码', 'req-1', received_by=a.id)['id'] == resolved['id']
    assert s.resolve_intake(raw['id'], 'directive', r.id)['id'] == resolved['id']
    assert len(s.inbox(r.id)) == 1
    with pytest.raises(ValueError):
        s.intake(o.id, '不同内容', 'req-1', received_by=a.id)
    question = s.intake(o.id, '现在是什么状态？', 'req-2', intent='question', role_id=r.id)
    task = s.create_task(r.id, w.id, '核对状态', ('交付',))
    execution = s.claim(lease.id, lease.token)
    context = s.build_context(execution.id, lease.token)
    assert [record['id'] for record in context['directives']] == [resolved['id']]
    assert question['id'] not in [record['id'] for record in context['directives']]
    s.override_directive(resolved['id'])
    assert s.build_context(execution.id, lease.token)['directives'] == []
    assert p.tasks.get(task.id).status == 'running'


def test_evolution_preserves_original_request_idempotency(organization):
    p, s, w, o, r, a, lease = organization
    record = s.intake(o.id, '保留正式原文', 'move-req', intent='directive', role_id=r.id)
    target = s.create_role(o.id, '继任职责')
    p.organization_evolution.transfer(r.id, target.id)
    replay = s.intake(o.id, '保留正式原文', 'move-req', intent='directive', role_id=r.id)
    assert replay['id'] == record['id'] and replay['role_id'] == target.id
    with pytest.raises(ValueError):
        s.intake(o.id, '保留正式原文', 'move-req', intent='directive', role_id=target.id)
    assert len(s.inbox(target.id)) == 1


def test_switch_reserves_target_until_cleanup_is_verified(organization):
    p, s, w, o, r, a, lease = organization
    task = s.create_task(r.id, w.id, '旧职责的内部资源', ('交付',))
    execution = s.claim(lease.id, lease.token)
    s.internal(execution.id, lease.token, 'internal-session')
    target = s.create_role(o.id, '切换目标')
    pending = s.switch(a.id, target.id)
    assert pending.status == 'switching'
    assert s.get_appointment(lease.id).status == 'released'
    with pytest.raises(PermissionError):
        s.claim(pending.id, pending.token)
    competitor = s.register(o.id, w.id, 'codex')
    with pytest.raises(ValueError, match='席位'):
        s.acquire(competitor.id, target.id)
    with pytest.raises(ValueError, match='两个有效'):
        s.acquire(a.id, r.id)
    s.confirm_cleanup(execution.id, owner_stopped=True, evidence={'host_check': '已核实内部会话关闭'})
    active = s.switch(a.id, target.id)
    assert active.id == pending.id and active.status == 'active'
    assert p.tasks.get(task.id).status == 'interrupted'


def test_canonical_task_creation_has_persistent_role_not_a_sidecar(organization):
    p, s, w, o, r, a, lease = organization
    task = p.create_task(w.id, '普通SDK入口也属于组织', acceptance=('交付',))
    owner = s.get_role(task.owner_role_id)
    assert owner.name == 'Generalist' and owner.organization_id == o.id
    assert task.status == 'ready'
    assert p.create_task(w.id, '显式专业职责', acceptance=('交付',), role_id=r.id).owner_role_id == r.id
    second = s.create('另一个组织', workspace_id=w.id)
    with pytest.raises(ValueError, match='多个组织'):
        p.create_task(w.id, '不得猜组织', acceptance=('交付',))
    assert second.id != o.id


def test_explicit_legacy_adoption_preserves_run_ids_and_actual_unknowns(organization):
    p, s, w, o, r, a, lease = organization
    task = p.tasks.create(w.id, '既有工作', acceptance=('交付',))
    run = p.tasks.create_run(task.id, 'codex')
    with pytest.raises(ValueError, match='孤儿'):
        s.adopt_task(task.id, r.id)
    p.tasks.finish_run(run.id, 'unknown', {'native_started': None, 'artifact': '已有成果未核实'})
    assert s.adopt_task(task.id, r.id).id == task.id
    assert p.tasks.get(task.id).status == 'interrupted'
    execution = s.claim(lease.id, lease.token)
    assert execution.checkpoint['prior_run_ids'] == [run.id]
    assert p.tasks.get_run(run.id).result['native_started'] is None
    assert s.get_execution(execution.id).agent_id == a.id


def test_idle_agent_lifecycle_is_independent_from_appointment(organization):
    p, s, w, o, r, a, lease = organization
    s.release(lease.id, lease.token)
    original = s.get_agent(a.id)
    s.clock = lambda: original.heartbeat_at + 301
    s.reap()
    assert s.get_agent(a.id).lifecycle == 'lost'
    with pytest.raises(PermissionError):
        s.pulse(a.id)
    assert s.recover_agent(a.id).incarnation == original.incarnation + 1
    assert s.get_agent(a.id).work_status == 'idle'


def test_v3_migration_does_not_assign_old_tasks_or_import_deployment(tmp_path):
    home = tmp_path / 'data'
    home.mkdir(mode=0o700)
    db_path = home / 'platform.sqlite3'
    fd = os.open(db_path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    db_path.chmod(0o600)
    db = sqlite3.connect(db_path)
    db.executescript(_SCHEMA)
    db.execute("INSERT INTO workspaces VALUES('old-w',?,'persistent','active',1,1,'deny')", (str(tmp_path),))
    db.execute("INSERT INTO tasks VALUES('old-t','old-w','old-s','old goal','','[]','[\"accept\"]','pending',1,1)")
    db.commit()
    db.close()
    with Platform(home) as p:
        assert p.store.connection.execute('PRAGMA user_version').fetchone()[0] == 8
        assert p.tasks.get('old-t').owner_role_id is None
        assert p.organization.list() == []
        assert len(p.store.connection.execute('PRAGMA table_info(tasks)').fetchall()) == 10
        assert len(p.store.connection.execute('PRAGMA table_info(runs)').fetchall()) == 9
