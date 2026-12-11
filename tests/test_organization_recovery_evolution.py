"""组织演化后的逻辑身份恢复消费当前职责，不复活旧任职或丢弃已有成果。"""
from pathlib import Path

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def work(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create("演化后的恢复", workspace_id=workspace.id)
        role = service.create_role(org.id, "原交付职责", requirements=("python",))
        agent = service.register(org.id, workspace.id, "manual", capabilities=("python",))
        appointment = service.acquire(agent.id, role.id)
        task = service.create_task(role.id, workspace.id, "保留中断成果", ("结果可核实",), priority=100)
        execution = service.claim(appointment.id, appointment.token, task.id)
        service.write_file(execution.id, appointment.token, "partial.txt", "不可丢弃的已有成果")
        service.checkpoint(execution.id, appointment.token,
                           {"artifacts": ["partial.txt"], "pending_actions": ["核实外部实际状态"]})
        service.prepare_effect(execution.id, appointment.token, "external-op", "先核实，禁止自动重放")
        service.close_agent(agent.id)
        yield platform, workspace, org, role, agent, appointment, task, execution


@pytest.mark.parametrize("other_work", [False, True], ids=["idle", "qualified-other-role"])
def test_recover_after_task_transfers_to_more_demanding_role(work, other_work):
    platform, workspace, org, role, agent, old_appointment, task, execution = work
    service = platform.organization
    specialist = service.create_role(org.id, "专业研究", requirements=("python", "research"))
    platform.organization_evolution.transfer(role.id, specialist.id)
    if other_work:
        other_role = service.create_role(org.id, "独立交付", requirements=("python",))
        other_task = service.create_task(other_role.id, workspace.id, "可独立完成的工作", ("结果可核实",))

    recovered = platform.organization_lifecycle.recover(agent.id)

    assert recovered.agent.id == agent.id
    assert recovered.agent.incarnation == agent.incarnation + 1
    if other_work:
        assert recovered.execution.task_id == other_task.id
        assert recovered.appointment.role_id == other_role.id
    else:
        assert recovered.appointment is None and recovered.execution is None
        assert recovered.agent.work_status == "idle"
        assert recovered.reason == "no_ready_work"
    assert service.get_role(role.id).status == "archived"
    assert platform.tasks.get(task.id).owner_role_id == specialist.id
    assert platform.tasks.get(task.id).status == "interrupted"
    assert service.get_execution(execution.id).checkpoint["artifacts"] == ["partial.txt"]
    assert (Path(workspace.root) / "partial.txt").read_text() == "不可丢弃的已有成果"
    assert platform.tasks.runs(task.id) == []
    assert platform.store.connection.execute(
        "SELECT status FROM execution_effects WHERE task_id=?", (task.id,)
    ).fetchone()[0] == "unknown"
    with pytest.raises(PermissionError):
        service.checkpoint(execution.id, old_appointment.token, {"stale": True})


def test_recover_still_prefers_qualified_previous_task_after_role_transfer(work):
    platform, workspace, org, role, agent, old_appointment, task, execution = work
    service = platform.organization
    successor_role = service.create_role(org.id, "继承交付", requirements=("python",))
    platform.organization_evolution.transfer(role.id, successor_role.id)
    urgent_role = service.create_role(org.id, "其他职责", requirements=("python",))
    urgent = service.create_task(urgent_role.id, workspace.id, "普通队列更高优先级", ("结果可核实",), human=True)

    recovered = platform.organization_lifecycle.recover(agent.id)

    assert recovered.appointment.role_id == successor_role.id
    assert recovered.execution.task_id == task.id
    assert recovered.execution.id != execution.id
    assert recovered.execution.checkpoint == service.get_execution(execution.id).checkpoint
    assert platform.tasks.get(urgent.id).status == "ready"
    assert (Path(workspace.root) / "partial.txt").read_text() == "不可丢弃的已有成果"
    with pytest.raises(ValueError, match="未知"):
        service.prepare_effect(recovered.execution.id, recovered.appointment.token,
                               "external-op", "禁止因为角色变化重放")
    with pytest.raises(PermissionError):
        service.checkpoint(execution.id, old_appointment.token, {"stale": True})


@pytest.mark.parametrize("entry", ["identity", "lifecycle"])
def test_archived_organization_rejects_recovery_without_reviving_agent(work, entry):
    platform, _workspace, org, _role, agent, _appointment, _task, _execution = work
    platform.organization_evolution.archive(org.id)
    before = platform.organization.get_agent(agent.id)
    recover = (platform.organization.recover_agent if entry == "identity"
               else platform.organization_lifecycle.recover)
    with pytest.raises(ValueError, match="组织已归档"):
        recover(agent.id)
    assert platform.organization.get_agent(agent.id) == before
    assert platform.organization.get(org.id).status == "archived"


def test_recycled_workspace_cannot_be_revived_by_identity_recovery(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as platform:
        workspace = platform.workspaces.attach(project)
        org = platform.organization.create("保留组织历史", workspace_id=workspace.id)
        agent = platform.organization.register(org.id, workspace.id, "manual")
        platform.organization.close_agent(agent.id)
        platform.workspaces.set_status(workspace.id, "idle")
        platform.workspaces.recycle(workspace.id, dry_run=False)
        before = platform.organization.get_agent(agent.id)
        with pytest.raises(ValueError, match="工作空间不存在或已回收"):
            platform.organization.recover_agent(agent.id)
        assert platform.organization.get_agent(agent.id) == before
        assert project.is_dir()
