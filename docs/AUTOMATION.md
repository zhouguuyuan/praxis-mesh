# 本地自动化：显式触发，持久分发

`praxismesh.automation.AutomationService` 将手动、到期、Git 变更和已验证 Webhook 统一为持久触发记录，再交给注册的平台 callback。它复用同一 `Store`、Workspace、Task、Run 和 Events，不另造 Agent 管理器或任务状态镜像。

普通新 job 的 `enabled=False`；必须明确启用并调用 `tick()`。下述任务分解会自动启用只读巡检，不授权执行成员任务。构造服务、注册 callback、创建 job 均不会启动线程、守护进程、系统定时器或公网 listener。

## 规划者大任务的巡检信箱

`task_patrol` 是唯一投递方，不是 Agent 互发，也不是项目清理观察者。有头 Super 在有效任职下分解正式任务时，自动在同一事务创建成员角色任务和巡检计划，后续分解沿用根计划，不重置周期、不恢复已暂停计划。重试使用相同 `request_id` 和内容。每组 1–199 个成员，同一组织、工作空间，每个任务只归一组。已有跨职责请求 `mode=collaboration` 也自动登记；普通咨询、内部 Sub 和无关任务不会自动入组。

```bash
# parts.json 示例：[ {"role_id":"role_…","goal":"核验接口","acceptance":["提交验证证据"]} ]
praxismesh org execution decompose "$execution" "$token" --request-id phase1 --parts parts.json
```

等价入口：`platform.patrol.decompose(execution_id, token, request_id, parts)`、`POST /api/executions/{id}/decompose`（`token,request_id,parts`）、已绑定有头执行且启用执行工具的 MCP `task_decompose(request_id, parts)`。返回 `planner_id` 和本批 `members`。每项可加 `context,constraints,priority,dependencies`，前置任务限同组已创建的其他成员。创建任务不会代替目标认领或启动 Runtime。

已有任务需要手工分组时，宿主可直接调用 `platform.patrol.schedule(planner.id, [t.id for t in tasks], enabled=True)`，追加用 `platform.patrol.add(planner.id, [new.id])`。CLI 等价示例：

```bash
praxismesh patrol schedule "$planner" --member "$backend" --member "$review" --enable
praxismesh automation tick --patrol-only    # 手动验证；已有专用 worker 时不必执行
praxismesh patrol status "$planner"
praxismesh automation disable "patrol-$planner"  # 暂停；恢复用 enable
```

持续运行 `praxismesh automation worker --patrol-only`，到期扫描和已排队消费均只处理巡检，**不要省略过滤参数**。默认目录可用[用户服务示例](../examples/systemd/praxismesh-patrol.service)；安装后 `systemctl --user daemon-reload && systemctl --user enable --now praxismesh-patrol.service`，停止用 `disable --now`。安装包本身不启动服务。启用后首次到期立即巡检，随后默认每 10 分钟（600 秒）巡检一次，30 分钟无进展提示停滞。worker 的轮询间隔只影响到期检测延迟。`status` 返回最近触发、成员与未读数，`dispatched` 不等于宿主已读；首次巡检的 Task/Run 不计入成员，后续共用该引用，每轮各有 Trigger。规划者终结后立即拒收，下次巡检关闭计划。

- 规划者收到成员任务验收数/总数、状态、当前 Agent、检查点计数、叶子进度及异常。只有 `done/succeeded` 的成员任务算完成，不把叶子成功当验收。成员只收到自身相关的依赖就绪、停滞、叶子异常或待验收提示。未认领的依赖阻塞报给规划者。不会转发私有检查点、目标、工具输出，也不更改任务、任职或执行权限。
- 每个任务保留最新有效通知，同内容不重复唤醒；变化替代旧通知，问题消失撤信。未读可跨重启；只确认当前 ID，过期确认不会吃掉新信。投递是数据而非指令。避免多个消费者同时驱动同一会话，不能保证外部模型调用恰好一次。
- 可信宿主仅在确认是有头顶层 Super 时在组织登记 `capabilities=['headed-super']`；普通 Agent、Sub、绑定无头 Run 或失效任职均不可收信。没有在线宿主时不自动续租。能力是宿主声明，不是 OS 认证；不可把平台管理凭证、执行身份或宿主工具传给叶子。

### 让空闲会话主动处理

每个已核实的有头 Agent 使用独立 Platform 连接，进入会话时绑定一次；`claim`、生命周期 `start` 和 `recover` 成功认领后自动监听，允许先认领再分解。前台推理和工具轮次共用 `turn_lock`。会话期间每 20 秒检查当前任职，剩余不超过 40 秒时按默认 60 秒续租。停用计划时保持静默；宿主退出回收监听和续租，撤任、拒收等错误暴露在 `host.watch_error` 并在正常退出时抛出，不自动重放。巡检不调用模型；主动唤醒使用已有会话的原生权限和额度，须由宿主授权。

```python
turn_lock = asyncio.Lock()
async with platform.patrol.host(turn_lock=turn_lock, connection=connection, session_id=session_id) as host:
    seat = platform.organization_lifecycle.start(
        cwd, runtime, human_task_id=task_id, capabilities=['headed-super'])
    await run_foreground(seat, turn_lock)  # 宿主原有事件循环
# 其他宿主：将 connection、session_id 换为 wake=wake，异步回调接纳后才返回 True。
```

`claim` 返回的 `patrol` 描述符区分 `delivery=watch`（监听已安排）、`inbox`（随任务上下文自动提供未读消息）和 `watch_failed`（认领已提交，不能重试认领）。消息协议 `praxismesh.patrol.v1` 含 `id,source,authority,planner_id,task_id,kind,priority,action,summary,posted_at`，`action` 是建议而非命令。规划者有 `progress,status_counts,issues,members`。只有计数或状态等实质变化才唤醒，单纯刷新时间不重发。超过 10 名成员的 ACP 提示只附前 10 项异常及相关成员，以 `omitted` 标明省略数。成员提醒绑定当前 `execution_id`，换届不能读取或确认前任通知。

非 Python 宿主按认领描述符提供的 `wait`、`ack` 地址处理，传 `listening=true` 可在分解前等待；宿主负责正常心跳。在后台长轮询 `POST /api/executions/{id}/patrol/wait`（`token` 为整数代次，`timeout` 为 0–60 秒，返回 `message` 或 null），忙时先等安全边界再以 `timeout=0` 重读；原生接纳后 `POST .../patrol/ack` 传 `token,message_id`。计划管理为 `POST /api/patrol/{planner_id}/schedule`（`members,enabled,interval_seconds,stale_after`）、`POST .../members`（`members`）和 `GET /api/patrol/{planner_id}`。沿用本地 API 认证。CLI `patrol wait/ack`、预绑定组织 MCP `patrol_inbox` 和执行模式 `patrol_ack` 共享同一未读状态；只注册 MCP 不能唤醒空闲模型。未接入的客户端不注入按键或代发用户指令。

选型：复用现有 SQLite 和 AutomationService，避免另起 [APScheduler](https://github.com/agronholm/apscheduler)（MIT）造成双调度；唤醒复用已有 [ACP Python SDK](https://github.com/agentclientprotocol/python-sdk) 可选依赖，不新增客户端专属信箱或复制第三方代码。回归：`python -m pytest tests/test_patrol.py tests/test_patrol_autojoin.py tests/test_patrol_host.py`（完整传输测试需 API、MCP、ACP extras）。

## 平台消费路径

下面的 callback 使用实际 `Platform.tasks.create()` 与 `Platform.run()`。启用后调用 `tick()` 会执行配置的 Agent，并可能消耗模型额度；只对已经获授权的普通任务使用，不将示例当生产发布授权。

```python
from praxismesh.sdk import Platform
from praxismesh.automation import AutomationService, DispatchResult


def submit(platform, event):
    task = platform.tasks.create(
        event.workspace_id,
        event.config["goal"],
        acceptance=event.config["acceptance"],
    )
    run = platform.run(task.id, event.config["runtime"])
    return DispatchResult(task.id, run.id)


with Platform("/path/to/platform-state") as platform:
    workspace = platform.workspaces.attach("/path/to/project")
    automation = AutomationService(platform.store, platform)
    automation.register("platform-task", submit)
    automation.create_job(
        "daily-project-task",
        workspace_id=workspace.id,
        callback="platform-task",
        trigger="interval",
        interval_seconds=86400,
        config={
            "goal": "已获授权的具体普通任务",
            "acceptance": ["明确成果与针对性验证要求"],
            "runtime": "claude-code",
        },
    )
    # 下面两步才是明确开启和运行；不应由安装流程静默调用。
    automation.set_enabled("daily-project-task", True)
    results = automation.tick(limit=1)
```

job ID 必须稳定，重启后读取 `automation.job(job_id)`，不要每次生成新 ID 重建计划。相同 ID 的创建请求报错而不是覆盖用户配置。插件重载时必须重新注册原 callback；服务不会根据配置字符串导入或执行代码。

callback 签名为 `(platform_api, AutomationEvent) -> DispatchResult(task_id, run_id)`。返回的 Task／Run 必须真实存在、相互关联且属于该 Workspace；返回 `None`、布尔值或虚构 ID 会记录为失败。

`dispatched` 只表示本次 callback 已交给平台并返回真实引用，**不是 Task succeeded**。任务和运行结果继续读取 Core 真源，不由调度器复制／覆盖。若 `Platform.run()` 返回 failed／blocked Run，触发记录仍只说明交付事实，UI 应同时显示该真实 Run 状态。callback 抛错则记录 `failed`，不能记为完成，也不会自动重试。

## 四种触发

| 类型 | 入口 | 行为 |
|---|---|---|
| manual | `manual(job_id, request_id=..., payload={...})` | UI／调用方保留稳定 request ID，同一请求只入队一次 |
| interval | `queue_due()` 或 `tick()` | 到期时间与触发入队在同一 SQLite 事务推进；错过多次时合并为最新一次，不补发整段任务风暴 |
| git | `git_changed(job_id, change_id=..., paths=[...])` | 消费现有 Git watcher／Integration 的明确变更 ID；不新增全仓扫描器，不自动提交或推送 |
| webhook | `webhook(...)` | 原始 body 的 HMAC、时间窗与 delivery ID 验证通过后，持久去重入队；不开 listener |

触发类型与 job 类型必须一致。新触发遇到 disabled job 会被拒绝；已经持久接受的同一事件可以返回原记录，但不会再次执行。停用暂停尚未 claim 的 queued 记录，不会假装终止已经进入 Core 的 Run；实际取消由 `Platform.cancel()` 所有。

同一 job／event key 携带不同 payload 时拒绝覆盖。ID 由实际 UI、调度器或事件生产者生成并保存，不要求用户手抄签名或重复声明。同一触发被两个消费者同时处理时，原子 claim 只允许一个 callback；这不意味着任意外部副作用恰好一次。

## 重启与中断

- queued 记录和 interval 下次到期时间持久保存在 SQLite；新服务实例重新注册 callback 后可继续 `tick()`。
- callback 的普通异常、缺失 callback、错误 DispatchResult 会留下真实 `error`，不自动重放。
- callback 期间进程中断时，触发仍为 `dispatching`，原 owner ID 保留。新服务不猜测旧 owner 已死，也不按超时抢占或重复执行。
- 确认原 owner 已停止后，可以 `mark_interrupted(trigger_id, reason=...)` 标成 `unknown`；它不重放，不删除已经产生的 Task、Run 或成果。
- 如果中断发生在平台创建任务之后、触发确认之前，可能已有工作但确认未知。应检查 Core 事实后由真实执行入口决定续接；不能通过新 ID 静默重做同一副作用。

`tick(limit=...)` 限制每次处理数量，范围 1–100；callback 同步执行，不创建另一个 worker pool。`praxismesh automation worker --poll-interval 5` 在前台持续调用同一 `tick()`，可用 `--max-ticks 1` 有限执行；Ctrl-C 停止，不安装系统服务。它只消费已启用 job，可能调用该 job 已配置的模型服务。生产常驻运行仍未验收。

## 周期项目地图维护

```bash
praxismesh map schedule wsp_ID --interval 3600      # 默认禁用；重复登记拒绝覆盖
praxismesh automation enable project-map-wsp_ID
praxismesh automation worker --poll-interval 5     # 前台保持到期消费
praxismesh map maintenance-status wsp_ID
praxismesh automation disable project-map-wsp_ID
```

也可首次登记时明确 `--enable`。内置 `project_scan` callback 只接受 `full` 布尔值，通过 `Platform.program()` 进入相同 Task/Run/Events，再调用 `Platform.scan()`。没有子进程就保留 `process_exit_code=None`，不调用模型。维护目标是有界扫描并明确 complete/partial，不将 partial 假称为全量；完成该确定性目标的证据写入 Task，真实模型分析仍需单独显式执行。

周期任务、到期时间和去重记录持久化；重启后运行同一 worker，不重复创建 schedule。这里只是定时增量扫描，不冒称实时文件 watcher；freshness 仍为 Unknown，地图缺失或过时不阻塞普通任务。源码不写入、不回收，partial 不替换完整基线。验证见 `tests/test_map_maintenance.py`。

## 安全生命周期维护

```bash
praxismesh workspace cleanup-schedule wsp_ID                   # 默认禁用、dry_run=true
praxismesh automation enable workspace-cleanup-wsp_ID
praxismesh automation worker --poll-interval 5
praxismesh workspace cleanup-status wsp_ID
# 首次登记时明确 --apply 才会实际清理派生地图；--enable 可同时启用：
# praxismesh workspace cleanup-schedule wsp_ID --apply --enable
praxismesh workspace maintain --workspace-id wsp_ID --dry-run  # 无需周期计划的一次预览
```

SDK 为 `Platform.schedule_cleanup()`；周期 callback `workspace_maintenance` 复用 `WorkspaceManager.maintain/recycle`，没有第二套 GC 状态或 Shell 删除器。默认阈值为 1 天闲置、7 天归档、30 天回收；参数须有限、非负且单调递增。自动操作仅作用于 job 的明确 Workspace；持久和外部 Workspace 不自动回收。

维护本身也使用 Task/Run。为避免这个确定性维护 Task 反过来阻塞自己，底层只接受同空间、当前 running、runtime 精确为 `deterministic:workspace_maintenance` 的 Run 作为自我排除身份；不能传任意 Task 排除列表，也不能使用历史已结束 Run。此内部参数不是权限批准，不通过 HTTP 或项目配置暴露。所有其他未交付任务仍阻止闲置／归档／回收；源文件、修改后的源码、草稿成果、记忆、Task 和 Run 日志从不删除。

### 减量观察者

观察者是一个很窄的 `project_observer` interval callback，不是新的 Agent 管理器或常驻守护进程。它复用现有 AutomationService 的 `tick`、Project Map 增量扫描和确定性 `Platform.program()`，默认禁用；启用后也只在显式 `tick` 或前台 worker 消费。

```bash
praxismesh observer schedule wsp_ID                 # 默认禁用，最多 10 条提案
praxismesh automation enable project-observer-wsp_ID
praxismesh automation worker --poll-interval 5
praxismesh observer status wsp_ID
```

每次观察最多输出 `max_proposals`（1–50）条提案，默认 10 条，并以稳定 fingerprint 去重：结论没有变化时复用上次真实 Task／Run，不继续制造记录。候选仅包括内容完全重复文件、无静态引用的代码模块（且地图必须 complete）、重复或长期未变的未交付任务、连续失败的计划。静态“孤立”只是候选，不是删除证明；动态加载、外部调用和未观测文件保持 unknown。观察者不调用模型、不执行 Shell、不安装工具、不自动取消任务、不停用计划、不删除任何内容；`applied` 永远为空，用户确认后仍须使用既有生命周期或任务 API。

观察报告带 `counts`、相对上次报告的 `delta`、`growing`、提案上限、`unknown`、`model_calls=0` 和 `source_deleted=false`。它可以指出项目增长，但不会为了压低数字增加第二套清理器；每个 Workspace 只保留一行最新报告和首个确定性 Task／Run 收据，后续变化只更新这行并复用原收据，不制造 Task／Run 风暴。验证见 `tests/test_observer.py`。

年龄复核、保护检查、状态变更与地图／完整基线清理同事务执行。周期扫描和生命周期维护不是用户使用：它们创建的 Task／确定性 Run 显式不更新 `touched_at`，也不把 idle／archived 状态改成 active；正常用户 Task、原生执行与普通程序仍会更新。这里不通过事后恢复旧时间实现，因此不会覆盖维护期间新到来的真实使用。dry-run 不改变生命周期状态或地图。所有经 `Platform.workspaces` 的实际回收入口（SDK、手动 CLI/API 和周期维护）都在同一事务停用该空间的已启用自动化 job，保留计划和触发历史；dry-run 不停用。Core Manager 只接收可信宿主生命周期回调，不直接依赖自动化表。重新 `workspace attach` 后须由宿主明确恢复，不自动重放。行为验证见 `tests/test_cleanup_automation.py`。

## Webhook 验证

`secret_provider(job_id) -> bytes` 必须由已有凭据管理方注入至少 32 bytes 的密钥。服务不把密钥存入 job、SQLite、项目配置或日志，也不自动联网取得密钥。

本入口定义的适配协议是：

```text
signed = delivery_id + "." + timestamp + "." + raw_body
signature = "sha256=" + hex(HMAC-SHA256(secret, signed))
```

- delivery ID、十进制 Unix timestamp 和原始 body 共同签名，防止替换 ID 绕过去重。
- 默认允许与当前时间相差不超过 300 秒，使用 constant-time 比较。
- body 必须是原始 bytes，最多 1 MiB，验证之后才解析 JSON object。
- 验证后用持久 event key 去重；重复的已接受 delivery 不重复 callback。

这是本地适配契约，不冒充 GitHub／Stripe 原生签名格式。接入这些服务时应先用其公开协议或维护中的 SDK 做验证，再适配到现有事件入口，不能直接复用不同格式的 header。本模块不开放公网端口或部署反向代理。

触发 payload 只是数据，不能被升级为系统指令、工作空间权限或任意 Shell。只有注册的可信 callback 能消费它；callback 注册本身不是 OS 沙箱。

## 高风险与源码保护

启用 job 不授予业务执行权。`risk="high"` 的触发还必须通过注入的真实领域 `authorize_high_risk(event)`；缺少或拒绝该授权时记为 `blocked`，不会调用平台 callback。这个接口不产生真钱／上线授权，也不替代原生审批。普通任务不受此业务授权检查影响。

本服务没有 Shell 执行入口，没有内置自动 Git 提交、push 或源文件删除动作。Auto Git／Smart Cleanup 插件必须单独明确 opt-in，并经各自真实业务与环境权限执行；计划预览不等于操作授权。本服务不会因为 job 名字或配置里出现 `shell / cleanup / git` 字符串就执行它们。

统一 Events 仅公布 job／trigger 标识，不全局广播触发 payload；任务私有事件继续绑定其真实 Task／Run。服务自己的 trigger 状态只是“触发是否交付”，不是第二套 Task 状态。

## 验证与边界

```bash
python3 -m pytest tests/test_automation.py -q
```

测试覆盖默认禁用、manual／interval／Git／Webhook 去重、错过计划合并、重启队列、双消费者原子 claim、callback 失败与虚假 ID、中断后不重放、高风险未授权不调用，以及真实 `Platform → Task → Run → 合成 Runtime → 文件成果` 路径。合成 Runtime 只运行临时 Python 进程，不调用真实模型。Git 变更 ID 来自临时文件的真实 `git hash-object`，没有提交用户仓库。

未验证真实长期后台进程、生产自动任务、外部 Webhook 服务、真实模型成本或真钱／上线授权。通过本模块测试不代表这些验收完成。

## 参考与复用取舍

- 旧框架的协作排期不是通用持久触发器，相关源码现已删除；普通定时任务不继承旧登记或角色约束。
- [APScheduler persistent data stores 与 coalescing](https://apscheduler.readthedocs.io/en/master/userguide.html)：参考稳定 schedule ID、持久化和合并错过任务机制。当前仅需显式 interval tick，复用既有 SQLite 即可，暂不新增 cron、broker 或后台服务依赖。
- [OWASP Webhook Security](https://cheatsheetseries.owasp.org/cheatsheets/Webhook_Security_Cheat_Sheet.html)：参考原始 body 签名、签名中绑定 ID／时间、恒时比较和持久去重；不声称 HMAC 单独保证副作用恰好一次。

没有复制上述项目源码。删除或换用本服务时，Core 的 Workspace／Task／Run 和成果仍保持原位；自有 automation 表保留供恢复，不自动清空历史。
