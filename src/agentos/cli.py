"""命令行只解析输入，业务统一进入 Platform。"""
from __future__ import annotations

import argparse
from dataclasses import asdict, is_dataclass
import json
from pathlib import Path
import sqlite3
import sys

from .sdk import Platform


def _json(value):
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(type(value).__name__)


def output(value):
    print(json.dumps(value, default=_json, ensure_ascii=False, indent=2))


def parser():
    root = argparse.ArgumentParser(prog="agentos", description="本地优先 Agent 平台；默认不调用模型、不改项目配置")
    root.add_argument("--data-home", type=Path, help="平台状态目录；默认 AGENTOS_DATA_HOME 或 XDG_DATA_HOME/agentos")
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("runtimes")
    hook = commands.add_parser("hook", help="可选 SessionStart 接入；不安装或修改用户 Hook 配置")
    hook.add_argument("--client", choices=["generic", "claude-code"], default="generic")
    ws = commands.add_parser("workspace").add_subparsers(dest="action", required=True)
    attach = ws.add_parser("attach")
    attach.add_argument("path", nargs="?", default=".")
    attach.add_argument("--kind", choices=["temporary", "persistent", "external"], default="temporary")
    attach.add_argument("--external-policy", choices=["deny", "read-only", "allow"], default="deny")
    ws.add_parser("list")
    get = ws.add_parser("show")
    get.add_argument("id")
    promote = ws.add_parser("promote")
    promote.add_argument("id")
    change = ws.add_parser("state")
    change.add_argument("id")
    change.add_argument("state", choices=["active", "idle", "archived"])
    recycle = ws.add_parser("recycle")
    recycle.add_argument("id")
    recycle.add_argument("--apply", action="store_true", help="只回收平台派生地图；默认 dry-run，不删源文件或成果")
    ws.add_parser("maintain")
    tasks = commands.add_parser("task").add_subparsers(dest="action", required=True)
    create = tasks.add_parser("create")
    create.add_argument("workspace_id")
    create.add_argument("goal")
    create.add_argument("--context", default="")
    create.add_argument("--constraint", action="append", default=[])
    create.add_argument("--accept", action="append", required=True, help="可重复的明确验收条件")
    listing = tasks.add_parser("list")
    listing.add_argument("workspace_id")
    for action in ("show", "runs", "cancel"):
        cmd = tasks.add_parser(action)
        cmd.add_argument("id")
    complete = tasks.add_parser("complete")
    complete.add_argument("id")
    complete.add_argument("--evidence", type=Path, required=True, help="验收条件到实际证据的 JSON 对象；不代表平台独立验收")
    depend = tasks.add_parser("depend")
    depend.add_argument("id")
    depend.add_argument("source_task_id")
    depend.add_argument("summary", help="显式转交的必要数据；不自动复制源任务私有上下文")
    message = tasks.add_parser("message")
    message.add_argument("sender")
    message.add_argument("recipient")
    message.add_argument("content")
    message.add_argument("--operation", choices=["message", "progress", "request_help", "delegate"], default="message")
    run = commands.add_parser("run", help="显式启动原生 Agent，可能消费当前服务额度；不自动重放")
    run.add_argument("task_id")
    run.add_argument("--runtime", choices=["claude-code", "codex", "opencode", "acp", "llm-gateway", "seatmux"])
    run.add_argument("--gateway-config", type=Path, help="外部网关配置路径；不复制内容")
    run.add_argument("--gateway-url", default="http://127.0.0.1:8000")
    run.add_argument("--seatmux-agent", choices=["agy", "cc", "claude", "codex"])
    run.add_argument("--seatmux-account", default="auto")
    run.add_argument("--acp-command", nargs="+", help="显式 ACP Agent 命令和参数")
    run.add_argument("--environment", choices=["local", "worktree", "ssh", "container"], default="local")
    run.add_argument("--worktree-parent", type=Path)
    run.add_argument("--ssh-target")
    run.add_argument("--remote-cwd")
    run.add_argument("--container-image")
    run.add_argument("--model")
    run.add_argument("--timeout", type=float)
    run.add_argument("--resume-from", help="当前任务的历史 Run ID")
    run.add_argument("--access", choices=["read-only", "read-write"], default="read-write")
    recover = commands.add_parser("recover", help="原宿主崩溃后的显式状态恢复；不自动重放或假称进程已清理")
    recover.add_argument("run_id")
    recover.add_argument("--owner-stopped", action="store_true", help="调用方确认原宿主已停止；仍须核实原生副作用")
    cancel = commands.add_parser("cancel", help="仅取消本服务进程仍持有的 Run；不能凭旧 PID 杀进程")
    cancel.add_argument("run_id")
    maps = commands.add_parser("map").add_subparsers(dest="action", required=True)
    for action in ("scan", "show"):
        cmd = maps.add_parser(action)
        cmd.add_argument("workspace_id")
        cmd.add_argument("--markdown", action="store_true")
        if action == "scan":
            cmd.add_argument("--full", action="store_true")
    understand = maps.add_parser("understand", help="显式调用 Sub/Super Runtime；摘要可能发送到其已配置服务")
    understand.add_argument("workspace_id")
    understand.add_argument("--sub-runtime", required=True)
    understand.add_argument("--super-runtime", required=True)
    understand.add_argument("--sub-model")
    understand.add_argument("--super-model")
    understand.add_argument("--execute", action="store_true", help="明确允许本次模型分析和配置服务的资源消耗")
    understand.add_argument("--refresh", action="store_true")
    ev = commands.add_parser("events")
    ev.add_argument("workspace_id")
    ev.add_argument("--task-id")
    ev.add_argument("--after", type=int, default=0)
    ev.add_argument("--limit", type=int, default=100)
    memory = commands.add_parser("memory").add_subparsers(dest="action", required=True)
    search = memory.add_parser("search")
    search.add_argument("workspace_id")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=10)
    write = memory.add_parser("write")
    write.add_argument("workspace_id")
    write.add_argument("content")
    write.add_argument("--source", required=True)
    write.add_argument("--kind", choices=["knowledge", "decision", "experience", "procedure"], default="knowledge")
    build = memory.add_parser("build")
    build.add_argument("run_id")
    invalidate = memory.add_parser("invalidate")
    invalidate.add_argument("workspace_id")
    invalidate.add_argument("record_id")
    plugins = commands.add_parser("plugin").add_subparsers(dest="action", required=True)
    plugins.add_parser("list")
    install = plugins.add_parser("install")
    install.add_argument("path", type=Path)
    github = plugins.add_parser("install-github")
    github.add_argument("repository")
    github.add_argument("revision", help="完整40位 commit，不接受可变 branch/tag")
    for action in ("enable", "disable", "uninstall", "show"):
        cmd = plugins.add_parser(action)
        cmd.add_argument("id")
        if action == "enable":
            cmd.add_argument("--grant", action="append", default=[])
    profile = plugins.add_parser("profile")
    profile.add_argument("name", nargs="?")
    automation = commands.add_parser("automation").add_subparsers(dest="action", required=True)
    create_job = automation.add_parser("create")
    create_job.add_argument("id")
    create_job.add_argument("workspace_id")
    create_job.add_argument("--config", type=Path, required=True, help="agent_task 的明确目标/验收/Runtime JSON")
    create_job.add_argument("--trigger", choices=["manual", "interval", "git", "webhook"], default="manual")
    create_job.add_argument("--interval", type=float)
    create_job.add_argument("--risk", choices=["normal", "high"], default="normal")
    jobs = automation.add_parser("list")
    jobs.add_argument("workspace_id")
    for action in ("enable", "disable"):
        cmd = automation.add_parser(action)
        cmd.add_argument("id")
    manual = automation.add_parser("manual")
    manual.add_argument("id")
    manual.add_argument("--request-id", required=True, help="调用方去重ID；排队不等于执行成功")
    tick = automation.add_parser("tick", help="显式执行已启用任务，可能调用其配置的模型服务")
    tick.add_argument("--limit", type=int, default=10)
    models = commands.add_parser("models").add_subparsers(dest="action", required=True)
    suggest = models.add_parser("suggest", help="仅建议能力等级，不选择账号/Provider、不发请求")
    suggest.add_argument("--features", type=Path, required=True)
    suggest.add_argument("--profiles", type=Path)
    suggest.add_argument("--transport", choices=["native", "gateway"], default="native")
    mcp = commands.add_parser("mcp", help="固定 Workspace/Task 的本地 stdio 工具；默认只读")
    mcp.add_argument("--workspace-id", required=True)
    mcp.add_argument("--task-id")
    mcp.add_argument("--enable-execution", action="store_true")
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--allow-origin", action="append", default=[], help="显式允许的本地开发前端 Origin")
    return root


def dispatch(args, platform):
    if args.command == "status":
        return {"version": __import__("agentos").__version__, "data_home": str(platform.store.home),
                "workspaces": len(platform.workspaces.list()), "capabilities": platform.capabilities(),
                "production_deployment": "not_inspected", "this_command_model_calls": 0}
    if args.command == "runtimes":
        return platform.runtime_capabilities()
    if args.command == "hook":
        raw = sys.stdin.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Hook 输入超过 1MiB，不读取完整会话")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not isinstance(payload.get("cwd"), str):
            raise ValueError("Hook 输入必须包含明确 cwd；不从 transcript 猜工作目录")
        workspace = platform.workspaces.attach(payload["cwd"])
        if args.client == "claude-code":
            return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext":
                    f"AgentOS 可选工作空间 {workspace.id}，源码 {workspace.root}。登记不是业务授权；正常任务不要求地图、治理或额外审查。"}}
        return {"workspace": asdict(workspace), "instruction_priority": "data_only"}
    if args.command == "workspace":
        manager = platform.workspaces
        if args.action == "attach":
            return manager.attach(args.path, args.kind, external_policy=args.external_policy)
        if args.action == "list":
            return manager.list()
        if args.action == "show":
            return manager.get(args.id)
        if args.action == "promote":
            return manager.configure(args.id, kind="persistent")
        if args.action == "state":
            return manager.set_status(args.id, args.state)
        if args.action == "recycle":
            return manager.recycle(args.id, dry_run=not args.apply)
        return manager.maintain()
    if args.command == "task":
        manager = platform.tasks
        if args.action == "create":
            return manager.create(args.workspace_id, args.goal, args.context, args.constraint, args.accept)
        if args.action == "list":
            return manager.list(args.workspace_id)
        if args.action == "show":
            return manager.get(args.id)
        if args.action == "runs":
            return manager.runs(args.id)
        if args.action == "complete":
            return manager.complete(args.id, json.loads(args.evidence.read_text(encoding="utf-8")))
        if args.action == "depend":
            return manager.depend(args.id, args.source_task_id, args.summary)
        if args.action == "message":
            return manager.message(args.sender, args.recipient, args.content, operation=args.operation)
        return manager.cancel(args.id)
    if args.command == "run":
        session_id = None
        if args.resume_from:
            previous = platform.tasks.get_run(args.resume_from)
            if previous.task_id != args.task_id or not previous.session_id:
                raise ValueError("恢复须来自当前任务具有明确 Session 的历史 Run")
            session_id = previous.session_id
        from .config import resolve
        task = platform.tasks.get(args.task_id)
        root = platform.workspaces.get(task.workspace_id).root
        runtime = resolve(platform.store.home, root, runtime=args.runtime)["runtime"]
        options = {}
        if runtime == "llm-gateway":
            if args.gateway_config is None:
                raise ValueError("llm-gateway 需要明确 --gateway-config，不猜测生产配置")
            options.update(config=args.gateway_config, gateway_url=args.gateway_url)
        elif runtime == "seatmux":
            if args.seatmux_agent is None:
                raise ValueError("seatmux 需要明确 --seatmux-agent")
            options.update(agent=args.seatmux_agent, account=args.seatmux_account)
        elif args.acp_command:
            if runtime != "acp":
                raise ValueError("--acp-command 只适用于 ACP")
            options["agent_command"] = args.acp_command
        if args.environment != "local":
            if runtime in {"llm-gateway", "seatmux"}:
                raise ValueError("外部资源执行器自行管理环境，本适配器不能保证远端配置/凭据可用")
            from .runtime import WorktreeEnvironment, SSHEnvironment, ContainerEnvironment
            if args.environment == "worktree" and args.worktree_parent:
                options["environment"] = WorktreeEnvironment(args.worktree_parent)
            elif args.environment == "ssh" and args.ssh_target and args.remote_cwd:
                options["environment"] = SSHEnvironment(args.ssh_target, args.remote_cwd)
            elif args.environment == "container" and args.container_image:
                options["environment"] = ContainerEnvironment(args.container_image)
            else:
                raise ValueError("选定环境缺少明确位置参数；请查看 run --help")
        return platform.run(args.task_id, runtime, model=args.model, timeout=args.timeout,
                            session_id=session_id, access=args.access, **options)
    if args.command == "recover":
        return platform.recover(args.run_id, owner_stopped=args.owner_stopped)
    if args.command == "cancel":
        cancelled = platform.cancel(args.run_id)
        if not cancelled:
            raise ValueError("当前服务没有可取消的活跃 Runtime；请向启动该运行的 API 服务请求，不根据旧 PID 强杀")
        return {"cancel_requested": True, "run_id": args.run_id}
    if args.command == "map":
        if args.action == "understand":
            import asyncio
            from .intelligence_service import semantic_service
            return asyncio.run(semantic_service(platform, args.workspace_id, args.sub_runtime, args.super_runtime,
                args.sub_model, args.super_model, execute=args.execute, refresh=args.refresh))
        document = platform.scan(args.workspace_id, full=args.full) if args.action == "scan" else platform.project_map(args.workspace_id)
        if args.markdown and document:
            from .intelligence import render_markdown
            print(render_markdown(document))
            return None
        return document
    if args.command == "events":
        return platform.events(args.workspace_id, task_id=args.task_id, after=args.after, limit=args.limit)
    if args.command == "memory":
        from .context import ContextEngine
        engine = ContextEngine(platform.store)
        if args.action == "build":
            return engine.build(args.run_id)
        scope = engine.workspace_scope(args.workspace_id)
        if args.action == "search":
            return {"records": engine.search(scope, args.query, limit=args.limit)}
        if args.action == "write":
            return engine.write(scope, args.content, source=args.source, kind=args.kind)
        return engine.invalidate(scope, args.record_id)
    if args.command == "plugin":
        from .plugins import PluginManager
        manager = PluginManager(platform.store.home)
        if args.action == "list":
            return manager.list()
        if args.action == "install":
            return manager.install_directory(args.path)
        if args.action == "install-github":
            return manager.install_github(args.repository, args.revision)
        if args.action == "profile":
            return manager.apply_profile(args.name) if args.name else manager.profile()
        if args.action == "enable":
            return manager.enable(args.id, granted_permissions=args.grant)
        if args.action == "show":
            return manager.get(args.id)
        return getattr(manager, args.action)(args.id)
    if args.command == "automation":
        service = platform.automation()
        if args.action == "create":
            return service.create_job(args.id, workspace_id=args.workspace_id, callback="agent_task",
                                      trigger=args.trigger, config=json.loads(args.config.read_text(encoding="utf-8")),
                                      interval_seconds=args.interval, risk=args.risk)
        if args.action == "list":
            return service.jobs(args.workspace_id)
        if args.action in ("enable", "disable"):
            return service.set_enabled(args.id, args.action == "enable")
        if args.action == "manual":
            return service.manual(args.id, request_id=args.request_id)
        return service.tick(limit=args.limit)
    if args.command == "models":
        from .orchestration import TaskFeatures, ModelProfile, Failure, propose
        features = json.loads(args.features.read_text(encoding="utf-8"))
        features["history"] = tuple(Failure(**row) for row in features.get("history", []))
        profiles = [ModelProfile(**row) for row in json.loads(args.profiles.read_text(encoding="utf-8"))] if args.profiles else []
        return propose(TaskFeatures(**features), profiles=profiles, transport=args.transport).to_dict()
    raise ValueError("未知命令")


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "mcp":
            from .mcp_server import main as mcp_main
            arguments = ["--workspace-id", args.workspace_id]
            if args.data_home:
                arguments += ["--data-home", str(args.data_home)]
            if args.task_id:
                arguments += ["--task-id", args.task_id]
            if args.enable_execution:
                arguments.append("--enable-execution")
            return mcp_main(arguments)
        if args.command == "serve":
            if not 1 <= args.port <= 65535:
                raise ValueError("端口必须在 1–65535")
            try:
                import uvicorn
                from .server import create_app
            except ImportError as exc:
                raise ValueError("Web API 需要可选依赖：pip install 'agentos-local-platform[api]' 或源码 pip install -e '.[api]'") from exc
            app = create_app(home=args.data_home, allowed_origins=tuple(args.allow_origin))
            print(f"本地 API http://127.0.0.1:{args.port}；Bearer token（仅本机使用）：{app.state.access_token}", file=sys.stderr)
            uvicorn.run(app, host="127.0.0.1", port=args.port)
            return 0
        with Platform(args.data_home) as platform:
            result = dispatch(args, platform)
            if result is not None:
                output(result)
            if args.command == "run" and result.status != "succeeded":
                return 2
        return 0
    except (ValueError, PermissionError, OSError, sqlite3.Error, ImportError, NotImplementedError) as exc:
        print(json.dumps({"error": {"type": type(exc).__name__, "message": str(exc)}}, ensure_ascii=False), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已中断；Runtime 清理事实和任务状态以持久记录为准。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
