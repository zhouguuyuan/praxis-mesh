"""Memory 更新以有效旧记录为比较条件；两客户端不能静默派生冲突版本。"""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def world(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "data") as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create("记忆更新", workspace_id=workspace.id)
        role = service.create_role(org.id, "持续职责")
        agent = service.register(org.id, workspace.id, "manual")
        lease = service.acquire(agent.id, role.id)
        task = service.create_task(role.id, workspace.id, "延续专业工作", ["保留当前知识"])
        execution = service.claim(lease.id, lease.token, task.id)
        owners = {"organization": org.id, "workspace": workspace.id, "role": role.id,
                  "task": task.id, "agent": agent.id}
        yield platform, service, org, role, lease, execution, owners


@pytest.mark.parametrize("scope", ["organization", "workspace", "role", "task", "agent"])
def test_stale_replacement_cannot_fork_active_memory_or_instructions(world, scope):
    _, service, org, _, lease, execution, owners = world
    original = service.remember(org.id, scope, owners[scope], "旧指令", "human:old", kind="instruction")
    current = service.remember(org.id, scope, owners[scope], "当前有效指令", "human:current",
                               kind="instruction", supersedes=original.id)
    with pytest.raises(ValueError, match="已失效|已被替代"):
        service.remember(org.id, scope, owners[scope], "过期页面的冲突指令", "human:stale",
                         kind="instruction", supersedes=original.id)
    assert [memory.id for memory in service.memories(org.id, scope, owners[scope])] == [current.id]
    instructions = service.build_context(execution.id, lease.token)["instructions"]
    assert [record["id"] for record in instructions] == [current.id]
    assert service._row("organization_memories", original.id)["valid"] == 0
    assert service._row("organization_memories", current.id)["supersedes"] == original.id


def test_explicitly_invalidated_memory_requires_new_record_not_stale_replacement(world):
    _, service, org, role, _, _, _ = world
    original = service.remember(org.id, "role", role.id, "已撤回的结论", "experiment:old")
    service.invalidate_memory(original.id)
    with pytest.raises(ValueError, match="已失效|已被替代"):
        service.remember(org.id, "role", role.id, "过期页面的修订", "experiment:stale", supersedes=original.id)
    assert service.memories(org.id, "role", role.id) == []
    fresh = service.remember(org.id, "role", role.id, "重新取得的独立证据", "experiment:new")
    assert fresh.supersedes is None
    assert service.memories(org.id, "role", role.id) == [fresh]


def test_two_connections_replace_one_memory_with_exactly_one_winner(world):
    platform, service, org, role, _, _, _ = world
    original = service.remember(org.id, "role", role.id, "并发更新的旧结论", "experiment:baseline")
    barrier = threading.Barrier(2)

    def update(content):
        with Platform(platform.store.home) as connection:
            barrier.wait(timeout=10)
            try:
                return connection.organization.remember(
                    org.id, "role", role.id, content, "experiment:concurrent", supersedes=original.id,
                )
            except ValueError as exc:
                assert "已失效" in str(exc) or "已被替代" in str(exc)
                return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(update, ["第一客户端结论", "第二客户端结论"]))
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    assert service.memories(org.id, "role", role.id) == winners
    assert platform.store.connection.execute(
        "SELECT count(*) FROM organization_memories WHERE supersedes=?", (original.id,),
    ).fetchone()[0] == 1
    assert platform.store.connection.execute("SELECT count(*) FROM organization_memory_fts").fetchone()[0] == 2
    # 同一合法继任版本仍可被继续更新，来源链和内容跨重开保存。
    next_version = service.remember(org.id, "role", role.id, "继续验证后的最新结论", "experiment:next",
                                    supersedes=winners[0].id)
    with Platform(platform.store.home) as restarted:
        assert restarted.organization.memories(org.id, "role", role.id) == [next_version]
        assert restarted.organization._row("organization_memories", winners[0].id)["supersedes"] == original.id


def test_replacement_cannot_cross_owner_and_does_not_invalidate_other_role(world):
    platform, service, org, role, _, _, _ = world
    other = service.create_role(org.id, "其他职责")
    original = service.remember(org.id, "role", role.id, "专业知识", "experiment:original")
    before = platform.store.connection.execute("SELECT count(*) FROM organization_memories").fetchone()[0]
    with pytest.raises(ValueError, match="同一记忆归属"):
        service.remember(org.id, "role", other.id, "不应发生的跨职责替代", "experiment:invalid", supersedes=original.id)
    assert service.memories(org.id, "role", role.id) == [original]
    assert platform.store.connection.execute("SELECT count(*) FROM organization_memories").fetchone()[0] == before
