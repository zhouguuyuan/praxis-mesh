"""生成可复核的项目现实快照；只读项目，不把文档声明当作运行事实。"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError


_INSTRUCTION_DIRS = (".claude/rules/", ".claude/skills/", ".claude/agents/")


def _has_symlink_component(root: str, relative: str) -> bool:
    current = root
    for component in relative.split("/"):
        current = os.path.join(current, component)
        if os.path.islink(current):
            return True
    return False


def _instruction_paths(repo_root: str, git_paths: list[str], include_unsafe: bool = False) -> list[str]:
    found = set()
    for relative in git_paths:
        if os.path.isabs(relative) or ".." in relative.split("/"):
            continue
        name = relative.rsplit("/", 1)[-1]
        if name in ("AGENTS.md", "CLAUDE.md") or relative == ".claude/settings.json":
            found.add(relative)
        elif any(relative.startswith(directory) for directory in _INSTRUCTION_DIRS):
            found.add(relative)
    if os.path.lexists(os.path.join(repo_root, ".claude/settings.local.json")):
        found.add(".claude/settings.local.json")
    paths = []
    for relative in sorted(found):
        path = os.path.join(repo_root, relative)
        unsafe = _has_symlink_component(repo_root, relative)
        if include_unsafe and unsafe:
            paths.append(relative)
        elif not unsafe and os.path.isfile(path):
            paths.append(relative)
    return paths


def instruction_paths(repo_root: str, include_unsafe: bool = False) -> list[str]:
    """List currently visible Agent instruction paths without walking data trees."""
    repo_root = os.path.abspath(repo_root)
    try:
        output = subprocess.run(
            ["git", "-C", repo_root, "ls-files", "--cached", "--others",
             "--exclude-standard", "-z"], check=True, capture_output=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise AgentOSError(f"无法枚举 Agent 指令文件：{exc}") from exc
    git_paths = [os.fsdecode(path) for path in output.split(b"\0") if path]
    return _instruction_paths(repo_root, git_paths, include_unsafe=include_unsafe)


def _disk_instruction_candidates(repo_root: str) -> list[str]:
    """盘上真实存在的候选指令文件（⛔ 不用 git 视图：被忽略的本地指令也在生效）。"""
    rows = []
    for name in ("AGENTS.md", "CLAUDE.md", ".claude/settings.json",
                 ".claude/settings.local.json"):
        if os.path.lexists(os.path.join(repo_root, name)):
            rows.append(name)
    for directory in _INSTRUCTION_DIRS:
        base = os.path.join(repo_root, directory.rstrip("/"))
        for current, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
            for name in files:
                rows.append(os.path.relpath(os.path.join(current, name), repo_root))
    return rows


def _instruction_skipped(repo_root: str, found: list[str]) -> dict:
    """「磁盘上在、但没进清单」的指令文件：⛔ 静默漏掉会印成完整计数。

    分两类（`check-ignore` 现读，不猜）：`ignored`（被 gitignore 排除）与
    `symlink`（含符号链接组件、默认不跟进）。两类都可能真的在生效。
    """
    listed = set(found)
    missing = sorted(set(_disk_instruction_candidates(repo_root)) - listed)
    symlink = [rel for rel in missing if _has_symlink_component(repo_root, rel)]
    rest = [rel for rel in missing if rel not in set(symlink)]
    ignored: set[str] = set()
    if rest:
        try:
            proc = subprocess.run(
                ["git", "-C", repo_root, "check-ignore", "-z", "--stdin"],
                input="\0".join(rest).encode(), capture_output=True, check=False)
            ignored = {os.fsdecode(path) for path in proc.stdout.split(b"\0") if path}
        except OSError:
            ignored = set()
    return {"ignored": sorted(ignored), "symlink": symlink,
            "unlisted": sorted(set(rest) - ignored)}


def create(repo_root: str, output_root: str) -> dict:
    """记录 Git 基线、工作区差异和实际存在的 Agent 指令文件哈希。"""
    repo_root = os.path.abspath(repo_root)
    try:
        commit = subprocess.run(
            ["git", "-C", repo_root, "rev-parse", "HEAD"], check=True,
            capture_output=True, text=True).stdout.strip()
        status = subprocess.run(
            ["git", "-C", repo_root, "status", "--porcelain=v1", "--untracked-files=all"],
            check=True, capture_output=True, text=True).stdout.splitlines()
        paths = subprocess.run(
            ["git", "-C", repo_root, "ls-files", "--cached", "--others",
             "--exclude-standard", "-z"], check=True, capture_output=True).stdout
        git_paths = [os.fsdecode(path) for path in paths.split(b"\0") if path]
    except (OSError, subprocess.CalledProcessError) as exc:
        raise AgentOSError(f"无法读取 Git 现实状态：{exc}") from exc

    instructions = []
    listed = _instruction_paths(repo_root, git_paths)
    for relative in listed:
        with open(os.path.join(repo_root, relative), "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        instructions.append({"path": relative, "sha256": digest})
    skipped = _instruction_skipped(repo_root, listed)

    snapshot = {
        "schema": "agentos.reality-snapshot/1",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "repo_root": repo_root,
        "git_head": commit,
        "git_status": status,
        "instructions": instructions,
        "instructions_skipped": skipped,
    }
    canonical = json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode("utf-8")
    digest = hashlib.sha256(canonical).hexdigest()[:16]
    snapshot_id = f"REAL-{digest}"
    snapshot["snapshot_id"] = snapshot_id
    path = os.path.join(output_root, "evidence", "reality-snapshots", f"{snapshot_id}.json")
    persistence.atomic_write_json(path, snapshot)
    return {"snapshot_id": snapshot_id, "path": path, "git_head": commit,
            "dirty_entries": len(status), "instruction_files": len(instructions),
            "instruction_skipped": skipped}
