"""组织快照是同一 SQLite 读视图，不是隐式依赖刷新或写事务。"""
import json
import subprocess
import sys

import pytest

from praxismesh.core.store import Store
from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "data") as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        organization = service.create("读取之前", workspace_id=workspace.id)
        role = service.create_role(organization.id, "工程", purpose="读取之前的职责")
        source = service.create_task(role.id, workspace.id, "先交付", ["验收"])
        waiting = service.create_task(role.id, workspace.id, "等待队列刷新", ["验收"], dependencies=[source.id])
        agent = service.register(organization.id, workspace.id, "manual")
        lease = service.acquire(agent.id, role.id)
        execution = service.claim(lease.id, lease.token, source.id)
        service.finish(execution.id, lease.token, "done", {"验收": "本地测试的实际调用方声明"})
        assert platform.tasks.get(waiting.id).status == "pending"
        yield platform, service, organization, role, waiting


def test_snapshot_does_not_refresh_tasks_or_open_a_write_transaction(scope):
    platform, service, organization, _, waiting = scope
    statements = []
    changes = platform.store.connection.total_changes
    platform.store.connection.set_trace_callback(statements.append)
    try:
        snapshot = service.snapshot(organization.id)
    finally:
        platform.store.connection.set_trace_callback(None)
    assert next(task for task in snapshot["tasks"] if task["id"] == waiting.id)["status"] == "pending"
    assert platform.tasks.get(waiting.id).status == "pending"
    assert platform.store.connection.total_changes == changes
    assert not platform.store.connection.in_transaction
    assert not any(statement.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE", "BEGIN IMMEDIATE"))
                   for statement in statements)
    assert set(snapshot) == {"organization", "roles", "agents", "appointments", "tasks", "messages", "memories", "directives"}
    # 消费队列才推进已满足依赖的任务，读取快照不代替该明确入口。
    assert next(task for task in service.queue(waiting.owner_role_id) if task["id"] == waiting.id)["status"] == "ready"


def test_cli_snapshot_returns_persisted_state_without_refreshing_it(scope):
    platform, _, organization, _, waiting = scope
    before = platform.tasks.get(waiting.id)
    result = subprocess.run(
        [sys.executable, "-m", "praxismesh", "--data-home", str(platform.store.home),
         "org", "snapshot", organization.id],
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    snapshot = json.loads(result.stdout)
    assert snapshot["organization"]["id"] == organization.id
    assert next(task for task in snapshot["tasks"] if task["id"] == waiting.id)["status"] == "pending"
    assert platform.tasks.get(waiting.id) == before


def test_snapshot_works_with_sqlite_query_only_enabled(scope):
    platform, service, organization, _, waiting = scope
    platform.store.connection.execute("PRAGMA query_only=ON")
    try:
        snapshot = service.snapshot(organization.id)
    finally:
        platform.store.connection.execute("PRAGMA query_only=OFF")
    assert snapshot["organization"]["id"] == organization.id
    assert next(task for task in snapshot["tasks"] if task["id"] == waiting.id)["status"] == "pending"
    assert not platform.store.connection.in_transaction


def test_snapshot_keeps_one_committed_view_while_wal_writer_commits(scope, monkeypatch):
    platform, service, organization, role, _ = scope
    read_roles = service.roles
    with Store(platform.store.home) as writer:
        writer.connection.execute("PRAGMA busy_timeout=200")

        def commit_between_reads(org_id):
            with writer.transaction() as db:
                db.execute("UPDATE organizations SET name=? WHERE id=?", ("读取期间的新名称", organization.id))
                db.execute("UPDATE roles SET purpose=? WHERE id=?", ("读取期间的新职责", role.id))
                Store.emit(db, "snapshot.fixture_changed", payload={"organization_id": organization.id})
            return read_roles(org_id)

        monkeypatch.setattr(service, "roles", commit_between_reads)
        snapshot = service.snapshot(organization.id)
    assert snapshot["organization"]["name"] == organization.name
    assert snapshot["roles"][0]["purpose"] == role.purpose
    # 写入确实在独立连接提交；快照结束后才能在本连接读到新版本。
    assert service.get(organization.id).name == "读取期间的新名称"
    assert service.get_role(role.id).purpose == "读取期间的新职责"
    assert not platform.store.connection.in_transaction


def test_snapshot_can_read_while_another_connection_holds_the_writer(scope):
    platform, service, organization, _, _ = scope
    platform.store.connection.execute("PRAGMA busy_timeout=200")
    with Store(platform.store.home) as writer, writer.transaction() as db:
        db.execute("UPDATE organizations SET name=? WHERE id=?", ("尚未提交", organization.id))
        snapshot = service.snapshot(organization.id)
        assert snapshot["organization"]["name"] == organization.name
        assert writer.connection.in_transaction
    assert service.get(organization.id).name == "尚未提交"


def test_snapshot_joins_existing_transaction_without_committing_it(scope):
    platform, service, organization, _, waiting = scope
    with pytest.raises(RuntimeError, match="owner rollback"), platform.store.transaction() as db:
        db.execute("UPDATE organizations SET name=? WHERE id=?", ("未提交的调用方状态", organization.id))
        snapshot = service.snapshot(organization.id)
        assert snapshot["organization"]["name"] == "未提交的调用方状态"
        assert next(task for task in snapshot["tasks"] if task["id"] == waiting.id)["status"] == "pending"
        assert platform.store.connection.in_transaction
        Store.emit(db, "snapshot.must_rollback", workspace_id="fixture")
        raise RuntimeError("owner rollback")
    assert service.get(organization.id).name == organization.name
    assert platform.store.events("fixture") == []
    assert not platform.store.connection.in_transaction


def test_snapshot_failure_closes_its_own_read_transaction(scope, monkeypatch):
    platform, service, organization, _, _ = scope

    def failed_projection(_):
        raise RuntimeError("projection failed")

    with monkeypatch.context() as patch:
        patch.setattr(service, "roles", failed_projection)
        with pytest.raises(RuntimeError, match="projection failed"):
            service.snapshot(organization.id)
    assert not platform.store.connection.in_transaction
    assert service.snapshot(organization.id)["organization"]["id"] == organization.id
    with pytest.raises(ValueError):
        service.snapshot("missing")
    assert not platform.store.connection.in_transaction
