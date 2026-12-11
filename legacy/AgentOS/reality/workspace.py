"""工作区版本读数：只回答「这是哪一份代码」，不判断代码好坏。

证据与运行观测都要绑定源码版本，否则「测过了」无法说明测的是哪一版 ⇒ 本模块是那个版本号的
**唯一读取处**（`runtime_tracing` 与 `verification/evidence` 都从这里取，⛔ 不再各写一份 `git rev-parse`）。
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess


def content_binding(repo_root: str, paths) -> dict:
    """绑定显式输入闭包（源码、测试、依赖、配置、政策及证据文件），不扫描全仓。"""
    root = Path(repo_root).resolve(strict=True)
    names = sorted(set(paths))
    if not names or len(names) > 256:
        raise ValueError("内容绑定需要 1..256 个显式文件")
    files, total = [], 0
    for name in names:
        if not isinstance(name, str) or not name:
            raise ValueError("内容绑定路径必须为非空字符串")
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name:
            raise ValueError(f"内容绑定路径必须是规范仓内相对路径: {name}")
        path = root / relative
        for component in (path, *path.parents):
            if component == root:
                break
            if component.is_symlink():
                raise ValueError(f"内容绑定拒绝 symlink: {name}")
        before = path.stat()
        if not stat.S_ISREG(before.st_mode) or before.st_size > 8 * 1024 * 1024:
            raise ValueError(f"内容绑定需要 <=8 MiB 的普通文件: {name}")
        total += before.st_size
        if total > 32 * 1024 * 1024:
            raise ValueError("内容绑定总字节数超过32 MiB")
        with path.open("rb") as stream:
            raw = stream.read(8 * 1024 * 1024 + 1)
        after = path.stat()
        if (before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError(f"内容绑定采集期间文件发生变化: {name}")
        if len(raw) != before.st_size:
            raise ValueError(f"内容绑定读取长度变化: {name}")
        files.append({"path": name, "sha256": hashlib.sha256(raw).hexdigest()})
    return {"schema": "agentos.evidence-inputs/1", "files": files}


def content_binding_gaps(binding: dict, repo_root: str) -> list[str]:
    """缺失、漂移、非法绑定均拒绝复用；未声明的依赖不在本函数的证明范围。"""
    if not isinstance(binding, dict) or binding.get("schema") != "agentos.evidence-inputs/1":
        return ["invalid-binding"]
    files = binding.get("files")
    if not isinstance(files, list) or not files or len(files) > 256:
        return ["invalid-files"]
    if any(not isinstance(row, dict) or set(row) != {"path", "sha256"}
           or not isinstance(row["path"], str) or not isinstance(row["sha256"], str)
           or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) for row in files):
        return ["invalid-file-binding"]
    paths = [row["path"] for row in files]
    if len(set(paths)) != len(paths):
        return ["duplicate-file-binding"]
    try:
        current = content_binding(repo_root, paths)
    except (OSError, ValueError, TypeError) as exc:
        return [f"unmeasurable:{type(exc).__name__}"]
    recorded = {row["path"]: row["sha256"] for row in files}
    return [row["path"] for row in current["files"] if recorded[row["path"]] != row["sha256"]]

UNVERSIONED = "unversioned"


def revision(repo_root: str) -> str:
    """当前 HEAD；不是 Git 仓库/读不到时返回 `unversioned`（⛔ 不伪造成某个版本）。"""
    try:
        return subprocess.run(
            ["git", "-C", os.path.abspath(repo_root), "rev-parse", "HEAD"], check=True,
            capture_output=True, text=True, timeout=5).stdout.strip() or UNVERSIONED
    except (OSError, subprocess.SubprocessError):
        return UNVERSIONED


def is_clean(repo_root: str) -> bool:
    """工作区是否干净；读不到状态时按「不干净」处理（⛔ 不把未知记成干净）。"""
    try:
        output = subprocess.run(
            ["git", "-C", os.path.abspath(repo_root), "status", "--porcelain",
             "--untracked-files=normal"], check=True, capture_output=True, text=True,
            timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return not output.strip()
