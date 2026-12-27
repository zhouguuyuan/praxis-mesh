"""Thin organization CLI over shared Core state, without separate organization/task/appointment storage."""
from __future__ import annotations

import json
import math
from pathlib import Path


_JSON_LIMIT = 256 * 1024


def _json_value(path: Path):
    with path.open("rb") as stream:
        data = stream.read(_JSON_LIMIT + 1)
    if len(data) > _JSON_LIMIT:
        raise ValueError("Organization JSON exceeds 256 KiB; provide necessary state, not complete sessions")
    return json.loads(data.decode("utf-8"))


def _object(path: Path) -> dict:
    value = _json_value(path)
    if not isinstance(value, dict):
        raise ValueError("Organization state and acceptance evidence must be JSON objects")
    return value


def _targets(path: Path) -> list:
    value = _json_value(path)
    if not isinstance(value, list):
        raise ValueError("Multi-Role directive targets must be a JSON array, never implicitly global instructions")
    return value  # Shared Router/Core validates each Role/Task/clause’s semantics.


def _lease(parser):
    parser.add_argument("appointment_id")
    parser.add_argument("token", type=int, help="Appointment generation returned by the current Appointment")


def _execution(parser):
    parser.add_argument("execution_id")
    parser.add_argument("token", type=int, help="Appointment generation of the current Execution")


def configure(commands):
    root = commands.add_parser("organization", aliases=["org"], help="Persistent organizations, Roles and dynamic appointments without automatic model calls")
    actions = root.add_subparsers(dest="org_action", required=True)
    create = actions.add_parser("create")
    create.add_argument("name")
    create.add_argument("--kind", choices=["temporary", "persistent"], default="persistent")
    create.add_argument("--workspace-id")
    listing = actions.add_parser("list")
    listing.add_argument("--workspace-id")
    show = actions.add_parser("show")
    show.add_argument("id")
    link = actions.add_parser("link", help="Link an organization work environment without copying source")
    link.add_argument("organization_id")
    link.add_argument("workspace_id")
    definition = actions.add_parser("definition", help="Explicitly import organization declarations without automatic execution or native permission changes").add_subparsers(dest="org_operation", required=True)
    template = definition.add_parser("template")
    template.add_argument("directory", type=Path)
    template.add_argument("--name", default="Organization")
    template.add_argument("--kind", choices=["temporary", "persistent"], default="persistent")
    importing = definition.add_parser("import")
    importing.add_argument("directory", type=Path)
    importing.add_argument("--organization-id", help="Explicitly update an organization; omission uses the directory’s sole recorded organization")
    importing.add_argument("--workspace-id", help="Explicitly link an existing Workspace without importing project paths from files")
    role = actions.add_parser("role").add_subparsers(dest="org_operation", required=True)
    role_list = role.add_parser("list")
    role_list.add_argument("organization_id")
    role_show = role.add_parser("show")
    role_show.add_argument("id")
    archive = role.add_parser("archive", help="Resolve unfinished tasks, effective directives and knowledge before archiving a Role")
    archive.add_argument("role_id")
    configure_role = role.add_parser("configure", help="Update complete responsibilities/authority/scope/interfaces rather than reducing a Role to a Prompt")
    configure_role.add_argument("role_id")
    configure_role.add_argument("--definition", type=Path, required=True)
    create_role = role.add_parser("create")
    create_role.add_argument("organization_id")
    create_role.add_argument("name")
    create_role.add_argument("--purpose", default="")
    create_role.add_argument("--requirement", action="append", default=[])
    create_role.add_argument("--capacity", type=int, default=1)
    role_template = role.add_parser("template", help="Generate editable Role files in a new directory without registration or execution")
    role_template.add_argument("directory", type=Path)
    role_template.add_argument("--name", default="Generalist")
    role_import = role.add_parser("import", help="Atomically import Role definitions/instructions/knowledge without native permission changes")
    role_import.add_argument("organization_id")
    role_import.add_argument("directory", type=Path)
    role_import.add_argument("--role-id", help="Updating an existing Role requires explicit selection; matching names never authorize overwrite")
    agent = actions.add_parser("agent").add_subparsers(dest="org_operation", required=True)
    agent_list = agent.add_parser("list")
    agent_list.add_argument("organization_id")
    agent_show = agent.add_parser("show")
    agent_show.add_argument("id")
    register = agent.add_parser("register", help="Explicitly register a top-level Agent; Subagents are not automatically members")
    register.add_argument("organization_id")
    register.add_argument("workspace_id")
    register.add_argument("runtime")
    register.add_argument("--model")
    register.add_argument("--capability", action="append", default=[])
    replace = agent.add_parser("replace-model", help="Preserve Agent identity/Role ownership without implicit model upgrades")
    replace.add_argument("agent_id")
    replace.add_argument("model")
    replace.add_argument("--runtime")
    replace.add_argument("--capability", action="append")
    for action in ("close", "recover"):
        item = agent.add_parser(action)
        item.add_argument("agent_id")
    appointment = actions.add_parser("appointment").add_subparsers(dest="org_operation", required=True)
    appointment_show = appointment.add_parser("show")
    appointment_show.add_argument("id")
    for action in ("acquire", "switch"):
        item = appointment.add_parser(action)
        item.add_argument("agent_id")
        item.add_argument("role_id")
        item.add_argument("--ttl", type=float, default=60)
    for action in ("renew", "release"):
        item = appointment.add_parser(action)
        _lease(item)
        if action == "renew":
            item.add_argument("--ttl", type=float, default=60)
    revoke = appointment.add_parser("revoke", help="Revoke controlled organization writes without claiming native process cleanup")
    revoke.add_argument("appointment_id")
    actions.add_parser("reap", help="Handle expired leases without blindly retrying external effects")
    task = actions.add_parser("task").add_subparsers(dest="org_operation", required=True)
    create_task = task.add_parser("create", help="Tasks durably belong to Roles and may be created without an appointee")
    create_task.add_argument("role_id")
    create_task.add_argument("workspace_id")
    create_task.add_argument("goal")
    create_task.add_argument("--accept", action="append", required=True)
    create_task.add_argument("--context", default="")
    create_task.add_argument("--constraint", action="append", default=[])
    create_task.add_argument("--priority", type=int, default=0)
    create_task.add_argument("--human", action="store_true")
    create_task.add_argument("--dependency", action="append", default=[])
    for action in ("cancel", "requeue"):
        item = task.add_parser(action)
        item.add_argument("task_id")
        item.add_argument("--reason", required=True)
    reassign = task.add_parser("reassign", help="Explicitly reassign unfinished work after confirming prior execution stopped and cleaned up")
    reassign.add_argument("task_id")
    reassign.add_argument("role_id")
    adopt = task.add_parser("adopt", help="Explicitly adopt unowned legacy Tasks while preserving task/run history")
    adopt.add_argument("task_id")
    adopt.add_argument("role_id")
    claim = task.add_parser("claim", help="Claim atomically while preserving the original goal and deliverables")
    _lease(claim)
    claim.add_argument("--task-id")
    execution = actions.add_parser("execution").add_subparsers(dest="org_operation", required=True)
    execution_show = execution.add_parser("show")
    execution_show.add_argument("id")
    execution_list = execution.add_parser("list")
    execution_list.add_argument("--task-id")
    execution_list.add_argument("--agent-id")
    cleanup = execution.add_parser("confirm-cleanup", help="Submit host-verified evidence that the prior executor stopped, never guesses from old PIDs")
    cleanup.add_argument("execution_id")
    cleanup.add_argument("--owner-stopped", action="store_true", required=True)
    cleanup.add_argument("--evidence", type=Path, required=True)
    write_file = execution.add_parser("write-file", help="Controlled file writes using appointment generation and expected contents/version")
    _execution(write_file)
    write_file.add_argument("--data", type=Path, required=True, help="JSON object containing path/content and optional expected_content/expected_version")
    request = execution.add_parser("request", help="Explicitly request another Role’s collaboration without private source context")
    _execution(request)
    request.add_argument("--target-role-id", required=True)
    request.add_argument("--request-id", required=True)
    request.add_argument("--content", required=True)
    request.add_argument("--mode", choices=["assistance", "collaboration"], default="assistance")
    request_result = execution.add_parser("request-result", help="Read actual specialist replies linked to this source Task")
    _execution(request_result)
    request_result.add_argument("--request-id", required=True)
    run = execution.add_parser("run", help="Explicitly start the registered Agent’s Runtime; may spend quota and preserves native approvals")
    _execution(run)
    run.add_argument("--timeout", type=float)
    run.add_argument("--session-id")
    run.add_argument("--access", choices=["read-only", "read-write"], default="read-write")
    run.add_argument("--terminal", action="store_true")
    context = execution.add_parser("context", help="Deterministically load effective Organization/Role instructions and Task constraints")
    _execution(context)
    checkpoint = execution.add_parser("checkpoint")
    _execution(checkpoint)
    checkpoint.add_argument("--data", type=Path, required=True)
    finish = execution.add_parser("finish", help="Finish execution; Done still requires actual goal-acceptance evidence")
    _execution(finish)
    finish.add_argument("status", choices=["done", "failed", "blocked", "interrupted", "cancelled"])
    finish.add_argument("--evidence", type=Path)
    internal = execution.add_parser("internal", help="Record an internal executor under its parent Execution without creating an organization member")
    _execution(internal)
    internal.add_argument("native_id")
    internal.add_argument("--kind", choices=["subagent", "teammate", "process"], default="subagent")
    effect = actions.add_parser("effect").add_subparsers(dest="org_operation", required=True)
    prepare = effect.add_parser("prepare", help="Record irreversible-effect intent; unknown outcomes forbid repeat execution")
    _execution(prepare)
    prepare.add_argument("operation_key")
    prepare.add_argument("description")
    resolve = effect.add_parser("resolve", help="Submit results/evidence only after checking actual external state")
    _execution(resolve)
    resolve.add_argument("operation_key")
    resolve.add_argument("status", choices=["applied", "not_applied"])
    resolve.add_argument("--evidence", type=Path, required=True)
    snapshot = actions.add_parser("snapshot", help="Show Agent identity, Role responsibility and current appointment separately from Runtime")
    snapshot.add_argument("organization_id")
    queue = task.add_parser("list")
    queue.add_argument("role_id")
    message = actions.add_parser("message").add_subparsers(dest="org_operation", required=True)
    send = message.add_parser("send")
    send.add_argument("organization_id")
    send.add_argument("role_id")
    send.add_argument("content")
    send.add_argument("--sender", default="human")
    send.add_argument("--kind", choices=["inform", "request", "reply", "propose", "decide"], default="inform")
    send.add_argument("--mode", choices=["collaboration", "service", "assistance"], default="collaboration")
    send.add_argument("--task-id")
    send.add_argument("--slice-id")
    send.add_argument("--reply-to")
    inbox = message.add_parser("inbox")
    inbox.add_argument("role_id")
    inbox.add_argument("--slice-id", help="Request messages only within the selected slice, without broadcasting other slices")
    memory = actions.add_parser("memory").add_subparsers(dest="org_operation", required=True)
    for action in ("write", "search"):
        item = memory.add_parser(action)
        item.add_argument("organization_id")
        item.add_argument("scope", choices=["organization", "workspace", "role", "task", "agent"])
        item.add_argument("owner_id")
        if action == "write":
            item.add_argument("content")
            item.add_argument("--source", required=True)
            item.add_argument("--kind", choices=["knowledge", "instruction", "constraint"], default="knowledge")
            item.add_argument("--supersedes", help="Replace memory within the same scope while retaining provenance/invalidation history")
        else:
            item.add_argument("query", nargs="?", default="")
    invalidate = memory.add_parser("invalidate")
    invalidate.add_argument("organization_id")
    invalidate.add_argument("id")
    override = actions.add_parser("override", help="Revoke an old human Directive with optional explicit replacement, never overwrite original text")
    override.add_argument("id")
    override.add_argument("--replacement-id")
    finish_internal = execution.add_parser("finish-internal", help="Save actual internal-executor receipts without inferring task success from process exit")
    finish_internal.add_argument("id")
    finish_internal.add_argument("token", type=int)
    finish_internal.add_argument("--result", type=Path, required=True)
    intake = actions.add_parser("intake", help="Persist original human input and route by responsibility; ambiguity stays unresolved rather than discarded")
    intake.add_argument("organization_id")
    intake.add_argument("content")
    intake.add_argument("--request-id", required=True, help="Stable caller ID for deduplicating repeated delivery")
    intake.add_argument("--source", default="human")
    intake.add_argument("--intent", choices=["question", "task", "directive", "discussion"])
    intake.add_argument("--role-id")
    intake.add_argument("--workspace-id")
    intake.add_argument("--task-id")
    intake.add_argument("--targets", type=Path, help="JSON array file of multi-Role Directive clauses; cannot combine with --role-id/--task-id")
    intake.add_argument("--received-by", help="Top-level Agent that received the original input; target responsibility follows actual meaning")
    intake.add_argument("--execute", action="store_true", help="Explicitly allow one native read-only semantic resolution; may spend quota, default makes no model call")
    intake.add_argument("--runtime", help="Explicitly selected installed semantic Runtime without automatic selection/downgrade")
    intake.add_argument("--model")
    intake.add_argument("--timeout", type=float, default=120)
    mcp = actions.add_parser("mcp", help="Fixed Workspace/Role organization MCP, read-only by default; no identity registration or Role acquisition")
    mcp.add_argument("--workspace-id", required=True)
    mcp.add_argument("--role-id", required=True)
    mcp.add_argument("--execution-id")
    mcp.add_argument("--token", type=int)
    mcp.add_argument("--enable-execution", action="store_true")
    mcp.add_argument("--runtime-options", type=Path, help="Explicit host-provided adapter options; model tools cannot override identity/permissions")
    mcp.add_argument("--access", choices=["read-only", "read-write"], default="read-write")
    mcp.add_argument("--session-id", help="This Task’s registered native Session explicitly selected after host verification")
    lifecycle = actions.add_parser("lifecycle").add_subparsers(dest="org_operation", required=True)
    for action in ("start", "work"):
        item = lifecycle.add_parser(action, help=("Identify organization, claim and explicitly execute one task; no work means no model call"
                                                  if action == "work" else "Identify Workspace/Organization, match Role and claim without automatic model execution"))
        item.add_argument("cwd")
        item.add_argument("runtime")
        item.add_argument("--organization-id")
        item.add_argument("--role-id")
        item.add_argument("--task-id")
        item.add_argument("--model")
        item.add_argument("--capability", action="append", default=[])
        if action == "work":
            item.add_argument("--execute", action="store_true", help="Explicitly permit the selected native Runtime to execute; may consume model quota")
            item.add_argument("--timeout", type=float)
            item.add_argument("--session-id", help="Native Session verified against selected Task/Runtime; no automatic resume")
            item.add_argument("--access", choices=["read-only", "read-write"], default="read-write")
    for action in ("stop", "recover"):
        item = lifecycle.add_parser(action)
        item.add_argument("agent_id")
    lifecycle.add_parser("tick", help="Maintain disconnection state from actual leases, not polling as a fabricated heartbeat")
    evolution = actions.add_parser("evolution").add_subparsers(dest="org_operation", required=True)
    inventory = evolution.add_parser("inventory", help="Derive a Role-migration inventory without manual record copying")
    inventory.add_argument("role_id")
    resize = evolution.add_parser("resize")
    resize.add_argument("role_id")
    resize.add_argument("capacity", type=int)
    merge = evolution.add_parser("merge")
    merge.add_argument("name")
    merge.add_argument("role_ids", nargs="+")
    merge.add_argument("--purpose", default="")
    split = evolution.add_parser("split")
    split.add_argument("role_id")
    split.add_argument("--plan", type=Path, required=True, help="JSON object with parts/assignments; IDs may come from inventory")
    transfer = evolution.add_parser("transfer")
    transfer.add_argument("source_role_id")
    transfer.add_argument("target_role_id")
    for action in ("archive", "metrics", "suggest"):
        item = evolution.add_parser(action)
        item.add_argument("organization_id")
    for action in ("propose", "apply"):
        item = evolution.add_parser(action, help="Propose responsibilities from project understanding; applying requires confirmation, never one Role per directory")
        item.add_argument("organization_id")
        item.add_argument("workspace_id")
        if action == "apply":
            item.add_argument("--plan", type=Path, required=True, help="Verified proposals JSON envelope returned by propose")
            item.add_argument("--confirm", action="store_true")


def dispatch(args, platform):
    service = platform.organization
    action = args.org_action
    operation = getattr(args, "org_operation", None)
    if action == "mcp":
        from .organization_mcp import create_server
        server = create_server(platform.store.home, workspace_id=args.workspace_id, role_id=args.role_id,
                    execution_id=args.execution_id, token=args.token, enable_execution=args.enable_execution,
                    runtime_options=_object(args.runtime_options) if args.runtime_options else None,
                    access=args.access, session_id=args.session_id)
        return server.run(transport="stdio")
    if action == "evolution":
        from .organization_evolution import OrganizationEvolution
        evolution = OrganizationEvolution(service)
        if operation == "propose":
            return evolution.propose_roles(args.organization_id, args.workspace_id)
        if operation == "apply":
            plan = _object(args.plan)
            if not isinstance(plan.get("proposals"), list):
                raise ValueError("Role proposal input must contain the proposals array generated by propose")
            return evolution.apply_role_proposals(args.organization_id, args.workspace_id,
                                                  plan["proposals"], confirmed=args.confirm)
        if operation == "inventory":
            return evolution.inventory(args.role_id)
        if operation == "resize":
            return evolution.resize(args.role_id, args.capacity)
        if operation == "merge":
            return evolution.merge(args.role_ids, args.name, purpose=args.purpose)
        if operation == "split":
            plan = _object(args.plan)
            if set(plan) != {"parts", "assignments"} or not isinstance(plan["parts"], list) or not isinstance(plan["assignments"], dict):
                raise ValueError("Role split plan must contain only a parts array and assignments object")
            return evolution.split(args.role_id, plan["parts"], plan["assignments"])
        if operation == "transfer":
            return evolution.transfer(args.source_role_id, args.target_role_id)
        return getattr(evolution, operation)(args.organization_id)
    if action == "lifecycle":
        from .organization_lifecycle import OrganizationLifecycle
        lifecycle = OrganizationLifecycle(platform)
        if operation in {"start", "work"}:
            if operation == "work":
                if not args.execute:
                    raise PermissionError("lifecycle work requires explicit --execute; lifecycle start may preview Role matching first")
                if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
                    raise ValueError("timeout must be finite and positive")
            selection = lifecycle.start(args.cwd, args.runtime, org_id=args.organization_id,
                                        human_task_id=args.task_id, model=args.model, capabilities=args.capability,
                                        human_role_id=args.role_id)
            if operation == "start":
                return selection
            try:
                run = lifecycle.work_once(selection, execute=True, timeout=args.timeout,
                                          session_id=args.session_id, access=args.access)
            except BaseException:
                # Exceptions returning no identity must not orphan an appointment; preserve deliverables and unknown cleanup facts.
                lifecycle.stop(selection.agent.id)
                raise
            execution = service.get_execution(selection.execution.id) if selection.execution else None
            return {"agent": service.get_agent(selection.agent.id),
                    "appointment": service.get_appointment(selection.appointment.id) if selection.appointment else None,
                    "execution": execution, "reason": selection.reason, "run": run,
                    "task_status": platform.tasks.get(execution.task_id).status if execution else None,
                    "native_permissions_changed": False}
        if operation == "tick":
            return lifecycle.tick()
        return getattr(lifecycle, operation)(args.agent_id)
    if action == "definition":
        from .organization_files import OrganizationFiles
        files = OrganizationFiles(service)
        if operation == "template":
            return files.template(args.directory, name=args.name, kind=args.kind)
        return files.apply(args.directory, organization_id=args.organization_id, workspace_id=args.workspace_id)
    if action == "create":
        return service.create(args.name, kind=args.kind, workspace_id=args.workspace_id)
    if action == "list":
        return service.list(workspace_id=args.workspace_id)
    if action == "show":
        return service.get(args.id)
    if action == "link":
        return service.link_workspace(args.organization_id, args.workspace_id)
    if action == "snapshot":
        return service.snapshot(args.organization_id)
    if action == "override":
        return service.override_directive(args.id, replacement_id=args.replacement_id)
    if action == "intake":
        resolver = None
        if args.execute:
            if args.runtime is None or args.workspace_id is None:
                raise ValueError("Semantic --execute requires explicit --runtime and --workspace-id")
            from .organization_routing import RuntimeResolver
            resolver = RuntimeResolver(platform, args.workspace_id, args.runtime, execute=True,
                                       model=args.model, timeout=args.timeout)
        elif args.runtime is not None or args.model is not None:
            raise ValueError("Semantic Runtime/Model selection requires explicit --execute; default spends no model quota")
        result = platform.organization_router(resolver=resolver).receive(args.organization_id, args.content,
                    request_id=args.request_id, source=args.source, intent=args.intent,
                    role_id=args.role_id, workspace_id=args.workspace_id,
                    task_id=args.task_id, received_by=args.received_by,
                    **({"targets": _targets(args.targets)} if args.targets is not None else {}))
        return {**result["input"], "routing": result}
    if action == "message":
        if operation == "inbox":
            return service.inbox(args.role_id, slice_id=args.slice_id)
        return service.send(args.organization_id, args.role_id, args.content, sender=args.sender,
                            kind=args.kind, mode=args.mode, task_id=args.task_id,
                            slice_id=args.slice_id, reply_to=args.reply_to)
    if action == "memory":
        if operation == "invalidate":
            return service.invalidate_memory(args.organization_id, args.id)
        if operation == "search":
            return service.memories(args.organization_id, args.scope, args.owner_id, query=args.query)
        return service.remember(args.organization_id, args.scope, args.owner_id, args.content,
                                source=args.source, kind=args.kind, supersedes=args.supersedes)
    if action == "role":
        if operation in {"template", "import"}:
            from .organization_role_files import RoleFiles
            files = RoleFiles(service)
            if operation == "template":
                return files.template(args.directory, name=args.name)
            return files.apply(args.organization_id, args.directory, role_id=args.role_id)
        if operation == "configure":
            definition = _object(args.definition)
            fields = {"responsibilities", "authority", "scope", "interfaces"}
            if set(definition) != fields or any(not isinstance(value, list) for value in definition.values()):
                raise ValueError("Role definitions require all four responsibilities/authority/scope/interfaces text arrays")
            return service.configure_role(args.role_id, **definition)
        if operation == "create":
            return service.create_role(args.organization_id, args.name, purpose=args.purpose,
                                       requirements=args.requirement, capacity=args.capacity)
        if operation == "list":
            return service.roles(args.organization_id)
        if operation == "show":
            return service.get_role(args.id)
        return service.archive_role(args.role_id)
    if action == "agent":
        if operation == "replace-model":
            return service.replace_model(args.agent_id, args.model, runtime=args.runtime, capabilities=args.capability)
        if operation == "list":
            return service.agents(args.organization_id)
        if operation == "show":
            return service.get_agent(args.id)
        if operation == "register":
            return service.register(args.organization_id, args.workspace_id, args.runtime,
                                    model=args.model, capabilities=args.capability)
        if operation == "close":
            return service.close_agent(args.agent_id)
        return service.recover_agent(args.agent_id)
    if action == "appointment":
        if operation == "show":
            return service.get_appointment(args.id)
        if operation in {"acquire", "switch"}:
            return getattr(service, operation)(args.agent_id, args.role_id, ttl=args.ttl)
        if operation == "renew":
            return service.heartbeat(args.appointment_id, args.token, ttl=args.ttl)
        if operation == "release":
            return service.release(args.appointment_id, args.token)
        return service.revoke(args.appointment_id)
    if action == "reap":
        return service.reap()
    if action == "task":
        if operation == "adopt":
            return service.adopt_task(args.task_id, args.role_id)
        if operation == "cancel":
            return service.cancel_task(args.task_id, reason=args.reason)
        if operation == "requeue":
            return service.requeue(args.task_id, reason=args.reason)
        if operation == "reassign":
            return service.reassign_task(args.task_id, args.role_id)
        if operation == "list":
            return service.queue(args.role_id)
        if operation == "create":
            return service.create_task(args.role_id, args.workspace_id, args.goal, args.accept,
                                       context=args.context, constraints=args.constraint,
                                       priority=args.priority, human=args.human, dependencies=args.dependency)
        return service.claim(args.appointment_id, args.token, task_id=args.task_id)
    if action == "execution":
        if operation in {"request", "request-result"}:
            from .organization_collaboration import OrganizationCollaboration
            collaboration = OrganizationCollaboration(service)
            if operation == "request-result":
                return collaboration.result(args.execution_id, args.token, args.request_id)
            return collaboration.request(args.execution_id, args.token, args.target_role_id,
                                         args.content, args.request_id, mode=args.mode)
        if operation == "list":
            return service.executions(task_id=args.task_id, agent_id=args.agent_id)
        if operation == "confirm-cleanup":
            return service.confirm_cleanup(args.execution_id, owner_stopped=args.owner_stopped,
                                           evidence=_object(args.evidence))
        if operation == "write-file":
            data = _object(args.data)
            if not {"path", "content"} <= set(data) or set(data) - {"path", "content", "expected_content", "expected_version"}:
                raise ValueError("File-write input requires path/content with only optional expected_content/expected_version")
            return service.write_file(args.execution_id, args.token, **data)
        if operation == "run":
            return platform.run_execution(args.execution_id, args.token, timeout=args.timeout,
                                          session_id=args.session_id, access=args.access, terminal=args.terminal)
        if operation == "finish-internal":
            return service.finish_internal(args.id, args.token, _object(args.result))
        if operation == "show":
            return service.get_execution(args.id)
        if operation == "context":
            return service.build_context(args.execution_id, args.token)
        if operation == "checkpoint":
            return service.checkpoint(args.execution_id, args.token, _object(args.data))
        if operation == "finish":
            evidence = _object(args.evidence) if args.evidence else None
            return service.finish(args.execution_id, args.token, args.status, evidence=evidence)
        return service.internal(args.execution_id, args.token, args.native_id, kind=args.kind)
    if action == "effect":
        if operation == "prepare":
            return service.prepare_effect(args.execution_id, args.token, args.operation_key, args.description)
        return service.resolve_effect(args.execution_id, args.token, args.operation_key, args.status,
                                      _object(args.evidence))
    raise ValueError("Unknown organization operation")
