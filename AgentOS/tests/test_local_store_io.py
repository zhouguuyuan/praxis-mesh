"""控制器 store 身份、别名/替换竞态与进程崩溃回归；只写临时 fixture。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import json
import multiprocessing
import os
from pathlib import Path
import stat
import sys
from threading import Barrier

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.coop import local_leases as leases
from AgentOS.coop import local_store_io as io


TASK = "AGOS-TSK-0001"


def plan():
    return leases.LocalPlan("isolated-project", "plan", 1,
                            (leases.LocalTask(TASK, owned_files=("src/a.py",)),),
                            (leases.LocalAgent("agent"),))


def grant(store, *, request="grant", expected_generation=0):
    return store.acquire(project_id="isolated-project", plan_id="plan", plan_version=1,
                         task_id=TASK, agent_id="agent", expected_generation=expected_generation,
                         request_id=request, now=10.0, ttl_seconds=20.0)


@pytest.fixture
def store(tmp_path):
    result = leases.LocalLeaseStore(tmp_path / "controller")
    result.initialize(plan(), now=0.0)
    return result


def reopen(store, path=None):
    return leases.LocalLeaseStore(store.directory if path is None else path, identity=store.identity)


def create_private_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def test_store_identity_is_explicit_and_files_are_private_regular_single_links(store):
    assert type(store.identity) is io.StoreIdentity
    assert stat.S_IMODE(os.stat(store.directory).st_mode) == 0o700
    for name in (io.STATE, io.LOCK):
        info = os.stat(Path(store.directory) / name)
        assert stat.S_ISREG(info.st_mode)
        assert info.st_nlink == 1
        assert stat.S_IMODE(info.st_mode) == 0o600
    with pytest.raises(leases.LeaseRejected, match="STORE_IDENTITY"):
        grant(leases.LocalLeaseStore(store.directory))
    # 任意盘上 JSON/字典不会被自动提升为控制器收据。
    with pytest.raises(leases.LeaseRejected, match="STORE_IDENTITY"):
        leases.LocalLeaseStore(store.directory, identity=asdict(store.identity))
    assert grant(reopen(store)).generation == 1


@pytest.mark.parametrize("name", [io.STATE, io.LOCK])
@pytest.mark.parametrize("alias_kind", ["symlink", "hardlink"])
def test_state_and_lock_aliases_block_without_a_business_commit(store, tmp_path, name, alias_kind):
    directory = Path(store.directory)
    target = directory / name
    before = Path(store.path).read_bytes()
    original = directory / (name + "-original")
    if alias_kind == "symlink":
        target.rename(original)
        target.symlink_to(original)
    else:
        os.link(target, tmp_path / (name + "-hard-alias"))
    with pytest.raises((leases.LeaseRejected, OSError)):
        grant(reopen(store))
    assert Path(store.path).read_bytes() == before
    assert (directory / io.BLOCKED).exists()
    if alias_kind == "symlink":
        target.unlink()
        original.rename(target)
    else:
        (tmp_path / (name + "-hard-alias")).unlink()
    # 修复名字本身不能自动撤销阻断，也不能重新取得 generation 1。
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        grant(reopen(store), request="after-restore")


@pytest.mark.parametrize("kind", ["symlink", "hardlink"])
def test_state_file_alias_cannot_be_used_as_an_independent_store(store, tmp_path, kind):
    alias = tmp_path / "state-alias.json"
    if kind == "symlink":
        alias.symlink_to(store.path)
    else:
        os.link(store.path, alias)
    before = Path(store.path).read_bytes()
    with pytest.raises((leases.LeaseRejected, OSError)):
        grant(reopen(store, alias))
    with pytest.raises(leases.LeaseRejected, match="STORE_EXISTS"):
        leases.LocalLeaseStore(alias).initialize(plan(), now=0.0)
    assert Path(store.path).read_bytes() == before
    if kind == "hardlink":
        with pytest.raises(leases.LeaseRejected, match="STORE_FILE"):
            grant(reopen(store))
    else:
        assert grant(reopen(store)).generation == 1


def test_directory_symlink_and_parent_symlink_are_not_followed(store, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(store.directory, target_is_directory=True)
    with pytest.raises((leases.LeaseRejected, OSError)):
        grant(reopen(store, alias))
    parent_alias = tmp_path / "parent-alias"
    parent_alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises((leases.LeaseRejected, OSError)):
        grant(reopen(store, parent_alias / "controller"))
    assert grant(reopen(store)).generation == 1


def test_copied_store_cannot_be_adopted_with_path_or_original_identity(store, tmp_path):
    copied = tmp_path / "copied"
    copied.mkdir(mode=0o700)
    for name in (io.STATE, io.LOCK):
        create_private_file(copied / name, (Path(store.directory) / name).read_bytes())
    with pytest.raises(leases.LeaseRejected, match="STORE_IDENTITY"):
        grant(leases.LocalLeaseStore(copied))
    with pytest.raises(leases.LeaseRejected, match="STORE_IDENTITY"):
        grant(reopen(store, copied))
    # 不得对身份不匹配的另一个目录写阻断标志。
    assert not (copied / io.BLOCKED).exists()
    assert grant(reopen(store)).generation == 1


@pytest.mark.parametrize("name", [io.STATE, io.LOCK])
@pytest.mark.parametrize("kind", ["fifo", "directory", "group-readable"])
def test_only_strict_private_regular_files_are_accepted(store, name, kind):
    target = Path(store.directory) / name
    if kind == "group-readable":
        target.chmod(0o640)  # 仅更改临时 fixture，不涉及用户或生产权限。
    else:
        target.rename(target.with_name(name + "-saved"))
        if kind == "fifo":
            os.mkfifo(target, 0o600)
        else:
            target.mkdir(mode=0o700)
    with pytest.raises((leases.LeaseRejected, OSError)):
        grant(reopen(store))
    assert (Path(store.directory) / io.BLOCKED).exists()


def test_missing_lock_is_never_recreated_during_recovery(store):
    target = Path(store.directory) / io.LOCK
    target.unlink()
    with pytest.raises((leases.LeaseRejected, OSError)):
        grant(reopen(store))
    assert not target.exists()
    with pytest.raises(leases.LeaseRejected, match="STORE_EXISTS"):
        leases.LocalLeaseStore(store.directory).initialize(plan(), now=0.0)
    assert not target.exists()


def test_missing_state_is_never_reinitialized_with_saved_identity(store):
    Path(store.path).unlink()
    with pytest.raises((leases.LeaseRejected, OSError)):
        grant(reopen(store))
    with pytest.raises(leases.LeaseRejected, match="STORE_EXISTS"):
        leases.LocalLeaseStore(store.directory).initialize(plan(), now=0.0)
    assert not Path(store.path).exists()


def test_hardlink_introduced_after_read_is_caught_before_commit(store, tmp_path, monkeypatch):
    read = io._read
    state_inode = os.stat(store.path).st_ino
    linked = False
    before = Path(store.path).read_bytes()

    def inject_link(fd):
        nonlocal linked
        result = read(fd)
        if not linked and os.fstat(fd).st_ino == state_inode:
            os.link(store.path, tmp_path / "late-alias")
            linked = True
        return result

    monkeypatch.setattr(io, "_read", inject_link)
    with pytest.raises(leases.LeaseRejected, match="STORE_FILE"):
        grant(store)
    assert linked
    assert Path(store.path).read_bytes() == before
    assert (Path(store.directory) / io.BLOCKED).exists()


def test_lock_replacement_between_open_and_flock_does_not_split_authority(store, monkeypatch):
    real_flock = io.fcntl.flock
    lock_path = Path(store.directory) / io.LOCK
    old_bytes = lock_path.read_bytes()
    swapped = False
    before = Path(store.path).read_bytes()

    def swap_before_flock(fd, mode):
        nonlocal swapped
        if not swapped and os.fstat(fd).st_ino == store.identity.lock_inode:
            swapped = True
            lock_path.rename(lock_path.with_name("old-lock"))
            create_private_file(lock_path, old_bytes)
        return real_flock(fd, mode)

    monkeypatch.setattr(io.fcntl, "flock", swap_before_flock)
    with pytest.raises(leases.LeaseRejected, match="STORE_REPLACED"):
        grant(store)
    assert Path(store.path).read_bytes() == before
    assert (Path(store.directory) / io.BLOCKED).exists()
    with pytest.raises(leases.LeaseRejected):
        grant(reopen(store), request="new-lock-request")


def test_directory_replacement_during_commit_cannot_redirect_dirfd_writes(store, tmp_path, monkeypatch):
    real_replace = io.os.replace
    original = Path(store.directory)
    moved = tmp_path / "controller-moved"
    redirected = False

    def move_directory(src, dst, *, src_dir_fd, dst_dir_fd):
        nonlocal redirected
        assert src_dir_fd == dst_dir_fd
        assert os.fstat(dst_dir_fd).st_ino == store.identity.directory_inode
        if not redirected:
            redirected = True
            original.rename(moved)
            original.mkdir(mode=0o700)
            create_private_file(original / io.STATE, b"foreign-state")
        return real_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    with monkeypatch.context() as scoped:
        scoped.setattr(io.os, "replace", move_directory)
        result = grant(store)
    assert result.generation == 1
    assert (original / io.STATE).read_bytes() == b"foreign-state"
    with pytest.raises(leases.LeaseRejected, match="STORE_IDENTITY"):
        grant(reopen(store), request="redirected")
    recovered = reopen(store, moved)
    assert recovered.snapshot()["generations"] == {TASK: 1}
    with pytest.raises(leases.LeaseRejected, match="STALE_GENERATION"):
        grant(recovered, request="not-generation-one-again")


def test_last_moment_source_replacement_is_uncertain_and_blocks_not_a_grant(store, tmp_path, monkeypatch):
    real_replace = io.os.replace
    directory = Path(store.directory)
    victim = tmp_path / "victim"
    create_private_file(victim, b"must-not-be-written")

    def swap_source(src, dst, *, src_dir_fd, dst_dir_fd):
        # 注入发生在最后一次检查后；不能宣称检查本身消除了任意同 UID 写者的竞态。
        (directory / src).rename(directory / "detached-stage")
        (directory / src).symlink_to(victim)
        return real_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr(io.os, "replace", swap_source)
    with pytest.raises(leases.StoreCommitUncertain, match="COMMIT_UNCERTAIN"):
        grant(store)
    assert victim.read_bytes() == b"must-not-be-written"
    assert (directory / io.BLOCKED).exists()
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        grant(reopen(store), request="after-unsafe-replace")


def test_post_rename_directory_sync_failure_is_not_reported_as_rollback(store, monkeypatch):
    real_sync = io.os.fsync
    failed = False

    def fail_first_directory_sync(fd):
        nonlocal failed
        if not failed and os.fstat(fd).st_ino == store.identity.directory_inode:
            failed = True
            raise OSError("fixture: directory fsync failed")
        return real_sync(fd)

    with monkeypatch.context() as scoped:
        scoped.setattr(io.os, "fsync", fail_first_directory_sync)
        with pytest.raises(leases.StoreCommitUncertain, match="COMMIT_UNCERTAIN"):
            grant(store)
    # 仅离线 fixture 检查：状态可能已提交，因此不能承诺失败后 generation 仍为零。
    state = json.loads(Path(store.path).read_text(encoding="utf-8"))
    assert state["generations"] == {TASK: 1}
    assert "grant" in state["requests"]
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        grant(reopen(store), request="must-not-retry")


def test_canonical_and_directory_alias_race_cannot_both_get_generation_one(store, tmp_path):
    alias = tmp_path / "racing-alias"
    alias.symlink_to(store.directory, target_is_directory=True)
    barrier = Barrier(2)

    def contender(path):
        barrier.wait(timeout=10)
        try:
            return grant(reopen(store, path))
        except (leases.LeaseRejected, OSError):
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(contender, (store.directory, alias)))
    assert sum(result is not None for result in results) == 1
    assert store.snapshot()["generations"] == {TASK: 1}


@pytest.mark.parametrize("kind", ["grant", "renew", "release", "complete", "replace_plan"])
def test_real_replace_followed_by_exception_is_uncertain_and_blocks_every_transition(store, monkeypatch, kind):
    handle = None
    if kind != "grant":
        handle = grant(store)
    if kind == "replace_plan":
        store.release(handle, request_id="pre-release", now=11.0)
    before = Path(store.path).read_bytes()
    real_replace = io.os.replace
    fault = OSError("fixture: real replacement completed before exception")
    calls = []

    def replace_then_raise(src, dst, **kwargs):
        calls.append((src, dst))
        real_replace(src, dst, **kwargs)
        raise fault

    def invoke():
        if kind == "grant":
            return grant(store, request="transition")
        if kind == "renew":
            return store.renew(handle, request_id="transition", now=12.0, ttl_seconds=30.0)
        if kind == "release":
            return store.release(handle, request_id="transition", now=12.0)
        if kind == "complete":
            return store.complete(handle, request_id="transition", now=12.0)
        return store.replace_plan(replace(plan(), version=2), expected_version=1,
                                  request_id="transition", now=12.0)

    with monkeypatch.context() as scoped:
        scoped.setattr(io.os, "replace", replace_then_raise)
        with pytest.raises(leases.StoreCommitUncertain, match="COMMIT_UNCERTAIN") as exc:
            invoke()
    assert exc.value.__cause__ is fault
    assert len(calls) == 1  # 不能自动重试底层 replacement。
    assert Path(store.path).read_bytes() != before
    committed = json.loads(Path(store.path).read_text(encoding="utf-8"))
    assert "transition" in committed["requests"]
    if kind == "grant":
        assert committed["generations"] == {TASK: 1}
    elif kind == "renew":
        assert committed["generations"] == {TASK: 2}
    elif kind == "release":
        assert committed["leases"][handle.lease_id]["status"] == "RELEASED"
    elif kind == "complete":
        assert committed["plan"]["tasks"][TASK]["status"] == "DONE"
    else:
        assert committed["plan"]["version"] == 2
    assert (Path(store.directory) / io.BLOCKED).exists()
    for blocked in (store, reopen(store)):
        with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
            grant(blocked, request="no-automatic-retry")


def test_initial_real_replace_then_exception_is_not_misreported_as_failed_creation(tmp_path, monkeypatch):
    store = leases.LocalLeaseStore(tmp_path / "uncertain-initialization")
    real_replace = io.os.replace

    def replace_then_raise(src, dst, **kwargs):
        real_replace(src, dst, **kwargs)
        raise OSError("fixture: initialized state was already replaced")

    with monkeypatch.context() as scoped:
        scoped.setattr(io.os, "replace", replace_then_raise)
        with pytest.raises(leases.StoreCommitUncertain, match="COMMIT_UNCERTAIN"):
            store.initialize(plan(), now=0.0)
    assert Path(store.path).exists()
    assert json.loads(Path(store.path).read_text(encoding="utf-8"))["serial"] == 0
    assert (Path(store.directory) / io.BLOCKED).exists()
    assert store.identity is None  # 不发布成功初始化的控制器收据。
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        grant(store)
    with pytest.raises(leases.LeaseRejected, match="STORE_EXISTS"):
        leases.LocalLeaseStore(store.directory).initialize(plan(), now=0.0)


def test_replace_exception_with_locked_proof_of_no_commit_preserves_original_error_contract(store, monkeypatch):
    before = Path(store.path).read_bytes()
    fault = OSError("fixture: replacement did not run")
    calls = []

    def fail_without_replace(*args, **kwargs):
        calls.append(True)
        raise fault

    with monkeypatch.context() as scoped:
        scoped.setattr(io.os, "replace", fail_without_replace)
        with pytest.raises(OSError) as exc:
            grant(store)
    assert exc.value is fault
    assert len(calls) == 1
    assert Path(store.path).read_bytes() == before
    assert not (Path(store.directory) / io.BLOCKED).exists()
    assert list(Path(store.directory).glob(".pending-*")) == []
    assert reopen(store).snapshot()["requests"] == {}
    # 调用方可在明确未提交后自行重新发起；实现本身没有自动重试。
    assert grant(store).generation == 1


def test_replace_attempt_with_failed_no_commit_proof_is_blocked_even_if_bytes_look_unchanged(store, monkeypatch):
    before = Path(store.path).read_bytes()
    real_stat = io.os.stat
    attempted = False

    def fail_without_replace(*args, **kwargs):
        nonlocal attempted
        attempted = True
        raise OSError("fixture: replace outcome requires proof")

    def deny_destination_inspection(path, *args, **kwargs):
        if attempted and path == io.STATE:
            raise OSError("fixture: cannot inspect destination while proving non-commit")
        return real_stat(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(io.os, "replace", fail_without_replace)
        scoped.setattr(io.os, "stat", deny_destination_inspection)
        with pytest.raises(leases.StoreCommitUncertain, match="COMMIT_UNCERTAIN"):
            grant(store)
    assert Path(store.path).read_bytes() == before
    assert (Path(store.directory) / io.BLOCKED).exists()
    assert list(Path(store.directory).glob(".pending-*"))  # 不确定时保留暂存项用于离线核查。
    for blocked in (store, reopen(store)):
        with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
            grant(blocked, request="cannot-retry")


def test_confirmed_pre_attempt_failure_does_not_attempt_replace_or_block(store, monkeypatch):
    before = Path(store.path).read_bytes()
    real_sync = io.os.fsync
    fault = OSError("fixture: staging sync failed before replacement attempt")

    def fail_stage_sync(fd):
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and info.st_ino != store.identity.lock_inode:
            raise fault
        return real_sync(fd)

    def must_not_replace(*args, **kwargs):
        pytest.fail("提交点前失败不得尝试 replacement")

    with monkeypatch.context() as scoped:
        scoped.setattr(io.os, "fsync", fail_stage_sync)
        scoped.setattr(io.os, "replace", must_not_replace)
        with pytest.raises(OSError) as exc:
            grant(store)
    assert exc.value is fault
    assert Path(store.path).read_bytes() == before
    assert not (Path(store.directory) / io.BLOCKED).exists()
    assert list(Path(store.directory).glob(".pending-*")) == []
    assert grant(store).generation == 1


def _crash_worker(directory, identity, phase):
    store = leases.LocalLeaseStore(directory, identity=identity)
    real_replace = io.os.replace

    def crash_at_replace(src, dst, **kwargs):
        if phase == "before":
            os._exit(31)
        real_replace(src, dst, **kwargs)
        os._exit(32)  # 模拟进程崩溃，不是断电耐久性证明。

    io.os.replace = crash_at_replace
    grant(store)


@pytest.mark.parametrize("phase", ["before", "after"])
def test_process_crash_recovery_preserves_store_identity_and_generation(store, phase):
    process = multiprocessing.get_context("spawn").Process(
        target=_crash_worker, args=(store.directory, store.identity, phase))
    process.start()
    try:
        process.join(timeout=30)
        assert process.exitcode == (31 if phase == "before" else 32)
        recovered = reopen(store)
        state = recovered.snapshot()
        if phase == "before":
            assert state["generations"] == {}
            assert list(Path(store.directory).glob(".pending-*"))
            assert grant(recovered).generation == 1
        else:
            assert state["generations"] == {TASK: 1}
            with pytest.raises(leases.LeaseRejected, match="REPLAY"):
                grant(recovered)
            with pytest.raises(leases.LeaseRejected, match="STALE_GENERATION"):
                grant(recovered, request="after-crash")
        assert recovered.identity == store.identity
        # 身份丢失时不从盘上状态/遗留文件猜测身份。
        with pytest.raises(leases.LeaseRejected, match="STORE_IDENTITY"):
            grant(leases.LocalLeaseStore(store.directory))
    finally:
        if process.is_alive():
            process.terminate()
        process.join(timeout=10)


def test_unproven_hostile_writer_and_production_boundary_remains_explicit():
    assert "不能证明对这种写者竞态安全" in io.__doc__
    assert "仍阻断生产/不可信共享目录" in io.__doc__
    assert "没有对任意" in leases.__doc__
    assert "COMMIT_UNCERTAIN" in leases.__doc__
