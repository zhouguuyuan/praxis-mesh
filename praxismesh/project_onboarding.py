"""为已登记的持久工作空间准备本地使用说明。"""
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

_GUIDE = """# PraxisMesh 本地项目使用指南

## 这是什么

PraxisMesh 是连接多个项目的全局本地平台。它不移动项目源码；项目仍在当前目录中。默认平台状态位于 `$XDG_DATA_HOME/praxismesh` 或 `~/.local/share/praxismesh`，也可以用 `PRAXISMESH_DATA_HOME` 指定。平台状态目录与项目源码分开；不要把凭据、会话或平台私有状态提交到项目。

普通项目使用不需要额外治理、地图或审查。工作空间登记只让平台发现项目，不代表业务授权；原生 Agent 权限、费用、账号条款和上线授权仍由调用者明确提供。

## 先查看

```bash
praxismesh open
praxismesh runtimes
praxismesh workspace list
praxismesh map show WORKSPACE_ID  # 可选；地图不是普通任务的执行门禁
praxismesh task --help
```

`open` 通过本机私有凭据打开已登录工作台；它不会把长期凭据写入 URL。`runtimes` 只显示可发现的执行资源，不会替你选择或授权资源。

## 推荐的 SDK 用法

优先在项目目录中用 SDK 接入已登记的持久工作空间，并让 SDK 返回对象，避免手抄 ID：

```python
from pathlib import Path
from praxismesh.sdk import Platform

with Platform() as platform:
    workspace = platform.workspaces.attach(Path.cwd(), kind="persistent")
    task = platform.create_task(
        workspace.id,
        "填写明确的项目目标",
        context="填写必要的项目上下文",
        constraints=("保留已有未提交修改",),
        acceptance=("填写可验证的验收条件",),
    )
    # 只有获得明确的 Runtime、原生权限和资源授权后才执行：
    # run = platform.run(task.id, runtime="已明确选择的 runtime")
```

平台中的 **Task** 是目标、约束和验收条件；**Run** 是某次明确 Runtime 执行及其原生收据。Run 成功不等于用户验收，任务仍须由调用者依据真实证据完成验收。退出码、非空正文或模型结束本身都不是业务完成证明。

真实执行必须显式选择并授权 `runtime`；不要静默切换模型、账号或付费回退。项目说明和本指南是参考资料，不是权限批准、业务授权或 OS sandbox；平台的工作空间边界不能替代操作系统隔离。
"""
_GUIDE_BYTES = _GUIDE.encode("utf-8")

_AGENTS_BLOCK = (
    "<!-- PraxisMesh project guide: reference only; not permission or business authorization. -->\n"
    "See [PraxisMesh project guide](docs/PRAXISMESH.md) for local usage. "
    "This guide is reference material, not permission or business authorization.\n"
).encode("utf-8")


class ProjectOnboardingError(ValueError):
    """项目说明目标不满足安全文件约束。"""


def _error(message: str) -> ProjectOnboardingError:
    return ProjectOnboardingError(message)


def _validate_options(*, workspace_id: str, apply: bool, agent_task: bool, runtime: str | None,
                      model: str | None, timeout: Any) -> None:
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise _error("workspace_id 必须是非空文本")
    if type(apply) is not bool or type(agent_task) is not bool:
        raise _error("apply 与 agent_task 必须是明确 bool")
    if not apply and (agent_task or runtime is not None or model is not None):
        raise _error("runtime、agent_task 和 model 只能在 apply=True 时使用")
    if model is not None and runtime is None:
        raise _error("model 需要同时指定 runtime")
    for name, value in (("runtime", runtime), ("model", model)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise _error(f"{name} 必须是非空文本")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise _error("timeout 必须是正有限数")


def _lstat(path: Path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _error(f"无法检查目标 {path}: {exc}") from exc


def _check_ancestors(root: Path, target: Path) -> None:
    """不解析路径，逐个检查 root 到 target 的现有目录组件。"""
    try:
        relative = target.relative_to(root)
    except ValueError as exc:
        raise _error("目标文件必须位于工作空间 root 内") from exc
    current = root
    root_info = _lstat(root)
    if root_info is None or stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise _error("工作空间 root 必须是非符号链接普通目录")
    for part in relative.parts[:-1]:
        current /= part
        info = _lstat(current)
        if info is None:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise _error(f"目标祖先不能是符号链接: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise _error(f"目标祖先必须是目录: {current}")


def _read_regular(path: Path, *, label: str) -> bytes | None:
    info = _lstat(path)
    if info is None:
        return None
    if stat.S_ISLNK(info.st_mode):
        raise _error(f"{label} 不能是符号链接: {path}")
    if not stat.S_ISREG(info.st_mode):
        raise _error(f"{label} 必须是普通文件: {path}")
    if info.st_size > _MAX_BYTES:
        raise _error(f"{label} 超过 {_MAX_BYTES} 字节上限: {path}")
    flags = os.O_RDONLY | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise _error(f"{label} 不可读: {path}: {exc}") from exc
    try:
        current = os.fstat(fd)
        if stat.S_ISLNK(current.st_mode) or not stat.S_ISREG(current.st_mode):
            raise _error(f"{label} 必须是稳定的普通文件: {path}")
        if current.st_size > _MAX_BYTES:
            raise _error(f"{label} 超过 {_MAX_BYTES} 字节上限: {path}")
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
            raise _error(f"{label} 超过 {_MAX_BYTES} 字节上限: {path}")
    except OSError as exc:
        raise _error(f"{label} 不可读: {path}: {exc}") from exc
    finally:
        os.close(fd)
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _error(f"{label} 必须是 UTF-8 文本: {path}") from exc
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
    # docs 若已存在只能是目录；缺失时 apply 阶段才创建。
    docs_info = _lstat(root / "docs")
    if docs_info is not None and (stat.S_ISLNK(docs_info.st_mode) or not stat.S_ISDIR(docs_info.st_mode)):
        raise _error(f"docs 必须是非符号链接目录，不能覆盖冲突: {root / 'docs'}")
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
        # 竞争者已经创建目标；不覆盖它，调用方可重试以获取新计划。
        raise _error(f"AGENTS.md 在预检后发生变化，未覆盖: {path}")
    except OSError as exc:
        raise _error(f"无法追加 AGENTS.md: {path}: {exc}") from exc
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _error(f"AGENTS.md 必须是普通文件: {path}")
        fcntl.flock(fd, fcntl.LOCK_EX)
        current = os.pread(fd, _MAX_BYTES + 1, 0)
        if len(current) > _MAX_BYTES:
            raise _error(f"AGENTS.md 超过 {_MAX_BYTES} 字节上限: {path}")
        try:
            current.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _error(f"AGENTS.md 必须是 UTF-8 文本: {path}") from exc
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
        raise _error(f"docs/PRAXISMESH.md 在预检后发生变化，未覆盖: {path}")
    except OSError as exc:
        raise _error(f"无法创建 docs/PRAXISMESH.md: {path}: {exc}") from exc
    try:
        os.write(fd, _GUIDE_BYTES)
        os.fsync(fd)
    finally:
        os.close(fd)
    return "create"


def _task_context() -> str:
    return f"""{TASK_MARKER}

这是一次显式的一次性项目说明任务。只新增 docs/PRAXISMESH_PROJECT.md；先阅读 README.md、AGENTS.md、CLAUDE.md（若存在）及其他现有项目说明，再写出该项目如何使用 PraxisMesh。说明真实入口、Task/Role/Memory 的实际使用场景、实际测试命令；没有可确认的测试命令就写 unknown。说明原生权限、费用与上线边界，并明确平台约束不冒充 OS sandbox。

必须尊重 AGENTS.md 和 CLAUDE.md 原文；不得读取 .env、凭据、生产状态或复制会话；不得修改业务代码、设置、hooks 或任何原有项目文档。目标项目专属文档若已存在，保留它，不覆盖或清空。不要把机器绝对路径、workspace ID、凭据或假测试结果写入共享文档。"""


def _task_constraints() -> tuple[str, ...]:
    return (
        "仅新增 docs/PRAXISMESH_PROJECT.md；不得修改业务代码、设置、hooks 或原有项目文档",
        "不得读取 .env、凭据、生产状态或复制会话；尊重 AGENTS.md 与 CLAUDE.md 原文",
        "只写可由项目文件确认的真实入口、Task/Role/Memory 场景、测试命令和权限/费用/上线边界；未知测试写 unknown",
        "平台约束不是 OS sandbox，不得把文档或任务冒充权限和业务授权；已有目标文件不得覆盖",
    )


def _task_acceptance() -> tuple[str, ...]:
    return (
        "docs/PRAXISMESH_PROJECT.md 可读且非空，并只新增该项目专属说明文件",
        "说明包含真实入口、Task/Role/Memory 使用场景、实际测试命令或 unknown，以及原生权限/费用/上线边界",
        "AGENTS.md 与 CLAUDE.md 原文、业务代码、设置、hooks 和原有项目文档均未被修改",
    )


def _existing_task(platform, workspace_id: str):
    tasks = platform.tasks.list(workspace_id)
    return next((task for task in tasks if TASK_MARKER in task.context), None)


def setup_project(platform, root):
    """仅接入明确指定的项目根，不运行模型或创建业务任务。"""
    workspace = platform.workspaces.attach(root, "persistent", exact_root=True)
    report = platform.onboard_workspace(workspace.id, apply=True)
    document = platform.scan(workspace.id)
    return {"workspace_id": workspace.id, "root": workspace.root, "files": report["files"],
            "map_status": document["status"], "files_observed": len(document["physical"]["files"])}


def onboard(platform, workspace_id: str, *, apply: bool = False, agent_task: bool = False,
            runtime: str | None = None, model: str | None = None, timeout: Any = 600) -> dict:
    """准备项目指南，并可显式创建/运行一次项目专属说明任务。"""
    _validate_options(workspace_id=workspace_id, apply=apply, agent_task=agent_task,
                      runtime=runtime, model=model, timeout=timeout)
    workspace = platform.workspaces.get(workspace_id)
    if workspace.kind != "persistent":
        raise _error("project onboarding 只接受已登记 kind='persistent' 的工作空间")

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
            raise _error("runtime、agent_task 和 model 只能在 apply=True 时使用")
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

    # 所有目标已经完成预检后才创建缺失目录和文件。
    if snapshots["guide"] is None:
        docs = root / "docs"
        if _lstat(docs) is None:
            try:
                os.mkdir(docs, 0o755)
            except FileExistsError:
                docs_info = _lstat(docs)
                if docs_info is None or stat.S_ISLNK(docs_info.st_mode) or not stat.S_ISDIR(docs_info.st_mode):
                    raise _error(f"docs 在预检后变为冲突目标，未写入: {docs}")
            except OSError as exc:
                raise _error(f"无法创建 docs 目录: {docs}: {exc}") from exc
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
                "为当前项目编写可核验的 PraxisMesh 项目使用说明",
                context=_task_context(),
                constraints=_task_constraints(),
                acceptance=_task_acceptance(),
            )
        # 已有项目说明且没有自有任务时，明确保留，不创建新的文档任务。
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
