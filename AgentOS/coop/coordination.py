"""资源协调、协作协议与所有权锁模块。

实现参考内容 §3.5 coordination 与 §0.1.4 单写者纪律：
提供明确的资源所有权独占锁机制，确保关键文件、账本或状态文件在任意时刻
仅有一个活跃修改者（single writer），防止并发写入冲突或分裂。
"""
from __future__ import annotations

import fcntl
import os
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.resource_lock/1"
_ID = re.compile(r"^AGOS-LCK-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "coop", "coordination")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, lock_id: str) -> str:
    if not isinstance(lock_id, str) or not _ID.fullmatch(lock_id):
        raise AgentOSError(f"Lock id 形如 AGOS-LCK-0001，收到 {lock_id!r}")
    return os.path.join(_directory(root), f"{lock_id}.json")


@contextmanager
def _lock(directory: str):
    with open(os.path.join(directory, ".lock"), "a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield handle
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _is_expired(expires_at: str) -> bool:
    try:
        t = datetime.fromisoformat(expires_at.replace("Z", "+00:00")).timestamp()
        return time.time() > t
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return True


class LeaseLostError(AgentOSError):
    """租约已失效；旧执行者不得继续发布或写任务状态。"""


class TargetConflictError(AgentOSError):
    """确定的正式写入冲突，附带可复用的最小任务指针。"""

    def __init__(self, related: list[dict]):
        self.related = related
        super().__init__(f"工程目标已被活跃任务持有：{related}")


def _validate_ttl(value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise AgentOSError("ttl_seconds 必须为正整数")


def normalize_targets(targets=()) -> list[dict]:
    """身份与范围必须显式给出，不从目标自然语言推断数学等价。"""
    if not isinstance(targets, (list, tuple)):
        raise AgentOSError("targets 必须是数组")
    result = []
    for row in targets:
        if not isinstance(row, dict) or set(row) != {"ref", "scope", "intent"}:
            raise AgentOSError("target 必须且只能含 ref/scope/intent")
        ref = identity.require_text(row["ref"], "target.ref")
        scope = identity.require_text(row["scope"], "target.scope")
        intent = identity.require_text(row["intent"], "target.intent").upper()
        if intent not in {"READ", "EXPERIMENT", "MODIFY", "ADOPT"}:
            raise AgentOSError(f"未知 target.intent：{intent}")
        target = {"ref": ref, "scope": scope, "intent": intent}
        if target not in result:
            result.append(target)
    return result


def normalize_owned_files(paths=()) -> list[str]:
    if not isinstance(paths, (list, tuple)):
        raise AgentOSError("owned_files 必须是数组")
    result = []
    for value in paths:
        name = identity.require_text(value, "owned_files").rstrip("/")
        path = PurePosixPath(name)
        if (not name or path.is_absolute() or ".." in path.parts or name == "."
                or path.as_posix() != name or any(c in name for c in "*?[]\\")):
            raise AgentOSError(f"owned_files 需要明确仓内相对文件/目录，不接受 glob：{value!r}")
        if name not in result:
            result.append(name)
    return result


def _path_overlap(left: str, right: str) -> bool:
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def _target_overlap(left: dict, right: dict) -> bool:
    return (left["ref"] == right["ref"]
            and (left["scope"] in {"*", "all"} or right["scope"] in {"*", "all"}
                 or left["scope"] == right["scope"]))


def _write_conflict(left: list[dict], right: list[dict],
                    left_files: list[str], right_files: list[str]) -> bool:
    if any(_path_overlap(a, b) for a in left_files for b in right_files):
        return True
    return any(_target_overlap(a, b) and a["intent"] in {"MODIFY", "ADOPT"}
               and b["intent"] in {"MODIFY", "ADOPT"} for a in left for b in right)


def _create_lock_unlocked(directory: str, *, resource_id: str, owner: str,
                          ttl_seconds: int, purpose: str, root: str, **metadata) -> dict:
    serials = [int(n[-9:-5]) for n in os.listdir(directory)
               if re.fullmatch(r"AGOS-LCK-[0-9]{4}\.json", n)]
    serial = max([persistence.id_highwater(directory), *serials]) + 1
    if serial > 9999:
        raise AgentOSError("AGOS-LCK 编号已用尽")
    persistence.set_id_highwater(directory, serial)
    row = {"schema": SCHEMA, "lock_id": identity.make_id("LCK", serial),
           "resource_id": resource_id, "owner": owner, "purpose": str(purpose or ""),
           "status": "ACTIVE", "acquired_at": identity.now(),
           "expires_at": datetime.fromtimestamp(time.time() + ttl_seconds,
                                                 timezone.utc).isoformat(),
           "released_at": None, **metadata}
    persistence.atomic_write_json(_path(root, row["lock_id"]), row)
    return row


def _active_records(directory: str) -> list[dict]:
    rows = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-LCK-[0-9]{4}\.json", name):
            row = persistence.read_json(os.path.join(directory, name))
            if row.get("status") == "ACTIVE" and not _is_expired(row.get("expires_at", "")):
                rows.append(row)
    return rows


def _public_lease(row: dict) -> dict:
    return {key: row.get(key) for key in
            ("task_ref", "resource_id", "owner", "lock_id", "expires_at", "targets", "owned_files")}


def acquire_task_lease(*, task_ref: str, owner: str, targets=(), owned_files=(),
                       ttl_seconds: int = 1800, root: str = "", repo_root: str = "") -> dict:
    """同一个既有租约原子保护整个目标集合；无部分获取或第二份状态表。"""
    task_ref = identity.require_text(task_ref, "task_ref")
    owner = identity.require_text(owner, "owner")
    _validate_ttl(ttl_seconds)
    targets = normalize_targets(targets)
    files = normalize_owned_files(owned_files)
    # 统一物理别名只用于冲突比较，展示与任务字段仍保留逻辑相对路径。
    base = Path(repo_root).resolve() if repo_root else None
    physical = [str((base / name).resolve()) for name in files] if base else files
    directory = _directory(root)
    with _lock(directory):
        related = []
        for row in _active_records(directory):
            if (row.get("resource_id") == task_ref
                    or _write_conflict(targets, row.get("targets", []), physical,
                                       row.get("physical_files", row.get("owned_files", [])))):
                related.append(_public_lease(row))
        if related:
            raise TargetConflictError(related)
        return _create_lock_unlocked(directory, resource_id=task_ref, task_ref=task_ref,
                                     owner=owner, ttl_seconds=ttl_seconds,
                                     purpose="mission task execution", root=root,
                                     targets=targets, owned_files=files, physical_files=physical)


@contextmanager
def task_lease_guard(*, lock_id: str, owner: str, root: str = ""):
    """发布端现读并持锁至落盘结束；不能阻止绕过此入口的任意文件 write。"""
    directory = _directory(root)
    with _lock(directory):
        row = persistence.read_json(_path(root, lock_id))
        if (row.get("owner") != owner or row.get("status") != "ACTIVE"
                or _is_expired(row.get("expires_at", ""))):
            raise LeaseLostError(f"锁 {lock_id} 已失效，拒绝旧代际发布")
        yield row


def verify_task_lease(*, lock_id: str, owner: str, root: str = "") -> dict:
    with task_lease_guard(lock_id=lock_id, owner=owner, root=root) as row:
        return dict(row)


def related_task_leases(*, targets=(), owned_files=(), root: str = "") -> list[dict]:
    """只暴露公共目标元数据，不读取其他任务片私有上下文。"""
    targets = normalize_targets(targets)
    files = normalize_owned_files(owned_files)
    directory = os.path.join(persistence.store_root(root), "coop", "coordination")
    if not os.path.isdir(directory):
        return []
    return [_public_lease(row) for row in _active_records(directory)
            if any(_target_overlap(a, b) for a in targets for b in row.get("targets", []))
            or any(_path_overlap(a, b) for a in files for b in row.get("owned_files", []))]


def _renew_unlocked(lock_id: str, owner: str, ttl_seconds: int, root: str) -> dict:
    _validate_ttl(ttl_seconds)
    lock = persistence.read_json(_path(root, lock_id))
    if _is_expired(lock.get("expires_at", "")):
        raise LeaseLostError(f"锁 {lock_id} 已过期，必须重新认领，不可复活旧代际")
    if lock.get("owner") != owner:
        raise AgentOSError(f"只有持有者 {lock.get('owner')} 可续期锁，当前请求者：{owner}")
    if lock.get("status") != "ACTIVE":
        raise AgentOSError(f"锁 {lock_id} 状态为 {lock.get('status')}，不可续期")

    now_sec = time.time()
    exp_sec = now_sec + ttl_seconds
    lock["expires_at"] = datetime.fromtimestamp(exp_sec, timezone.utc).isoformat()
    persistence.atomic_write_json(_path(root, lock_id), lock)
    return lock


def acquire_lock(*, resource_id: str, owner: str, ttl_seconds: int = 300,
                 purpose: str = "", root: str = "") -> dict:
    """申请一个资源的所有权锁。若已被他人持有且未过期，抛出 AgentOSError。"""
    resource_id = identity.require_text(resource_id, "resource_id")
    owner = identity.require_text(owner, "owner")
    _validate_ttl(ttl_seconds)

    directory = _directory(root)
    with _lock(directory):
        # 检查是否已有活跃锁
        for name in os.listdir(directory):
            if re.fullmatch(r"AGOS-LCK-[0-9]{4}\.json", name):
                rec = persistence.read_json(os.path.join(directory, name))
                if rec.get("resource_id") == resource_id and rec.get("status") == "ACTIVE":
                    if not _is_expired(rec.get("expires_at", "")):
                        if rec.get("owner") == owner:
                            # 续期
                            return _renew_unlocked(lock_id=rec["lock_id"], owner=owner,
                                                   ttl_seconds=ttl_seconds, root=root)
                        raise AgentOSError(
                            f"资源 {resource_id!r} 已被 {rec.get('owner')!r} 持有锁 {rec['lock_id']}，"
                            f"到期时间 {rec.get('expires_at')}"
                        )
                    else:
                        # 已过期，置为 EXPIRED
                        rec["status"] = "EXPIRED"
                        rec["released_at"] = identity.now()
                        persistence.atomic_write_json(os.path.join(directory, name), rec)

        return _create_lock_unlocked(directory, resource_id=resource_id, owner=owner,
                                     ttl_seconds=ttl_seconds, purpose=purpose, root=root)


def renew_lock(*, lock_id: str, owner: str, ttl_seconds: int = 300, root: str = "") -> dict:
    directory = _directory(root)
    with _lock(directory):
        return _renew_unlocked(lock_id=lock_id, owner=owner, ttl_seconds=ttl_seconds, root=root)


def release_lock(*, lock_id: str, owner: str, root: str = "") -> dict:
    directory = _directory(root)
    with _lock(directory):
        lock = persistence.read_json(_path(root, lock_id))
        if lock.get("owner") != owner:
            raise AgentOSError(f"只有持有者 {lock.get('owner')} 可释放锁，当前请求者：{owner}")
        if lock.get("status") == "ACTIVE":
            lock["status"] = "RELEASED"
            lock["released_at"] = identity.now()
            persistence.atomic_write_json(_path(root, lock_id), lock)
        return lock


def get_active_lock(*, resource_id: str, root: str = "") -> dict | None:
    directory = _directory(root)
    if not os.path.exists(directory):
        return None
    for name in os.listdir(directory):
        if re.fullmatch(r"AGOS-LCK-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if (rec.get("resource_id") == resource_id and rec.get("status") == "ACTIVE"
                    and not _is_expired(rec.get("expires_at", ""))):
                return rec
    return None
