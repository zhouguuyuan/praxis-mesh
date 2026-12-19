# PraxisMesh v3 协议

PraxisMesh v3 把“想做什么”“允许做什么”“尝试做了什么”“实际观察到什么”和“谁声明完成”分开。CLI、SDK、FastAPI 和 MCP 仍共享同一个 SQLite 状态源；v3 是兼容层，不要求外部 Runtime 或 Provider 立即迁移。

## 对象

| 对象 | 含义 | 是否执行证据 |
| --- | --- | --- |
| `CommandEnvelope` | 调用方请求平台执行一个动作，带 `idempotency_key`、actor、authority、因果关联和可选版本 | 否 |
| `Task` / `TaskSpec` | 用户目标、约束和验收条件 | 否 |
| `ExecutionGrant` | 对某个 Task/Workspace、Runtime、访问模式和有效期的显式授权 | 否；是执行前置事实 |
| `RunAttempt` | 一次不可覆盖的执行尝试，与兼容的旧 `Run` 通过 `run_id` 关联 | 否；是生命周期记录 |
| `Observation` | Runtime 或平台实际观察到的事件，包含 cursor 和 evidence class | 是观察证据 |
| `Receipt` | 对一次 Attempt 的结构化原生结果，未知字段保持 `null`/`unknown` | 是 Runtime 收据 |
| `Attestation` | 调用方逐条件提交的领域验收声明 | 是调用方声明，不是服务端独立验证 |

`observed`、`declared`、`unknown` 不可互换。进程退出码 0、非空正文、HTTP 成功、模型回合结束或 MCP 请求结束都不能单独产生 `Attestation`。

## Command 幂等

每个可重试写操作应生成 `CommandEnvelope`：

```json
{
  "schema": "praxismesh.command/1",
  "command": "execution.submit",
  "idempotency_key": "ui-task-123-submit-1",
  "actor": "local-user",
  "authority": "caller",
  "payload": {"task_id": "task_...", "grant_id": "grant_..."}
}
```

`complete_with_git` 使用的键同时绑定验收证据和路径列表，同键重试返回原快照，不把后续编辑归入已验收成果。Git 写入与 SQLite 不是分布式事务，存档失败不撤销验收事实，须检查 ref 与事件。

相同 `idempotency_key` 必须携带相同 command 和 payload，重试返回原结果；不同 payload 冲突；已被其他调用者保留的 pending command 不排队、不自动重放；失败 command 保留失败事实，不通过换 Runtime 或账号隐式重试。

## 执行路径

```text
Intent/Task
  → ExecutionGrant
  → CommandEnvelope(execution.submit)
  → RunAttempt
  → compatibility Run + Runtime observations
  → Receipt
  → Task awaiting_acceptance
  → CommandEnvelope(task.attest)
  → Attestation
  → Task succeeded
```

组织 Role、Appointment 和 heartbeat 仍由组织服务拥有；未来只需向 coordinator 提供 `ExecutionGrant`，不应把完整 `Platform` 或内部组织表结构作为 Runtime 契约。Runtime/Provider 仍拥有原生工具审批、账号、重试、额度和 served model；PraxisMesh 只保存其实际报告内容。

## 恢复与取消

恢复必须使用同一 Task 的显式 Session 和新的 Attempt。旧 Attempt/Run 不覆写。取消只表示本平台实际持有的 Runtime 收到了取消请求；原生进程、远端后代和副作用未被确认时保持 `unknown`。MCP JSON-RPC 取消不等于 native Run 已停止。

`execution.resume` 的显式 grant 请求必须带 `resume_from_attempt_id`；`submit_attempt` 与 `resume_attempt` 都核验历史 Task、Runtime、Session 和终态。兼容 `run --resume-from RUN_ID` 使用指定 Run；只有 Session 时选择最新的匹配 Run。新 Attempt 的 `resumed_from_attempt_id` 保存来源；历史 Run 若从未产生 Attempt 则为 `null`，不合成记录。SQLite 触发器拒绝写入与 Run 所属 Task 冲突的 Attempt。

宿主崩溃后先核实原宿主已停止、原生进程与副作用。若已有活跃 Run，使用 `praxismesh recover RUN_ID --owner-stopped`，在同一事务中标记 Run/Attempt 为 `unknown` 并终结关联的 pending command。若尚未产生 Run，或 Run 已终结而 command 仍 pending，用 `praxismesh pending-commands` 查看 `command_id` 和关联 Run（pending 不代表原宿主已停止），执行 `praxismesh resolve-command COMMAND_ID --owner-stopped`。仅把该命令标为 `failed / UnknownExecution`，不释放幂等键、不确认清理、不重放业务。`owner_stopped` 是调用方声明，不是宿主探测。

## 兼容与迁移

数据库 schema v8 增加 v3 协议表，保留旧 `tasks`、`runs`、`events` 和历史 `agentos.* /1` schema 标识。旧接口继续返回兼容 Task/Run 投影；新的协议表不应被旧入口竞写。旧 AgentOS 数据、凭据、会话和生产实例不会自动导入。

协议表位于同一 SQLite 事务边界内，初始化失败必须回滚表结构、版本、状态和事件。数据目录与数据库文件需要仅所有者可访问；平台拒绝宽权限路径，不会静默修改用户数据权限。

回退前先停止对该数据目录的写入。旧版本不支持 v8，不要手改 `user_version`；如需回退，另选升级前的一致 SQLite 备份和匹配的程序版本，保留新库与未交付产物。只有历史数据可用时，缺失的授权、来源和收据仍是未知。

## 当前实现边界

- 旧 `Platform.run()` 是兼容 façade；实际 Runtime 编排由 `ExecutionCoordinator` 执行。Run 创建时即绑定 `RunAttempt`，启动后记录 `running`，终态时在同一 SQLite 写事务投影 Run、Attempt、Receipt 和结束 Observation。
- 普通 Task 的 `ExecutionGrant.fencing_token` 是一次授权的唯一协议标识；组织 Task 的 grant 会保存 `execution_id` 并复用 `OrganizationService` 的 Appointment/Execution fencing token。`capabilities` 与 `budget_usd` 在没有可验证 Runtime enforcement 时会被拒绝，不是声明字段就自动获得权限。
- `expected_version` 已保留协议字段，但当前没有统一领域版本比较器；调用方提交它会收到 unsupported，而不会被静默忽略。
- 原生收据缺失或超过协议正文预算时，Run 的完整结果仍保存在兼容 `runs.result_json`，协议 `Receipt` 会明确标记 `authority="platform"` 或 `unknown`，不冒充 Runtime 收据。
- `task.create`、显式 `execution.grant`、`execution.submit`/`resume`、`task.attest`、`execution.interrupt`、`recover`、取消和 `automation.tick` 支持可选 `idempotency_key`。CLI 交互终端依赖本次 TTY 回调，不能携带幂等键。带有 Python Runtime 对象、宿主 callback、环境实例或其他私有执行选项的调用不能通过相同幂等键复用。
- 一个 `ExecutionGrant`、一个 `command_id` 和一个兼容 `run_id` 最多各消费一次；观察 cursor 由数据库事务内单调分配。服务崩溃留下的 pending command 不会自动重放，须由调用方核实后显式恢复或重新提交合法新 Attempt。

这些边界不代表外部 Provider、模型、SSH、Docker 或真实生产 Runtime 已完成验收。

## 实现取舍

[Powertools for AWS Lambda](https://docs.aws.amazon.com/powertools/python/latest/utilities/idempotency/) 的进行中记录可在超时后允许重试。本地 Runtime 可能留下副作用，因此只参考其请求去重语义，不引入其存储后端或超时重放逻辑。工作台复用现有 [TanStack Query](https://github.com/TanStack/query)（MIT）的 mutation 与缓存，不复制独立任务状态。
