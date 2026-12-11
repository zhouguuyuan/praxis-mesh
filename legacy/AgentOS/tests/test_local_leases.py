"""本地原子租约回归：只使用 tmp_path 文件，不调用模型、命令或现有状态库。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import multiprocessing
from pathlib import Path
import sys
from threading import Barrier

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.coop import local_leases as leases
from AgentOS.coop import local_store_io as store_io
from AgentOS.core.errors import AgentOSError
from AgentOS.governance.authority.execution_policy import ExecutionRole


T1, T2 = "AGOS-TSK-0001", "AGOS-TSK-0002"


def make_plan(*, paths=("./src/a.py", "src/b.py"), dependent=False, version=1):
    return leases.LocalPlan(
        project_id="fixture-project", plan_id="fixture-plan", version=version,
        tasks=(
            leases.LocalTask(T1, required_capabilities=("python",), owned_files=(paths[0],)),
            leases.LocalTask(T2, required_capabilities=("python",), owned_files=(paths[1],),
                             depends_on=(T1,) if dependent else ()),
        ),
        agents=(leases.LocalAgent("agent-a", capabilities=("python",)),
                leases.LocalAgent("agent-b", capabilities=("python",))),
    )


def new_store(tmp_path, plan=None):
    store = leases.LocalLeaseStore(tmp_path / "controller-store")
    store.initialize(make_plan() if plan is None else plan, now=0.0)
    return store


@pytest.fixture
def store(tmp_path):
    return new_store(tmp_path)


def acquire(store, **changes):
    request = dict(project_id="fixture-project", plan_id="fixture-plan", plan_version=1,
                   task_id=T1, agent_id="agent-a", expected_generation=0,
                   request_id="acquire-1", now=10.0, ttl_seconds=20.0)
    request.update(changes)
    return store.acquire(**request)


def rejects_without_commit(store, code, action):
    before = Path(store.path).read_bytes()
    with pytest.raises(leases.LeaseRejected) as exc:
        action()
    assert exc.value.code == code
    assert Path(store.path).read_bytes() == before


def test_explicit_store_path_and_non_overwriting_initialization(tmp_path, monkeypatch):
    unrelated = tmp_path / "do-not-touch"
    monkeypatch.setenv("AGENTOS_ROOT", str(unrelated))
    with pytest.raises(leases.LeaseRejected, match="STORE_PATH"):
        leases.LocalLeaseStore("relative.json")
    directory = tmp_path / "fresh-controller"
    store = leases.LocalLeaseStore(directory)
    assert not directory.exists()
    store.initialize(make_plan(), now=0.0)
    assert store.identity is not None
    rejects_without_commit(store, "STORE_EXISTS", lambda: store.initialize(make_plan(), now=0.0))
    assert not unrelated.exists()


def test_foreign_state_schema_cannot_be_used_as_a_lease_store(tmp_path):
    path = tmp_path / "foreign.json"
    path.write_text('{"schema":"unrelated-state/1"}', encoding="utf-8")
    store = leases.LocalLeaseStore(path)
    before = path.read_bytes()
    with pytest.raises(leases.LeaseRejected, match="STORE_IDENTITY"):
        acquire(store)
    with pytest.raises(leases.LeaseRejected, match="STORE_EXISTS"):
        store.initialize(make_plan(), now=0.0)
    assert path.read_bytes() == before


def test_grant_atomically_binds_plan_generation_expiry_role_and_normalized_paths(store):
    handle = acquire(store)
    assert handle == leases.LeaseHandle(
        lease_id="local-lease-1", project_id="fixture-project", plan_id="fixture-plan", plan_version=1,
        task_id=T1, agent_id="agent-a", generation=1, expires_at=30.0,
        execution_role=ExecutionRole.SUB, owned_files=("src/a.py",),
    )
    state = store.snapshot()
    assert state["serial"] == 1
    assert state["generations"] == {T1: 1}
    assert state["leases"][handle.lease_id]["status"] == "ACTIVE"
    assert state["requests"] == {"acquire-1": {"kind": "ACQUIRE", "at": 10.0}}
    # 本地授予不改写项目文件，也不产生真实执行成功状态。
    assert state["plan"]["tasks"][T1]["status"] == "OPEN"
    assert not (Path(store.path).parent / "src").exists()


@pytest.mark.parametrize("field,value", [
    ("project_id", "another-project"), ("plan_id", "another-plan"), ("plan_version", 2),
])
def test_request_must_match_plan_inside_transaction(store, field, value):
    rejects_without_commit(store, "PLAN_MISMATCH", lambda: acquire(store, **{field: value}))


def test_dependencies_block_until_local_completion_is_atomically_committed(tmp_path):
    store = new_store(tmp_path, make_plan(dependent=True))
    rejects_without_commit(store, "DEPENDENCY_NOT_DONE", lambda: acquire(store, task_id=T2))
    upstream = acquire(store)
    # 已获得前置租约不等于前置 DONE。
    rejects_without_commit(store, "DEPENDENCY_NOT_DONE", lambda: acquire(
        store, task_id=T2, agent_id="agent-b", request_id="downstream"))
    store.complete(upstream, request_id="complete-upstream", now=11.0)
    downstream = acquire(store, task_id=T2, agent_id="agent-b", request_id="downstream", now=12.0)
    state = store.snapshot()
    assert downstream.task_id == T2
    assert state["plan"]["tasks"][T1]["status"] == "DONE"
    assert state["leases"][upstream.lease_id]["status"] == "COMPLETED"
    assert "不是外部测试通过或 Mission 完成" in leases.LocalLeaseStore.complete.__doc__


@pytest.mark.parametrize("agent,code", [
    (leases.LocalAgent("agent-a", role="MISSION_OWNER", capabilities=("python",)), "ROLE_MISMATCH"),
    (leases.LocalAgent("agent-a", execution_role=ExecutionRole.VERIFIER, capabilities=("python",)), "ROLE_MISMATCH"),
    (leases.LocalAgent("agent-a", capabilities=()), "CAPABILITY_MISMATCH"),
    (leases.LocalAgent("agent-a", capabilities=("python",), status="UNAVAILABLE"), "AGENT_UNAVAILABLE"),
])
def test_role_capability_and_availability_come_from_locked_plan_not_request(tmp_path, agent, code):
    plan = replace(make_plan(), agents=(agent,))
    store = new_store(tmp_path, plan)
    rejects_without_commit(store, code, lambda: acquire(store))


def test_non_sub_cannot_be_assigned_a_write_domain(tmp_path):
    plan = make_plan()
    task = replace(plan.tasks[0], execution_role=ExecutionRole.SUPER)
    store = leases.LocalLeaseStore(tmp_path / "new.json")
    with pytest.raises(leases.LeaseRejected, match="INVALID_PLAN"):
        store.initialize(replace(plan, tasks=(task, plan.tasks[1])), now=0.0)
    assert not Path(store.path).exists()


@pytest.mark.parametrize("paths", [
    ("src/a.py", "./src/a.py"), ("src/a.py", "src/tmp/../a.py"),
    ("src", "src/a.py"), ("src/a.py", "src"),
])
def test_normalized_same_and_parent_paths_cannot_be_leased_concurrently(tmp_path, paths):
    store = new_store(tmp_path, make_plan(paths=paths))
    first = acquire(store)
    rejects_without_commit(store, "PATH_CONFLICT", lambda: acquire(
        store, task_id=T2, agent_id="agent-b", request_id="conflict"))
    store.release(first, request_id="release", now=11.0)
    second = acquire(store, task_id=T2, agent_id="agent-b", request_id="conflict", now=12.0)
    assert second.task_id == T2


def test_failed_acquire_does_not_consume_request_or_generation(store):
    rejects_without_commit(store, "UNKNOWN_RESOURCE", lambda: acquire(store, agent_id="missing"))
    handle = acquire(store)
    assert handle.generation == 1
    assert handle.lease_id == "local-lease-1"


@pytest.mark.parametrize("ttl", [0, -1, True, float("nan"), float("inf"), leases.MAX_TTL_SECONDS + 1])
def test_invalid_ttl_has_no_partial_grant(store, ttl):
    with pytest.raises(leases.LeaseRejected):
        before = Path(store.path).read_bytes()
        acquire(store, ttl_seconds=ttl)
    assert Path(store.path).read_bytes() == before


def test_replay_protection_is_persistent_and_cross_operation(store):
    handle = acquire(store)
    reopened = leases.LocalLeaseStore(store.directory, identity=store.identity)
    rejects_without_commit(reopened, "REPLAY", lambda: acquire(reopened))
    rejects_without_commit(reopened, "REPLAY", lambda: reopened.release(
        handle, request_id="acquire-1", now=11.0))
    rejects_without_commit(reopened, "STALE_GENERATION", lambda: acquire(
        reopened, request_id="new-request", expected_generation=0, now=11.0))


def test_renewal_advances_generation_and_invalidates_every_field_of_old_handle(store):
    first = acquire(store)
    renewed = store.renew(first, request_id="renew", now=11.0, ttl_seconds=30.0)
    assert renewed.generation == first.generation + 1
    assert renewed.expires_at == 41.0
    assert renewed.lease_id == first.lease_id
    rejects_without_commit(store, "STALE_HANDLE", lambda: store.release(first, request_id="old-release", now=12.0))
    rejects_without_commit(store, "STALE_HANDLE", lambda: store.complete(first, request_id="old-complete", now=12.0))
    rejects_without_commit(store, "REPLAY", lambda: store.renew(
        renewed, request_id="renew", now=12.0, ttl_seconds=40.0))
    store.release(renewed, request_id="release", now=12.0)
    rejects_without_commit(store, "LEASE_INACTIVE", lambda: store.release(
        renewed, request_id="release-again", now=13.0))


@pytest.mark.parametrize("field,value", [
    ("agent_id", "agent-b"), ("task_id", T2), ("generation", 2),
    ("expires_at", 300.0), ("owned_files", ("other.py",)), ("execution_role", ExecutionRole.SUPER),
])
def test_handle_cannot_change_binding_generation_expiry_or_scope(store, field, value):
    handle = acquire(store)
    fake = replace(handle, **{field: value})
    rejects_without_commit(store, "STALE_HANDLE", lambda: store.release(fake, request_id="fake", now=11.0))


def test_exact_expiry_boundary_allows_reacquire_but_rejects_old_handle(store):
    first = acquire(store)
    rejects_without_commit(store, "LEASE_INACTIVE", lambda: store.renew(
        first, request_id="late-renew", now=30.0, ttl_seconds=20.0))
    second = acquire(store, agent_id="agent-b", expected_generation=1, request_id="reacquire", now=30.0)
    assert second.generation == 2
    assert second.lease_id != first.lease_id
    state = store.snapshot()
    assert state["leases"][first.lease_id]["status"] == "EXPIRED"
    rejects_without_commit(store, "STALE_GENERATION", lambda: store.release(
        first, request_id="old-handle", now=31.0))


def test_failed_operation_does_not_persist_expiry_cleanup_or_time(store):
    first = acquire(store)
    rejects_without_commit(store, "UNKNOWN_RESOURCE", lambda: acquire(
        store, agent_id="missing", now=31.0, request_id="failed"))
    state = store.snapshot()
    assert state["leases"][first.lease_id]["status"] == "ACTIVE"
    assert state["last_now"] == 10.0
    # 不读墙上时钟；传入时刻的 expires_at 仍使它无法续期。
    rejects_without_commit(store, "LEASE_INACTIVE", lambda: store.release(first, request_id="expired", now=31.0))


def test_time_regression_cannot_revive_an_expired_or_replaced_lease(store):
    first = acquire(store)
    second = acquire(store, task_id=T2, agent_id="agent-b", request_id="later", now=31.0)
    assert second.expires_at == 51.0
    rejects_without_commit(store, "TIME_REGRESSION", lambda: store.release(first, request_id="rewind", now=20.0))


def test_plan_replace_is_cas_and_preserves_replay_and_generation_highwater(store):
    first = acquire(store)
    version_two = replace(make_plan(), version=2)
    rejects_without_commit(store, "PLAN_IN_USE", lambda: store.replace_plan(
        version_two, expected_version=1, request_id="replace", now=11.0))
    store.release(first, request_id="release", now=11.0)
    store.replace_plan(version_two, expected_version=1, request_id="replace", now=12.0)
    rejects_without_commit(store, "PLAN_MISMATCH", lambda: acquire(
        store, plan_version=1, expected_generation=1, request_id="stale-plan", now=13.0))
    rejects_without_commit(store, "REPLAY", lambda: acquire(
        store, plan_version=2, expected_generation=1, request_id="acquire-1", now=13.0))
    rejects_without_commit(store, "STALE_GENERATION", lambda: acquire(
        store, plan_version=2, expected_generation=0, request_id="old-generation", now=13.0))
    current = acquire(store, plan_version=2, expected_generation=1, request_id="version-two", now=13.0)
    assert current.generation == 2
    assert current.plan_version == 2


def test_plan_revision_rechecks_new_capabilities_on_next_acquire(store):
    plan = make_plan(version=2)
    plan = replace(plan, tasks=(replace(plan.tasks[0], required_capabilities=("rust",)), plan.tasks[1]))
    store.replace_plan(plan, expected_version=1, request_id="revise", now=1.0)
    rejects_without_commit(store, "CAPABILITY_MISMATCH", lambda: acquire(store, plan_version=2))


def test_plan_revision_cannot_delete_tasks_or_regress_done(store):
    first = acquire(store)
    store.complete(first, request_id="done", now=11.0)
    rejects_without_commit(store, "DONE_REGRESSION", lambda: store.replace_plan(
        make_plan(version=2), expected_version=1, request_id="regress", now=12.0))
    plan = replace(make_plan(version=2), tasks=())
    rejects_without_commit(store, "TASK_REMOVAL", lambda: store.replace_plan(
        plan, expected_version=1, request_id="delete", now=12.0))


@pytest.mark.parametrize("change", [
    {"owned_files": ("src/changed.py",)},
    {"required_capabilities": ("python", "rust")},
    {"required_capabilities": ()},
    {"required_role": "INTEGRATION_OWNER"},
    {"execution_role": ExecutionRole.VERIFIER},
    {"depends_on": ("AGOS-TSK-0003",)},
])
def test_done_execution_definition_and_dependencies_cannot_reuse_completion(tmp_path, change):
    original = make_plan(dependent=True)
    # 空写域使执行角色变更本身结构合法，确保命中 DONE 定义冻结，而非前置格式校验。
    original = replace(original, tasks=(replace(original.tasks[0], owned_files=()), original.tasks[1],
                                        leases.LocalTask("AGOS-TSK-0003")))
    store = new_store(tmp_path, original)
    first = acquire(store)
    store.complete(first, request_id="original-completion", now=11.0)
    before = store.snapshot()
    changed_done = replace(original.tasks[0], status="DONE", **change)
    revision = replace(original, version=2, tasks=(changed_done, *original.tasks[1:]))
    rejects_without_commit(store, "DONE_DEFINITION_CHANGED", lambda: store.replace_plan(
        revision, expected_version=1, request_id="changed-definition", now=12.0))
    # 被拒的 v2 不能携带 A 的旧 DONE 放行 B；整个计划、完成租约及账本保持原样。
    rejects_without_commit(store, "PLAN_MISMATCH", lambda: acquire(
        store, plan_version=2, task_id=T2, agent_id="agent-b", request_id="b-in-rejected-version", now=13.0))
    assert store.snapshot() == before
    assert before["leases"][first.lease_id]["status"] == "COMPLETED"
    assert before["leases"][first.lease_id]["plan_version"] == 1


def test_unchanged_done_definition_allows_revision_and_preserves_original_completion_binding(tmp_path):
    original = make_plan(dependent=True)
    store = new_store(tmp_path, original)
    first = acquire(store)
    store.complete(first, request_id="original-completion", now=11.0)
    before = store.snapshot()
    # 正控：路径别名、角色大小写及能力重复项经规范化后并未改变执行定义。
    same_done = replace(original.tasks[0], status="DONE", owned_files=("src//a.py",),
                        required_role="domain-engineer", required_capabilities=("python", "python"))
    revision = replace(original, version=2, tasks=(same_done, original.tasks[1]))
    store.replace_plan(revision, expected_version=1, request_id="unchanged-definition", now=12.0)
    after = store.snapshot()
    assert after["plan"]["tasks"][T1] == before["plan"]["tasks"][T1]
    assert after["leases"] == before["leases"]
    assert after["generations"] == before["generations"]
    assert after["requests"]["original-completion"] == before["requests"]["original-completion"]
    assert after["leases"][first.lease_id]["plan_version"] == 1
    downstream = acquire(store, plan_version=2, task_id=T2, agent_id="agent-b", request_id="unchanged-b", now=13.0)
    assert downstream.task_id == T2


def test_new_work_requires_new_task_id_and_b_waits_for_its_own_completion(tmp_path):
    original = make_plan(dependent=True)
    store = new_store(tmp_path, original)
    old_a = acquire(store)
    store.complete(old_a, request_id="old-a-complete", now=11.0)
    before = store.snapshot()
    new_id = "AGOS-TSK-0003"
    new_work = leases.LocalTask(new_id, required_capabilities=("rust",), owned_files=("src/new-a.py",))
    new_b = replace(original.tasks[1], depends_on=(T1, new_id))
    revision = replace(original, version=2,
                       tasks=(replace(original.tasks[0], status="DONE"), new_b, new_work),
                       agents=(original.agents[0], replace(original.agents[1], capabilities=("python", "rust"))))
    store.replace_plan(revision, expected_version=1, request_id="new-work-plan", now=12.0)
    # A 的旧完成记录仍然存在，但不能证明新工作已完成。
    rejects_without_commit(store, "DEPENDENCY_NOT_DONE", lambda: acquire(
        store, plan_version=2, task_id=T2, agent_id="agent-a", request_id="waiting-b", now=13.0))
    new_a = acquire(store, plan_version=2, task_id=new_id, agent_id="agent-b",
                    request_id="new-a-acquire", now=13.0)
    assert new_a.task_id != old_a.task_id
    assert new_a.lease_id != old_a.lease_id
    assert new_a.owned_files == ("src/new-a.py",)
    # 取得新租约也不是新工作 DONE；旧完成句柄不能代替新任务完成。
    rejects_without_commit(store, "DEPENDENCY_NOT_DONE", lambda: acquire(
        store, plan_version=2, task_id=T2, agent_id="agent-a", request_id="waiting-b", now=14.0))
    rejects_without_commit(store, "PLAN_MISMATCH", lambda: store.complete(
        old_a, request_id="reuse-old-a", now=14.0))
    store.complete(new_a, request_id="new-a-complete", now=14.0)
    downstream = acquire(store, plan_version=2, task_id=T2, agent_id="agent-a", request_id="waiting-b", now=15.0)
    assert downstream.task_id == T2
    after = store.snapshot()
    assert after["leases"][old_a.lease_id] == before["leases"][old_a.lease_id]
    assert after["requests"]["old-a-complete"] == before["requests"]["old-a-complete"]
    assert after["leases"][new_a.lease_id]["status"] == "COMPLETED"
    assert after["leases"][new_a.lease_id]["task_id"] == new_id
    assert after["leases"][new_a.lease_id]["plan_version"] == 2


def test_invalid_dag_never_creates_a_business_state_file(tmp_path):
    plan = make_plan()
    cycle = replace(plan, tasks=(replace(plan.tasks[0], depends_on=(T2,)), replace(plan.tasks[1], depends_on=(T1,))))
    store = leases.LocalLeaseStore(tmp_path / "bad.json")
    with pytest.raises(AgentOSError, match="成环"):
        store.initialize(cycle, now=0.0)
    assert not Path(store.path).exists()


def test_atomic_replace_failure_rolls_back_grant_and_replay_record(store, monkeypatch):
    before = Path(store.path).read_bytes()

    def fail_before_replace(*args, **kwargs):
        raise OSError("fixture: 替换提交前失败")

    with monkeypatch.context() as scoped:
        scoped.setattr(store_io.os, "replace", fail_before_replace)
        with pytest.raises(OSError, match="替换提交前失败"):
            acquire(store)
    assert Path(store.path).read_bytes() == before
    assert list(Path(store.path).parent.glob(".pending-*")) == []
    assert acquire(store).generation == 1


def test_atomic_replace_failure_does_not_publish_partial_done(tmp_path, monkeypatch):
    store = new_store(tmp_path, make_plan(dependent=True))
    first = acquire(store)
    before = Path(store.path).read_bytes()

    def fail_before_replace(*args, **kwargs):
        raise OSError("fixture: 完成提交失败")

    with monkeypatch.context() as scoped:
        scoped.setattr(store_io.os, "replace", fail_before_replace)
        with pytest.raises(OSError):
            store.complete(first, request_id="complete", now=11.0)
    assert Path(store.path).read_bytes() == before
    rejects_without_commit(store, "DEPENDENCY_NOT_DONE", lambda: acquire(
        store, task_id=T2, agent_id="agent-b", request_id="dependent", now=12.0))
    # 同一完成请求 ID 未被失败消耗。
    store.complete(first, request_id="complete", now=12.0)


def threaded_race(store, requests):
    barrier = Barrier(len(requests))

    def contender(request):
        barrier.wait(timeout=10)
        try:
            return acquire(leases.LocalLeaseStore(store.directory, identity=store.identity), **request)
        except leases.LeaseRejected as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(contender, requests))


def test_concurrent_same_task_has_exactly_one_lease_and_one_consumed_request(store):
    results = threaded_race(store, [
        {"agent_id": "agent-a", "request_id": "racer-a"},
        {"agent_id": "agent-b", "request_id": "racer-b"},
    ])
    assert sum(isinstance(result, leases.LeaseHandle) for result in results) == 1
    assert "STALE_GENERATION" in results
    state = store.snapshot()
    assert len(state["leases"]) == len(state["requests"]) == state["serial"] == 1
    assert state["generations"] == {T1: 1}


def test_concurrent_conflicting_paths_have_one_winner_without_partial_loser(tmp_path):
    store = new_store(tmp_path, make_plan(paths=("src/a.py", "./src/a.py")))
    results = threaded_race(store, [
        {"task_id": T1, "agent_id": "agent-a", "request_id": "racer-a"},
        {"task_id": T2, "agent_id": "agent-b", "request_id": "racer-b"},
    ])
    assert sum(isinstance(result, leases.LeaseHandle) for result in results) == 1
    assert "PATH_CONFLICT" in results
    assert len(store.snapshot()["generations"]) == 1


def test_concurrent_same_agent_is_not_overallocated(store):
    results = threaded_race(store, [
        {"task_id": T1, "request_id": "racer-a"},
        {"task_id": T2, "request_id": "racer-b"},
    ])
    assert sum(isinstance(result, leases.LeaseHandle) for result in results) == 1
    assert "AGENT_LEASED" in results


def test_nonconflicting_concurrent_tasks_both_obtain_leases_without_lost_update(store):
    results = threaded_race(store, [
        {"task_id": T1, "agent_id": "agent-a", "request_id": "racer-a"},
        {"task_id": T2, "agent_id": "agent-b", "request_id": "racer-b"},
    ])
    assert all(isinstance(result, leases.LeaseHandle) for result in results)
    state = store.snapshot()
    assert len(state["leases"]) == len(state["requests"]) == state["serial"] == 2
    assert state["generations"] == {T1: 1, T2: 1}


def test_concurrent_replay_id_is_consumed_by_only_one_successful_transaction(store):
    results = threaded_race(store, [
        {"task_id": T1, "agent_id": "agent-a", "request_id": "same-nonce"},
        {"task_id": T2, "agent_id": "agent-b", "request_id": "same-nonce"},
    ])
    assert sum(isinstance(result, leases.LeaseHandle) for result in results) == 1
    assert "REPLAY" in results
    state = store.snapshot()
    assert len(state["leases"]) == len(state["requests"]) == state["serial"] == 1


def test_plan_revision_and_acquire_cannot_commit_against_different_versions(store):
    barrier = Barrier(2)

    def grant():
        barrier.wait(timeout=10)
        try:
            acquire(leases.LocalLeaseStore(store.directory, identity=store.identity))
            return "GRANTED"
        except leases.LeaseRejected as exc:
            return exc.code

    def revise():
        barrier.wait(timeout=10)
        try:
            leases.LocalLeaseStore(store.directory, identity=store.identity).replace_plan(
                make_plan(version=2), expected_version=1, request_id="revision", now=10.0)
            return "REVISED"
        except leases.LeaseRejected as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        grant_future, revision_future = pool.submit(grant), pool.submit(revise)
        pair = (grant_future.result(timeout=20), revision_future.result(timeout=20))
    assert pair in (("GRANTED", "PLAN_IN_USE"), ("PLAN_MISMATCH", "REVISED"))
    state = store.snapshot()
    assert len(state["requests"]) == 1
    if pair[0] == "GRANTED":
        assert state["plan"]["version"] == 1
        assert len(state["leases"]) == 1
    else:
        assert state["plan"]["version"] == 2
        assert state["leases"] == {}


@pytest.mark.parametrize("kind", ["renew", "release", "replace_plan"])
def test_other_transition_commit_failures_leave_every_business_field_unchanged(store, monkeypatch, kind):
    handle = acquire(store)
    if kind == "replace_plan":
        store.release(handle, request_id="pre-release", now=11.0)
    before = Path(store.path).read_bytes()

    def fail_commit(*args, **kwargs):
        raise OSError("fixture: 提交失败")

    def invoke():
        if kind == "renew":
            return store.renew(handle, request_id="transition", now=12.0, ttl_seconds=30.0)
        if kind == "release":
            return store.release(handle, request_id="transition", now=12.0)
        return store.replace_plan(make_plan(version=2), expected_version=1, request_id="transition", now=12.0)

    with monkeypatch.context() as scoped:
        scoped.setattr(store_io.os, "replace", fail_commit)
        with pytest.raises(OSError, match="提交失败"):
            invoke()
    assert Path(store.path).read_bytes() == before
    assert "transition" not in store.snapshot()["requests"]
    invoke()
    assert "transition" in store.snapshot()["requests"]


def _process_contender(path, identity, barrier, queue, suffix):
    # 只访问传入的临时 fixture 文件，无默认状态根或外部命令。
    barrier.wait(timeout=20)
    try:
        acquire(leases.LocalLeaseStore(path, identity=identity), agent_id=f"agent-{suffix}", request_id=f"process-{suffix}")
        queue.put("GRANTED")
    except leases.LeaseRejected as exc:
        queue.put(exc.code)


def test_separate_processes_share_the_same_file_lock(store):
    context = multiprocessing.get_context("spawn")
    barrier, queue = context.Barrier(2), context.Queue()
    children = [context.Process(target=_process_contender, args=(store.directory, store.identity, barrier, queue, suffix))
                for suffix in ("a", "b")]
    try:
        for child in children:
            child.start()
        results = [queue.get(timeout=30) for _ in children]
        for child in children:
            child.join(timeout=20)
            assert child.exitcode == 0
        assert sorted(results) == ["GRANTED", "STALE_GENERATION"]
        assert len(store.snapshot()["leases"]) == 1
    finally:
        for child in children:
            if child.pid is not None:
                if child.is_alive():
                    child.terminate()
                child.join(timeout=10)
        queue.close()
        queue.join_thread()
