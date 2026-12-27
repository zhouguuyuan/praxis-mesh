"""组织核心的薄 CLI 适配；不自行维护组织、任务或任职状态。"""
from __future__ import annotations

import json
import math
from pathlib import Path


_JSON_LIMIT = 256 * 1024


def _json_value(path: Path):
    with path.open("rb") as stream:
        data = stream.read(_JSON_LIMIT + 1)
    if len(data) > _JSON_LIMIT:
        raise ValueError("组织 JSON 输入超过 256 KiB；请提供必要状态，不导入完整会话")
    return json.loads(data.decode("utf-8"))


def _object(path: Path) -> dict:
    value = _json_value(path)
    if not isinstance(value, dict):
        raise ValueError("组织状态与验收证据必须是 JSON 对象")
    return value


def _targets(path: Path) -> list:
    value = _json_value(path)
    if not isinstance(value, list):
        raise ValueError("多职责指令 targets 必须是 JSON 数组；不隐式转为全局指令")
    return value  # 每个职责/任务/子条款的语义校验由统一 Router/Core 负责。


def _lease(parser):
    parser.add_argument("appointment_id")
    parser.add_argument("token", type=int, help="当前 Appointment 返回的任职代次")


def _execution(parser):
    parser.add_argument("execution_id")
    parser.add_argument("token", type=int, help="当前 Execution 的任职代次")


def configure(commands):
    root = commands.add_parser("organization", aliases=["org"], help="持久组织、角色与动态任职；不自动调用模型")
    actions = root.add_subparsers(dest="org_action", required=True)
    create = actions.add_parser("create")
    create.add_argument("name")
    create.add_argument("--kind", choices=["temporary", "persistent"], default="persistent")
    create.add_argument("--workspace-id")
    listing = actions.add_parser("list")
    listing.add_argument("--workspace-id")
    show = actions.add_parser("show")
    show.add_argument("id")
    link = actions.add_parser("link", help="增加组织工作环境关联；不复制项目源文件")
    link.add_argument("organization_id")
    link.add_argument("workspace_id")
    definition = actions.add_parser("definition", help="显式导入组织目录声明，不自动运行或变更原生权限").add_subparsers(dest="org_operation", required=True)
    template = definition.add_parser("template")
    template.add_argument("directory", type=Path)
    template.add_argument("--name", default="Organization")
    template.add_argument("--kind", choices=["temporary", "persistent"], default="persistent")
    importing = definition.add_parser("import")
    importing.add_argument("directory", type=Path)
    importing.add_argument("--organization-id", help="显式更新既有组织；省略时使用此目录已记录的唯一组织")
    importing.add_argument("--workspace-id", help="显式关联现有 Workspace，不从文件导入项目路径")
    role = actions.add_parser("role").add_subparsers(dest="org_operation", required=True)
    role_list = role.add_parser("list")
    role_list.add_argument("organization_id")
    role_show = role.add_parser("show")
    role_show.add_argument("id")
    archive = role.add_parser("archive", help="归档职责前必须处理未完成任务、有效指令和知识")
    archive.add_argument("role_id")
    configure_role = role.add_parser("configure", help="更新完整职责/权限/范围/服务定义，不把角色退化为 Prompt")
    configure_role.add_argument("role_id")
    configure_role.add_argument("--definition", type=Path, required=True)
    create_role = role.add_parser("create")
    create_role.add_argument("organization_id")
    create_role.add_argument("name")
    create_role.add_argument("--purpose", default="")
    create_role.add_argument("--requirement", action="append", default=[])
    create_role.add_argument("--capacity", type=int, default=1)
    role_template = role.add_parser("template", help="在新目录生成可编辑角色文件，不登记或执行")
    role_template.add_argument("directory", type=Path)
    role_template.add_argument("--name", default="Generalist")
    role_import = role.add_parser("import", help="显式事务导入角色定义、指令和知识，不更改原生权限")
    role_import.add_argument("organization_id")
    role_import.add_argument("directory", type=Path)
    role_import.add_argument("--role-id", help="更新现有职责必须明确指定；不会按同名覆盖")
    agent = actions.add_parser("agent").add_subparsers(dest="org_operation", required=True)
    agent_list = agent.add_parser("list")
    agent_list.add_argument("organization_id")
    agent_show = agent.add_parser("show")
    agent_show.add_argument("id")
    register = agent.add_parser("register", help="显式登记顶层 Agent，不自动把 Subagent 注册为成员")
    register.add_argument("organization_id")
    register.add_argument("workspace_id")
    register.add_argument("runtime")
    register.add_argument("--model")
    register.add_argument("--capability", action="append", default=[])
    replace = agent.add_parser("replace-model", help="保留 Agent 身份与角色归属，不隐式消费升级模型")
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
    revoke = appointment.add_parser("revoke", help="撤销受控组织写入权限；不假称原生进程已清理")
    revoke.add_argument("appointment_id")
    actions.add_parser("reap", help="处理已过期租约；不盲重试外部副作用")
    task = actions.add_parser("task").add_subparsers(dest="org_operation", required=True)
    create_task = task.add_parser("create", help="任务持久归属 Role；未任职也可创建")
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
    reassign = task.add_parser("reassign", help="原执行已停止并清理后，显式调整未完成任务归属")
    reassign.add_argument("task_id")
    reassign.add_argument("role_id")
    adopt = task.add_parser("adopt", help="显式接纳未归属的旧平台任务，保留原任务与运行历史")
    adopt.add_argument("task_id")
    adopt.add_argument("role_id")
    claim = task.add_parser("claim", help="原子认领；保留原任务目标和已有成果")
    _lease(claim)
    claim.add_argument("--task-id")
    execution = actions.add_parser("execution").add_subparsers(dest="org_operation", required=True)
    execution_show = execution.add_parser("show")
    execution_show.add_argument("id")
    execution_list = execution.add_parser("list")
    execution_list.add_argument("--task-id")
    execution_list.add_argument("--agent-id")
    plan = execution.add_parser("decompose", help="分解有头 Super 当前任务，自动登记巡检，不运行模型",
        epilog="Example: praxismesh org execution decompose execution-1 1 --request-id phase1 --parts parts.json")
    _execution(plan)
    plan.add_argument("--request-id", required=True, help="稳定的批次 ID，重试不重复创建")
    plan.add_argument("--parts", type=Path, required=True, help="JSON 数组文件，每项含 role_id、goal 和 acceptance 数组")
    batch = execution.add_parser("dispatch-batch", help="同轮并行派发 1–4 个独立叶子；必须明确 --execute")
    _execution(batch)
    batch.add_argument("--jobs", type=Path, required=True, help="JSON 数组文件；每项含 key、goal、acceptance，可选独占 files（默认只读）")
    batch.add_argument("--execute", action="store_true", help="明确允许执行本批叶子")
    dispatch_sub = execution.add_parser("dispatch", help="显式派发一个叶子 Sub；必须明确 --execute")
    _execution(dispatch_sub)
    dispatch_sub.add_argument("--key", required=True, help="稳定的叶子 key；失败重试不得改名")
    dispatch_sub.add_argument("--goal", required=True)
    dispatch_sub.add_argument("--accept", action="append", required=True, help="可重复的明确验收条件")
    dispatch_sub.add_argument("--context", default="")
    dispatch_sub.add_argument("--constraint", action="append", default=[])
    dispatch_sub.add_argument("--sub", help="目标 Sub；省略时使用 canonical 目标")
    dispatch_sub.add_argument("--replaces", help="被替代的失败叶子 key")
    dispatch_sub.add_argument("--file", action="append", dest="files", help="可重复的独占写入路径；省略表示只读约定")
    dispatch_sub.add_argument("--heavy", action="store_true", help="标记为重作业；同一父 Execution 同时只允许一个")
    dispatch_sub.add_argument("--execute", action="store_true", help="明确允许本次 Sub 执行")
    subtasks = execution.add_parser("subtasks", help="列出父 Execution 的叶子 Sub")
    _execution(subtasks)
    accept_sub = execution.add_parser("accept-sub", help="提交单个叶子 Sub 的实际验收证据")
    _execution(accept_sub)
    accept_sub.add_argument("--key", required=True)
    accept_sub.add_argument("--evidence", type=Path, required=True, help="验收条件到实际证据的 JSON 对象")
    cleanup = execution.add_parser("confirm-cleanup", help="宿主核实原执行者已停止后提交证据，不以旧 PID 猜测")
    cleanup.add_argument("execution_id")
    cleanup.add_argument("--owner-stopped", action="store_true", required=True)
    cleanup.add_argument("--evidence", type=Path, required=True)
    write_file = execution.add_parser("write-file", help="按任职代次和期望内容/版本执行受控文件写入")
    _execution(write_file)
    write_file.add_argument("--data", type=Path, required=True, help="包含 path/content，可选 expected_content/expected_version 的 JSON 对象")
    request = execution.add_parser("request", help="向其他职责显式请求协作；不共享来源私有上下文")
    _execution(request)
    request.add_argument("--target-role-id", required=True)
    request.add_argument("--request-id", required=True)
    request.add_argument("--content", required=True)
    request.add_argument("--mode", choices=["assistance", "collaboration"], default="assistance")
    request_result = execution.add_parser("request-result", help="读取本来源任务准确关联的真实专业回复")
    _execution(request_result)
    request_result.add_argument("--request-id", required=True)
    run = execution.add_parser("run", help="显式启动登记 Agent 的 Runtime，可能消耗额度；保留原生审批")
    _execution(run)
    run.add_argument("--timeout", type=float)
    run.add_argument("--session-id")
    run.add_argument("--access", choices=["read-only", "read-write"], default="read-write")
    run.add_argument("--terminal", action="store_true")
    context = execution.add_parser("context", help="确定性加载有效组织/角色指令与任务约束")
    _execution(context)
    checkpoint = execution.add_parser("checkpoint")
    _execution(checkpoint)
    checkpoint.add_argument("--data", type=Path, required=True)
    finish = execution.add_parser("finish", help="结束执行；Done 仍须实际目标验收证据")
    _execution(finish)
    finish.add_argument("status", choices=["done", "failed", "blocked", "interrupted", "cancelled"])
    finish.add_argument("--evidence", type=Path)
    internal = execution.add_parser("internal", help="记录父 Execution 的内部执行者，不创建组织成员")
    _execution(internal)
    internal.add_argument("native_id")
    internal.add_argument("--kind", choices=["subagent", "teammate", "process"], default="subagent")
    effect = actions.add_parser("effect").add_subparsers(dest="org_operation", required=True)
    prepare = effect.add_parser("prepare", help="记录不可逆操作意图；unknown 不允许重复执行")
    _execution(prepare)
    prepare.add_argument("operation_key")
    prepare.add_argument("description")
    resolve = effect.add_parser("resolve", help="只有已查询外部真实状态后才提交结果与证据")
    _execution(resolve)
    resolve.add_argument("operation_key")
    resolve.add_argument("status", choices=["applied", "not_applied"])
    resolve.add_argument("--evidence", type=Path, required=True)
    snapshot = actions.add_parser("snapshot", help="同时查看 Agent 实体、Role 职责与当前任职，不混淆 Runtime")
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
    inbox.add_argument("--slice-id", help="仅请求指定任务片内消息，不广播其他片内容")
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
            item.add_argument("--supersedes", help="替代同一作用域内已有记忆，保留来源与失效历史")
        else:
            item.add_argument("query", nargs="?", default="")
    invalidate = memory.add_parser("invalidate")
    invalidate.add_argument("id")
    override = actions.add_parser("override", help="撤销旧人类指令，可明确关联替代指令；不覆盖原话")
    override.add_argument("id")
    override.add_argument("--replacement-id")
    finish_internal = execution.add_parser("finish-internal", help="保存内部执行者的真实收据，不从进程结束推测任务成功")
    finish_internal.add_argument("id")
    finish_internal.add_argument("token", type=int)
    finish_internal.add_argument("--result", type=Path, required=True)
    intake = actions.add_parser("intake", help="保存人类原话并按职责路由；歧义保持待定，不静默丢弃")
    intake.add_argument("organization_id")
    intake.add_argument("content")
    intake.add_argument("--request-id", required=True, help="调用方稳定 ID，用于重复投递去重")
    intake.add_argument("--source", default="human")
    intake.add_argument("--intent", choices=["question", "task", "directive", "discussion"])
    intake.add_argument("--role-id")
    intake.add_argument("--workspace-id")
    intake.add_argument("--task-id")
    intake.add_argument("--targets", type=Path, help="多职责 Directive 子条款 JSON 数组文件；不与 --role-id/--task-id 混用")
    intake.add_argument("--received-by", help="接收原话的顶层 Agent；目标职责仍按实际意义确定")
    intake.add_argument("--execute", action="store_true", help="显式允许一次原生只读语义解析，可能消费额度；默认不调用模型")
    intake.add_argument("--runtime", help="语义解析明确选择的已安装 Runtime；不自动选择或降级")
    intake.add_argument("--model")
    intake.add_argument("--timeout", type=float, default=120)
    mcp = actions.add_parser("mcp", help="固定 Workspace/Role 的组织 MCP，默认只读；不会开放身份登记与角色领工")
    mcp.add_argument("--workspace-id", required=True)
    mcp.add_argument("--role-id", required=True)
    mcp.add_argument("--execution-id")
    mcp.add_argument("--token", type=int)
    mcp.add_argument("--enable-execution", action="store_true")
    mcp.add_argument("--runtime-options", type=Path, help="宿主明确提供的原生适配器选项，不开放模型工具覆写身份或权限")
    mcp.add_argument("--access", choices=["read-only", "read-write"], default="read-write")
    mcp.add_argument("--session-id", help="宿主核实后明确指定的本任务已登记原生 Session")
    lifecycle = actions.add_parser("lifecycle").add_subparsers(dest="org_operation", required=True)
    for action in ("start", "work"):
        item = lifecycle.add_parser(action, help=("识别组织、认领并显式执行一次工作；无任务不调用模型"
                                                  if action == "work" else "识别工作空间与组织、匹配职责并认领；不自动执行模型"))
        item.add_argument("cwd")
        item.add_argument("runtime")
        item.add_argument("--organization-id")
        item.add_argument("--role-id")
        item.add_argument("--task-id")
        item.add_argument("--model")
        item.add_argument("--capability", action="append", default=[])
        if action == "work":
            item.add_argument("--execute", action="store_true", help="明确允许所选原生 Runtime 执行，可能消费模型额度")
            item.add_argument("--timeout", type=float)
            item.add_argument("--session-id", help="已核实属于所选 Task/Runtime 的原生 Session；不自动恢复")
            item.add_argument("--access", choices=["read-only", "read-write"], default="read-write")
    for action in ("stop", "recover"):
        item = lifecycle.add_parser(action)
        item.add_argument("agent_id")
    lifecycle.add_parser("tick", help="按真实租约维护失联状态；不以轮询伪造存活心跳")
    evolution = actions.add_parser("evolution").add_subparsers(dest="org_operation", required=True)
    inventory = evolution.add_parser("inventory", help="派生角色迁移清单，不要求人工复制记录")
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
    split.add_argument("--plan", type=Path, required=True, help="含 parts 和 assignments 的 JSON 对象，ID 可由 inventory 派生")
    transfer = evolution.add_parser("transfer")
    transfer.add_argument("source_role_id")
    transfer.add_argument("target_role_id")
    for action in ("archive", "metrics", "suggest"):
        item = evolution.add_parser(action)
        item.add_argument("organization_id")
    for action in ("propose", "apply"):
        item = evolution.add_parser(action, help="依据项目认知提出职责建议；应用必须明确确认，不按目录机械建角色")
        item.add_argument("organization_id")
        item.add_argument("workspace_id")
        if action == "apply":
            item.add_argument("--plan", type=Path, required=True, help="propose 返回且已核实的 proposals JSON envelope")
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
                raise ValueError("职责建议输入必须包含 propose 生成的 proposals 数组")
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
                raise ValueError("角色拆分计划必须只包含 parts 数组与 assignments 对象")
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
                    raise PermissionError("lifecycle work 需要明确 --execute；可先用 lifecycle start 仅匹配职责")
                if args.timeout is not None and (not math.isfinite(args.timeout) or args.timeout <= 0):
                    raise ValueError("timeout 必须为有限正数")
            selection = lifecycle.start(args.cwd, args.runtime, org_id=args.organization_id,
                                        human_task_id=args.task_id, model=args.model, capabilities=args.capability,
                                        human_role_id=args.role_id)
            if operation == "start":
                return selection
            try:
                run = lifecycle.work_once(selection, execute=True, timeout=args.timeout,
                                          session_id=args.session_id, access=args.access)
            except BaseException:
                # 未返回身份的异常不能留下无人可继续控制的任职；已有成果和未知清理事实仍保留。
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
                raise ValueError("语义解析 --execute 必须明确提供 --runtime 和 --workspace-id")
            from .organization_routing import RuntimeResolver
            resolver = RuntimeResolver(platform, args.workspace_id, args.runtime, execute=True,
                                       model=args.model, timeout=args.timeout)
        elif args.runtime is not None or args.model is not None:
            raise ValueError("指定语义 Runtime/Model 必须明确 --execute；默认不消费模型额度")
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
            return service.invalidate_memory(args.id)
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
                raise ValueError("角色定义必须完整提供 responsibilities/authority/scope/interfaces 四个文本数组")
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
        if operation == "decompose":
            return platform.patrol.decompose(args.execution_id, args.token, args.request_id, _json_value(args.parts))
        if operation == "dispatch-batch":
            if not args.execute:
                raise PermissionError("execution dispatch-batch 需要明确 --execute")
            return platform.dispatch_subs(args.execution_id, args.token, _json_value(args.jobs))
        if operation == "dispatch":
            if not args.execute:
                raise PermissionError("execution dispatch 需要明确 --execute")
            return platform.dispatch_sub(
                args.execution_id, args.token, key=args.key, goal=args.goal,
                acceptance=args.accept, context=args.context, constraints=args.constraint,
                sub=args.sub, replaces=args.replaces, files=args.files, heavy=args.heavy,
            )
        if operation == "subtasks":
            return platform.subtasks(args.execution_id, args.token)
        if operation == "accept-sub":
            return platform.accept_sub(args.execution_id, args.token, args.key, _object(args.evidence))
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
                raise ValueError("文件写入输入须有 path/content，仅可额外提供 expected_content/expected_version")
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
    raise ValueError("未知组织操作")
