"""显式 Git 隔离准备；调用方将返回值保存到既有 workspace 记录。

只在授权的新目标路径创建 detached worktree，不创建任务状态、分支或提交。
脏输入必须逐文件声明且覆盖所有可见变更；不猜测依赖闭包。失败保留本次
创建的目录和 Git 元数据，不自动 remove/prune/reset/stash。Git worktree 共享
对象库和配置，不是安全沙箱；调用方仍负责权限、租约、资源及结果集成。
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from AgentOS.coop.workspace import normalize_owned_files, paths_overlap
from AgentOS.core.errors import AgentOSError
from AgentOS.reality.workspace import UNVERSIONED, revision

MAX_INPUT_FILES = 64
MAX_INPUT_BYTES = 8 * 1024 * 1024
_DENIED_PARTS = frozenset({
    ".git", ".agentos", ".claude", ".omc", "secret", "secrets", "data",
    "datasets", "archive", "runs", "results", "promoted", "node_modules",
    "venv", ".venv", "envs", "__pycache__", "tmp",
})
_SOURCE_SUFFIXES = frozenset({
    ".py", ".md", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".sh", ".js", ".ts", ".tsx", ".jsx", ".css",
    ".html", ".sql", ".go", ".rs", ".c", ".h",
})
_GIT_REDIRECT = (
    "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


def _git(root: Path, *args: str) -> bytes:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    try:
        return subprocess.run(
            ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
             "-C", str(root), *args], env=env, check=True, capture_output=True, timeout=30,
        ).stdout
    except subprocess.CalledProcessError as exc:
        detail = os.fsdecode(exc.stderr)[-1500:]
        raise AgentOSError(f"GIT_COMMAND_FAILED: git {args[0]}: {detail}") from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AgentOSError(f"GIT_COMMAND_FAILED: git {args[0]}: {exc}") from exc


def _no_links(path: Path) -> None:
    for component in (path, *path.parents):
        if component.is_symlink():
            raise AgentOSError(f"SYMLINK_UNSUPPORTED: {component}")


def _status(root: Path) -> bytes:
    return _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                "--ignore-submodules=none", "--no-renames")


def _changed_paths(status: bytes) -> set[str]:
    paths = set()
    for entry in status.split(b"\0"):
        if not entry:
            continue
        if len(entry) < 4 or entry[2:3] != b" " or b"U" in entry[:2] or entry[:2] == b"AA":
            raise AgentOSError("UNMERGED_INPUT: 先解决源工作区冲突")
        paths.add(os.fsdecode(entry[3:]))
    return paths


def _input_snapshot(root: Path, paths: list[str]) -> dict[str, tuple[bytes | None, int]]:
    snapshot = {}
    total = 0
    for name in paths:
        relative = Path(name)
        if (any(part.casefold() in _DENIED_PARTS for part in relative.parts)
                or relative.name.casefold().startswith(".env")
                or re.search(r"credential|password|private[_-]?key|secret|token", name, re.IGNORECASE)
                or relative.suffix.lower() not in _SOURCE_SUFFIXES):
            raise AgentOSError(f"INPUT_NOT_SOURCE: 不复制机密、数据或环境文件：{name}")
        path = root / name
        _no_links(path)
        if not path.exists():
            snapshot[name] = (None, 0)
            continue
        before = path.stat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_INPUT_BYTES:
            raise AgentOSError(f"INPUT_NOT_REGULAR_OR_TOO_LARGE: {name}")
        with path.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        after = path.stat()
        if ((before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                != (after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                or len(raw) != before.st_size):
            raise AgentOSError(f"SOURCE_CHANGED: 输入读取期间变化：{name}")
        total += len(raw)
        if total > MAX_INPUT_BYTES:
            raise AgentOSError("INPUT_BUDGET_EXCEEDED: overlay 总计最多8 MiB")
        snapshot[name] = (raw, stat.S_IMODE(before.st_mode))
    return snapshot


def _nested_workspace(source: Path, target: Path, declared: list[str]) -> bool:
    if target == source or target in source.parents:
        raise AgentOSError("TARGET_OVERLAPS_SOURCE: 目标不得覆盖源仓")
    if source not in target.parents:
        return False
    relative = target.relative_to(source)
    if ".git" in relative.parts or any(paths_overlap(relative.as_posix(), path) for path in declared):
        raise AgentOSError("TARGET_OVERLAPS_INPUT: 仓内目标不得覆盖Git元数据、输入或写域")
    try:
        for path in (target.parent, target):
            _git(source, "check-ignore", "--quiet", "--", path.relative_to(source).as_posix() + "/")
    except AgentOSError as exc:
        raise AgentOSError("TARGET_NESTED_NOT_IGNORED: 仓内目标及现存父目录必须被Git明确忽略") from exc
    return True


def _version(name: str, value: tuple[bytes | None, int]) -> dict:
    raw, mode = value
    return {"path": name, "state": "ABSENT" if raw is None else "PRESENT", "mode": mode,
            "revision": None if raw is None else hashlib.sha256(raw).hexdigest()}


def prepare_git_workspace(*, repo_root: str | Path, target_path: str | Path,
                          owner: str, base_revision: str = "HEAD",
                          owned_files: list[str] | None = None,
                          input_paths: list[str] | None = None) -> dict:
    """创建显式隔离工作区并返回可写入既有 workspace 的准备收据。

    目标须为普通现存父目录下的全新绝对路径；仓内仅允许Git明确忽略的
    状态目录，且不得与输入/写域/Git元数据重叠。base_revision 只
    接受 HEAD 或完整 commit ID；有 overlay 时必须以当前 HEAD 为基准。
    owned_files 限定精确文件；input_paths 的dirty overlay须属于owned_files，
    干净的只读输入须与基准blob一致，不扩大写权限。脏源存在
    任何未声明变更就拒绝；忽略文件不复制，未声明依赖仍不在证明范围内。
    调用期间源输入漂移会失败；失败后的本次目标路径会保留并出现在错误中。
    """
    if not isinstance(owner, str) or not owner.strip():
        raise AgentOSError("OWNER_REQUIRED: 提供真实 workspace owner")
    if any(os.environ.get(key) for key in _GIT_REDIRECT):
        raise AgentOSError("GIT_ENV_REDIRECT: 拒绝继承另一 Git 工作区/索引")
    source = Path(os.path.abspath(repo_root))
    target = Path(target_path)
    _no_links(source)
    if not target.is_absolute() or ".." in target.parts:
        raise AgentOSError("TARGET_NOT_ABSOLUTE: 目标须为明确的绝对路径")
    _no_links(target)
    if target.exists() or not target.parent.is_dir():
        raise AgentOSError("TARGET_NOT_NEW: 目标须不存在且父目录须已存在")
    top = Path(os.fsdecode(_git(source, "rev-parse", "--show-toplevel")).strip())
    if source != top:
        raise AgentOSError("REPO_ROOT_REQUIRED: 仅接受 Git 工作区根")
    if target == source or target in source.parents:
        raise AgentOSError("TARGET_OVERLAPS_SOURCE: 目标不得覆盖源仓")
    head = revision(str(source))
    if head == UNVERSIONED:
        raise AgentOSError("COMMIT_REQUIRED: 源仓必须有可读取的提交")
    if base_revision == "HEAD":
        base = head
    elif isinstance(base_revision, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base_revision):
        base = base_revision
    else:
        raise AgentOSError("COMMIT_ID_REQUIRED: 基准须为HEAD或完整commit ID")
    if _git(source, "cat-file", "-t", base).strip() != b"commit":
        raise AgentOSError("COMMIT_REQUIRED: 基准不是commit")
    # Git 链接工作区不是沙箱；先拒绝会把文件写入引向别处的已提交链接。
    for entry in _git(source, "ls-tree", "-r", "-z", base).split(b"\0"):
        if entry.startswith((b"120000 ", b"160000 ")):
            linked_path = os.fsdecode(entry.split(b"\t", 1)[-1])
            raise AgentOSError(f"BASE_LINK_UNSUPPORTED: {linked_path}")
    owned = normalize_owned_files(owned_files or [])
    inputs = normalize_owned_files(input_paths or [])
    nested = _nested_workspace(source, target, [*owned, *inputs])
    if len(set(inputs) | set(owned)) > MAX_INPUT_FILES:
        raise AgentOSError("INPUT_BUDGET_EXCEEDED: 最多64个显式输入/独占文件")
    all_inputs = _input_snapshot(source, sorted(set(inputs) | set(owned)))
    owned_snapshot = {name: all_inputs[name] for name in owned}
    initial_status = _status(source)
    changed = _changed_paths(initial_status)
    for name in inputs:
        if name in changed and name not in owned:
            raise AgentOSError(f"INPUT_OUTSIDE_OWNERSHIP: dirty overlay需要写域：{name}")
    omitted = changed - set(inputs)
    if omitted:
        names = ", ".join(sorted(omitted)[:8])
        raise AgentOSError(f"DIRTY_INPUTS_UNDECLARED: {len(omitted)}项变更未声明：{names}")
    if changed and base != head:
        raise AgentOSError("OVERLAY_BASE_MISMATCH: dirty输入只能叠加当前HEAD")
    snapshot = _input_snapshot(source, inputs)
    for name, (raw, _) in snapshot.items():
        if raw is None and name not in changed:
            raise AgentOSError(f"INPUT_MISSING: {name}")
        if name not in changed:
            try:
                committed = _git(source, "show", f"{base}:{name}")
            except AgentOSError as exc:
                raise AgentOSError(f"READ_INPUT_NOT_VERSIONED: {name}") from exc
            if committed != raw:
                raise AgentOSError(f"READ_INPUT_VERSION_MISMATCH: {name}")
    if revision(str(source)) != head or _status(source) != initial_status:
        raise AgentOSError("SOURCE_CHANGED: 源版本或变更列表已变化")

    created = False
    try:
        # 原子保留本次目录，绝不接管并发出现的已有目标。
        target.mkdir(mode=0o700)
        created = True
        _git(source, "worktree", "add", "--detach", str(target), base)
        receipts = []
        for name, (raw, mode) in snapshot.items():
            if name not in changed:
                receipts.append(_version(name, (raw, mode)))
                continue
            destination = target / name
            _no_links(destination)
            if raw is None:
                if destination.exists():
                    if not destination.is_file():
                        raise AgentOSError(f"OVERLAY_TARGET_NOT_FILE: {name}")
                    destination.unlink()
                receipts.append({"path": name, "state": "DELETED", "revision": None})
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(raw)
                    os.fchmod(stream.fileno(), mode & 0o777)
                receipts.append({"path": name, "state": "PRESENT",
                                 "revision": hashlib.sha256(raw).hexdigest()})
        if (revision(str(source)) != head or _status(source) != initial_status
                or _input_snapshot(source, inputs) != snapshot
                or _input_snapshot(source, owned) != owned_snapshot):
            raise AgentOSError("SOURCE_CHANGED: 准备期间源输入漂移")
        if _input_snapshot(target, inputs) != snapshot:
            raise AgentOSError("PREPARED_INPUT_MISMATCH: 候选输入与声明源版本不一致")
        if revision(str(target)) != base or _git(target, "branch", "--show-current").strip():
            raise AgentOSError("WORKTREE_NOT_DETACHED: 目标不是指定基准的detached工作区")
        return {"status": "PREPARED", "workspace_path": str(target), "repo_root": str(source),
                "base_revision": base, "owner": owner.strip(), "inputs": receipts,
                "owned_inputs": [_version(name, value) for name, value in owned_snapshot.items()],
                "nested_ignored_workspace": nested,
                "input_scope": "committed_base_plus_explicit_overlay",
                "boundary": "准备收据不是运行成功、结果集成或权限沙箱证明"}
    except (OSError, AgentOSError) as exc:
        if created:
            raise AgentOSError(f"PREPARATION_FAILED_PRESERVED: {target}: {exc}") from exc
        raise AgentOSError(f"TARGET_RESERVATION_FAILED: {target}: {exc}") from exc


def _common_dir(root: Path) -> Path:
    return Path(os.fsdecode(_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")).strip())


def _replace_file(path: Path, value: tuple[bytes | None, int]) -> None:
    raw, mode = value
    if raw is None:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            os.fchmod(stream.fileno(), mode & 0o777)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def apply_git_workspace(*, receipt: dict, owned_files: list[str], repo_root: str | Path) -> dict:
    """在调用方当前任务租约 guard 内，将已验证候选按文件级 exact CAS 回源。

    所有冲突先预检，current==proposed 可幂等重放。合作调用者在 Git 公共目录
    稳定锁上串行；任意外部写入不受该锁控制，逐项落盘前另做乐观复检。
    单文件原子替换并非多文件事务；若中途失败，返回 PARTIAL/具名已应用项，
    保留候选，不回滚用户变化、不自动提交。调用方必须在原树重验才能发布成功。
    """
    if not isinstance(receipt, dict) or receipt.get("status") != "PREPARED":
        raise AgentOSError("PREPARED_RECEIPT_REQUIRED: 缺少原工作区准备收据")
    if any(os.environ.get(key) for key in _GIT_REDIRECT):
        raise AgentOSError("GIT_ENV_REDIRECT: 拒绝继承另一 Git 工作区/索引")
    source = Path(os.path.abspath(repo_root))
    candidate = Path(receipt.get("workspace_path", ""))
    _no_links(source)
    _no_links(candidate)
    if (receipt.get("repo_root") != str(source) or not candidate.is_absolute()
            or source == candidate or candidate in source.parents):
        raise AgentOSError("RECEIPT_ROOT_MISMATCH: 源仓或候选路径不匹配")
    owned = normalize_owned_files(owned_files)
    nested = _nested_workspace(source, candidate, owned)
    if bool(receipt.get("nested_ignored_workspace", False)) != nested:
        raise AgentOSError("RECEIPT_ROOT_MISMATCH: 仓内隔离标记不匹配")
    baseline_rows = receipt.get("owned_inputs")
    if (not owned or len(owned) > MAX_INPUT_FILES or not isinstance(baseline_rows, list)
            or len(baseline_rows) != len(owned)
            or any(not isinstance(row, dict) for row in baseline_rows)):
        raise AgentOSError("OWNED_BASELINE_REQUIRED: 需要1..64个准备时的精确文件版本")
    if {row.get("path") for row in baseline_rows} != set(owned):
        raise AgentOSError("OWNED_BASELINE_MISMATCH: 不得扩大准备时写域")
    baseline = {row["path"]: row for row in baseline_rows}
    for row in baseline_rows:
        present = row.get("state") == "PRESENT"
        if (row.get("state") not in ("PRESENT", "ABSENT")
                or not isinstance(row.get("mode"), int) or not 0 <= row["mode"] <= 0o777
                or (present and not re.fullmatch(r"[a-f0-9]{64}", str(row.get("revision"))))
                or (not present and (row.get("revision") is not None or row["mode"] != 0))):
            raise AgentOSError("OWNED_BASELINE_INVALID: 非法输入版本")
    base = receipt.get("base_revision")
    if not isinstance(base, str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", base):
        raise AgentOSError("COMMIT_ID_REQUIRED: 缺少准备时commit ID")
    if (revision(str(candidate)) != base or _git(candidate, "branch", "--show-current").strip()
            or _common_dir(candidate) != _common_dir(source)):
        raise AgentOSError("CANDIDATE_BASE_MISMATCH: 候选必须保留原仓detached基准")
    candidate_status = _status(candidate)
    extra = _changed_paths(candidate_status) - set(owned)
    if extra:
        raise AgentOSError(f"CANDIDATE_OUTSIDE_OWNERSHIP: {', '.join(sorted(extra)[:8])}")
    proposed = _input_snapshot(candidate, owned)
    intended = [name for name in owned if _version(name, proposed[name]) != baseline[name]]
    common = _common_dir(source)
    _no_links(common)
    lock_fd = os.open(common / "agentos-workspace-apply.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    applied = []
    with os.fdopen(lock_fd, "a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if revision(str(source)) != base:
            return {"status": "CONFLICT", "conflicts": ["source_revision"], "applied_files": []}
        current = _input_snapshot(source, owned)
        conflicts = [name for name in intended if _version(name, current[name]) != baseline[name]
                     and current[name] != proposed[name]]
        if conflicts:
            return {"status": "CONFLICT", "conflicts": conflicts, "applied_files": []}
        if _input_snapshot(candidate, owned) != proposed or _status(candidate) != candidate_status:
            return {"status": "CONFLICT", "conflicts": ["candidate_changed"], "applied_files": []}
        for name in intended:
            try:
                observed = _input_snapshot(source, [name])[name]
                if revision(str(source)) != base or observed != current[name]:
                    return {"status": "PARTIAL" if applied else "CONFLICT",
                            "conflicts": [name], "applied_files": applied,
                            "workspace_path": str(candidate)}
                if observed == proposed[name]:
                    continue
                _replace_file(source / name, proposed[name])
                applied.append(name)
            except (OSError, AgentOSError) as exc:
                return {"status": "PARTIAL" if applied else "CONFLICT",
                        "conflicts": [name], "applied_files": applied,
                        "workspace_path": str(candidate), "detail": str(exc)}
        return {"status": "APPLIED", "applied_files": applied, "conflicts": [],
                "workspace_path": str(candidate), "base_revision": base,
                "merge_method": "file_exact_cas", "runtime_verified": False}
