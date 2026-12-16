"""The CLI parses input only; all business logic goes through Platform."""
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


def _onboarding_options(command):
    command.add_argument("--agent-task", action="store_true", help="Create or reuse one project-specific explanation task without automatically calling a model")
    command.add_argument("--runtime", help="Explicitly run one project explanation task; may use the selected Runtime quota and never retries automatically")
    command.add_argument("--model", help="Model for this explicit project explanation run; does not change routing configuration")
    command.add_argument("--timeout", type=float, default=600, help="Timeout for this explicit run in seconds, default 600")


def parser():
    root = argparse.ArgumentParser(prog="praxismesh", description="PraxisMesh: a human-led, local-first Agent organization framework; no model calls or project configuration changes by default")
    root.add_argument("--data-home", type=Path, help="Platform state directory; defaults to PRAXISMESH_DATA_HOME or XDG_DATA_HOME/praxismesh")
    commands = root.add_subparsers(dest="command", required=True)
    from .organization_cli import configure as configure_organization
    configure_organization(commands)
    commands.add_parser("status")
    commands.add_parser("runtimes")
    from .git_cli import configure as configure_git
    configure_git(commands)
    from .client_install import configure as configure_integration
    configure_integration(commands)
    skills = commands.add_parser("skills", help="Discover local Skills/Hooks read-only, without model calls or installation scripts")
    skills.add_argument("--project", type=Path, help="Also inspect client capabilities in the selected project")
    skills.add_argument("--user-home", type=Path, help="Explicit client user root; defaults to the current user HOME")
    hook = commands.add_parser("hook", help="Optional SessionStart integration; does not install or modify user Hook configuration")
    hook.add_argument("--client", choices=["generic", "claude-code"], default="generic")
    ws = commands.add_parser("workspace").add_subparsers(dest="action", required=True)
    attach = ws.add_parser("attach")
    attach.add_argument("path", nargs="?", default=".")
    attach.add_argument("--kind", choices=["temporary", "persistent", "external"], default="temporary")
    attach.add_argument("--external-policy", choices=["deny", "read-only", "allow"], default="deny")
    attach.add_argument("--onboard", action="store_true", help="Write usage notes and an AGENTS.md reference for a persistent project without overwriting existing documents")
    _onboarding_options(attach)
    onboard = ws.add_parser("onboard", help="Persistent project usage notes; preview by default, write only with --apply, call an Agent once only with --runtime")
    onboard.add_argument("id", help="Registered persistent workspace ID")
    onboard.add_argument("--apply", action="store_true", help="Explicitly write usage notes and entry references into this project")
    _onboarding_options(onboard)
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
    recycle.add_argument("--apply", action="store_true", help="Reclaim only platform-derived maps; dry-run by default, never delete source or deliverables")
    maintain = ws.add_parser("maintain")
    maintain.add_argument("--workspace-id")
    maintain.add_argument("--dry-run", action="store_true")
    cleanup = ws.add_parser("cleanup-schedule", help="Register safe maintenance schedule; disabled and preview-only by default, preserving source and deliverables")
    cleanup.add_argument("id")
    cleanup.add_argument("--interval", type=float, default=86400)
    cleanup.add_argument("--enable", action="store_true")
    cleanup.add_argument("--apply", action="store_true", help="Reclaim derived maps when due; still cannot delete user files or deliverables")
    cleanup.add_argument("--idle-after", type=float, default=86400)
    cleanup.add_argument("--archive-after", type=float, default=604800)
    cleanup.add_argument("--recycle-after", type=float, default=2592000)
    cleanup_status = ws.add_parser("cleanup-status")
    cleanup_status.add_argument("id")
    tasks = commands.add_parser("task").add_subparsers(dest="action", required=True)
    create = tasks.add_parser("create")
    create.add_argument("workspace_id")
    create.add_argument("goal")
    create.add_argument("--role-id", help="Explicit ongoing responsibility; defaults to responsibilities identified by the platform")
    create.add_argument("--slice-id", help="Explicit host-selected temporary collaboration slice; an isolated new task slice by default")
    create.add_argument("--context", default="")
    create.add_argument("--constraint", action="append", default=[])
    create.add_argument("--accept", action="append", required=True, help="Repeatable explicit acceptance criterion")
    listing = tasks.add_parser("list")
    listing.add_argument("workspace_id")
    for action in ("show", "runs", "cancel"):
        cmd = tasks.add_parser(action)
        cmd.add_argument("id")
    complete = tasks.add_parser("complete")
    complete.add_argument("id")
    complete.add_argument("--evidence", type=Path, required=True, help="JSON object mapping criteria to actual evidence; not independent platform acceptance")
    complete.add_argument("--git-path", action="append", help="Explicit Auto Git for this run: isolated snapshots of these relative files after acceptance, without moving branches")
    depend = tasks.add_parser("depend")
    depend.add_argument("id")
    depend.add_argument("source_task_id")
    depend.add_argument("summary", help="Necessary data explicitly handed over; never copy private source-task context automatically")
    message = tasks.add_parser("message")
    message.add_argument("sender")
    message.add_argument("recipient")
    message.add_argument("content")
    message.add_argument("--operation", choices=["message", "progress", "request_help", "delegate"], default="message")
    run = commands.add_parser("run", help="Explicitly start a native Agent; may use service quota and never replays automatically")
    run.add_argument("task_id")
    run.add_argument("--execution-id", help="Role tasks must bind a claimed organization Execution")
    run.add_argument("--token", type=int, help="Valid assignment generation for the corresponding Execution")
    from .runtime.api import runtime_name
    run.add_argument("--runtime", type=runtime_name, help="Builtin, trusted host-registered or explicitly deployed and enabled Runtime; no code imported from project configuration")
    run.add_argument("--terminal", action="store_true", help="Explicit native PTY interaction; retains native approvals and never starts an arbitrary Shell")
    run.add_argument("--execution-mode", choices=["managed", "native"], help="Per-run execution mode for a deployed plugin; does not change default configuration")
    run.add_argument("--channel", help="Explicit native channel for native mode, not a managed target ID")
    run.add_argument("--gateway-config", type=Path, help="External gateway configuration path; contents are not copied")
    run.add_argument("--gateway-url", help="Explicit external local endpoint; defaults to the deployed plugin address")
    from .integrations import SEATMUX_AGENTS
    run.add_argument("--seatmux-agent", choices=SEATMUX_AGENTS)
    run.add_argument("--seatmux-account", default="auto")
    run.add_argument("--acp-command", nargs="+", help="Explicit ACP Agent command and arguments")
    run.add_argument("--environment", choices=["local", "worktree", "ssh", "container"], default="local")
    run.add_argument("--worktree-parent", type=Path)
    run.add_argument("--ssh-target")
    run.add_argument("--ssh-config", type=Path, help="Trusted host OpenSSH configuration; no global changes or weakened host verification")
    run.add_argument("--remote-cwd")
    run.add_argument("--container-image")
    run.add_argument("--model")
    run.add_argument("--timeout", type=float)
    run.add_argument("--resume-from", help="Historical Run ID for the current task")
    run.add_argument("--access", choices=["read-only", "read-write"], default="read-write")
    adaptive = commands.add_parser("run-adaptive", help="Select explicitly bound Sub/Super by task requirements, execute once without automatic upgrade or replay")
    adaptive.add_argument("task_id")
    adaptive.add_argument("--features", type=Path, required=True, help="TaskFeatures JSON; model names do not establish capabilities")
    adaptive.add_argument("--bindings", type=Path, required=True, help="Explicit JSON bindings from sub/super to runtime/model")
    adaptive.add_argument("--profiles", type=Path, help="Optional public model capability and pricing metadata JSON")
    adaptive.add_argument("--transport", choices=["native", "gateway"], default="native")
    recover = commands.add_parser("recover", help="Explicit state recovery after original host crash; no automatic replay or claims of process cleanup")
    recover.add_argument("run_id")
    recover.add_argument("--owner-stopped", action="store_true", help="Caller confirms the original host stopped; native side effects still require verification")
    cancel = commands.add_parser("cancel", help="Cancel only a Run still owned by this service process; old PIDs do not authorize killing processes")
    cancel.add_argument("run_id")
    maps = commands.add_parser("map").add_subparsers(dest="action", required=True)
    for action in ("scan", "show"):
        cmd = maps.add_parser(action)
        cmd.add_argument("workspace_id")
        cmd.add_argument("--markdown", action="store_true")
        if action == "scan":
            cmd.add_argument("--full", action="store_true")
    schedule = maps.add_parser("schedule", help="Register scheduled incremental map task; disabled by default, without installing a background service")
    schedule.add_argument("workspace_id")
    schedule.add_argument("--interval", type=float, default=3600)
    schedule.add_argument("--enable", action="store_true")
    maintenance = maps.add_parser("maintenance-status", help="Show map and scheduled maintenance status without creating execution gates")
    maintenance.add_argument("workspace_id")
    understand = maps.add_parser("understand", help="Explicitly call Sub/Super Runtime; summaries may be sent to its configured service")
    understand.add_argument("workspace_id")
    understand.add_argument("--sub-runtime", required=True)
    understand.add_argument("--super-runtime", required=True)
    understand.add_argument("--sub-model")
    understand.add_argument("--super-model")
    understand.add_argument("--execute", action="store_true", help="Explicitly allow resource consumption by this model analysis and configured service")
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
    plugin = commands.add_parser("plugin")
    plugin.add_argument("--process-sandbox", action="store_true", help="Trusted host explicitly enables Linux Bubblewrap/seccomp; not enabled by Manifest or network requests")
    plugins = plugin.add_subparsers(dest="action", required=True)
    plugins.add_parser("list")
    orchestra = commands.add_parser("orchestra", help="Control the deployed Orchestra plugin resident service independently of source directories")
    orchestra.add_argument("action", choices=["on", "off", "status"])
    registry = plugins.add_parser("registry", help="Read an explicit local index only; an index establishes neither trust nor permission")
    registry.add_argument("--index", type=Path, required=True)
    indexed = plugins.add_parser("install-index", help="Select pinned GitHub version from an explicit index; installation stays disabled by default")
    indexed.add_argument("id")
    indexed.add_argument("--index", type=Path, required=True)
    deploy = plugins.add_parser("deploy-index", help="Explicitly authorize isolated marketplace-plugin Python environment and Runtime integration without taking over production services")
    deploy.add_argument("id")
    deploy.add_argument("--index", type=Path, required=True)
    deploy.add_argument("--grant", action="append", default=[])
    deploy.add_argument("--no-service", action="store_true", help="Install executor only without starting the plugin-owned resident service")
    upgrade = plugins.add_parser("upgrade-index", help="Install pinned marketplace upgrade before switching owned service; restore old version on failure and retain configuration and data")
    upgrade.add_argument("id")
    upgrade.add_argument("--index", type=Path, required=True)
    upgrade.add_argument("--version", required=True, help="Explicitly confirmed target marketplace version")
    upgrade.add_argument("--revision", required=True, help="Explicitly confirmed full source commit")
    upgrade.add_argument("--grant", action="append", default=[])
    activate = plugins.add_parser("activate-version", help="Switch deployed versions, retaining plugin configuration without migrating the old ledger")
    activate.add_argument("id")
    activate.add_argument("version")
    activate.add_argument("--grant", action="append", default=[])
    invoke = plugins.add_parser("invoke", help="Invoke enabled extensions; declarative by default, with processes requiring an explicit host sandbox")
    invoke.add_argument("id")
    invoke.add_argument("extension_id")
    invoke.add_argument("--arguments", type=Path, required=True, help="Explicit JSON data, not a Shell string")
    invoke.add_argument("--platform-context", action="store_true", help="Explicit platform read-only capabilities bound to a Workspace or actual Run; no execution permission granted")
    invoke_scope = invoke.add_mutually_exclusive_group()
    invoke_scope.add_argument("--workspace-id", help="Sandbox mounts by default; with --platform-context, bind public context only")
    invoke_scope.add_argument("--run-id", help="Available only with --platform-context; derive Task/slice/Session from an actual Run, without parameter overrides")
    invoke.add_argument("--access", choices=["read-only", "read-write"], default="read-only", help="Control existing process sandbox mounts only, without widening platform read-only capabilities")
    install = plugins.add_parser("install")
    install.add_argument("path", type=Path)
    github = plugins.add_parser("install-github")
    github.add_argument("repository")
    github.add_argument("revision", help="Full 40-character commit; mutable branches/tags are not accepted")
    github.add_argument("--subdirectory", help="Explicit plugin directory within repository; safe relative path only, default repository root")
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
    create_job.add_argument("--config", type=Path, required=True, help="Explicit agent_task goal/acceptance/Runtime JSON")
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
    manual.add_argument("--request-id", required=True, help="Caller deduplication ID; queuing does not prove execution success")
    tick = automation.add_parser("tick", help="Explicitly execute enabled tasks; may call their configured model service")
    tick.add_argument("--limit", type=int, default=10)
    worker = automation.add_parser("worker", help="Continuously invoke the same tick in foreground; execute enabled jobs only, potentially using their model quota")
    worker.add_argument("--limit", type=int, default=10)
    worker.add_argument("--poll-interval", type=float, default=5)
    worker.add_argument("--max-ticks", type=int, help="Optional finite count; continuous by default, stop with Ctrl-C")
    models = commands.add_parser("models").add_subparsers(dest="action", required=True)
    suggest = models.add_parser("suggest", help="Suggest capability tier only; no account/Provider selection or requests")
    suggest.add_argument("--features", type=Path, required=True)
    suggest.add_argument("--profiles", type=Path)
    suggest.add_argument("--transport", choices=["native", "gateway"], default="native")
    mcp = commands.add_parser("mcp", help="Local stdio tools bound to Workspace/Task; read-only by default")
    mcp.add_argument("--workspace-id", required=True)
    mcp.add_argument("--task-id")
    mcp.add_argument("--enable-execution", action="store_true")
    mcp.add_argument("--routing-bindings", type=Path, help="Host-configured sub/super Runtime binding JSON; does not automatically enable execution")
    mcp.add_argument("--routing-profiles", type=Path, help="Host-provided public model capability/budget metadata JSON")
    mcp.add_argument("--context-model", type=Path, help="Trusted local BGE-M3 ONNX directory; no download, requires --context-index")
    mcp.add_argument("--context-index", type=Path, help="Existing local Qdrant index directory; memory is not indexed automatically")
    workbench = commands.add_parser("open", help="Open an authenticated workbench using private local credentials without manually entering a Bearer token")
    workbench.add_argument("--url", help="Current local service URL; defaults to connection file in the same data-home")
    workbench.add_argument("--token-file", type=Path, help="Existing private Bearer file, read only by the local launcher and never passed to the page")
    workbench.add_argument("--print-url", action="store_true", help="Print a single-use 60-second login URL and SSH tunnel command without opening a browser")
    workbench.add_argument("--local-port", type=int, help="Local browser port for the SSH tunnel; defaults to the service port")
    doctor = commands.add_parser("doctor", help="Check versions, listener, manager and health; exit 2 on error")
    doctor.add_argument("--offline", action="store_true", help="Skip the authenticated local HTTP health check")
    service = commands.add_parser("service", help="Manage only marked systemd --user units")
    service.add_argument("action", choices=["install", "status", "logs", "uninstall"])
    service.add_argument("--unit", help="Unit name, default praxismesh.service. Use distinct names per instance")
    service.add_argument("--port", type=int, default=8766, help="Listen on 127.0.0.1 only")
    service.add_argument("--gateway-url", help="Same as serve --gateway-url")
    service.add_argument("--token-file", type=Path, help="Same as serve --token-file")
    service.add_argument("--adopt", action="store_true", help="Back up and adopt an existing non-owned unit")
    service.add_argument("--enable-linger", action="store_true", help="Explicitly use loginctl enable-linger to run after logout")
    service.add_argument("--lines", type=int, default=200, help="Number of log lines")
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8766)
    serve.add_argument("--token-file", type=Path, help="Read or create the current user 0600 Bearer file without logging its token")
    serve.add_argument("--open-browser", action="store_true", help="Open an authenticated browser when ready, without long-lived Bearer tokens in page or URL")
    serve.add_argument("--allow-origin", action="append", default=[], help="Explicitly allowed local development frontend Origin")
    serve.add_argument("--gateway-url", help="Optional local Orchestra root URL for read-only workbench access; disconnected by default, with no configuration or credential reads")
    serve.add_argument("--context-model", type=Path, help="Trusted local BGE-M3 ONNX directory; no download, requires --context-index")
    serve.add_argument("--context-index", type=Path, help="Local Qdrant index directory; only explicitly selected memory is indexed")
    return root


def dispatch(args, platform):
    if args.command == "orchestra":
        from .plugins import PluginManager
        from .plugins.deployment import control_service
        return control_service(PluginManager(platform.store.home), "orchestra", args.action)
    if args.command in {"organization", "org"}:
        from .organization_cli import dispatch as dispatch_organization
        return dispatch_organization(args, platform)
    if args.command == "status":
        return {"version": __import__("praxismesh").__version__, "data_home": str(platform.store.home),
                "workspaces": len(platform.workspaces.list()), "capabilities": platform.capabilities(),
                "production_deployment": "not_inspected", "this_command_model_calls": 0}
    if args.command == "runtimes":
        return platform.runtime_capabilities()
    if args.command == "git":
        from .git_cli import dispatch as dispatch_git
        return dispatch_git(args, platform)
    if args.command == "hook":
        raw = sys.stdin.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Hook input exceeds 1MiB; full transcripts are not read")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or not isinstance(payload.get("cwd"), str):
            raise ValueError("Hook input must contain an explicit cwd; working directory is never guessed from transcripts")
        from .workspaces import WorkspaceBoundaryError
        try:
            workspace = platform.workspaces.attach(payload["cwd"])
        except WorkspaceBoundaryError as exc:
            if args.client == "claude-code":
                return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext":
                        f"PraxisMesh skipped automatic registration of the current directory:{exc}. The session can continue normally; start from the project directory when a project workspace is needed."}}
            return {"workspace": None, "skipped": True, "reason": str(exc), "instruction_priority": "data_only"}
        if args.client == "claude-code":
            return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext":
                    f"Optional PraxisMesh workspace {workspace.id}, source {workspace.root}. Registration is not business authorization; ordinary tasks need no map, governance or extra review."}}
        return {"workspace": asdict(workspace), "instruction_priority": "data_only"}
    if args.command == "workspace":
        manager = platform.workspaces
        if args.action == "attach":
            if args.onboard and args.kind != "persistent":
                raise ValueError("--onboard applies only to --kind persistent; ordinary attachment never writes project documents")
            if not args.onboard and (args.agent_task or args.runtime or args.model or args.timeout != 600):
                raise ValueError("Project explanation parameters require explicit --onboard; ordinary registration never calls an Agent")
            workspace = manager.attach(args.path, args.kind, external_policy=args.external_policy)
            if args.onboard:
                return platform.onboard_workspace(workspace.id, apply=True, agent_task=args.agent_task,
                    runtime=args.runtime, model=args.model, timeout=args.timeout)
            return workspace
        if args.action == "onboard":
            return platform.onboard_workspace(args.id, apply=args.apply, agent_task=args.agent_task,
                runtime=args.runtime, model=args.model, timeout=args.timeout)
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
        if args.action == "cleanup-schedule":
            return platform.schedule_cleanup(args.id, interval_seconds=args.interval, enabled=args.enable,
                dry_run=not args.apply, idle_after=args.idle_after, archive_after=args.archive_after,
                recycle_after=args.recycle_after)
        if args.action == "cleanup-status":
            return platform.cleanup_status(args.id)
        return manager.maintain(workspace_id=args.workspace_id, dry_run=args.dry_run)
    if args.command == "task":
        manager = platform.tasks
        if args.action == "create":
            return platform.create_task(args.workspace_id, args.goal, context=args.context,
                                        constraints=args.constraint, acceptance=args.accept,
                                        role_id=args.role_id, slice_id=args.slice_id)
        if args.action == "list":
            return manager.list(args.workspace_id)
        if args.action == "show":
            return manager.get(args.id)
        if args.action == "runs":
            return manager.runs(args.id)
        if args.action == "complete":
            evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
            if args.git_path:
                return platform.complete_with_git(args.id, evidence, paths=args.git_path)
            return platform.complete_task(args.id, evidence)
        if args.action == "depend":
            return manager.depend(args.id, args.source_task_id, args.summary)
        if args.action == "message":
            return manager.message(args.sender, args.recipient, args.content, operation=args.operation)
        if manager.get(args.id).owner_role_id is not None:
            return platform.organization.cancel_task(args.id, reason="Explicit human CLI cancellation")
        return manager.cancel(args.id)
    if args.command == "run":
        session_id = None
        if args.resume_from:
            previous = platform.tasks.get_run(args.resume_from)
            if previous.task_id != args.task_id or not previous.session_id:
                raise ValueError("Resume requires a historical Run for the current task with an explicit Session")
            session_id = previous.session_id
        from .config import resolve
        task = platform.tasks.get(args.task_id)
        root = platform.workspaces.get(task.workspace_id).root
        runtime = resolve(platform.store.home, root, runtime=args.runtime)["runtime"]
        options = {}
        if args.execution_mode is not None:
            options["execution_mode"] = args.execution_mode
        if args.channel is not None:
            options["channel"] = args.channel
        if args.execution_mode == "native" and (args.gateway_config is not None or args.gateway_url is not None):
            raise ValueError("Native mode rejects --gateway-config/--gateway-url instead of ignoring explicit connection parameters")
        if args.execution_id is not None or args.token is not None:
            if args.execution_id is None or args.token is None:
                raise ValueError("Organization execution requires both --execution-id and --token")
            options.update(execution_id=args.execution_id, token=args.token)
        if runtime == "orchestra":
            if args.gateway_config is not None:
                options["config"] = args.gateway_config
            if args.gateway_url is not None:
                options["gateway_url"] = args.gateway_url
        elif runtime == "seatmux":
            if args.seatmux_agent is None:
                raise ValueError("seatmux requires explicit --seatmux-agent")
            options.update(agent=args.seatmux_agent, account=args.seatmux_account)
        elif args.acp_command:
            if runtime != "acp":
                raise ValueError("--acp-command applies only to ACP")
            options["agent_command"] = args.acp_command
        if args.ssh_config is not None and args.environment != "ssh":
            raise ValueError("--ssh-config applies only to --environment ssh")
        if args.environment != "local":
            if runtime in {"orchestra", "seatmux"}:
                raise ValueError("External executors manage their own environments; this adapter cannot guarantee remote configuration or credentials")
            from .runtime import WorktreeEnvironment, SSHEnvironment, ContainerEnvironment
            if args.environment == "worktree" and args.worktree_parent:
                options["environment"] = WorktreeEnvironment(args.worktree_parent)
            elif args.environment == "ssh" and args.ssh_target and args.remote_cwd:
                options["environment"] = SSHEnvironment(args.ssh_target, args.remote_cwd, config_file=args.ssh_config)
            elif args.environment == "container" and args.container_image:
                options["environment"] = ContainerEnvironment(args.container_image)
            else:
                raise ValueError("Selected environment lacks an explicit location parameter; see run --help")
        if args.terminal:
            from .cli_terminal import run_terminal
            return run_terminal(platform, args.task_id, runtime, model=args.model, timeout=args.timeout,
                                session_id=session_id, access=args.access, **options)
        return platform.run(args.task_id, runtime, model=args.model, timeout=args.timeout,
                            session_id=session_id, access=args.access, **options)
    if args.command == "run-adaptive":
        from .orchestration import TaskFeatures, Failure, ModelProfile, RuntimeBinding

        def load(path):
            with path.open(encoding="utf-8") as stream:
                data = stream.read(1024 * 1024 + 1)
            if len(data) > 1024 * 1024:
                raise ValueError("Routing configuration exceeds 1MiB")
            return json.loads(data)

        raw_features, raw_bindings = load(args.features), load(args.bindings)
        raw_profiles = load(args.profiles) if args.profiles else []
        if not isinstance(raw_features, dict) or not isinstance(raw_bindings, dict) or not isinstance(raw_profiles, list):
            raise ValueError("features/bindings must be objects and profiles must be an array")
        bindings = {}
        allowed_options = {"timeout", "access", "config", "gateway_url", "agent", "account", "agent_command"}
        try:
            raw_features["history"] = tuple(Failure(**item) for item in raw_features.get("history", []))
            features = TaskFeatures(**raw_features)
            profiles = [ModelProfile(**item) for item in raw_profiles]
            for tier, item in raw_bindings.items():
                if tier not in {"sub", "super"} or not isinstance(item, dict):
                    raise ValueError("CLI accepts Sub/Super Runtime bindings only; use SDK ProgramBinding for deterministic callables")
                if set(item) - {"runtime", "model", "profile_id", "options"}:
                    raise ValueError("Bindings accept only runtime/model/profile_id/options")
                options = item.get("options", {})
                if not isinstance(options, dict) or set(options) - allowed_options:
                    raise ValueError("CLI bindings reject arbitrary executables, permission overrides, interactive terminals and imported callables")
                bindings[tier] = RuntimeBinding(**item)
        except (TypeError, KeyError) as exc:
            raise ValueError("Routing JSON violates TaskFeatures/ModelProfile/RuntimeBinding contracts") from exc
        return platform.run_adaptive(args.task_id, features, bindings=bindings, profiles=profiles,
                                     transport=args.transport)
    if args.command == "recover":
        return platform.recover(args.run_id, owner_stopped=args.owner_stopped)
    if args.command == "cancel":
        cancelled = platform.cancel(args.run_id)
        if not cancelled:
            raise ValueError("This service has no cancellable active Runtime; contact the API service that started the run instead of killing historical PIDs")
        return {"cancel_requested": True, "run_id": args.run_id}
    if args.command == "map":
        if args.action == "schedule":
            return platform.schedule_map(args.workspace_id, interval_seconds=args.interval, enabled=args.enable)
        if args.action == "maintenance-status":
            return platform.map_maintenance_status(args.workspace_id)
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
        from .plugins import PluginManager, Registry
        sandbox = None
        if args.process_sandbox:
            from .plugins.sandbox import BubblewrapSandbox
            sandbox = BubblewrapSandbox()
        manager = PluginManager(platform.store.home, sandbox=sandbox)
        if args.action == "registry":
            return {"schema": "agentos.plugin-index/1", "plugins": Registry.read(args.index).entries()}
        if args.action == "install-index":
            return manager.install_from_registry(Registry.read(args.index), args.id)
        if args.action == "deploy-index":
            from .plugins.deployment import deploy
            return deploy(manager, Registry.read(args.index), args.id, granted_permissions=args.grant,
                          start_service=not args.no_service)
        if args.action == "upgrade-index":
            from .plugins.deployment import upgrade
            return upgrade(manager, Registry.read(args.index), args.id, granted_permissions=args.grant,
                           version=args.version, revision=args.revision)
        if args.action == "activate-version":
            from .plugins.deployment import activate
            return activate(manager, args.id, args.version, granted_permissions=args.grant)
        if args.action == "invoke":
            import asyncio
            host = None
            workspace = None
            if args.platform_context:
                if not (args.workspace_id or args.run_id):
                    raise ValueError("--platform-context requires --workspace-id or --run-id")
                if args.process_sandbox:
                    raise ValueError("Platform read-only capabilities apply only to declarative plugins; process sandboxes do not support HostServices RPC")
                from .plugins.platform_host import platform_host
                host = platform_host(platform, workspace_id=args.workspace_id, run_id=args.run_id)
            else:
                if args.run_id:
                    raise ValueError("--run-id requires explicit --platform-context and never opens platform capabilities automatically")
                workspace = platform.workspaces.get(args.workspace_id).root if args.workspace_id else None
            with args.arguments.open(encoding="utf-8") as stream:
                raw = stream.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                raise ValueError("Plugin arguments exceed 1MiB")
            return asyncio.run(manager.invoke(args.id, args.extension_id, json.loads(raw), host=host,
                                               workspace=workspace, workspace_access=args.access))
        if args.action == "list":
            return manager.list()
        if args.action == "install":
            return manager.install_directory(args.path)
        if args.action == "install-github":
            return manager.install_github(args.repository, args.revision, subdirectory=args.subdirectory)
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
        if args.action == "worker":
            import math
            import time
            if not math.isfinite(args.poll_interval) or args.poll_interval <= 0:
                raise ValueError("poll-interval must be finite and positive")
            if args.max_ticks is not None and args.max_ticks <= 0:
                raise ValueError("max-ticks must be a positive integer")
            count = 0
            while args.max_ticks is None or count < args.max_ticks:
                dispatched = service.tick(limit=args.limit)
                count += 1
                print(json.dumps({"tick": count, "dispatched": dispatched}, default=_json, ensure_ascii=False), flush=True)
                if args.max_ticks is None or count < args.max_ticks:
                    time.sleep(args.poll_interval)
            return None
        return service.tick(limit=args.limit)
    if args.command == "models":
        from .orchestration import TaskFeatures, ModelProfile, Failure, propose
        features = json.loads(args.features.read_text(encoding="utf-8"))
        features["history"] = tuple(Failure(**row) for row in features.get("history", []))
        profiles = [ModelProfile(**row) for row in json.loads(args.profiles.read_text(encoding="utf-8"))] if args.profiles else []
        return propose(TaskFeatures(**features), profiles=profiles, transport=args.transport).to_dict()
    raise ValueError("Unknown command")


_WORDMARK = r"""  ◇───◇───◇    PraxisMesh
  │ ╲ │ ╱ │    ──────────
  ◇───◇───◇    agent workbench"""


def _show_wordmark():
    """Decorate interactive help only. Pipes and narrow terminals keep plain help."""
    import os
    import shutil

    if not sys.stdout.isatty() or shutil.get_terminal_size().columns < 40:
        return
    try:
        _WORDMARK.encode(sys.stdout.encoding or "ascii")
    except UnicodeEncodeError:
        return
    term = os.environ.get("TERM", "")
    if "NO_COLOR" not in os.environ and "256color" in term:
        print("\033[38;5;108m" + _WORDMARK + "\033[0m\n")
    else:
        print(_WORDMARK + "\n")


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments in (["--help"], ["-h"]):
        _show_wordmark()
    args = parser().parse_args(arguments)
    try:
        if args.command == "open":
            from .core.store import data_home
            from .workbench_open import open_workbench
            output(open_workbench(data_home(args.data_home), url=args.url, token_file=args.token_file,
                                  print_url=args.print_url, local_port=args.local_port))
            return 0
        if args.command == "doctor":
            from .core.store import data_home
            from .deployment import report
            result = report(data_home(args.data_home), probe=not args.offline)
            output(result)
            return 0 if result["ok"] else 2
        if args.command == "service":
            from .core.store import data_home
            from . import deployment
            home = data_home(args.data_home)
            if args.action == "install":
                result = deployment.install(home, port=args.port, unit=args.unit or deployment.DEFAULT_UNIT,
                                            adopt=args.adopt, enable_linger=args.enable_linger,
                                            gateway_url=args.gateway_url,
                                            token_file=args.token_file.expanduser().absolute() if args.token_file else None)
            elif args.action == "uninstall":
                result = deployment.uninstall(home, unit=args.unit)
            elif args.action == "logs":
                return deployment.logs(home, unit=args.unit, lines=args.lines)
            else:
                result = deployment.report(home, probe=False)["service"]
            output(result)
            return 0 if result.get("status") != "error" else 2
        if args.command == "skills":
            from .client_capabilities import discover
            from .client_catalog import recommendations
            output({**discover(user_home=args.user_home, project_root=args.project), "recommendations": recommendations()})
            return 0
        if args.command == "integration":
            from .client_install import manage
            from .core.store import data_home
            result = manage(args.action, client=args.client, client_home=args.client_home,
                            scope=args.scope, data_home=data_home(args.data_home), apply=args.apply, bundle=args.bundle)
            output(result)
            return 2 if result["status"] == "conflict" else 0
        if args.command == "mcp":
            from .mcp_server import main as mcp_main
            arguments = ["--workspace-id", args.workspace_id]
            if args.data_home:
                arguments += ["--data-home", str(args.data_home)]
            if args.task_id:
                arguments += ["--task-id", args.task_id]
            if args.enable_execution:
                arguments.append("--enable-execution")
            if args.routing_bindings:
                arguments += ["--routing-bindings", str(args.routing_bindings)]
            if args.routing_profiles:
                arguments += ["--routing-profiles", str(args.routing_profiles)]
            if args.context_model is not None:
                arguments += ["--context-model", str(args.context_model)]
            if args.context_index is not None:
                arguments += ["--context-index", str(args.context_index)]
            return mcp_main(arguments)
        if args.command == "serve":
            if not 1 <= args.port <= 65535:
                raise ValueError("Port must be 1–65535")
            try:
                import uvicorn
                from .server import create_app
            except ImportError as exc:
                raise ValueError("Web API requires optional dependencies: pip install 'praxismesh[api]' or from source: pip install -e '.[api]'") from exc
            from .context_host import open_context_index
            with open_context_index(model_path=args.context_model, index_path=args.context_index) as index:
                from .core.store import data_home
                from .serve_credentials import load_or_create_token
                home = data_home(args.data_home)
                home.mkdir(parents=True, exist_ok=True, mode=0o700)
                token_file = args.token_file
                if token_file is None:
                    token_file = home / "api-token"
                app = create_app(home=args.data_home, allowed_origins=tuple(args.allow_origin), context_index=index,
                                 token=load_or_create_token(token_file), gateway_url=args.gateway_url)
                from .workbench_open import open_after_start, record_workbench
                url = f"http://127.0.0.1:{args.port}"
                record_workbench(home, url, token_file)
                if args.open_browser:
                    open_after_start(home, url=url, token_file=token_file)
                import shlex
                opener = shlex.join(["praxismesh", "--data-home", str(home), "open"])
                print(f"Local API {url}; run {opener} to sign in automatically without copying a Bearer token.", file=sys.stderr)
                uvicorn.run(app, host="127.0.0.1", port=args.port, ws_max_size=65536)
            return 0
        with Platform(args.data_home) as platform:
            result = dispatch(args, platform)
            if result is not None:
                output(result)
            organization_run = (args.command in {"organization", "org"}
                                and args.org_action == "execution" and args.org_operation == "run")
            if (args.command in {"run", "run-adaptive"} or organization_run) and result.status != "succeeded":
                return 2
            onboarding = (args.command == "workspace" and
                          (args.action == "onboard" or (args.action == "attach" and args.onboard)))
            if onboarding and args.runtime:
                if result["run"] is not None and result["run"].status != "succeeded":
                    return 2
                if not result.get("agent_document_nonempty", False):
                    return 2
            organization_work = (args.command in {"organization", "org"}
                                 and args.org_action == "lifecycle" and args.org_operation == "work")
            if organization_work and result["run"] is not None and result["run"].status != "succeeded":
                return 2
        return 0
    except (ValueError, PermissionError, OSError, sqlite3.Error, ImportError, NotImplementedError) as exc:
        print(json.dumps({"error": {"type": type(exc).__name__, "message": str(exc)}}, ensure_ascii=False), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted; persisted records determine Runtime cleanup facts and task state.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
