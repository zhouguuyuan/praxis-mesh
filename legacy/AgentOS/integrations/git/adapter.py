"""Git 适配：把「哪一版代码、改了什么」读成结构化事实。

⭐ 版本号的唯一读取处仍是 `reality/workspace.py`；本模块**引用它**，⛔ 不另写一份
`git rev-parse`。这里只补它没有的两个读数：逐文件变更与 worktree 清单。

⛔ 只读：不 commit、不 checkout、不 stash——写操作属于人（或用户明确授权的流程）。
"""
from __future__ import annotations

import os
import subprocess

from AgentOS.core.errors import AgentOSError
from AgentOS.reality import workspace


def _git(repo_root: str, *args: str, timeout: int = 30) -> str:
    try:
        return subprocess.run(["git", "-C", os.path.abspath(repo_root), *args],
                              check=True, capture_output=True, text=True,
                              timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise AgentOSError(f"git {' '.join(args)} 失败：{type(exc).__name__}: {exc}") from exc


def list_files(repo_root: str) -> list[str]:
    """工作区可见文件（已跟踪 + 未忽略未跟踪）。⛔ 不走 `os.walk`：数据卷不该进分母。"""
    output = _git(repo_root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    return [os.fsdecode(item) for item in output.encode("utf-8").split(b"\0") if item]


def status(repo_root: str) -> dict:
    """`{head, branch, clean, changed, worktrees}`；未跟踪文件也在 `changed` 里。"""
    porcelain = _git(repo_root, "status", "--porcelain=v1", "--untracked-files=all")
    changed = []
    for line in porcelain.splitlines():
        if not line.strip():
            continue
        code, _, path = line[:2], line[2:3], line[3:]
        changed.append({"status": code.strip() or "??", "path": path})
    branch = ""
    for line in _git(repo_root, "branch", "--show-current").splitlines():
        branch = line.strip()
        break
    worktrees = []
    for line in _git(repo_root, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            worktrees.append({"path": line[len("worktree "):]})
        elif line.startswith("branch ") and worktrees:
            worktrees[-1]["branch"] = line[len("branch "):]
        elif line.startswith("HEAD ") and worktrees:
            worktrees[-1]["head"] = line[len("HEAD "):]
    return {"head": workspace.revision(repo_root), "branch": branch,
            "clean": workspace.is_clean(repo_root), "changed": changed,
            "worktrees": worktrees}


def blob_at(repo_root: str, revision: str, path: str) -> str | None:
    """读某一版的文件内容；该路径不在该版本 ⇒ `None`（⛔ 不返回空串冒充空文件）。"""
    try:
        return subprocess.run(["git", "-C", os.path.abspath(repo_root), "show",
                               f"{revision}:{path}"], check=True, capture_output=True,
                              text=True, timeout=30).stdout
    except subprocess.CalledProcessError:
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        raise AgentOSError(f"git show {revision}:{path} 失败：{exc}") from exc


def log(repo_root: str, *, limit: int = 10, path: str = "") -> list[dict]:
    if limit <= 0:
        raise AgentOSError("limit 必须是正整数")
    args = ["log", f"-{limit}", "--format=%H%x1f%an%x1f%aI%x1f%s"]
    if path:
        args += ["--", path]
    rows = []
    for line in _git(repo_root, *args).splitlines():
        if not line.strip():
            continue
        commit, author, when, subject = (line.split("\x1f") + ["", "", "", ""])[:4]
        rows.append({"commit": commit, "author": author, "at": when, "subject": subject})
    return rows
