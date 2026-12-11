# 组织核心

本文解释实体—角色解耦组织（ERDO）的使用方式、旧部署边界与验证方法。设计原则见 [PHILOSOPHY.md](../PHILOSOPHY.md)。新平台正式名称为 PraxisMesh，这是一次 breaking change：发行包、Python 导入、CLI 与 `python -m` 入口均为 `praxismesh`，不提供新平台 `agentos` 兼容层；新平台环境变量使用 `PRAXISMESH_*`，默认数据目录为 `$XDG_DATA_HOME/praxismesh` 或 `~/.local/share/praxismesh`，项目配置为 `.praxismesh.toml`，旧数据与配置不自动搬迁。一级 `praxismesh/` 是平台 Python 包，源码通过 `python -m praxismesh` 启动，`legacy/AgentOS/` 是保留原名及自身接口的 legacy/opt-in 旧框架，不是新 Core 的前置；旧生产安装 `~/.claude/AgentOS` 保持不动。

**开发边界：组织重构不能等同于完整目标架构或生产迁移验收。** SDK、CLI、API、前端、原生 Runtime、模型资源和操作系统隔离分别具有自己的验证范围；某一层成功不能证明其他层也已经具备能力。

## 对象与状态的归属

| 对象 | 持久责任 | 不应混同 |
| --- | --- | --- |
| Organization | 角色、任职、工作与协作关系 | 单个 Workspace 或在线进程 |
| Agent | 具体执行身份、运行环境和工作责任 | 模型、Role、Session |
| Role | 持续职责、权限范围、任务和知识 | Prompt、目录或临时任务标签 |
| Appointment | 某个 Agent 的当前有效任职与代次 | 单纯 `agent.role` 字段 |
| Task | 角色持有的目标、验收及持续进度 | 一次模型调用 |
| Execution | 某个 Agent 在某次有效任职下的实际执行 | 已验收的交付 |
| Message | 面向职责的持久消息 | 即时中断或授权凭据 |
| Memory | 有来源、有效性和明确范围的知识 | 无差别保存全部 transcript |

Workspace 保留环境和源代码位置的语义。Task、Run、Events 继续复用平台状态链路，不建立第二套可独立修改的任务清单。需要在版本控制中编辑职责、指令及知识时，使用[可编辑角色文件](ROLE_FILES.md)的显式导入入口；多角色可以通过[组织目录声明](ORGANIZATION_FILES.md)一次事务导入，不会由此自动建立任职或运行模型。

任务状态、原生 Run 收据和用户验收是三个不同事实：原生成功不等于任务完成。目标设计中的 `Done` 对应已经满足验收的交付，不允许仅凭退出码、回合结束或非空正文得出。既有状态拼写与组织入口的具体映射以实现为准，不在文档中暗示已经全量改名。

## 最小可运行链路

以下 SDK 示例使用临时项目和数据目录，执行确定性的本地文件操作，不调用模型、不启动服务、不消耗模型额度。`manual` 只是本示例登记的执行来源，不声明存在同名原生 Runtime Adapter。ID 直接来自返回对象，无需人工复制。

先安装源码包，或在仓库根目录使用 `PYTHONPATH=. python3` 执行：

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from praxismesh.sdk import Platform

with TemporaryDirectory(prefix='organization-doc-') as directory:
    root = Path(directory)
    project = root / 'project'
    project.mkdir()
    with Platform(root / 'data') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        service = platform.organization
        org = service.create('本地组织链路验证', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Generalist', purpose='交付本地任务')
        agent = service.register(org.id, workspace.id, 'manual')
        appointment = service.acquire(agent.id, role.id)
        criterion = '结果文件内容为42'
        task = service.create_task(role.id, workspace.id, '生成结果文件', [criterion])
        execution = service.claim(appointment.id, appointment.token, task_id=task.id)
        assert execution is not None

        result = project / 'result.txt'
        result.write_text('42\n')
        assert result.read_text() == '42\n'
        service.checkpoint(execution.id, appointment.token, {
            'artifacts': [str(result)], 'pending_actions': [],
        })
        service.finish(execution.id, appointment.token, 'done', evidence={
            criterion: '读取result.txt验证内容为42',
        })
        service.release(appointment.id, appointment.token)
        assert platform.tasks.get(task.id).status == 'done'

    # 关闭全部连接后重开，任务和检查点不依赖原 Agent 会话。
    with Platform(root / 'data') as platform:
        assert platform.tasks.get(task.id).status == 'done'
        checkpoint = platform.organization.get_execution(execution.id).checkpoint
        assert checkpoint['pending_actions'] == []
```

这里 `finish(..., 'done', evidence=...)` 记录的是调用方验收声明；示例确实读取并检查了结果文件，但平台不会凭证据文本自动证明外部任务完成。文件写入由调用方直接执行，因此该例也不证明 Shell 已受到 fencing 或 OS 沙箱保护。

人类取消任务后可以显式恢复原任务，不需要复制 Task 或清空已有成果：

```bash
praxismesh org task cancel TASK --reason '暂停并核查已有成果'
praxismesh org task requeue TASK --reason '已核实原执行停止，继续原任务'
```

`TASK` 是已有任务 ID；恢复不新建 Run，也不启动模型。资源清理未知时拒绝；不可逆操作未知时只允许保留状态接管查询，不盲目重放；依赖仍需满足。已归档的 Role 或 Organization 不因恢复而复活，已验收完成的任务不能用此入口重开。

上述本地链路已实际运行，通过组织创建、角色任职、任务认领、结果文件检查、检查点、Done、释放和重开持久状态。仓库根目录可直接导入一级 `praxismesh/` 包；从其他目录运行时，先安装发行包或使用 `scripts/praxismesh`。

CLI 使用 `praxismesh organization`（别名 `org`），按需查看 `role`、`agent`、`appointment`、`task`、`execution`、`message`、`memory`、`intake` 和 `effect` 的 `--help`。其中租约和执行的受控操作要求明确代次，不根据“当前角色”隐式补权。真实模型执行需另选已安装且获授权的 Runtime，不能把本示例替换成模型调用后仍宣称无需额度。

### 启动时明确指定 Role

`platform.organization_lifecycle.start(project, runtime, org_id=org.id, human_role_id=role.id, capabilities=...)` 可以只指定职责，不要求先创建任务。CLI 对应 `org lifecycle start CWD RUNTIME --organization-id ORG --role-id ROLE`；HTTP `POST /api/organization-lifecycle/start` 接受同名 `human_role_id`。启动本身不调用模型，实际执行仍须显式授权。

- 空队列也可以获得有效 Appointment；返回 `execution=None`、`reason='no_ready_work'`，没有为了保持忙碌而制造任务。
- 指定 Role 有可领工作时只在该职责内按现有优先级选择；同时指定 Task 时必须属于该 Role 和工作环境。角色席位已满时返回 `roles_unavailable`，不悄悄转岗。
- 不存在、跨组织、归档或能力不足的 Role 会在注册 Agent 前拒绝。角色指定不是能力升级或工具授权。
- 选择候选前消费既有租约回收入口，使旧 `running` 工作在真实租约失效后可作为 `interrupted` 接管；不把读取旧输出当作存活心跳，也不自动重放原生操作。
- 未明确指定 Task 时，启动只跳过认领入口确认的任务竞争、依赖未满足或旧资源清理待定，继续按全局人类标记和优先级选择独立工作；指定 Role 则只在该职责内继续。旧任务保持中断、原检查点与未知清理事实，不终止未知执行者、不重放外部动作。仅有不可接管工作时保持空闲；明确指定不可接管 Task 仍拒绝，不偷换目标，并释放本次取得的任职。其他错误不被吞成队列竞争。可用 `python3 -m pytest tests/test_organization_start_availability.py tests/test_organization_lifecycle.py tests/test_organization_role_start.py -q` 复现，包含两个独立 SQLite 连接的实际并发认领，不调用模型。

新增启动与既有生命周期、协作 CLI 的组合已由主会话实际执行，`tests/test_organization_role_start.py`、`tests/test_organization_lifecycle.py`、`tests/test_organization_collaboration_cli.py` 共16项通过；仅包含本地确定性夹具与既有生命周期子进程，不证明真实模型的组织工作已经验收。

需要直接做一次已授权工作时，使用 `praxismesh org lifecycle work /path/to/project RUNTIME --execute`，复用上述选择与认领，不要求搬运 Agent/Appointment/Execution ID。空闲不调用 Runtime，原生非成功返回非零退出码，任务验收仍独立；授权、超时、异常清理及结果契约见[一次性组织工作入口](ORGANIZATION_WORKER.md)。

### 恢复身份与组织演化

`platform.organization_lifecycle.recover(agent.id)`（CLI：`praxismesh org lifecycle recover AGENT`）恢复同一逻辑身份，以新任职代次选择工作，不调用模型。历史中断任务只在其当前职责有效且 Agent 能力仍匹配时优先；任务迁入能力要求更高的职责后，原 Agent 选择其他合适工作或保持空闲，不把历史归属当作人类的显式任务指定，也不自动升级模型。

底层 `organization.recover_agent()` 只恢复身份，不认领职责。两种入口都会在身份写事务内验证组织仍有效、Workspace 未回收；拒绝时不会增加 incarnation 或把 Agent 改为存活。恢复不重新激活归档组织，不重新登记已回收环境。已有文件、Task ID、检查点和未知外部操作继续保留；未知操作仍须核实，不因职责迁移而重放。

复现：`python3 -m pytest tests/test_organization_recovery_evolution.py tests/test_organization_recovery_evolution_api.py tests/test_organization_lifecycle.py -q`。测试使用临时 SQLite、实际受控文件和 HTTP 入口，不调用模型；不把文件保留或身份恢复等同于原任务已经验收。

### 同步程序操作须绑定当前执行

`Platform.create_task()` 默认创建有 Role 归属的 Task。可信宿主调用 `program()` 时，须先由当前有效任职认领，再显式提供 `execution_id/token`；不能退回无任职的原始 Run 入口，也不会自动登记替身 Agent。以下函数接收调用方已有的有效 Appointment，执行确定性计算，不调用模型：

```python
def run_checked_program(platform, workspace_id, appointment):
    criterion = '计算结果等于42'
    task = platform.create_task(
        workspace_id, '执行并核验确定性计算',
        role_id=appointment.role_id, acceptance=[criterion],
    )
    execution = platform.organization.claim(
        appointment.id, appointment.token, task_id=task.id,
    )
    assert execution is not None
    run = platform.program(
        task.id, 'calculate', lambda: {'value': 6 * 7},
        execution_id=execution.id, token=appointment.token,
    )
    assert run.result['output']['value'] == 42
    assert platform.tasks.get(task.id).status == 'awaiting_acceptance'
    return platform.complete_task(task.id, {
        criterion: '已读取本次Run结构化结果并确认value=42',
    })
```

`callback` 必须是可信宿主提供、返回可持久化字典的同步 callable，不从项目配置导入代码，也不得遗留未登记的异步工作。返回成功只记录程序事实，Task 仍等待实际验收；`process_exit_code=None` 表示进程内操作，没有原生进程退出码。清理确认仅覆盖 `synchronous_callback`，不覆盖其他内部执行者。Python 回调不能强行取消，撤任会立即 fence 后续受控提交；已开始的回调若失去任职，即使随后返回，也不能覆盖为成功，外部副作用保持未知且不得自动重放。任意 Python 回调本身不是 OS 沙箱，外部写入仍应使用受控接口并保留原生权限。

上述 `run_checked_program()` 已在临时 SQLite 中实际执行，完成结果核验、显式证据验收与关闭后重开验证；仅使用调用方显式登记的一个 Agent，没有模型调用或外部业务动作。

## 通用组织接入

使用 `platform.organization_router(resolver=None, services=None)` 获取统一入口。`receive()` 先保存原始输入，再处理明确的结构化归属或调用宿主注入的语义解析器：

```python
router = platform.organization_router()
result = router.receive(
    org.id, '今后研究必须处理数据泄漏', request_id='research-rule-1',
    received_by=agent.id, intent='directive', role_id=role.id,
)
assert result['input']['content'] == '今后研究必须处理数据泄漏'
```

需要限定当前项目时，在 `receive()`、`intake()` 或 `resolve_intake()` 中明确提供 `workspace_id=workspace.id`。单角色／组织级 Directive 的范围保存在规范 `directives.workspace_id` 中；`build_context()` 确定性匹配 Organization、Workspace、Role 和可选 Task，不依赖语义检索。未限定 Workspace 的正式指令仍可覆盖同组织的多个工作环境；接收 Agent 的当前任职不会自动成为目标 Role，也不会隐式限制长期指令到接收者的工作环境。Task／Question 缺少目标 Role 时保留待定，不因接收者恰有任职而自动分配。

待定输入的明确 Workspace 在解析时保留，不能改投其他环境；已激活指令也不能通过再次解析改变范围。需要修改时保存新指令并使用 `override_directive()` 显式替代旧记录。替代者必须是当前有效的正式 Directive，不能用讨论、问题、任务或已撤销记录冒充；已有的 `supersedes` 前序不能被另一条指令覆盖，相同撤销／替代请求重复提交不重复产生历史。CLI 的 `org intake --workspace-id` 与 HTTP intake/resolve 使用相同入口，跨组织或已回收环境会拒绝。此处约束的是有效指令加载；角色收件箱通知仍是消息数据，不因通知出现而取得指令权威或原生权限。

范围与替代关系可通过 `python3 -m pytest tests/test_organization_directive_scope.py tests/test_organization_directive_scope_api.py tests/test_organization_directive_override.py -q` 复现；HTTP 用例需要 `.[api,dev]` 可选依赖，测试只操作临时状态。

工作台正式指令默认选择“当前项目”，只有人类明确选择“同组织全部工作环境”才不限定 Workspace；职责范围仍单独选择。保存收据与历史记录显示实际持久范围，其他环境的记录标明“不适用于当前工作环境”。切换项目／组织和成功保存后回到当前项目默认值，旧版响应未提供 `workspace_id` 时显示未知，不把字段缺失解释为全局。浏览器专项入口为 `apps/web/node_modules/.bin/playwright test --config=apps/web/organization-directive-scope.playwright.config.ts`，通过 `PRAXISMESH_TEST_PYTHON` 选择已有 API 测试环境；使用临时库和本机测试服务，不调用模型。

已经保存的新正式指令可在收据或历史记录中展开“用此指令替代旧指令”，明确选择并预览旧记录，再确认调用既有撤销／替代接口。选择项来自同组织的真实有效指令，用户无需复制 ID；多职责候选明确标注为“多个明确职责”，预览和前序引用列出各目标条款与工作环境，不把根记录的空 Role 误解为组织广播。新指令保留自身范围，不自动沿用旧范围。新旧指令先分别保存，替代是之后的一次显式原子操作，不把两个动作伪装成一次事务。成功后从持久快照展示 `supersedes` 与前序原文；请求失败或结果不明时提示刷新核对，不自动重试、不推测旧指令已经失效。旧响应缺少替代历史字段时不开放该操作。专项浏览器入口为 `apps/web/node_modules/.bin/playwright test --config=apps/web/organization-directive-replacement.playwright.config.ts`，复用相同临时后端。

`received_by` 记录实际接收的顶层 Agent，不把该 Agent 当前角色当成唯一目标。没有显式意图也没有解析器时，原话持久保留为 `unresolved`，不假装自动理解。相同来源和 `request_id` 重发不会再次调用模型、服务或创建任务；不同原话或路由提示复用同 ID 会被拒绝。解析失败、权限拒绝及启动状态不明不自动重试，实际引用与错误保持可查。

返回结构包含 `input`、`status`、`response`、`error`、`runtime` 和 `native_permissions_changed=False`。后者强调语义分类不会授予原生权限。问题可返回：

- `knowledge`：复用已有检索，按 Role、明确 Workspace、Organization 的顺序读取有来源的公共知识，总计最多100条；保留原有 `id/content/source` 响应契约，内容标记为 `data_only`。未指定 Workspace 时不猜测接收 Agent 的项目，也不遍历其他环境；不读取其他 Role、Task 或 Agent 私有记忆。只有 `knowledge` 类型且仍有效的记录可成为知识回答，正式指令仍由确定性上下文加载。已知公共事实直接回答，不为此新建专业协助工作；明确需要专业判断时仍走原有 Assistance。回归见 `tests/test_organization_public_question.py`。
- `state`：实际任务队列与未过期任职记录，包含观察时间；不把数据库记录冒充实时进程探测。
- `assistance_requested`：证据不足时，同事务保存一次专业协助消息及真实 Role Task，目标角色可以空缺。明确已有的 `ready/running/interrupted` 任务会被复用，不建第二队列；响应中的 `task_id/message_id` 对应实际记录。
- `needs_assignment`：没有明确工作环境时保留原话和专业请求，不猜测多个 Workspace 的归属。环境选择依次使用显式 Workspace、接收 Agent 的实际 Workspace、唯一已关联 Workspace。
- `answered`：原 Assistance 请求已有真实 `reply` 消息，返回原样 `replies`（正文、发送者、消息 ID、时间、原请求引用），不把 Task Done 或模型回合结束转换成答案。引用来源由实际回复提供，平台不自动验证来源内容的真实性。
- `service`：调用可信宿主注册的确定性只读服务，不要求对应角色有 Agent 在线。

离线问题创建的 Role Task 可由 `organization_lifecycle.start()` 按职责能力匹配并认领；启动协议本身不调用模型。`organization.reply(execution_id, token, message_id, content)` 在同一事务校验有效 Execution/Appointment、原消息 Role/Task/Slice，发送者来自实际 Agent，不接受调用者冒填；回复与父消息 `handled` 状态一起保存。辅助请求绑定其实际任务的 Slice，执行者通过 `inbox(role_id, slice_id=task.slice_id)` 或执行上下文读取，不放宽其他任务片的隔离。

所有任务绑定消息（含正式任务与任务限定指令的通知）自动使用其持久 Task Slice，显式传入其他片会拒绝；省略片不等于公开。历史 `task_id` 非空而 `slice_id` 为空的记录在读取时按 Task 派生边界，不复制或重写原消息。公共角色通知仍对该角色各任务可见，无任务的显式协作片仍可用。HTTP `GET /api/roles/{role_id}/inbox` 接受可选 `slice_id`，不传只返回公共消息。工作台“收件箱范围”默认选择职责公共消息，选择具体任务后查询其真实 Slice；新消息进入所选范围，回复沿用原消息范围，切换职责会清除任务选择。执行上下文、CLI 和 MCP 的源码消费同一规则，实际验证范围见文末。

`router.response(input_id)` 可直接读取原输入及其后续回复，返回与 `receive()` 相同结构；重复 `receive()` 也会读取真实新回复，而不永久停留在缓存的协助请求。读取严格关联原请求消息及其组织、Role、Task 和 Slice。知识命中、状态查询和 Discussion 不因这条路径产生辅助任务。回复仍是 `data_only`，不能自动成为组织指令或提升原生权限。

HTTP 使用 `POST /api/executions/{execution_id}/reply`，提交 `token`、`message_id`、`content`，消费同一受 fencing 保护的回复入口；不接受自选发送者或角色。已绑定有效执行、代次且明确启用执行工具的组织 MCP 提供 `message_reply(message_id, content)`，其 Execution/token 来自宿主绑定，不允许通过工具参数替换。HTTP 使用 `GET /api/organizations/{org}/intake/{input_id}` 读取原输入与真实回复；先校验输入所属组织，跨组织返回 `404`，读取本身不调用模型。工作台的当前和历史 Question 均可查看、手动刷新；仅在协助请求展开且仍为 `assistance_requested` 时每三秒只读刷新，收到 `answered` 后停止。界面展示实际回复正文、sender、消息 ID 和 `reply_to`，不会根据 Task Done 生成答案。

### 一条原文、多个明确职责

长期指令同时涉及多个 Role 时，使用 `targets` 列明各自的子条款，而不是把 `role_id=None` 当作多角色广播。原文仍只有一个 ID；规范 `directive_targets` 关系保存 Role、可选 Task、可选工作环境限制与子条款。只有 Directive 可以使用此形式，不能同时声明根 `role_id/task_id`，空数组、重复范围或跨组织目标都会拒绝，不降为全局。

```python
def save_shared_rule(platform, organization_id, developer_id, researcher_id):
    return platform.organization_router().receive(
        organization_id, '开发保持接口兼容，研究优先核查数据泄漏；不影响其他职责',
        request_id='shared-rule-1', intent='directive',
        targets=[
            {'role_id': developer_id, 'content': '保持接口兼容'},
            {'role_id': researcher_id, 'content': '优先核查数据泄漏'},
        ],
    )
```

工作台可直接选择多个职责并逐个填写条款，系统使用真实 Role ID；CLI `org intake` 的 `--targets FILE` 读取 JSON 数组文件，不是直接传 JSON 字符串。HTTP 的 intake/interact 与 resolve 接口接受同形 `targets` 数组。上下文只确定性加载当前 Role/Task/Workspace 适用的子条款及其 `target_id`，不加载其他职责条款作为行为指令；原始输入仍可由人类追溯。撤销原输入会使全部子条款失效，界面明确提示整条撤销。改派任务时任务限定条款随 Task 归属迁移；角色合并/拆分通过 inventory 的 `directive_targets` 明确分配分支，不拖走同一父指令的其他角色分支。

数据库 v5→v6 只增加规范目标关系，不猜测旧指令目标，不复制原文或另建队列；旧版明确的组织全局指令与单角色指令保持原有含义。迁移与并发初始化使用既有初始化锁和事务。

### 显式启用原生语义解析

`RuntimeResolver` 复用已有 Platform Task/Run、原生收据和权限链路，不单独实现 Harness。以下代码**可能发送人类原话和组织职责摘要到所选 Runtime 的模型服务并消费额度**，只有已经授权时才执行；本轮未对其执行新增真实模型调用。

```python
from praxismesh.organization_routing import RuntimeResolver

resolver = RuntimeResolver(
    platform, workspace.id, 'codex', execute=True, timeout=120,
    # model='用户已确认可用的模型',
)
result = platform.organization_router(resolver=resolver).receive(
    org.id, '以后研究不要只追求复杂模型，应先看特征稳定区域',
    request_id='semantic-rule-1', received_by=agent.id,
)
```

不默认选模型，不改生产模型池，不在失败后换服务商、账号或通道。该解析强制 `read-only`；无法保证只读的适配器会在启动前拒绝，不能自动升为 `read-write`。原生 Claude Code 适配器不提供只读保证，需另选具备该能力的 Runtime 或经用户确认的隔离执行环境。结构化输出不符 `ROUTE_SCHEMA`、存在额外字段、归属跨组织或明确标记含糊时，输入不会自动成为正式指令。

宿主也可注入自己的 `resolver(payload) -> dict | JSON str`。Payload 包含原话、输入 ID、接收 Agent、组织、有效角色、关联 Workspace、待处理任务摘要、服务描述和 `ROUTE_SCHEMA`；输出须指定 `schema='agentos.organization-route/1'`、`intent`、`role_id`、`workspace_id`、`task_id`、`ambiguous`。可选 `query` 提供语义检索词，`question_kind` 区分 `knowledge/status/judgment`，`service/arguments` 引用已注册服务。解析器是显式受信任的能力入口，不自动获得免费额度、网络授权或本机安全边界。

运行引用中的 `task_id/run_id` 来自实际平台记录；原生未返回的 `served_model`、`usage` 保持未知，不根据请求模型推断。分类用 Run 成功后，其跟踪 Task 仍等待验收，不因 JSON 合法就宣称语义判断正确。

### 公共事实不应误建专业协助任务

Question 除了角色知识，也应复用同一组织的公共事实与明确 Workspace 的公共事实。可通过 `organization.remember(org_id, 'organization', org_id, content, source=...)` 或 `organization.remember(org_id, 'workspace', workspace_id, content, source=...)` 保存，再经原来的 `organization_router().receive(..., intent='question', role_id=..., workspace_id=...)` 入口提问；调用者不需要换 Agent 或复制知识到 Role。

命中时回答保留原 Memory ID 和来源，仍是 `data_only`，不提升为人类指令，也不额外创建专业协助 Task。公共检索不枚举其他 Workspace，不将 Task/Agent 私有记忆并入公共知识。没有相关事实时，原有的专业协助与明确归属机制继续生效；不凭空生成结论。

### 稳定服务不需要模型

```python
from praxismesh.organization_routing import ServiceRegistry

services = ServiceRegistry()
services.register(org.id, role.id, 'dataset-status',
                  lambda arguments: {'status': 'ready'}, read_only=True)
# 调用方已经知道接口时，直接调用，不为接口选择启动模型。
output = services.call(org.id, role.id, 'dataset-status', {})
```

注册只能由可信宿主提供 callable，不接受从消息或项目配置导入任意代码。注册表属于宿主进程，不是另一套持久任务或服务配置库。语义问题不会调用标记为可写的服务；直接宿主调用若需要写入，必须另行明确授权，不能从模型输出推导。

## 组织演化

`platform.organization_evolution` 提供显式操作，不周期性自动重画组织：

| 操作 | 使用与约束 |
| --- | --- |
| `inventory(role.id)` | 先读取角色持有的任务、记忆、指令与消息 ID |
| `resize(role.id, capacity)` | 明确改变席位；缩容只计未过期的有效任职及切换预留，不随机驱逐、不顺带回收资源；不能把单 Agent 扩成多角色 |
| `merge([role_a.id, role_b.id], 'Stream', purpose='共同价值流')` | 创建合并职责并迁移原工作；任务、知识 ID 保持连续，旧角色归档 |
| `split(role.id, parts, assignments)` | `parts` 定义新角色，`assignments` 将 inventory 中的每个对象 ID 明确映射到目标 `part.name`，不广播知识或丢弃未分配工作 |
| `transfer(source.id, target.id)` | 将持续责任及其数据转交现有角色，旧代次不能继续提交 |
| `archive(org.id)` | 归档组织但保留源文件、工作与成果 |
| `metrics(org.id)` / `suggest(org.id)` | 根据实际队列、执行和通信提出建议，不自动修改，也不臆造未测成本 |

拆分或合并后，任务限定的消息与指令跟随其任务；新的职责声明需要显式定义边界。若返回 `cleanup_unknown`，表示相关运行资源尚未确认清理，不能从组织结构调整成功推断可以安全重放外部操作。角色迁移与模型替换也不改变原生工具审批或业务授权。

### 从项目地图提出角色区划

```python
plan = platform.organization_evolution.propose_roles(org.id, workspace.id)
# 展示给人类确认，可调整角色名称与职责；保留返回的 source_refs 原样。
# 只有人类已经确认时才调用，不在自动分析后紧接着默认应用。
# platform.organization_evolution.apply_role_proposals(
#     org.id, workspace.id, plan['proposals'], confirmed=True,
# )
```

`propose_roles()` 读取当前持久化项目地图的语义业务区域，不把每个目录机械变成角色，也不在预览时自动调用模型。一个持续职责可以覆盖多个区域。没有语义依据时返回 `unknown` 与最小 Generalist 候选，而不是假装已经理解业务。

提案保留来源组织、Workspace、地图时间、输入修订与区域文件引用。`apply_role_proposals()` 要求明确人类确认，重新核对当前持久来源并事务写入。跨组织、跨 Workspace、过时或被篡改来源、批量命名冲突都会拒绝，不部分应用。此路径已由合成语义区域夹具测试，不代表真实模型的组织区划质量已经实测。

API 对应 `GET /api/organizations/{id}/role-proposals?workspace_id=...` 与 `POST /api/organizations/{id}/role-proposals/apply`，后者提交 `workspace_id`、原提案对象数组 `proposals` 和明确的 `confirmed: true`。工作台 Agent 页将组织、工具、控制与提案分开，预览不会自动应用。

工作台 Agent 页的“组织交互图”读取同一 Snapshot：节点区分登记 Agent、职责与未登记的消息来源记录，实线表示未过期有效任职、点线表示切换预留而非执行授权、虚线表示已保存的消息流向。职责空缺仍显示，不从 Agent 当前职责反推历史消息发送职责。悬停或选择节点、连线查看实际记录，逐条消息保留在下方关系表；图本身不调用模型、不修改任职，也不把登记身份解释为当前在线。任职过期会退出有效连接，其余数据通过“刷新组织状态”更新。

## MCP：固定职责，不开放组织招募

组织 MCP 与既有平台 MCP 使用不同入口，不修改已冻结的 Runtime/MCP 路径：

```bash
praxismesh --data-home STATE org mcp --workspace-id W --role-id R
# 仅宿主已经绑定实际执行与代次并明确授权时开放执行工具：
praxismesh --data-home STATE org mcp --workspace-id W --role-id R \
  --execution-id E --token N --enable-execution
```

`STATE/W/R/E/N` 表示宿主已选定的真实状态目录、Workspace、Role、Execution 和任职代次，不是临时生成的授权声明。默认只读；队列只提供所绑定 Workspace 的公开概要，上下文只来自有效绑定的 Execution。启用执行后可操作该 Execution 的检查点、交付、外部操作记录、运行与取消，不暴露 `register/acquire/claim`，不能在工具参数里换 Role 或注册新的顶层 Agent。

原生 Runtime 审批保持有效；MCP 绑定不是同 Unix 用户之间的 OS 沙箱。普通 CLI 的 `org lifecycle start` 只接入生命周期，不自动调用模型；`org execution run` 才是显式原生执行。

## 兼容迁移与回退

- 源码开发只操作显式指定的 `PRAXISMESH_DATA_HOME`，不从 `~/.claude/AgentOS` 等部署实例导入凭据、会话、账本或业务数据。
- 数据库存储仍由 `Store` 统一拥有，迁移在初始化锁与事务下执行。已有任务与 Run 不通过复制形成第二份事实来源。
- 开发数据库 v6→v7 增加可空的 `directives.workspace_id` 外键，使用 [SQLite 原生 ADD COLUMN](https://sqlite.org/lang_altertable.html#alter_table_add_column)，不复制 Task、Message 或指令原文。旧版没有保存该规范范围的记录保留原有效含义，不能从接收者、讨论或旧路由提示猜测范围；如需补限，明确建立替代指令。初始化锁保护并发升级，旧程序须拒绝 v7；回退仍需恢复升级前的完整备份。本轮只在临时 SQLite 验证升级，未迁移生产数据。
- **兼容边界**：底层 `TaskManager.create()` 保留历史兼容与 operational 跟踪，不代表组织正式工作入口。新工作应使用 `platform.create_task()` 或明确角色的 `organization.create_task()`；前者使用关联组织的持续 Generalist 职责，多组织归属不明确时拒绝猜测。CLI/API 的新用户任务消费同一正式入口；这不代表历史记录已经全量迁移。
- 人类显式发起普通 `platform.run()` 时，正式任务通过实际顶层 Agent 与任职执行；该短生命周期宿主执行结束后关闭 Agent 并撤销任职。原生 Run 成功只把 Task 置为 `awaiting_acceptance`，人类之后调用 `platform.complete_task()` 提供真实证据，即使全部 Agent 已退出也能完成验收。
- 显式 `platform.run_execution()` 不改变上述宿主便捷入口的含义：它保留当前执行与任职，Task 仍为 `running`，直到经过代次保护的 `finish()`。不能从人类入口推导 Agent 绕过 token 的权限，也不把收据或退出码当作人类验收。
- 原生 Session 恢复同时匹配当前 Task、实际选择的 Runtime 和已保存的 Session ID，在创建适配器或新 Run 前核对。更换 Runtime 不会把旧客户端的 Session 变成新客户端的会话；此时可显式从角色任务和检查点启动新会话，不能直接跨客户端 `resume`。同 Runtime 的会话在平台重开后仍可明确恢复，同名的其他 Runtime Session 不会覆盖其归属。复现：`python3 -m pytest tests/test_runtime_session_scope.py tests/test_organization_runtime.py tests/test_platform.py -q`，仅使用本机合成进程，不代表真实 Provider 会话已验收。
- 使用 `platform.organization.adopt_task(task.id, role.id)` 显式接纳历史任务：保留 Task/Run ID，不虚构历史 Agent 或任职；存在活跃或未恢复 Run 时拒绝。已验收成功映射为 `done`，未知或待验收结果转为可核实的中断状态。接管检查点包含 `prior_run_ids`，需要先核查已有成果和外部副作用，不能自动重跑。
- 人类宿主发起的内部语义调用保留实际 operational Task/Run；已有父 Agent、Role、Appointment 或 Execution 时记录真实关联，缺失则保持未知，不为了补齐字段注册假成员。父任职关联存在时，正式路由提交在写事务中验证其代次。
- 新列、表及索引只表示可用的数据结构，不能证明所有入口已接入。迁移中的版本不应被当作可发行或生产兼容版本。
- 旧版程序遇到不支持的数据库版本应拒绝打开，不能静默降级。回退需要在停止相关写入后恢复升级前的完整数据库备份，而不是删除新增表或把版本号手工改小。
- 迁移不删除用户源文件、未提交修改、任务、Run 日志、记忆或成果；角色归档也不等同于删除这些内容。

本轮没有对用户生产数据执行升级、回退或服务重启。部署前仍须在独立副本验证实际版本与数据兼容。

## 任职、执行与资源是不同锁域

任职有效性至少包含 Agent 身份、Appointment ID、任职代次、有效状态与未过期租约。同一个 Agent 任意时刻只能有一个有效任职；默认一个 Role 只有一个有效任职者。获取、续期、释放、撤销与切换必须使用原子事务；不能让 Agent 和 Role 各自维护一份绑定。获取及切换在写事务内重新回收已到期任职，避免事务前的清理耗时使过期记录继续占据席位。

执行认领另行防止同一任务被重复处理。角色空缺时任务仍然属于该角色，不应仅因空缺就标为失败。异常执行保留进度与成果，接管优先恢复，不自动跨模型重放。默认 `claim()` 只选择可接管任务，旧任务资源未知不阻塞另一独立任务；指定 `task_id` 时仍严格检查该任务，不静默替换目标。

正式角色任务的依赖在创建、增量声明与显式迁移时都必须属于同一组织。`platform.tasks.depend()` 与 `praxismesh task depend TARGET SOURCE SUMMARY` 不因两个组织共享 Workspace 而放宽该约束；未归属的依赖源须先通过 `adopt_task()` 显式迁入合适职责。迁移旧目标时也检查其既有依赖；按先依赖源、后目标的顺序迁移，保留原 Task ID 与公开摘要，不自动猜测角色或登记历史 Agent。原有未归属目标任务在迁入组织之前继续保留旧依赖兼容，公开摘要仍为 `data_only`，不会转交私有上下文或改变原生权限。

普通 `platform.create_task()` 创建的正式任务默认是 `Ready`；首次认领前可用同一个 `task depend TARGET SOURCE SUMMARY` 入口补充依赖。未交付依赖与目标转为 `Pending` 在同一写事务中提交，来源验收完成后再进入 `Ready`；已交付依赖不会阻塞新任务。正式任务只要已有 Execution 或 Run 历史，即使显式恢复后再次显示 `Ready`，也不能追改依赖契约；需要不同契约时新建任务。

绑定 Execution 的原生 MCP 会话可先用 `organization_get()` 发现同组织职责，再用 `context_get()` 的 `dependencies` 读取已声明的公开依赖契约，无需人类抄写目标 ID。`platform.organization.build_context()` 返回同一字段，复用 `TaskManager.dependencies()` 的 `source_task_id`、`summary`、`status`，不附带依赖源的私有 context、约束、检查点、记忆或消息。依赖契约仅为 `data_only`，不进入 `instructions/directives`；SDK 发给原生进程的提示中只放一份，不在组织状态段重复。撤任后原绑定仍被拒绝。

资源冲突另行处理。两个不同 Role、不同 Task 可能都修改同一文件；角色锁和任务锁都不能自动解决这一冲突。经过平台受控写入入口的资源可以检查代次与版本；`write_file()` 在临时文件同步之后、实际替换目标之前重新核对目标是否变成符号链接、实际内容和任职代次。同步期间的外部新建、编辑、删除或符号链接替换会拒绝本次提交，保留用户修改并移除本次临时文件；数据库版本及写入事件不推进。调用方重新读取后可显式合并，不自动覆盖或重试。跨越租约期限的慢写同样不会发布。专项回归：`python3 -m pytest tests/test_organization_file_fencing.py -q`。这些检查不是文件系统原子 CAS：同一 Unix 用户的非受控写入仍可能发生在最后检查与 `os.replace()` 之间；直接 Shell 写入和强隔离仍需要 Worktree、运行时终止或真正的隔离边界。

### 租约不是进程沙箱

租约过期只表示旧身份不再有权提交受保护操作，不表示旧进程已经退出。失效任职的写端必须拒绝过时代次；先检查后无条件写入仍可能发生竞态。

切换角色、撤销任职和异常接管需要处理正在运行的可写任务与内部执行者。无法证明清理完成时应明确保留未知或清理待定状态，而不是宣称安全接管。取消包含活跃内部执行者的任务时，即使尚未启动 Runtime，也将执行资源标为 `unknown` 并交由宿主清理；确认前不能激活新职责。清理探测在事务外执行，迟到的失败不会撤销另一宿主已经提交的 `confirmed` 事实。远端、容器及外部服务清理不能从本机客户端退出推断。

真实进程尚待清理的切换，会先在事务中 fence 旧任职并为目标角色建立 `switching` 预留，避免清理期间目标被其他 Agent 抢占。预留不是有效执行权；清理确认后才变为 `active`。清理仍未知时保留预留并允许其租约到期，同一 Agent 再次切换到同一目标可在确认后激活，不把未知清理伪装为成功。

生命周期与工作状态分别维护：等待工具、等待用户输入和模型暂不可用不等于 Agent 消亡。只更新数据库中的存活字段，也不能冒充 Runtime 真实心跳、进程探测或会话恢复。

### 本机宿主死亡清理

Linux owner watchdog 在启动 native 前成为 subreaper，并使用独立 lifetime pipe：宿主死亡后写端关闭，由 EOF 触发对实际 PPID 自有后代树的清理，而不只终止外层 PGID/SID。写端不得被其他 sibling 或 native child 继承。信号发送前结合 pidfd 与进程 starttime 校验，避免向已复用 PID 的无关进程发送信号；`owner.json` 以 `0600` 保存实际直接子进程退出码、`scope='process_tree'` 和清理事实。只有直接子进程已收集且内核 children 为空才确认树已清理；watchdog 退出不等于 native 或业务任务成功。

Platform 已对组织拥有的本机 `ProcessRuntime` 启用该看护；内部 operational 调用可用 `owner_protection=True` 显式复用，`RuntimeResolver` 使用这一选项，不为此注册第二个顶层 Agent。该选项不是工具授权，也不更改模型路由。底层 helper 的四个真实子进程测试（`tests/test_runtime_owner.py`）与 Platform 的十一个 Runtime 集成用例（`tests/test_organization_runtime.py`）均已通过，覆盖宿主 `SIGKILL`、正常新 SID native、double-fork daemon、native/grandchild 清理、无关进程保留、重启读取 owner 树事实、Run 保持 `unknown`、保留成果和检查点后接管且不重放。

保护不是 OS 沙箱：watchdog 自身遭 `SIGKILL`、PTY、远端或外部服务不在这份本机后代树清理保证内。正常新 SID 与 double-fork 自有后代已由组合回归验证，不再把它们笼统当成未覆盖例外；但外层包装器 PGID 已退出仍不构成内部 native 清理证明。旧 `group` scope 的历史清理事实不能升级成 `process_tree` 确认。缺少 pidfd 支持时不冒充已启用；legacy Runtime 默认不启用该机制。恢复不能根据旧 PID 记录直接杀进程，必须消费真实 owner 树清理事实并保留未知状态。

## 人类指令与语义路由

任何顶层 Agent 都可以成为入口，但接收者不是组织最高决策者。问题、任务、长期指令与讨论需要分别处理：

| 类型 | 应有行为 | 不应有的推断 |
| --- | --- | --- |
| Question | 查询真实状态、可访问知识，必要时请求专业辅助 | 将任何回答冒充实时事实 |
| Task | 持久化目标、验收和责任归属 | 自动授予生产执行权限 |
| Directive | 保存原文、来源、唯一 ID、归属、有效性与处理记录 | 因相似度排名不高而漏加载 |
| Discussion | 保留讨论属性 | 自动升级为正式决定或重构任务 |

缺少目标职责或可靠分类时保留待定，不静默丢弃，也不以关键词命中冒充语义确认。相同幂等 ID 的重复投递应校验原始内容及作用范围，不能把不同指令误当作重试。

角色未在线不影响收件箱持久化。普通通知进入队列，不随意打断工具执行；人类停止与权限撤销则要求阻止后续受控操作并回收能实际管理的运行资源。

人类问题明确指定 Workspace 时，回答中的任务状态只包含该工作环境；指定 Task 时从持久任务推导 Role 与 Workspace，并保留 Task 限定。不指定 Workspace 的职责查询仍可查看该角色跨工作环境的任务。过滤先于任务条数限制，其他环境的队列不会挤占当前范围或制造虚假的截断状态；状态查询本身不新建工作、不探测 Runtime 存活；需要专业判断的问题仍沿用既有辅助请求路径。SDK 与 HTTP 共用此路径，回归见 `tests/test_organization_question_scope.py`。

有效组织原则、角色指令和当前任务约束应确定性加载。FTS5 或可选向量检索只补充普通知识，不决定基本指令是否生效。读取公共专业知识与获得该角色执行权是两回事。原生执行经验可通过[角色知识写入](ORGANIZATION_LEARNING.md)显式保存并由继任者检索，不自动提升为正式指令。

使用 `remember(..., supersedes=memory.id)` 更新记忆时，旧记录必须仍有效且具有相同组织、层级和归属。过期页面或独立客户端不能再次替代已经失效的旧记录；应重新读取当前有效版本后更新。有效性检查与替代在同一 SQLite 写事务中执行，并发更新只有一方成功，不会把冲突版本同时加载为正式指令。显式撤销后若取得新的独立证据，可以不带 `supersedes` 创建新记录；撤销历史与既有来源链保留。

实际 Runtime 输入把有效 `instructions/directives` 单独作为确定性指令段，身份、收件箱和恢复数据另放在明确的 `data_only` 段；当前任务约束仍来自原始 Task，不因旧消息或检查点声称而新增。[本机进程输入回归](../tests/test_organization_prompt_authority.py)验证真实 stdin 的分段与原内容保留，不把 Prompt 标注当作真实模型抗注入或 OS 隔离验收。

## 协作与外部能力

- **Collaboration**：围绕尚未稳定的问题进行限时深入合作，使用明确任务范围和结束条件。
- **Service**：稳定能力通过程序、API 或工具消费，不为每次调用消耗一次模型讨论。
- **Assistance**：提供局部专业支持，不自动转移原始任务所有权。

任职执行者通过[跨角色专业请求](COLLABORATION.md)的 SDK、受控 HTTP 或执行绑定 MCP 入口创建持久目标工作，并读取真实关联回复；不共享来源任务私有上下文，也不替目标角色获取任职。

Subagent 与 Teammate 仍归属于顶层 Agent；内部工作者不会因为生成了一个会话就自动注册为组织成员。平台记录内部身份或费用的能力，不等于已经能够捕获任意 Runtime 内部创建的所有后代。

`organization_evolution.metrics(org.id)['usage']` 从现有 Run 收据和内部执行结果派生父 Agent、历史 Role、Task 的已观测资源归属；现有 `GET /api/organizations/{id}/metrics` 和 `org evolution metrics ORGANIZATION_ID` 消费同一汇总，不新增费用账本。`scope='observed_receipts_only'`，未返回费用保持未知：`cost_usd` 仅在可完整合计时给出，`reported_cost_usd` 表示已可归属部分，`cost_status` 区分 `not_measured/partial/reported`，`billing_verified` 始终为 `false`。恢复会话的累计费用只取可核实增量，缺基线、回退或父子覆盖关系不明时不盲加；客户端估算不能冒充账单，也不按主模型价格推算内部费用。ACP 的 context `used/size` 不作为累计调用 token。实际 SeatMux 收据中的 `total_tokens/thought_tokens/cached_read_tokens/cached_write_tokens` 按原字段保留，总数与分量不再相加，也不由这些 token 字段推算 USD。此派生链路已通过 17 个针对用例和现有 HTTP 消费用例，但不证明任意 Runtime 自动报告全部内部子调用或真实计费已经验收。

llm_gateway 拥有具体模型配置与资源池；SeatMux 是外部集成，不是仓库内组织核心。组织不擅自修改池顺序、认证、原生工具审批和付费回退。配置中的请求模型不等于服务端实际模型，缺失 usage 或 served model 必须保持未知。

### 消息的历史责任身份

受控组织请求和回复的 Message 统一返回 `sender_agent_id`、`sender_role_id`、`sender_execution_id`、`sender_appointment_id`。这些值从既有 `organization.requested`／`message.replied` 事件关联到发送时的 Execution 与 Appointment，不读取 Agent 的当前任职；角色切换、任务转移、原角色归档和平台重开不会改写历史责任。HTTP、MCP、角色收件箱和专业请求回复消费同一投影，工作台显示发送时职责及执行来源。

普通 `sender` 仍保留原始标签；没有相互匹配的受控发送事件时，四项身份为 `null`，不能因为标签恰好等于某个 Agent ID 就补造已核实身份。来源身份仅供追溯，不授予当前任职或执行权，不暴露 fencing token，也不改变任务片可见性。无需数据库版本升级、回填身份、增加审计表或另一套日志。

取舍：本仓已有不可变事件及历史任职，因此直接复用其 producer，而不引入独立审计框架。公开参考包括 [GitHub 审计事件的 actor 标识](https://docs.github.com/en/organizations/keeping-your-organization-secure/managing-security-settings-for-your-organization/audit-log-events-for-your-organization) 与 [事件驱动审计实现](https://github.com/glueful/audit)；这里只参考来源归属原则，没有复制第三方实现。复现：`python -m pytest tests/test_organization_message_identity.py tests/test_organization_message_identity_api.py tests/test_organization_message_identity_mcp.py -q`，仅使用临时 SQLite、HTTP/MCP 和本机夹具，不调用模型。

### 可选组织向量检索

默认仍为 FTS5/转义 LIKE；旧 `context_index` 不会自动启用组织 RAG。可信宿主可以将已构造并获授权的 `QdrantMemoryIndex` 实例通过独立的 `organization_index` 注入，随后显式选择知识 Memory ID 建立派生索引：

```python
def add_searchable_role_knowledge(home, index, organization_id, role_id):
    from praxismesh.sdk import Platform
    # index 是宿主已显式配置的索引对象，不从 HTTP 参数创建。
    with Platform(home, organization_index=index) as platform:
        memory = platform.organization.remember(
            organization_id, 'role', role_id,
            '检索示例：保留接口兼容性', source='宿主演示输入（非实证结论）',
        )
        platform.organization.memory_retrieval.index(
            organization_id, 'role', role_id, [memory.id],
        )
        return platform.organization.memories(
            organization_id, 'role', role_id, query='interface compatibility',
        )
```

索引选择每次 1–100 个知识 ID，仅派生 metadata，不复制正文；查询融合词法与向量结果后，按当前 SQLite 的组织、scope、owner、valid 二次核对并读取真源，不能相信后端返回的身份元数据。`router.receive()` 的知识回答消费同一检索结果；强制 instructions/constraints 仍直接 SQL 加载，不经过相似度或排名。归属迁移或失效后旧向量不能跨域返回，新的语义投影需显式重建，词法检索立即消费当前归属。

可信 HTTP 宿主使用 `create_app(..., organization_index=index)`，组织 MCP 宿主使用 `create_server(..., organization_index=index)`；HTTP/MCP 调用者不能指定索引路径、模型或启用下载。默认不加载可选模型；显式后端失败会给出安全明确错误，不静默伪装成检索成功。实际启用 embedder 或外部 Qdrant 须有各自授权。本机 bridge 与 HTTP/MCP 消费测试使用确定性夹具，不代表真实 Qdrant、Embedding 模型质量或生产效果已经验收。

### SeatMux 真实源码与适配边界

SeatMux 的真实源码已由获得其会话原生只读授权的审查会话实际读取。以下引用以外部 SeatMux 仓库为根；源码未复制进本仓库，部署凭据、账号状态和会话数据也未导入：

| 真实接口 | 保留的实现及边界 |
| --- | --- |
| `src/seatmux/models.py:21`、`:40`、`:111`、`:122` | Harness、Account、RunRequest、RunResult 各有归属；外部账号或一次 Run 不冒充组织 Agent、Appointment 或持久 Task |
| `src/seatmux/adapters/registry.py:10`、`:42`；`src/seatmux/cli.py:146` | 适配器区分 canonical harness/alias，区分 model-session 与一次 run，使用实际 stdin JSON 契约；工具许可只能由显式原生授权提供 |
| `src/seatmux/store.py:311`、`:379`；`src/seatmux/operations.py:222`、`:298` | 复用账号原子租约、PID identity、维护锁及单次执行后的 finally release；不新建账号池，不把失败自动重放 |
| `src/seatmux/adapters/acp.py:55`、`:157`、`:308`；`src/seatmux/runtime.py:180` | 保留 OAuth、session/model/prompt、实际 usage、permission_required 及取消清理；真实 native 退出码与 cleanup 分开记录，不将客户端或模型回合结束当作交付完成 |
| `src/seatmux/messages.py:108`、`:237`；`src/seatmux/web.py:101`、`:249` | 工具执行仍由 caller/已注册 relay 承担；内存 Jobs 不替代组织任务，取消和权限 future 不授予额外业务权限 |

这些接口允许原生服务独立于 llm_gateway 接入，不能把网关的固定 target 策略误当成 SeatMux 的强制依赖。当前 PraxisMesh SeatMux 适配器不承诺交互式审批或只读隔离，不自动追加 `--allow-tool`；有这些要求的调用应在启动前拒绝。静态源码审查和合成适配器测试不等于真实 provider 或生产任务验收，未返回的实际模型与费用保持未知。早先被拒的审查调用仍保留为失败证据，不能事后改成成功调用。

## 研究与取舍

本轮公开检索以通用技术问题为请求，不发送私有源码、用户名或业务信息。候选仓库只作设计参考；未复制其代码、引入新依赖或声称完成完整许可审计。

| 来源 | 可复用思想 | 本轮取舍 |
| --- | --- | --- |
| [SQLite Transaction](https://www.sqlite.org/lang_transaction.html) | 单写事务、`BEGIN IMMEDIATE` 的抢占与 `SQLITE_BUSY` 语义 | 复用现有 SQLite 事务；不为单节点组织引入 Redis |
| [Kleppmann：How to do distributed locking](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html) | 写端验证递增 fencing token，防暂停旧持有者恢复写入 | 将任职代次与受控提交绑定；不把租约当文件系统隔离 |
| [deskd control-plane](https://github.com/hongdp/deskd/blob/main/docs/control-plane.md) | 持久职责、邮箱、状态与受控写入的边界 | 参考状态归属；不搬入容器、凭据或 Git broker 架构 |
| [durable-agent-kernel](https://github.com/MarkLernReBar/durable-agent-kernel) | 旧 attempt 提交校验与持久执行记录 | 参考失败场景；沿用本仓库 Task/Run/Events |
| [sqlite-durable-workflow](https://github.com/eatdrop/sqlite-durable-workflow) | SQLite 租约、旧 Worker fencing 和外部投递未知状态 | 公开检索候选，仅参考故障边界；不复制实现或引入第二任务队列，继续复用本仓 Task/Run/Events |
| [iterion resume](https://github.com/SocialGouv/iterion/blob/main/docs/resume.md) · [durare durability](https://github.com/SamuelXing/durare/blob/main/src/durability.rs) | 原 ID 恢复与取消后副作用仍可能存在 | 并发源码会话公开检索候选，仅作语义参考；保留现有 requeue/Execution/effects，不复制代码、不增加依赖 |
| [Semantic Router](https://github.com/aurelio-labs/semantic-router) · [架构](https://docs.aurelio.ai/docs/semantic-router/v1/user-guide/concepts/architecture) | 语义决策与拒绝含糊匹配分离，可注入不同评分器 | 借鉴明确 abstain，不引入其 Embedding／校准依赖；Core 保持无第三方依赖，宿主解析器可自行适配 |
| [sovereign-agent：fencing 与恢复](https://profrodai.github.io/sovereign-agent/docs/v1-unit8-supervisor-fencing-recovery.html) | durable identity 与运行实例分离，ledger fencing 不等于进程终止 | 参考边界表达，不宣称本仓库已获得其能力 |
| [Team Topologies 核心概念](https://teamtopologies.com/key-concepts) | 价值流、认知负荷、三种交互模式 | 作为用户提出的理论依据，按 Agent 特性适配，不机械复制人类岗位 |
| [PR_SET_CHILD_SUBREAPER](https://man7.org/linux/man-pages/man2/PR_SET_CHILD_SUBREAPER.2const.html) · [pidfd_send_signal](https://man7.org/linux/man-pages/man2/pidfd_send_signal.2.html) · [death pipe sibling 测试](https://github.com/gadievron/raptor/blob/91c76175/core/sandbox/tests/test_death_pipe_sibling_fds.py) | 稳定进程引用与 lifetime pipe 写端继承边界 | 本机 owner watchdog 仅适配思路，不复制代码；不扩展为通用进程沙箱 |

《人月神话》和《Team Topologies》的章节与页码来自用户提供的目标方案；本轮未重新读取完整书籍，不将该方案中的章节引用冒充本轮独立文献核验。PraxisMesh 命名尚未完成包索引、域名及商标清权，不宣称唯一性或可注册性。

## 验证边界

验收至少应分别覆盖并发任职、同 Agent 双角色冲突、租约失效、过期提交、任务独占、重启后的持久状态、角色切换、内部执行者失效、人类指令幂等、空缺角色收件箱和不可逆操作恢复。平台接口测试与临时子进程测试只证明被测输入与路径，不证明真实模型或生产服务效果。

测试每批最多三个文件，不并发启动多个重负载测试。原生模型、远端进程、生产服务或不可逆操作需要各自授权与实际证据；未测就保留未测。Sub 或原生工具权限请求被拒时保留错误并停止该路径，不将失败调用计为完成，也不跨账号、模型或通道重放。

### 2026-12-10 增量实测

以下结果来自主会话及同仓并发源码会话的真实命令与日志，整合时核对了产物；不是将原生 Sub 权限失败算作委派交付，也不累计各批重复用例。

| 针对范围（均位于 `tests/`） | 实测结果 |
| --- | --- |
| `test_organization_human_recovery.py`、`test_organization_cancellation.py`、`test_organization_cli.py` | 26 通过；取消内部资源、迟到清理竞争、真实本机子进程及显式恢复公开入口 |
| `test_organization_recovery_safety.py`、`test_organization_concurrency.py` | 14 通过；获取/切换的事务间到期与并发排他 |
| `test_organization_queue_availability.py`、`test_organization.py`、`test_organization_concurrency.py` | 25 通过；默认跳过资源未知旧任务、显式目标仍严格拒绝、原检查点及未知外部操作不重放 |
| `test_organization_file_fencing.py`、`test_organization.py`、`test_organization_concurrency.py` | 26 通过；慢写到期拒绝、新旧文件保留及重启接管 |
| `test_organization_resize.py`、`test_organization_evolution.py`、`test_organization_directive_evolution.py` | 26 通过；过期 active/switching 不阻止缩容，未过期预留受保护 |
| `test_organization_runtime.py`、`test_organization_lifecycle.py`、`test_organization_program.py` | 27 通过；本机进程、异常退出、旧会话、模型失败与清理连接 |
| `test_organization_message_scope_api.py`、`test_organization_api.py` | 17 通过；真实 HTTP/CLI 消费任务片边界；有 Starlette/httpx 弃用警告 |
| `test_organization_message_scope.py` 与 `test_organization_routing.py::test_two_connections_route_one_input_without_duplicate_tasks` | 8 通过；新消息、历史空片、幂等路由与回复隔离 |
| `test_organization_mcp.py`、`test_organization_retrieval_api.py` | 12 通过；官方 MCP 内存/stdio 协议、固定职责与执行代次、任务片隔离、实际本机执行/取消及 HTTP 检索接入 |
| `test_organization_memory_updates.py`、`test_organization_memory_updates_api.py`、`test_organization_retrieval.py` | 21 通过；五层记忆过期更新拒绝、独立 SQLite 连接唯一更新者、正式指令不分叉、HTTP 入口与词法/可选向量检索兼容；两份新增测试 Ruff 通过 |
| `test_mcp_server.py` 的真实 stdio、显式执行与双 stdio 进程互斥三个用例 | 3 通过；通用平台入口同样只产生一次实际本机 fixture 调用，不把 Run 成功当作用户任务完成 |
| `test_organization_collaboration_stdio.py` | 1 通过；跨角色请求在两个真实 CLI stdio 服务进程间保持幂等，专业回复原样回读，撤任后拒绝旧绑定；无模型调用，日志 `.migration/org-collaboration-stdio.log` |
| `test_organization_learning_stdio.py` | 1 通过；受代次约束的角色知识写入在两个真实 CLI stdio 服务进程间保持幂等和可检索，知识不进入指令层，撤任后旧重试及新写入均拒绝；无模型调用，日志 `.migration/org-learning-stdio-final.log`；工具契约见 [执行经验进入角色知识](ORGANIZATION_LEARNING.md) |
| `test_organization_dependency_scope.py`、`test_organization.py`、`test_workflows.py` | 30 通过；SDK/CLI 增量依赖、HTTP 创建与显式迁移的组织约束一致，同组织跨角色依赖、先源后目标迁移、旧任务依赖及实际本机 fixture 交付链路保持；日志 `.migration/org-dependency-scope-integrated.log` |
| `test_organization_dependency_ready.py`、`test_organization_dependency_scope.py`、`test_workflows.py` | 26 通过；普通 Ready 任务经 SDK/CLI 补充依赖、依赖交付后认领、旧执行/Run 契约保护与独立连接认领竞态；新增测试 Ruff 通过，样式修正后受影响竞态单例再通过；日志 `.migration/org-dependency-ready-u06rjsxe/` |
| `test_organization_dependency_context.py`、`test_organization_prompt_authority.py`、`test_organization.py` | 16 通过；公开依赖从同一 TaskManager producer 进入 Core/官方 MCP，上下文重开、撤任拒绝、源任务私有数据隔离及本机 stdin 中 data_only 契约只出现一次；新增测试 Ruff 通过；日志 `.migration/org-dependency-context-_0zijb_w/`，不代表真实模型抗注入或生产执行已验收 |
| `test_organization_all_agents_exit.py` | 1 通过（0.48 秒），Ruff 通过；两个实际工作 Agent 写入文件与检查点后全部关闭，离线收件、平台重开、新 Agent 显式 Role 接管，保留任务归属、知识/约束和未知外部动作，拒绝旧执行提交及盲目重放；区别于初始零 Agent 的持久化测试，无模型调用；日志 `.migration/org-all-agents-exit-pj778ff_/` |

消息回归首次使用系统 Python 时因缺少 `fastapi` 收集失败，后复用已有隔离环境完成上述 API 验证，没有安装依赖。工作台首次两文件 3 通过、2 失败；失败是重载后未重新选择工作空间的测试假设。修正操作路径并新增任务片收件箱闭环后，针对这两个失败及新用例的浏览器批次 3 通过（19.3 秒）；原先另外 3 项保持原批证据，不声称重新全跑。TypeScript `--noEmit` 通过。

```bash
# 每次 pytest 最多三个文件；替换为上表对应批次即可。
PYTHONPATH=. python3 -m pytest tests/test_organization_cancellation.py tests/test_organization_recovery_safety.py tests/test_organization_file_fencing.py
node apps/web/node_modules/typescript/bin/tsc --noEmit --project apps/web/tsconfig.json
# PYTHON 应是已有 pytest/fastapi/httpx/uvicorn 的隔离环境解释器。
AGENTOS_TEST_PYTHON="$PYTHON" npm --prefix apps/web run test:browser -- --config organization.playwright.config.ts --grep '职责、任职|专业协助回复|角色收件箱按真实任务片'
```

最初已有环境缺少 `ruff` 与可选 `mcp` 包；后在 `.migration/org-mcp-venv` 独立安装项目声明的 `.[mcp,api,dev]`，以官方 `mcp==1.30.0` 完成上表 12 项协议/HTTP 用例，无跳过。复现命令为 `.migration/org-mcp-venv/bin/python -m pytest tests/test_organization_mcp.py tests/test_organization_retrieval_api.py -q`，结果保留在 `.migration/org-mcp-protocol.log`。该安装没有改动现有环境、服务或权限。

独立环境另装 `ruff==0.17.7` 后，仅为本会话新增的 `test_organization_recovery_safety.py`、`test_organization_human_recovery.py`、`test_organization_queue_availability.py` 修正未使用解包变量的命名；三文件 Ruff 检查通过，修改后同批 18 项测试全部通过（`.migration/org-new-tests-ruff-fixed.log`、`.migration/org-final-incremental-tests.log`）。这不是整个源码的 lint 绿灯：`organization.py` 单文件检查仍有 5 项既有诊断，分别为两处 import 顺序、一处清理边界的宽异常捕获、两处保留 `ValueError` 的类型检查；未为通过 lint 改变公开错误或清理契约，详见 `.migration/org-core-ruff.log`。

配置 Sub 实际选中 `hydrogen4`/SeatMux ACP，但 `run_command` 返回 `permission_required`，没有审查产物，未换模型或通道重放。以上均不是实际 Provider 质量、生产迁移、远端/容器清理或任意 Shell 的 OS 沙箱验收；本轮未更改生产配置、运行服务或业务授权。
