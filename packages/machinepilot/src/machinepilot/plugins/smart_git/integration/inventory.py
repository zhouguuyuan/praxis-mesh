"""只读本地 Git 仓库发现适配器。

基于 Python 3.14 标准库与只读 git 子进程实现本地目录树扫描，
输出 JSON 可序列化的仓库清单、错误列表与扫描状态。
"""

from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Iterable
from heapq import nsmallest
import json
import os
import selectors
import signal
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlparse


# 默认排除的依赖、缓存、数据与构建产物目录名
DEFAULT_EXCLUDED_DIR_NAMES: tuple[str, ...] = (
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".tox",
    ".nox",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    "dist",
    "build",
    "target",
    "vendor",
    ".gradle",
    ".cargo",
    ".npm",
    ".pnpm-store",
    ".yarn",
    "Pods",
    "DerivedData",
    "data",
    "datasets",
    "logs",
    "runs",
    "artifacts",
    "snapshots",
    "tmp",
    "temp",
    ".tmp",
    "archive",
    "backups",
    ".worktrees",
    "worktrees",
    ".omc",
    ".agentos",
    "site-packages",
    "envs",
    "input_capture",
    "s4_replay_outbox",
    ".next",
    ".nuxt",
    ".svelte-kit",
    "coverage",
    "htmlcov",
    ".eggs",
    ".terraform",
    ".direnv",
)

# 仓库根目录下的指令文件名
INSTRUCTION_FILENAMES: tuple[str, ...] = ("CLAUDE.md", "AGENTS.md")

# 只读 git 子进程超时时间（秒）
_GIT_TIMEOUT_SECONDS = 10


def _build_git_env() -> dict[str, str]:
    """构造只读 git 子进程环境变量，禁用可选锁与交互式凭据提示。"""
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def _run_git(repo_path: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    """在指定仓库路径下执行只读 git 命令（不使用 shell）。"""
    return subprocess.run(
        ["git", "-C", repo_path, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_build_git_env(),
        timeout=_GIT_TIMEOUT_SECONDS,
        check=False,
    )


def parse_github_repo(remote_url: str) -> str | None:
    """从 remote URL 中提取 github.com 的 'owner/repo'，并剥离全部凭据。

    仅接受 github.com 的 https://、ssh:// 与 scp 风格（user@github.com:owner/repo）URL。
    非 github.com 或格式不合法时返回 None，且绝不回显原始 URL。
    """
    raw = remote_url.strip()
    if not raw:
        return None

    path_part = ""
    if "://" in raw:
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("https", "ssh"):
            return None
        hostname = (parsed.hostname or "").lower()
        if hostname != "github.com":
            return None
        path_part = parsed.path or ""
    else:
        # 处理 scp 风格地址，例如 git@github.com:owner/repo.git
        if ":" not in raw:
            return None
        host_section, path_part = raw.split(":", 1)
        if "@" in host_section:
            _, host_section = host_section.rsplit("@", 1)
        if host_section.lower() != "github.com":
            return None

    cleaned = path_part.strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    cleaned = cleaned.strip("/")
    parts = [part for part in cleaned.split("/") if part]
    if len(parts) != 2:
        return None
    owner, repo = parts
    return f"{owner}/{repo}"


def _parse_porcelain_z(chunks: Iterable[bytes]) -> int:
    """按 NUL 计数，跨块只留 XY、空格和路径首字节，不解码文件名。"""
    count = 0
    prefix = b""
    original_path = False
    for chunk in chunks:
        fields = chunk.split(b"\0")
        fields[0] = prefix + fields[0]
        prefix = fields.pop()[:4]
        for field in fields:
            if original_path and field:
                original_path = False
                continue
            if len(field) < 4 or field[2:3] != b" ":
                raise ValueError("git status 记录不完整")
            count += 1
            xy = field[:2]
            original_path = b"R" in xy or b"C" in xy
    if prefix or original_path:
        raise ValueError("git status 输出被截断")
    return count


def _status_count(repo_path: str) -> int:
    """读取和等待退出共用原超时；失败时不采用部分计数。"""
    argv = ["git", "-C", repo_path, "status", "--porcelain", "-z"]
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=_build_git_env(), start_new_session=True) as proc:
        deadline = time.monotonic() + _GIT_TIMEOUT_SECONDS

        def chunks() -> Iterable[bytes]:
            assert proc.stdout is not None
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise subprocess.TimeoutExpired(argv, _GIT_TIMEOUT_SECONDS)
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        return
                    yield chunk

        try:
            count = _parse_porcelain_z(chunks())
            code = proc.wait(timeout=max(0, deadline - time.monotonic()))
        except BaseException:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
        if code:
            raise subprocess.CalledProcessError(code, argv)
        return count


def _collect_instruction_files(repo_path: str) -> list[str]:
    """收集仓库根目录下的 CLAUDE.md 与 AGENTS.md 真实路径（不跟随符号链接）。"""
    found: list[str] = []
    for name in INSTRUCTION_FILENAMES:
        candidate = os.path.join(repo_path, name)
        try:
            if not os.path.islink(candidate) and os.path.isfile(candidate):
                found.append(os.path.realpath(candidate))
        except OSError:
            continue
    return found


def _extract_github_remote(repo_path: str) -> str | None:
    """读取仓库 remote 配置并提取脱敏后的 github.com 'owner/repo'。"""
    try:
        origin_res = _run_git(repo_path, ["config", "--get", "remote.origin.url"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if origin_res.returncode == 0:
        parsed = parse_github_repo(origin_res.stdout)
        if parsed is not None:
            return parsed

    try:
        all_res = _run_git(repo_path, ["config", "--get-regexp", r"^remote\..*\.url$"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if all_res.returncode != 0:
        return None
    for line in all_res.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            parsed = parse_github_repo(parts[1])
            if parsed is not None:
                return parsed
    return None


def _inspect_repository(repo_path: str) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """通过只读 git 命令采集单个仓库元数据。

    返回 (repo_record, git_dir, error_message)。
    """
    try:
        rev_res = _run_git(
            repo_path,
            ["rev-parse", "--path-format=absolute", "--git-common-dir", "--git-dir"],
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, None, f"git rev-parse failed: {type(exc).__name__}"

    if rev_res.returncode != 0:
        return None, None, "git rev-parse failed: not a valid git repository"

    lines = [line.strip() for line in rev_res.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return None, None, "git rev-parse failed: incomplete git-dir output"

    common_dir = os.path.realpath(lines[0])
    git_dir = os.path.realpath(lines[1])

    head_sha: str | None = None
    try:
        head_res = _run_git(repo_path, ["rev-parse", "--verify", "HEAD"])
        if head_res.returncode == 0:
            head_sha = head_res.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        head_sha = None

    default_branch: str | None = None
    try:
        branch_res = _run_git(
            repo_path,
            ["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"],
        )
        if branch_res.returncode == 0:
            ref = branch_res.stdout.strip()
            prefix = "refs/remotes/origin/"
            if ref.startswith(prefix):
                default_branch = ref[len(prefix) :] or None
            elif ref:
                default_branch = ref
    except (OSError, subprocess.TimeoutExpired):
        default_branch = None

    github_repo = _extract_github_remote(repo_path)
    instruction_files = _collect_instruction_files(repo_path)

    # 状态检查失败或超时时，绝不将仓库标记为 clean（dirty=False）
    dirty = True
    dirty_count = 0
    status_error: str | None = None
    try:
        dirty_count = _status_count(repo_path)
        dirty = dirty_count > 0
    except subprocess.CalledProcessError as exc:
        status_error = f"git status failed with exit code {exc.returncode}"
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        status_error = f"git status failed: {type(exc).__name__}"

    record: dict[str, Any] = {
        "path": repo_path,
        "common_dir": common_dir,
        "github_repo": github_repo,
        "default_branch": default_branch,
        "head": head_sha,
        "dirty": dirty,
        "dirty_count": dirty_count,
        "instruction_files": instruction_files,
    }
    if status_error is not None:
        record["error"] = status_error

    return record, git_dir, None


def _is_excluded_path(path: str, excluded_paths: tuple[str, ...]) -> bool:
    """判断规范化路径是否命中或位于显式排除路径之下。"""
    for ex in excluded_paths:
        if path == ex or path.startswith(ex + os.sep):
            return True
    return False


def _scan_directory(
    path: str, excluded_names: set[str], excluded_paths: tuple[str, ...], seen: set[str], slots: int,
) -> tuple[bool, list[str]]:
    """流式检查目录项；只保留有机会入队的子目录，另留一项用于判断截断。"""
    has_marker = False

    def children() -> Iterable[str]:
        nonlocal has_marker
        with os.scandir(path) as entries:
            for entry in entries:
                try:
                    if entry.name == '.git':
                        # 工作树的 .git 也可能是普通文件；即使队列已满也必须检查。
                        has_marker = not entry.is_symlink()
                    elif entry.name not in excluded_names and entry.is_dir(follow_symlinks=False):
                        child = os.path.realpath(entry.path)
                        if child not in seen and not _is_excluded_path(child, excluded_paths):
                            yield child
                except OSError:
                    continue

    candidates = nsmallest(slots + 1, children())
    return has_marker, candidates


def discover(
    roots: Iterable[str],
    excluded: Iterable[str] = (),
    max_dirs: int = 50000,
) -> dict[str, Any]:
    """在给定根路径下只读发现 Git 仓库并返回 JSON 可序列化结果。

    参数:
        roots: 待扫描的根目录路径集合。
        excluded: 显式排除的目录路径集合。
        max_dirs: 最大访问目录数上限；达到上限时严格停止并设置 truncated=True。
    """
    excluded_dir_names = set(DEFAULT_EXCLUDED_DIR_NAMES)
    normalized_excluded = tuple(
        sorted({os.path.realpath(os.path.abspath(p)) for p in excluded if p})
    )
    exclusions_summary: list[str] = [
        f"dir_name:{name}" for name in DEFAULT_EXCLUDED_DIR_NAMES
    ] + [f"path:{path}" for path in normalized_excluded]

    errors: list[dict[str, str]] = []
    # 按 common_dir 归并去重，记录 (is_primary_worktree, record)
    repos_by_common_dir: dict[str, tuple[bool, dict[str, Any]]] = {}
    visited_dirs = 0
    truncated = False

    queue: deque[str] = deque()
    seen_dirs: set[str] = set()

    for raw_root in roots:
        if not raw_root:
            errors.append({"path": str(raw_root), "error": "empty root path"})
            continue
        abs_root = os.path.abspath(raw_root)
        if not os.path.exists(abs_root):
            errors.append({"path": abs_root, "error": "root path does not exist"})
            continue
        if not os.path.isdir(abs_root):
            errors.append({"path": abs_root, "error": "root path is not a directory"})
            continue
        real_root = os.path.realpath(abs_root)
        if _is_excluded_path(real_root, normalized_excluded):
            continue
        if real_root not in seen_dirs:
            seen_dirs.add(real_root)
            queue.append(real_root)

    while queue:
        if visited_dirs >= max_dirs:
            truncated = True
            break

        current_dir = queue.popleft()
        visited_dirs += 1

        slots = max(0, max_dirs - visited_dirs - len(queue))
        try:
            has_git_marker, child_dirs = _scan_directory(
                current_dir, excluded_dir_names, normalized_excluded, seen_dirs, slots,
            )
        except OSError as exc:
            errors.append({"path": current_dir, "error": f"scan failed: {exc.strerror or type(exc).__name__}"})
            continue

        if len(child_dirs) > slots:
            truncated = True
            child_dirs.pop()
        seen_dirs.update(child_dirs)

        if has_git_marker:
            record, git_dir, repo_err = _inspect_repository(current_dir)
            if repo_err is not None:
                errors.append({"path": current_dir, "error": repo_err})
            elif record is not None and git_dir is not None:
                common_dir = record["common_dir"]
                is_primary = git_dir == common_dir
                existing = repos_by_common_dir.get(common_dir)
                if existing is None:
                    repos_by_common_dir[common_dir] = (is_primary, record)
                else:
                    prev_primary, prev_record = existing
                    # 同一 common_dir 下优先保留主工作区（git_dir == common_dir），其次按路径字典序稳定保留
                    if (is_primary and not prev_primary) or (
                        is_primary == prev_primary and record["path"] < prev_record["path"]
                    ):
                        repos_by_common_dir[common_dir] = (is_primary, record)

        # 继续向下遍历以支持嵌套仓库发现
        queue.extend(child_dirs)

    repositories = sorted(
        (item[1] for item in repos_by_common_dir.values()),
        key=lambda r: r["path"],
    )

    return {
        "repositories": repositories,
        "errors": errors,
        "truncated": truncated,
        "visited_dirs": visited_dirs,
        "exclusions": exclusions_summary,
    }


def main(argv: list[str] | None = None) -> int:
    """命令行入口：接收一个或多个根路径并输出 JSON 发现结果。"""
    parser = argparse.ArgumentParser(description="只读发现本地 Git 仓库并输出 JSON 清单。")
    parser.add_argument("roots", nargs="+", help="待扫描的根目录路径")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="需要排除的目录路径（可多次指定）",
    )
    parser.add_argument(
        "--max-dirs",
        type=int,
        default=50000,
        help="最大扫描目录数上限（默认 50000）",
    )
    args = parser.parse_args(argv)
    result = discover(args.roots, excluded=args.exclude, max_dirs=args.max_dirs)
    sys.stdout.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
