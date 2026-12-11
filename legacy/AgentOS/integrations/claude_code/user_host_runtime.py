"""Claude Code 用户宿主的 runtime 切片：``exec`` / ``hook`` / ``install``。

本模块只做薄转调：

- 项目登记与只读解析由 :mod:`user_host` 提供（``resolve_project`` / ``project_environment``）。
- 配置只由 :mod:`AgentOS.environment.config` 实际校验；⛔ 不补默认、⛔ 不自己解析 YAML。
- ``exec`` 原样转发到既有领域 CLI。
- ``hook`` 保留 ``SessionStart`` 作可选项目发现，并由原生生命周期登记任务片；
  显式 ``--mission/--task`` 仅在同片有效任务租约验证后现读最小上下文；
  ``SubagentStart`` 继承任务片，``PreToolUse`` 只限制通信与私有上下文路径。
- ``install`` lazy 转调已完成的 ``user_host_install.main``，不 resolve、不 mkdir。

⛔ 未登记 / 未启用的项目：具名报错并返回 2；hook 则空输出返回 0。全程零写。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from AgentOS.integrations.claude_code import user_host

__all__ = ["main"]

HOOK_EVENTS = ("SessionStart", "SubagentStart", "PreToolUse", "SessionEnd")
EXEC_IDENTITY_FLAGS = ("--root", "--repo-root")


class _Refused(Exception):
    """可具名上报的拒绝；由 ``main`` 统一转为 stderr + 返回 2。"""


def _err(message: str) -> int:
    print(f"user-host-runtime: {message}", file=sys.stderr)
    return 2


def _flag_present(rest: list[str], names: tuple[str, ...]) -> str | None:
    """拒绝受保护 flag 及其任意非空 ``--`` 前缀。

    下游 argparse 默认接受 ``--roo`` / ``--repo-ro`` / ``--state-ro`` /
    ``--project-i`` 等缩写；只比对完整名字会漏掉这些可覆盖身份的写法。
    """
    for token in rest:
        base = token.split("=", 1)[0]
        if not base.startswith("--") or len(base) <= 2:
            continue
        if any(name.startswith(base) for name in names):
            return base
    return None


def _resolve(home: Any, project: Any) -> dict | None:
    try:
        return user_host.resolve_project(project=project, home=home)
    except ValueError as exc:  # 坏登记不忽略
        raise _Refused(f"bad project registration: {exc}") from exc


def _require_binding(home: Any, project: Any) -> dict:
    binding = _resolve(home, project)
    if binding is None:
        where = project if project is not None else os.getcwd()
        raise _Refused(f"no enabled project binding for {where}")
    return binding


@contextlib.contextmanager
def _project_scope(binding: dict, cwd: str | None = None) -> Iterator[None]:
    """临时切换进程环境与 cwd；``finally`` 完整还原（含新增/删除的键）。"""
    saved_env = dict(os.environ)
    saved_cwd = os.getcwd()
    # ⛔ 必须先算：``project_environment`` 以 ``dict(os.environ)`` 为底座，
    # 若在 ``clear()`` 之后再调用，父进程的 PATH/代理/普通变量会全部丢失。
    target_env = user_host.project_environment(binding)
    try:
        os.environ.clear()
        os.environ.update(target_env)
        if cwd is not None:
            os.chdir(cwd)
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        os.chdir(saved_cwd)


def _validate_config() -> None:
    """在已切换的项目环境下实际校验配置；坏配置具名拒绝，不补默认。"""
    from AgentOS.core.errors import AgentOSError
    from AgentOS.environment import config as config_module

    try:
        config_module.project()
        config_module.capabilities()
    except (AgentOSError, OSError) as exc:
        where = os.environ.get("AGENTOS_CONFIG_DIR", "?")
        raise _Refused(f"bad project config under {where}: {exc}") from exc


def _exec(rest: list[str], home: Any, project: Any) -> int:
    bad = _flag_present(rest, EXEC_IDENTITY_FLAGS)
    if bad:
        raise _Refused(f"exec must not override {bad}; identity comes from the binding")
    binding = _require_binding(home, project)
    with _project_scope(binding, cwd=binding["project_root"]):
        _validate_config()
        from AgentOS.integrations.claude_code import temporary_environment

        temporary_environment(os.environ, prepare=True)
        os.makedirs(binding["state_root"], exist_ok=True)
        from AgentOS.interfaces.cli import agentos

        return agentos.main(
            ["--repo-root", binding["project_root"], "--root", binding["state_root"], *rest]
        )


def _parse_hook(rest: list[str]) -> tuple[str, dict[str, str]]:
    options: dict[str, str] = {}
    allowed = ("--event", "--mission", "--task", "--budget-bytes", "--max-hits",
               "--knowledge-socket", "--resume-session")
    index = 0
    while index < len(rest):
        token = rest[index]
        name, separator, value = token.partition("=")
        if name not in allowed or name in options:
            raise _Refused(f"unsupported or duplicate hook argument: {name}")
        if not separator:
            if index + 1 >= len(rest) or rest[index + 1].startswith("--"):
                raise _Refused(f"{name} requires a value")
            index += 1
            value = rest[index]
        options[name] = value
        index += 1
    event = options.pop("--event", "")
    if event not in HOOK_EVENTS:
        raise _Refused(f"hook event must be one of {', '.join(HOOK_EVENTS)}")

    from AgentOS.knowledge import context as context_module

    if "--budget-bytes" in options:
        try:
            budget = int(options["--budget-bytes"])
        except (TypeError, ValueError) as exc:
            raise _Refused("--budget-bytes must be an integer") from exc
        if not 4096 <= budget <= context_module.MAX_CONTEXT_BYTES:
            raise _Refused(f"--budget-bytes must be 4096..{context_module.MAX_CONTEXT_BYTES}")
    if "--max-hits" in options:
        try:
            max_hits = int(options["--max-hits"])
        except (TypeError, ValueError) as exc:
            raise _Refused("--max-hits must be an integer") from exc
        if not 1 <= max_hits <= 25:
            raise _Refused("--max-hits must be 1..25")
    if "--resume-session" in options and not re.fullmatch(
            r"[A-Za-z0-9_-]{1,128}", options["--resume-session"]):
        raise _Refused("--resume-session must be a native session ID")
    return event, options


def _read_payload() -> dict:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
        raise _Refused(f"bad hook payload: {exc}") from exc
    if not isinstance(payload, dict):
        raise _Refused("bad hook payload: expected a JSON object")
    return payload


def _runtime_command(binding: dict) -> str:
    """可直接粘贴消费的运行时前缀；路径经 ``shlex.quote``，含空格也能还原 argv。"""
    parts = (
        "python3",
        f"{binding['home']}/agentos",
        "--home", str(binding["home"]),
        "--project", str(binding["project_root"]),
    )
    return " ".join(shlex.quote(str(part)) for part in parts)


def _context_text(binding: dict) -> str:
    runtime = _runtime_command(binding)
    return (
        f"AgentOS {binding['name']}（可选项目发现，不接管生命周期），状态根 {binding['state_root']}。"
        f"运行前缀（可直接消费）：{runtime}。领域CLI：exec -- sessions --json（--root/--repo-root 不得覆盖或缩写）。"
        "可直接使用 OMC/Claude Code 原生协作；任意会话都可按需协调，消息仅用于协作，不授予业务执行权。"
        "不同任务片仍不得读取私有上下文；权限、额度与业务门禁遵循平台原生流程。"
    )


def _checkpoint_hint(binding: dict, members: dict[str, dict], current_session: str,
                     request: dict[str, str], budget_bytes: int) -> dict:
    """在现有 Task lease 内读取同片 checkpoint；失败只降级 continuity 通道。"""
    source_session = request.get("--resume-session") or current_session
    base = {
        "status": "UNAVAILABLE",
        "source_session_id": source_session,
        "content_verified": False,
        "source_revalidation": "RECHECK_REQUIRED",
        "authority": "LOW",
    }
    if source_session not in members:
        base["reason"] = "RECOVERY_SESSION_UNAVAILABLE"
        return base
    try:
        from AgentOS.integrations.claude_code import handoff_hook

        api = handoff_hook._coop_api()
        repo = Path(binding["project_root"]).resolve()
        coop = api.resolve_coop(repo)
        if coop is None:
            base["reason"] = "COOP_UNAVAILABLE"
            return base
        coop = Path(coop)
        coop_resolved = coop.resolve()
        try:
            coop_resolved.relative_to(repo)
        except ValueError:
            base["reason"] = "COOP_PATH_UNSAFE"
            return base
        checkpoints = coop / "checkpoints"
        if checkpoints.is_symlink():
            base["reason"] = "CHECKPOINT_PATH_UNSAFE"
            return base
        path = api.checkpoint_path(coop, source_session)
        if path.parent != checkpoints or path.is_symlink():
            base["reason"] = "CHECKPOINT_PATH_UNSAFE"
            return base
        try:
            pointer = path.relative_to(repo).as_posix()
        except ValueError:
            base["reason"] = "CHECKPOINT_PATH_UNSAFE"
            return base
        base["pointer"] = pointer
        try:
            file_stat = path.lstat()
        except FileNotFoundError:
            base["reason"] = "CHECKPOINT_MISSING"
            return base
        if not stat.S_ISREG(file_stat.st_mode):
            base["reason"] = "CHECKPOINT_PATH_UNSAFE"
            return base
        from AgentOS.knowledge import context as context_module

        size = file_stat.st_size
        if size > context_module.MAX_CONTEXT_BYTES:
            base.update(status="DEFERRED", reason="CHECKPOINT_SIZE_EXCEEDS_MAX")
            return base
        if size > budget_bytes:
            base.update(status="DEFERRED", reason="CHECKPOINT_SIZE_EXCEEDS_BUDGET")
            return base
        saved = api.read_checkpoint(coop, source_session)
        if saved is None:
            base["reason"] = "CHECKPOINT_EXPIRED"
            return base
        document = saved.get("document")
        if not isinstance(document, dict):
            base["reason"] = "CHECKPOINT_MALFORMED"
            return base
        mission_id, task_id = request["--mission"], request["--task"]
        if ((document.get("mission_id") and document["mission_id"] != mission_id)
                or (document.get("task_id") and document["task_id"] != task_id)):
            base["status"] = "UNRELATED_TASK"
            base["reason"] = "UNRELATED_TASK"
            return base
        # next_prompt 是交接材料，不是当前 Task 的授权或执行指令，故不消费也不输出。
        hint = {key: value for key, value in document.items() if key != "next_prompt"}
        base.update(status="RECOVERY_HINT", document=hint,
                    updated_at=saved.get("updated_at"))
        return base
    except (OSError, ValueError, TypeError, KeyError, ImportError):
        base["reason"] = "CHECKPOINT_UNAVAILABLE"
        return base


def _task_context_text(binding: dict, payload: dict, request: dict[str, str]) -> str:
    """显式引用只是选择器；原生会话片身份与当前任务租约才允许读取任务正文。"""
    if not request:
        return ""  # 普通会话不读任务表、租约、来源或记忆。
    from AgentOS.coop import coordination
    from AgentOS.coop.task_slices import SliceRegistry
    from AgentOS.core import identity
    from AgentOS.core.errors import AgentOSError
    from AgentOS.knowledge import context as context_module
    from AgentOS.missions.decomposition import tasks
    from AgentOS.missions.lifecycle.lifecycle import Mission

    reason = "INVALID_TASK_REFERENCE"
    try:
        mission_id, task_id = request.get("--mission", ""), request.get("--task", "")
        if not mission_id or not task_id:
            raise ValueError("显式上下文需要同时提供 --mission 和 --task")
        identity.check_id("MIS", mission_id)
        identity.check_id("TSK", task_id)
        reason = "SESSION_BINDING_UNAVAILABLE"
        session = payload.get("session_id")
        registry = SliceRegistry(Path(binding["state_root"]) / "coop" / "task_slices.json")
        members = registry.snapshot_for(session)
        root = binding["state_root"]
        task_ref = f"mission:{mission_id}:task:{task_id}"
        # 先查公共协调元数据；未确认同片owner前，不读取指定Mission中的私有任务。
        reason = "TASK_LEASE_UNAVAILABLE"
        lease = coordination.get_active_lock(resource_id=task_ref, root=root)
        if lease is None or lease.get("owner") not in members or lease.get("task_ref") != task_ref:
            raise ValueError("指定任务没有当前会话片持有的有效任务租约")
        with coordination.task_lease_guard(lock_id=lease["lock_id"], owner=lease["owner"], root=root):
            reason = "TASK_BINDING_UNAVAILABLE"
            mission = Mission.load(root, mission_id)
            task = tasks.get(mission, task_id)
            execution = task.get("execution") or {}
            generation = execution.get("generation")
            if (task.get("owner", {}).get("agent") != lease["owner"]
                    or execution.get("lease_owner") != lease["owner"]
                    or execution.get("lease_id") != lease["lock_id"]
                    or not isinstance(generation, int) or isinstance(generation, bool) or generation < 1
                    or execution.get("fencing_token") != f"{lease['lock_id']}:{generation}"):
                raise ValueError("任务执行绑定与当前租约代际不一致")
            reason = "TASK_SCOPE_UNAVAILABLE"
            if not task.get("targets"):
                raise ValueError("任务没有显式知识scope；请先按原Task入口指定targets")
            try:
                budget_bytes = int(request.get("--budget-bytes", context_module.MAX_CONTEXT_BYTES))
                max_hits = int(request.get("--max-hits", 5))
            except (TypeError, ValueError) as exc:
                raise ValueError("上下文参数不是有效整数") from exc
            knowledge_socket = request.get("--knowledge-socket", "")
            reason = "CONTEXT_BUILD_UNAVAILABLE"
            with _project_scope(binding):
                capsule = context_module.build_task_context(
                    mission.data, task, repo_root=binding["project_root"], store_root=root,
                    budget_bytes=budget_bytes, max_hits=max_hits,
                    knowledge_socket=knowledge_socket)
            recovery = _checkpoint_hint(binding, members, session, request, budget_bytes)
            capsule["continuity"] = recovery
            text = json.dumps(capsule, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if len(text.encode("utf-8")) > budget_bytes:
                # 保留正式 Task 合同；交接正文只退回具名指针，不截断 capsule。
                capsule["continuity"] = {
                    key: recovery[key] for key in
                    ("status", "source_session_id", "content_verified", "source_revalidation",
                     "authority", "pointer", "reason") if key in recovery
                }
                capsule["continuity"].update(status="DEFERRED", reason="CHECKPOINT_BUDGET_EXCEEDED")
                text = json.dumps(capsule, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if len(text.encode("utf-8")) > budget_bytes:
                raise ValueError("任务上下文超过显式 budget；必要契约未截断，请缩小scope后按原context入口展开")
        command_args = [*shlex.split(_runtime_command(binding)), "exec", "--", "context", "build",
                        mission_id, "--task", task_id, "--json"]
        for name in ("--budget-bytes", "--max-hits", "--knowledge-socket"):
            if name in request:
                command_args.extend((name, request[name]))
        command = shlex.join(command_args)
        return (f"\n显式Task上下文（启动/恢复时现读，不代表任务验收或执行授权）：{text}"
                f"\n按需重新装配：{command}。知识发布仍走原TaskResult/Compiler；未读取前序会话正文。")
    except (AgentOSError, OSError, ValueError, TypeError, KeyError, ImportError) as exc:
        # 不打印异常正文：它可能含其他片的owner、路径或文档片段。
        return (f"\n显式Task上下文 UNAVAILABLE（{reason}/{type(exc).__name__}）；未扩大读取范围或改变任务状态。"
                "请核对当前会话片、原Task租约/代际及显式targets，再从既有lookup/context入口恢复；"
                "会话不受阻塞。")


def _emit_hook(event: str, binding: dict, task_context: str = "") -> None:
    document = {
        "hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": _context_text(binding) + task_context,
        }
    }
    print(json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


_SLICE_MANIFEST = Path("/run/agentos/slice.json")


def _sandbox_hook(event: str, payload: dict, *, task_requested: bool = False) -> int | None:
    """只消费调度器的固定只读挂载；环境变量不构成身份来源。"""
    if not _SLICE_MANIFEST.exists():
        return None
    from AgentOS.coop.task_slices import SliceRegistry
    from AgentOS.core.errors import AgentOSError
    from AgentOS.integrations.claude_code import communication_hook
    from AgentOS.integrations.claude_code.slice_sandbox import (
        SandboxError,
        register_child,
    )

    try:
        if not os.statvfs(_SLICE_MANIFEST).f_flag & os.ST_RDONLY:
            raise ValueError("slice launch manifest must be a read-only mount")
        launch = json.loads(_SLICE_MANIFEST.read_text(encoding="utf-8"))
        registry_path = "/run/agentos/registry/task_slices.json"
        registrar_path = "/run/agentos/registrar.sock"
        if (launch.get("schema") != "agentos.task_slice_launch/1"
                or launch.get("registry") != registry_path
                or launch.get("registrar") != registrar_path):
            raise ValueError("invalid fixed slice launch manifest")
        registry = SliceRegistry(registry_path)
        lead = registry.resolve(launch["session_id"])
        if lead["task_slice_id"] != launch["task_slice_id"]:
            raise ValueError("launch identity does not match registry")

        def register(member, *, parent_session_id=None):
            parent = parent_session_id
            if parent is None and member != lead["session_id"]:
                parent = lead["session_id"]
            return register_child(member, parent_session_id=parent, socket_path=registrar_path)

        session = payload.get("session_id")
        if event != "SessionStart" and registry.resolve(session)["task_slice_id"] != lead["task_slice_id"]:
            raise ValueError("session is outside the launch slice")
        communication_hook.handle_event(event, payload, registry_path,
                                        teams_root=Path.home() / ".claude" / "teams",
                                        registrar=register, strict_slice=True)
        if registry.resolve(session)["task_slice_id"] != lead["task_slice_id"]:
            raise ValueError("session is outside the launch slice")
        if event == "SessionStart":
            print(json.dumps({"hookSpecificOutput": {"hookEventName": event,
                "additionalContext": "当前执行环境只属于一个固定任务片。片内按需使用原生 Agent/Team 协作；不轮询日常进度。跨片直接通信与私有上下文读取仍受隔离；跨片依赖须通过已配置的受信依赖流程处理，不改变业务授权或 START 门禁。" + (
                    "\n显式Task上下文 UNAVAILABLE（SANDBOX_TASK_BINDING_UNAVAILABLE）；固定launch未提供受信任务绑定，未扩大读取范围，会话不受阻塞。"
                    if task_requested else "")}}, ensure_ascii=False))
        return 0
    except (ValueError, AgentOSError, OSError, KeyError, TypeError, SandboxError) as exc:
        if event == "PreToolUse":
            print(json.dumps(communication_hook.denied(str(exc)), ensure_ascii=False))
            return 0
        raise _Refused(f"sandbox identity registration failed: {exc}") from exc


def _hook(rest: list[str], home: Any, project: Any) -> int:
    event, task_request = _parse_hook(rest)
    payload = _read_payload()
    if event == "SessionEnd":
        from AgentOS.integrations.claude_code import handoff_hook

        try:
            return handoff_hook.enqueue(payload, home=home, project=project)
        except (ValueError, OSError) as exc:
            raise _Refused(f"handoff 未启动: {exc}") from exc
    sandbox_result = _sandbox_hook(event, payload, task_requested=bool(task_request))
    if sandbox_result is not None:
        return sandbox_result
    cwd = payload.get("cwd")
    if cwd is None:
        cwd = project if project is not None else os.getcwd()
    if not isinstance(cwd, str) or not cwd:
        raise _Refused("bad hook payload: cwd must be a non-empty string")
    binding = _resolve(home, cwd)
    if binding is None and event != "PreToolUse" and not payload.get("session_id"):
        return 0  # 无原生生命周期身份时不创建状态；不得由消息内容补身份。
    # 未启用项目只登记宿主通信身份，不创建项目治理状态或注入领域上下文。
    # 普通原生协作不要求本地治理注册；受保护私有路径仍由 _private_access 校验。
    from pathlib import Path

    from AgentOS.core.errors import AgentOSError
    from AgentOS.integrations.claude_code import communication_hook

    host = Path(home or user_host.DEFAULT_HOME).expanduser().resolve()
    state_root = Path(binding["state_root"]) if binding else host / ".state"
    if binding is not None and event == "SessionStart":
        with _project_scope(binding):
            _validate_config()  # 无效项目不产生身份状态。
    try:
        communication_hook.handle_event(
            event, payload, state_root / "coop" / "task_slices.json",
            teams_root=host.parent / "teams",
        )
    except (ValueError, AgentOSError, OSError, KeyError, TypeError) as exc:
        if event == "PreToolUse":
            print(json.dumps(communication_hook.denied(str(exc)), ensure_ascii=False))
            return 0
        raise _Refused(f"task-slice registration failed: {exc}") from exc
    if event != "SessionStart" or binding is None:
        return 0
    _emit_hook(event, binding, _task_context_text(binding, payload, task_request))
    return 0


def _install(rest: list[str], home: Any) -> int:
    """包根推导与校验只在 user_host_install 一处；这里原样透传
    ``--package-root`` / ``--adopt-launcher``，⛔ 不复制第二套推导。"""
    from AgentOS.integrations.claude_code import user_host_install

    return user_host_install.main(["--home", str(home or user_host.DEFAULT_HOME), *rest])


def main(argv: list[str] | None = None, home: Any = None, project: Any = None) -> int:
    """registry 转调入口：``main([action, *rest], home=..., project=...)``。"""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return _err("missing action; expected exec, hook or install")
    action, rest = args[0], args[1:]
    if rest and rest[0] == "--":  # 只去掉 rest 开头的分隔符；下游参数内的 -- 原样保留。
        rest = rest[1:]
    try:
        if action == "exec":
            return _exec(rest, home, project)
        if action == "hook":
            return _hook(rest, home, project)
        if action == "install":
            return _install(rest, home)
        return _err(f"unknown action {action!r}; expected exec, hook or install")
    except _Refused as exc:
        return _err(str(exc))
    except SystemExit as exc:  # 保留被转调 CLI 的参数拒绝语义。
        return exc.code if isinstance(exc.code, int) else 2


if __name__ == "__main__":
    raise SystemExit(main())
