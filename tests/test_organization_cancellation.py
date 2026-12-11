"""取消与撤任共享内部资源清理约束，不把取消状态当作进程退出。"""
import subprocess
import sys

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create("取消恢复", workspace_id=workspace.id)
        role = service.create_role(org.id, "实现")
        agent = service.register(org.id, workspace.id, "manual")
        lease = service.acquire(agent.id, role.id)
        task = service.create_task(role.id, workspace.id, "持续工作", ("交付",))
        execution = service.claim(lease.id, lease.token, task.id)
        yield platform, service, org, role, agent, lease, task, execution


def test_cancel_internal_work_requires_cleanup_before_role_switch(scope):
    platform, service, org, role, agent, lease, task, execution = scope
    internal = service.internal(execution.id, lease.token, "native-child")
    service.checkpoint(execution.id, lease.token, {"artifacts": ["partial.txt"]})

    platform.tasks.cancel(task.id)
    cancelled = service.get_execution(execution.id)
    assert cancelled.status == "cancelled"
    assert cancelled.cleanup == "unknown"
    assert cancelled.checkpoint == {"artifacts": ["partial.txt"]}
    with pytest.raises(PermissionError):
        service.finish_internal(internal["id"], lease.token, {"late": True})

    target = service.create_role(org.id, "文档")
    pending = service.switch(agent.id, target.id)
    assert pending.status == "switching"
    with pytest.raises(PermissionError):
        service.claim(pending.id, pending.token)
    service.confirm_cleanup(
        execution.id, owner_stopped=True, evidence={"host": "已核实内部进程退出"},
    )
    assert service.switch(agent.id, target.id).status == "active"
    assert platform.tasks.get(task.id).owner_role_id == role.id
    assert platform.tasks.get(task.id).status == "cancelled"


def test_cancel_dispatches_registered_internal_cleanup_once(scope):
    _, service, _, _, _, lease, task, execution = scope
    internal = service.internal(execution.id, lease.token, "native-child")
    observed = []

    def cleanup(current):
        observed.append((current.id, current.status, current.cleanup))
        return True

    service.cleanup = cleanup
    service.cancel_task(task.id)
    assert observed == [(execution.id, "cancelled", "unknown")]
    assert service.get_execution(execution.id).cleanup == "confirmed"
    row = service.store.connection.execute(
        "SELECT status FROM internal_executors WHERE id=?", (internal["id"],),
    ).fetchone()
    assert row[0] == "terminated"


def test_late_failed_cleanup_cannot_undo_host_confirmation(scope):
    platform, service, _, _, _, lease, task, execution = scope
    service.internal(execution.id, lease.token, "native-child")
    service.cancel_task(task.id)

    def late_cleanup(_):
        # 独立宿主连接在旧清理探测返回之前完成核实。
        with Platform(platform.store.home) as host:
            host.organization.confirm_cleanup(
                execution.id, owner_stopped=True, evidence={"host": "实际退出已核实"},
            )
        return False

    service.cleanup = late_cleanup
    service.reap()
    assert service.get_execution(execution.id).cleanup == "confirmed"


def test_host_cleanup_reaps_real_registered_process_before_switch(scope):
    platform, service, org, _, agent, lease, task, execution = scope
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", "import time; print('ready', flush=True); time.sleep(60)"],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert child.stdout.readline().strip() == "ready"
        internal = service.internal(execution.id, lease.token, str(child.pid), kind="process")

        def cleanup(current):
            assert current.id == execution.id
            child.terminate()
            child.wait(timeout=5)
            return child.poll() is not None

        service.cleanup = cleanup
        service.cancel_task(task.id)
        assert child.returncode == -15
        assert service.get_execution(execution.id).cleanup == "confirmed"
        row = platform.store.connection.execute(
            "SELECT status FROM internal_executors WHERE id=?", (internal["id"],),
        ).fetchone()
        assert row[0] == "terminated"
        target = service.create_role(org.id, "后续职责")
        assert service.switch(agent.id, target.id).status == "active"
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)
        child.stdout.close()


def test_cancel_without_native_resources_does_not_require_cleanup(scope):
    _, service, org, _, agent, _, task, execution = scope
    service.cancel_task(task.id)
    assert service.get_execution(execution.id).cleanup == "not_started"
    target = service.create_role(org.id, "文档")
    assert service.switch(agent.id, target.id).status == "active"
