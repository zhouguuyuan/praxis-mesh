"""独立 SQLite 连接验证任职排他性、代次及无会话持久性。"""
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def organization(tmp_path):
    home = tmp_path / "state"
    project = tmp_path / "project"
    project.mkdir()
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        service = platform.organization
        org = service.create("持续组织", workspace_id=workspace.id)
        role = service.create_role(org.id, "Research", purpose="持续研究职责")
        first = service.register(org.id, workspace.id, "fixture-runtime")
        second = service.register(org.id, workspace.id, "fixture-runtime")
        yield platform, org, workspace, role, first, second


def race_acquisitions(home, pairs):
    """每个工作线程自建连接，不能靠单一 Python 对象的锁通过测试。"""
    barrier = threading.Barrier(len(pairs))

    def acquire(pair):
        with Platform(home) as platform:
            barrier.wait(timeout=10)
            try:
                appointment = platform.organization.acquire(*pair, ttl=60)
                return "acquired", appointment
            except (ValueError, PermissionError) as exc:
                return "rejected", str(exc)

    with ThreadPoolExecutor(max_workers=len(pairs)) as workers:
        return list(workers.map(acquire, pairs))


def test_independent_connections_compete_for_one_role(organization):
    platform, _, _, role, first, second = organization
    results = race_acquisitions(platform.store.home, [(first.id, role.id), (second.id, role.id)])
    assert sorted(status for status, _ in results) == ["acquired", "rejected"]
    winner = next(value for status, value in results if status == "acquired")
    assert winner.role_id == role.id
    active = platform.store.connection.execute(
        "SELECT agent_id FROM appointments WHERE role_id=? AND status='active'", (role.id,),
    ).fetchall()
    assert [row[0] for row in active] == [winner.agent_id]


def test_independent_connections_compete_for_one_agent(organization):
    platform, org, _, role, first, _ = organization
    other = platform.organization.create_role(org.id, "Developer", purpose="实现")
    results = race_acquisitions(platform.store.home, [(first.id, role.id), (first.id, other.id)])
    assert sorted(status for status, _ in results) == ["acquired", "rejected"]
    active = platform.store.connection.execute(
        "SELECT role_id FROM appointments WHERE agent_id=? AND status='active'", (first.id,),
    ).fetchall()
    assert len(active) == 1
    assert active[0][0] in {role.id, other.id}


def test_independent_claims_do_not_duplicate_execution_with_two_seats(organization):
    platform, org, workspace, _, first, second = organization
    service = platform.organization
    role = service.create_role(org.id, "Parallel Research", purpose="明确扩容的席位", capacity=2)
    appointments = [service.acquire(agent.id, role.id) for agent in (first, second)]
    task = service.create_task(role.id, workspace.id, "只能认领一次", acceptance=("唯一活跃执行",))
    barrier = threading.Barrier(2)

    def claim(appointment):
        with Platform(platform.store.home) as connection:
            barrier.wait(timeout=10)
            try:
                execution = connection.organization.claim(appointment.id, appointment.token, task.id)
                return "claimed", execution
            except (ValueError, PermissionError) as exc:
                return "rejected", str(exc)

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(claim, appointments))
    assert sorted(status for status, _ in results) == ["claimed", "rejected"]
    rows = platform.store.connection.execute(
        "SELECT agent_id FROM executions WHERE task_id=? AND status='running'", (task.id,),
    ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] in {first.id, second.id}


def test_expired_appointment_cannot_renew_release_or_checkpoint(organization):
    platform, _, workspace, role, first, second = organization
    now = [1000.0]
    service = type(platform.organization)(platform.store, clock=lambda: now[0])
    old = service.acquire(first.id, role.id, ttl=10)
    task = service.create_task(role.id, workspace.id, "保留已有成果", acceptance=("成果可恢复",))
    execution = service.claim(old.id, old.token, task.id)
    progress = {"progress": "已有结果", "artifacts": ["partial.py"], "pending_actions": ["继续验证"]}
    service.checkpoint(execution.id, old.token, progress)
    now[0] += 11
    replacement = service.acquire(second.id, role.id, ttl=60)
    assert replacement.token > old.token
    for operation in (
        lambda: service.heartbeat(old.id, old.token),
        lambda: service.release(old.id, old.token),
        lambda: service.checkpoint(execution.id, old.token, {"progress": "过期写入"}),
    ):
        with pytest.raises(PermissionError):
            operation()
    # 旧请求不能撤销继任者的租约；新任职仍能续期。
    renewed = service.heartbeat(replacement.id, replacement.token)
    assert renewed.id == replacement.id
    assert service.get_execution(execution.id).checkpoint == progress


def test_lease_is_invalid_at_expiry_even_without_successor(organization):
    platform, _, workspace, role, first, _ = organization
    now = [1000.0]
    service = type(platform.organization)(platform.store, clock=lambda: now[0])
    appointment = service.acquire(first.id, role.id, ttl=10)
    task = service.create_task(role.id, workspace.id, "到期不能继续认领", acceptance=("拒绝过期执行",))
    now[0] = appointment.expires_at
    with pytest.raises(PermissionError):
        service.heartbeat(appointment.id, appointment.token)
    with pytest.raises(PermissionError):
        service.claim(appointment.id, appointment.token, task.id)


def test_task_takeover_preserves_role_and_checkpoint(organization):
    platform, _, workspace, role, first, second = organization
    now = [1000.0]
    service = type(platform.organization)(platform.store, clock=lambda: now[0])
    old = service.acquire(first.id, role.id, ttl=10)
    task = service.create_task(role.id, workspace.id, "中断后继续", acceptance=("保留进度",))
    execution = service.claim(old.id, old.token, task.id)
    service.checkpoint(execution.id, old.token, {"artifacts": ["partial.txt"], "next": "从断点继续"})
    now[0] += 11
    current = service.acquire(second.id, role.id, ttl=60)
    resumed = service.claim(current.id, current.token, task.id)
    assert resumed.id != execution.id
    assert resumed.task_id == task.id
    assert resumed.agent_id == second.id
    assert platform.tasks.get(task.id).owner_role_id == role.id
    # 不以创建新执行记录代替恢复；旧成果仍可追溯，不被清空。
    interrupted = service.get_execution(execution.id)
    assert interrupted.status == "interrupted"
    assert interrupted.checkpoint["artifacts"] == ["partial.txt"]
    assert platform.tasks.get(task.id).progress["next"] == "从断点继续"


def test_role_tasks_memory_survive_platform_restart_without_agents(tmp_path):
    home = tmp_path / "state"
    project = tmp_path / "project"
    project.mkdir()
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        service = platform.organization
        org = service.create("无在线 Agent 也持续存在", workspace_id=workspace.id)
        role = service.create_role(org.id, "Research", purpose="长期职责")
        task = service.create_task(role.id, workspace.id, "等待未来任职者", acceptance=("继任者可领取",))
        memory = service.remember(org.id, "role", role.id, "已验证的专业知识", source="experiment:001")
        assert platform.store.connection.execute("SELECT count(*) FROM agents").fetchone()[0] == 0
    with Platform(home) as platform:
        service = platform.organization
        queue = service.queue(role.id)
        assert next(item for item in queue if item["id"] == task.id)["role_id"] == role.id
        memories = service.memories(org.id, "role", role.id)
        assert any(item.id == memory.id and item.content == "已验证的专业知识" for item in memories)
        assert platform.store.connection.execute("SELECT count(*) FROM agents").fetchone()[0] == 0
        agent = service.register(org.id, workspace.id, "fixture-runtime")
        appointment = service.acquire(agent.id, role.id)
        execution = service.claim(appointment.id, appointment.token, task.id)
        assert execution.task_id == task.id


def test_fencing_generation_survives_store_reopen(organization):
    platform, _, _, role, first, second = organization
    original = platform.organization.acquire(first.id, role.id)
    platform.organization.release(original.id, original.token)
    with Platform(platform.store.home) as reopened:
        replacement = reopened.organization.acquire(second.id, role.id)
        assert replacement.token > original.token
        with pytest.raises(PermissionError):
            reopened.organization.heartbeat(original.id, original.token)


def test_failed_switch_keeps_original_appointment(organization):
    platform, org, _, role, first, second = organization
    service = platform.organization
    target = service.create_role(org.id, "Developer", purpose="实现")
    original = service.acquire(first.id, role.id)
    occupied = service.acquire(second.id, target.id)
    with pytest.raises((ValueError, PermissionError)):
        service.switch(first.id, target.id)
    assert service.heartbeat(original.id, original.token).id == original.id
    assert service.heartbeat(occupied.id, occupied.token).id == occupied.id
