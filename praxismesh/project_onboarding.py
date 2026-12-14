"""Prepare local usage notes for a registered persistent workspace."""
from __future__ import annotations

import fcntl
import math
import os
from pathlib import Path
import stat
from typing import Any


SCHEMA = "praxismesh.project-onboarding/1"
TASK_MARKER = SCHEMA
_MAX_BYTES = 2 * 1024 * 1024

_GUIDE = """# PraxisMesh local project guide

## Overview

PraxisMesh is a global local-first platform connecting multiple projects. Project source stays in its current directory. Platform state defaults to `$XDG_DATA_HOME/praxismesh` or `~/.local/share/praxismesh`, or an explicit `PRAXISMESH_DATA_HOME`. Keep platform state separate from source; never commit credentials, sessions or private platform state into the project.

Ordinary project work needs no extra governance, map or review. Workspace registration enables discovery, not business authorization; callers still explicitly supply native Agent permissions, spending approval, account terms and deployment authorization.

## Inspect first

```bash
praxismesh open
praxismesh runtimes
praxismesh workspace list
praxismesh map show WORKSPACE_ID  # Optional; maps are not execution gates for ordinary work
praxismesh task --help
```

`open` opens an authenticated workbench through private local credentials without putting long-lived credentials in URLs. `runtimes` lists discoverable execution resources without selecting or authorizing them for you.

## Recommended SDK usage

Use the SDK from the project directory to connect the registered persistent workspace and consume returned objects instead of copying IDs manually:

```python
from pathlib import Path
from praxismesh.sdk import Platform

with Platform() as platform:
    workspace = platform.workspaces.attach(Path.cwd(), kind="persistent")
    task = platform.create_task(
        workspace.id,
        "Enter an explicit project goal",
        context="Enter necessary project context",
        constraints=("Preserve existing uncommitted changes",),
        acceptance=("Enter verifiable acceptance criteria",),
    )
    # Execute only after explicit Runtime, native-permission and resource authorization:
    # run = platform.run(task.id, runtime="explicitly-selected-runtime")
```

A platform Task records a goal, constraints and acceptance criteria; a Run records one explicit Runtime execution and native receipt. Run success is not user acceptance: callers still check actual evidence against the goal. Exit codes, nonempty text and model completion alone never prove business completion.

Real execution requires explicit selection and authorization of `runtime`; never switch models/accounts or enable paid fallback silently. Project notes and this guide are reference material, not permission grants, business authorization or OS sandboxes. Workspace boundaries do not replace operating-system isolation.
"""
_GUIDE_BYTES = _GUIDE.encode("utf-8")

_AGENTS_BLOCK = (
    "<!-- PraxisMesh project guide: reference only; not permission or business authorization. -->\n"
    "See [PraxisMesh project guide](docs/PRAXISMESH.md) for local usage. "
    "This guide is reference material, not permission or business authorization.\n"
).encode("utf-8")


class ProjectOnboardingError(ValueError):
    """Project explanation target violates safe-file constraints."""


def _error(message: str) -> ProjectOnboardingError:
    return ProjectOnboardingError(message)


def _validate_options(*, workspace_id: str, apply: bool, agent_task: bool, runtime: str | None,
                      model: str | None, timeout: Any) -> None:
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise _error("workspace_id must be nonempty text")
    if type(apply) is not bool or type(agent_task) is not bool:
        raise _error("apply and agent_task must be explicit bool values")
    if not apply and (agent_task or runtime is not None or model is not None):
        raise _error("runtime, agent_task and model require apply=True")
    if model is not None and runtime is None:
        raise _error("model also requires runtime")
    for name, value in (("runtime", runtime), ("model", model)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise _error(f"{name} must be nonempty text")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise _error("timeout must be finite and positive")


def _lstat(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _error(f"Cannot inspect target {path}: {exc}") from exc


def _check_ancestors(root: Path, target: Path) -> None:
    """Check existing directory components from root to target individually without resolving paths."""
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise _error("Target file must stay within workspace root") from exc
    current = root
    root_info = _lstat(root)
    if root_info is None or stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise _error("Workspace root must be a regular non-symlink directory")
    for part in relative.parts[:-1]:
        current /= part
        info = _lstat(current)
        if info is None:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise _error(f"Target ancestor must not be a symbolic link: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise _error(f"Target ancestor must be a directory: {current}")


def _read_regular(path: Path, *, label: str) -> bytes | None:
    info = _lstat(path)
    if info is None:
        return None
    if stat.S_ISLNK(info.st_mode):
        raise _error(f"{label} must not be a symbolic link: {path}")
    if not stat.S_ISREG(info.st_mode):
        raise _error(f"{label} must be a regular file: {path}")
    if info.st_size > _MAX_BYTES:
        raise _error(f"{label} exceeds {_MAX_BYTES} byte limit: {path}")
    flags = os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise _error(f"{label} unreadable: {path}: {exc}") from exc
    try:
        current = os.fstat(fd)
        if stat.S_ISLNK(current.st_mode) or not stat.S_ISREG(current.st_mode):
            raise _error(f"{label} must be a stable regular file: {path}")
        if current.st_size > _MAX_BYTES:
            raise _error(f"{label} exceeds {_MAX_BYTES} byte limit: {path}")
        chunks: list[bytes] = []
        remaining = _MAX_BYTES + 1
        while remaining:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        content = b"".join(chunks)
        if len(content) > _MAX_BYTES:
            raise _error(f"{label} exceeds {_MAX_BYTES} byte limit: {path}")
    except OSError as exc:
        raise _error(f"{label} unreadable: {path}: {exc}") from exc
    finally:
        os.close(fd)
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _error(f"{label} must be UTF-8 text: {path}") from exc
    return content


def _paths(workspace_root: str | Path) -> dict[str, Path]:
    root = Path(workspace_root)
    return {
        "guide": root / "docs" / "PRAXISMESH.md",
        "agents": root / "AGENTS.md",
        "project": root / "docs" / "PRAXISMESH_PROJECT.md",
    }


def _preflight(root: Path) -> dict[str, bytes | None]:
    paths = _paths(root)
    for path in paths.values():
        _check_ancestors(root, path)
    # Existing docs must be a directory; create missing docs only during apply.
    docs_info = _lstat(root / "docs")
    if docs_info is not None and (stat.S_ISLNK(docs_info.st_mode) or not stat.S_ISDIR(docs_info.st_mode)):
        raise _error(f"docs must be a non-symlink directory; conflicting targets are not overwritten: {root / 'docs'}")
    return {
        "guide": _read_regular(paths["guide"], label="docs/PRAXISMESH.md"),
        "agents": _read_regular(paths["agents"], label="AGENTS.md"),
        "project": _read_regular(paths["project"], label="docs/PRAXISMESH_PROJECT.md"),
    }


def _file_action(content: bytes | None, expected: bytes) -> str:
    if content is None:
        return "create"
    return "unchanged" if content == expected else "preserved"


def _agents_action(content: bytes | None) -> str:
    if content is None:
        return "create"
    return "unchanged" if b"docs/PRAXISMESH.md" in content else "append"


def _append_agents(path: Path, original: bytes | None) -> str:
    flags = os.O_RDWR | os.O_APPEND | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
    created = original is None
    if created:
        flags |= os.O_CREAT | os.O_EXCL
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError:
        # Another writer created the target; preserve it and let the caller request a fresh plan.
        raise _error(f"AGENTS.md changed after preflight; not overwritten: {path}")
    except OSError as exc:
        raise _error(f"Cannot append to AGENTS.md: {path}: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _error(f"AGENTS.md must be a regular file: {path}")
        fcntl.flock(fd, fcntl.LOCK_EX)
        current = os.pread(fd, _MAX_BYTES + 1, 0)
        if len(current) > _MAX_BYTES:
            raise _error(f"AGENTS.md exceeds {_MAX_BYTES} byte limit: {path}")
        try:
            current.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _error(f"AGENTS.md must be UTF-8 text: {path}") from exc
        if b"docs/PRAXISMESH.md" in current:
            return "unchanged"
        prefix = b"" if not current or current.endswith(b"\n") else b"\n"
        os.write(fd, prefix + _AGENTS_BLOCK)
        os.fsync(fd)
        return "create" if created else "append"
    finally:
        os.close(fd)


def _create_guide(path: Path) -> str:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o644)
    except FileExistsError:
        raise _error(f"docs/PRAXISMESH.md changed after preflight; not overwritten: {path}")
    except OSError as exc:
        raise _error(f"Cannot create docs/PRAXISMESH.md: {path}: {exc}") from exc
    try:
        os.write(fd, _GUIDE_BYTES)
        os.fsync(fd)
    finally:
        os.close(fd)
    return "create"


def _task_context() -> str:
    return f"""{TASK_MARKER}

This is an explicit one-shot project explanation task. Add only docs/PRAXISMESH_PROJECT.md. First read README.md, AGENTS.md, CLAUDE.md when present and existing project notes, then explain how this project uses PraxisMesh. Document actual entry points, Task/Role/Memory use cases and real test commands; write unknown if no test command is verifiable. State native-permission, spending and deployment boundaries, and that platform constraints are not OS sandboxes.

Respect the original AGENTS.md and CLAUDE.md. Never read .env, credentials or production state, copy sessions, or modify business code, settings, hooks or existing project documents. Preserve any existing project-specific target document without overwriting or clearing it. Keep machine absolute paths, workspace IDs, credentials and fabricated test results out of shared documents."""


def _task_constraints() -> tuple[str, ...]:
    return (
        "Add only docs/PRAXISMESH_PROJECT.md; never modify business code, settings, hooks or existing project documents",
        "Never read .env, credentials or production state, or copy sessions; respect original AGENTS.md and CLAUDE.md",
        "Write only entry points, Task/Role/Memory cases, test commands and permission/spending/deployment boundaries verifiable from project files; unknown tests stay unknown",
        "Platform constraints are not OS sandboxes; documents/tasks do not grant permissions or business authorization; existing target files must not be overwritten",
    )


def _task_acceptance() -> tuple[str, ...]:
    return (
        "docs/PRAXISMESH_PROJECT.md is readable and nonempty, and is the only added project explanation file",
        "Notes include actual entry points, Task/Role/Memory cases, real test commands or unknown, and native-permission/spending/deployment boundaries",
        "Original AGENTS.md and CLAUDE.md, business code, settings, hooks and existing project documents are unchanged",
    )


def _existing_task(platform, workspace_id: str):
    tasks = platform.tasks.list(workspace_id)
    return next((task for task in tasks if TASK_MARKER in task.context), None)


def onboard(platform, workspace_id: str, *, apply: bool = False, agent_task: bool = False,
            runtime: str | None = None, model: str | None = None, timeout: Any = 600) -> dict:
    """Prepare a project guide and optionally create/run one explicitly selected project-specific explanation task."""
    _validate_options(workspace_id=workspace_id, apply=apply, agent_task=agent_task,
                      runtime=runtime, model=model, timeout=timeout)
    workspace = platform.workspaces.get(workspace_id)
    if workspace.kind != "persistent":
        raise _error("project onboarding accepts only registered workspaces with kind='persistent' workspaces")

    root = Path(workspace.root)
    snapshots = _preflight(root)
    paths = _paths(root)
    agents_action = _agents_action(snapshots["agents"])
    files = [
        {"path": "docs/PRAXISMESH.md", "action": _file_action(snapshots["guide"], _GUIDE_BYTES)},
        {"path": "AGENTS.md", "action": agents_action},
    ]
    need_agent_flow = apply and (agent_task or runtime is not None)
    project_present = snapshots["project"] is not None
    if need_agent_flow:
        files.append({"path": "docs/PRAXISMESH_PROJECT.md",
                      "action": "preserved" if project_present else "deferred"})
    task = None
    run = None
    existing = None

    if not apply:
        if agent_task or runtime is not None:
            raise _error("runtime, agent_task and model require apply=True")
        return {
            "schema": SCHEMA,
            "status": "planned",
            "workspace": workspace,
            "files": files,
            "task": None,
            "run": None,
            "agent_document_present": project_present,
            "verification": "unverified",
        }

    # Create missing directories/files only after every target passes preflight.
    if snapshots["guide"] is None:
        docs = root / "docs"
        if _lstat(docs) is None:
            try:
                os.mkdir(docs, 0o755)
            except FileExistsError:
                docs_info = _lstat(docs)
                if docs_info is None or stat.S_ISLNK(docs_info.st_mode) or not stat.S_ISDIR(docs_info.st_mode):
                    raise _error(f"docs became a conflicting target after preflight; nothing written: {docs}")
            except OSError as exc:
                raise _error(f"Cannot create docs directory: {docs}: {exc}") from exc
        _create_guide(paths["guide"])
        files[0]["action"] = "create"
    else:
        files[0]["action"] = "unchanged" if snapshots["guide"] == _GUIDE_BYTES else "preserved"

    if agents_action != "unchanged":
        files[1]["action"] = _append_agents(paths["agents"], snapshots["agents"])
    else:
        files[1]["action"] = "unchanged"

    if need_agent_flow:
        existing = _existing_task(platform, workspace_id)
        if existing is not None:
            task = existing
        elif not project_present:
            task = platform.create_task(
                workspace_id,
                "Write verifiable PraxisMesh usage notes for the current project",
                context=_task_context(),
                constraints=_task_constraints(),
                acceptance=_task_acceptance(),
            )
        # Existing project notes without an owned task are preserved without creating another explanation task.
        if task is not None:
            previous_runs = platform.tasks.runs(task.id)
            if previous_runs:
                run = previous_runs[-1]
            elif runtime is not None:
                run = platform.run(task.id, runtime, model=model, timeout=timeout)
            task = platform.tasks.get(task.id)

    if run is not None:
        agent_status = run.status
    else:
        agent_status = None
    after_project = _read_regular(paths["project"], label="docs/PRAXISMESH_PROJECT.md")
    if need_agent_flow and not project_present and after_project is not None:
        files[-1]["action"] = "created-by-agent"
    return {
        "schema": SCHEMA,
        "status": "ready",
        "workspace": workspace,
        "files": files,
        "task": task,
        "run": run,
        "agent_document_present": after_project is not None,
        "agent_document_nonempty": bool(after_project),
        "verification": "unverified",
        "agent_status": agent_status,
    }
