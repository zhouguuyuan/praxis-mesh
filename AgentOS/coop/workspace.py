"""工作区、文件所有权与环境隔离管理模块。

实现参考内容 §3.5 workspace 与 §0.1.4 文件所有权纪律：
管理工作区（Workspace/Worktree）、文件所有权声明（owned_files）与并发冲突排查，
确保多会话协作时不会相互踩踏或改写他人正在编辑的文件。
"""
from __future__ import annotations

import fcntl
import os
import posixpath
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.workspace/1"
_ID = re.compile(r"^AGOS-WSP-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "coop", "workspace")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, wsp_id: str) -> str:
    if not isinstance(wsp_id, str) or not _ID.fullmatch(wsp_id):
        raise AgentOSError(f"Workspace id 形如 AGOS-WSP-0001，收到 {wsp_id!r}")
    return os.path.join(_directory(root), f"{wsp_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def normalize_owned_files(paths: list[str]) -> list[str]:
    """规范化项目相对独占路径；纯词法检查，不冒充 realpath 或 sandbox。

    目录声明覆盖子路径。真实执行前仍须由 Runner 检查符号链接与项目根边界。
    """
    if not isinstance(paths, list):
        raise AgentOSError("owned_files 必须是路径数组")
    cleaned = set()
    for raw in paths:
        if (not isinstance(raw, str) or not raw.strip() or chr(92) in raw
                or any(ord(char) < 32 for char in raw)
                or any(char in raw for char in "*?[]")
                or ":" in raw):
            raise AgentOSError(f"独占路径必须是明确的项目相对路径：{raw!r}")
        path = posixpath.normpath(raw.strip())
        if path.startswith("/") or path in (".", "..") or path.startswith("../"):
            raise AgentOSError(f"独占路径不得逃逸项目根或覆盖整个项目：{raw!r}")
        cleaned.add(path)
    return sorted(cleaned)


def paths_overlap(left: str, right: str) -> bool:
    """规范路径相同或存在父子关系时，视为独占冲突。"""
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def claim_workspace(*, session_id: str, owned_files: list[str],
                    branch_or_worktree: str = "main", scratch_dir: str = "",
                    root: str = "") -> dict:
    """声明并登记一个工作区所有权，包含其独占负责的文件集合。"""
    session_id = identity.require_text(session_id, "session_id")
    cleaned_files = normalize_owned_files(owned_files)

    directory = _directory(root)
    with _lock(directory):
        # 并发冲突排查：是否有其他活跃工作区声明了相同文件
        conflicts = check_conflict(proposed_files=cleaned_files, current_session_id=session_id, root=root)
        if conflicts:
            conflicting_info = ", ".join(f"{c['file']} (held by {c['held_by_session']})" for c in conflicts)
            raise AgentOSError(f"工作区文件所有权冲突：{conflicting_info}")

        serials = [int(n[-9:-5]) for n in os.listdir(directory)
                   if re.fullmatch(r"AGOS-WSP-[0-9]{4}\.json", n)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-WSP 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        wsp_id = identity.make_id("WSP", serial)

        row = {
            "schema": SCHEMA,
            "workspace_id": wsp_id,
            "session_id": session_id,
            "branch_or_worktree": branch_or_worktree,
            "scratch_dir": scratch_dir,
            "owned_files": cleaned_files,
            "status": "ACTIVE",
            "claimed_at": identity.now(),
            "released_at": None,
        }
        persistence.atomic_write_json(_path(root, wsp_id), row)
        return row


def release_workspace(workspace_id: str, *, root: str = "") -> dict:
    directory = _directory(root)
    with _lock(directory):
        wsp = persistence.read_json(_path(root, workspace_id))
        if wsp.get("status") == "ACTIVE":
            wsp["status"] = "RELEASED"
            wsp["released_at"] = identity.now()
            persistence.atomic_write_json(_path(root, workspace_id), wsp)
        return wsp


def check_conflict(*, proposed_files: list[str], current_session_id: str = "", root: str = "") -> list[dict]:
    """检查提议的文件集是否与当前其他活跃工作区冲突。"""
    proposed_set = set(normalize_owned_files(proposed_files))
    if not proposed_set:
        return []

    active_ws = list_workspaces(active_only=True, root=root)
    conflicts = []
    for ws in active_ws:
        if current_session_id and ws.get("session_id") == current_session_id:
            continue
        ws_files = normalize_owned_files(ws.get("owned_files", []))
        overlap = sorted(f for f in proposed_set
                         if any(paths_overlap(f, held) for held in ws_files))
        for f in overlap:
            conflicts.append({
                "file": f,
                "held_by_workspace": ws["workspace_id"],
                "held_by_session": ws["session_id"]
            })
    return conflicts


def get_workspace(workspace_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, workspace_id))


def list_workspaces(*, active_only: bool = True, root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-WSP-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if active_only and rec.get("status") != "ACTIVE":
                continue
            records.append(rec)
    return records
