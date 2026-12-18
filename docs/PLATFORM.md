# 平台核心与实施边界

新平台正式名称为 **PraxisMesh**，发行包、Python 导入、CLI 与 `python -m` 入口均为 `praxismesh`。一级 `praxismesh/` 是平台 Python 包，源码通过 `python -m praxismesh` 启动；旧框架及其专属部署、治理技能和测试源码已删除，不再保留并行的旧架构。旧生产安装 `~/.claude/AgentOS` 不在本平台源码迁移范围内。

## 单一运行链路

`CLI / SDK / API / MCP → Platform → WorkspaceManager / TaskManager / ContextEngine / Analyzer → Runtime Adapter → 原生 Agent`

Core 仅包含纯数据对象和 SQLite。Workspace、Task、Run、Agent、Context、Capability 分别表达项目身份、用户目标、一次执行、逻辑执行者、作用域资料及可协商能力。Coordinator/Worker 是逻辑分工，不是自动授权。API 与 MCP 是薄适配，不维护任务镜像。

### v3 执行协议

执行控制面通过 [`docs/PROTOCOL.md`](PROTOCOL.md) 中的 `CommandEnvelope`、`ExecutionGrant`、`RunAttempt`、`Observation`、`Receipt` 和 `Attestation` 分离请求、授权、尝试、事实与验收声明。`Platform.run()` 仍是兼容 façade，实际编排集中在 `ExecutionCoordinator`；旧 `Task`／`Run`／`Events` 是兼容投影，协议表与它们共享同一 SQLite 事务，不创建第二状态源。`Run succeeded` 只推进 `awaiting_acceptance`，不自动完成 Task。

所有入口的可重试写操作可携带 `idempotency_key`。同一 key 只返回原结果；payload 冲突、pending、已失败命令分别保留为冲突、in-flight 或失败事实，不自动重放。Runtime、Provider、账号、模型、费用和原生审批仍由外部 Runtime 拥有；无法真实 enforce 的 capability／budget 不会被协议字段伪装成授权。

## 唯一状态与事务

- `platform.sqlite3` 保存工作空间、任务、运行、事件、显式记忆和项目地图。领域写入与事件同事务提交。
- 数据库初建及历史 schema 升级在初始化锁内以单个显式事务提交；失败时表结构、版本、状态和事件一起回滚，修复后可重开原目录。SQLite 已自动回滚时保留原始错误，不用第二次回滚的错误替换它。复现：`python3 -m pytest tests/test_store_transactions.py tests/test_core.py tests/test_organization.py -o addopts= -q`，仅使用测试临时数据库。实现沿用标准库，不引入迁移框架；依据 [sqlite3 的事务语义](https://docs.python.org/3/library/sqlite3.html#transaction-control)及 [CPython 事务文档澄清](https://github.com/python/cpython/issues/94017)，不在迁移事务内使用会隐式提交的 `executescript()`。
- `TaskManager.get/list/role_queue` 共用单条任务投影查询及行转换，在同一读取快照返回任务、可选角色归属和最新 checkpoint，不再逐任务往返数据库。最新记录沿用 `created_at DESC,rowid DESC`；未归属任务仍不读取组织进度，单任务查询不对全库执行窗口排序。不改变任务排序或公开字段。组织队列仍按人类标记、优先级、创建时间、ID 排序，包含角色校验后的读取查询数不随任务数增加。复现：`python3 -m pytest tests/test_task_queries.py tests/test_organization_queue_queries.py -o addopts= -q`，查询计数不等同生产耗时收益。
- 就绪刷新由组织服务在原事务内执行：角色队列只刷新本角色；认领、显式迁入和恢复只刷新当前角色与工作空间。其他角色／项目保留原状态，消费自己的队列或认领时再检查真实依赖；不需要全库状态推进才能开始独立工作。`queue(role_id, refresh=False)` 保持纯读取，不打开写事务或更新就绪状态；依赖判断、fencing 和资源清理限制不变。复现：`python3 -m pytest tests/test_organization_queue_queries.py tests/test_organization_dependency_ready.py tests/test_organization_queue_availability.py -o addopts= -q`。
- `organization.snapshot()`、`org snapshot` 与 HTTP 组织快照只读取当前数据库视图，不因查看而刷新依赖或改写任务。多查询在同一 deferred 读事务内组装，WAL 下允许其他连接写入；已有事务则沿用包含调用方未提交变更的视图，不提前提交或回滚该事务，也不把这些变更宣称为已提交事实。deferred 仅选择 SQLite 事务模式，不是权限边界，写路径仍默认 `BEGIN IMMEDIATE`。复现：`python3 -m pytest tests/test_organization_snapshot.py tests/test_store_transactions.py tests/test_core.py -o addopts= -q`。实现复用现有 SQLite/WAL，依据 [SQLite 快照隔离](https://sqlite.org/isolation.html)与 [CPython 多次 SELECT 一致性讨论](https://github.com/python/cpython/issues/162418)，不新增缓存或组织状态镜像。
- 生命周期的席位竞争判断只查询当前角色的任职计数，不读取整个组织快照或队列。`active/switching` 且 `expires_at > now` 才计入占用，仍由原 `acquire` 在写事务内决定是否可任职，计数不是额外授权。复现：`python3 -m pytest tests/test_organization_capacity.py tests/test_organization_lifecycle.py tests/test_organization_role_start.py -o addopts= -q`。
- 共享 Store 的 Automation／Context 延迟 schema 初始化先检查真实数据库；所需表与索引齐备／所需列已存在时只读返回，不重复执行 DDL 或取得写锁。缺失时使用 `Store.schema_transaction()`：独立调用沿用 `BEGIN IMMEDIATE`，已有事务使用私有 SAVEPOINT，不隐式提交外层；初始化失败撤销本次可回滚 DDL，SQLite 已强制回滚时保留原始错误。外层回滚后可再次初始化，不用内存标记冒充迁移已提交。Core 版本、普通领域事务的嵌套限制与原生只读限制不变。复现：`python3 -m pytest tests/test_automation_initialization.py tests/test_context_initialization.py tests/test_store_transactions.py -o addopts= -q`。依据 [SQLite SAVEPOINT](https://sqlite.org/lang_savepoint.html)并参考 [sqlite-utils 原子块](https://github.com/simonw/sqlite-utils/blob/main/sqlite_utils/db.py)，只复用原生事务机制，不引入 ORM 或迁移登记层。
- Run 日志留平台数据目录，单 Run 私有目录和日志分别以 0700/0600 创建。原生结果原样保存；未知 usage、served model、费用不填零或猜测。
- 原生成功只推进 Task 到 `awaiting_acceptance`，调用方逐条件提交真实证据后记录 `caller_attestation`。不设固定审查角色，不把原生成功等同领域验收。
- 外层退出始终消费 Runtime 实际观察的 `process_exit_code`。直接 SeatMux CLI 不在 JSON 重复报告自身退出码，不要求额外生产 `seatmux_exit_code`，也不补造该字段；包装器明确提供它时才校验实际整数零，null、布尔值、浮点数或文本保留 Unknown。非 null 的 `error` 字段即使为空容器也不能被成功标记抵消；容器形式的状态／错误码不让事件观察先抛 `TypeError`。真实退出码、产物和原始收据继续原样保存，权限拒绝仍阻塞且不重放。定向复现：`python -m pytest tests/test_receipt_integrity.py tests/test_receipts.py tests/test_integrations.py -o addopts= -q`，只执行本地合成客户端，不是模型或 SeatMux 验收。
- 已终结 Run 不覆写。未知或阻塞任务可显式开启新 Run；失败或取消任务仅通过明确的原生 Session 显式恢复，普通重试建立新 Task。已验收成功的 Task 不复活。
- 活动 Run handle 注册表仅用于控制本服务实际启动的进程，跨 Platform 请求按同一数据目录共享。它不同于公开 `RuntimeRegistry`：后者注册可信宿主提供的第三方实现，协商能力，不从项目配置导入代码。
- 跨服务进程重启后保留运行事实，但不能凭旧 PID 杀进程、假称已经取消或自动重放。`recover RUN_ID --owner-stopped` 仅在调用方确认原宿主已停止后把孤儿运行标为 Unknown 并释放任务占用，明确原生进程清理和副作用仍未知。
- 显式 PTY 支持活跃 Run 的 send/resize 与安全偏移日志回放，不创建任意 Shell。原始字节不解析成成功收据，退出 0 仍可能是 Unknown。可信宿主的 `Platform.program()` 同样进入 Task/Run/Events，但没有进程就保留退出码 None；成功也不自动等于 Task 验收。

## Workspace

自动识别最近独立 Git 根，兼容 `.git` 文件形式的 Worktree；非 Git 项目取最近已知项目标记，否则采用明确传入目录。规范路径唯一登记，嵌套独立 Git 项目不冒用父身份。未部署 PraxisMesh 的项目无需写入任何配置。

临时、持久、外部类型互相独立；访问策略可配置为 deny/read-only/allow。`access` 解析真实路径，防止符号链接逃逸平台读取策略。此服务策略不约束同 Unix 用户直接运行的 Shell，真正文件执行边界仍由原生 Runtime 沙箱或显式环境负责。

回收仅清最新地图与完整扫描基线；源文件、未提交修改、Run 日志、记忆和成果一律保留。活跃或未交付任务阻止回收，持久和外部项目不自动回收。生命周期维护是显式 `workspace maintain`，当前不安装后台守护进程。

`WorktreeEnvironment(parent)` 默认保留隔离工作树。显式选择 `remove_clean=True` 时，只有工作树无修改、未跟踪／忽略文件，且 HEAD 与创建时相同才回收；新提交（包括空提交）仍保留，不能把干净索引当成果已交付。运行元数据保存 `initial_head`，因新提交保留时的 `cleanup.head` 是实际当前提交；源仓库无关的 HEAD 变化不阻止本次干净旧工作树回收。需要删除保留目录时，先交付其中成果再使用 Git 的显式工作树管理，不按目录名批量删。复现：`python -m pytest tests/test_worktree_delivery.py -o addopts= -q`，只操作测试新建的临时仓库。

## 项目认知与 Context

Physical、确定性 AST 观察与 Operational 信息由标准库分析器维护，模型局部和全局理解由显式回调与 Runtime 服务执行。稳定 ID 不依赖扫描时间，缓存按 Workspace 分区。最新地图用于展示，目录清单完整时另存增量基线；单文件解析失败不阻断基线，目录未完整发现时未观测不等同删除。扫描遵守 Git 忽略规则、安装/仓库边界和审计快照排除，结构事实与模型/运行结论分开；默认模块列表与一键接入流程见[项目接入](PROJECT_ONBOARDING.md)。

上下文来自 Global、Workspace、Task、Session；Task 片内共享，片间临时信息隔离。Session 作用域从真实 Run 推导，不接受调用方仅凭自报 slice 就获得其他片记忆。检索保留来源、范围、失效状态和 `data_only` 标签；资料不能覆盖目标或权限。项目级显式知识可共享，不导入全量历史 transcript。

## Git 与 Auto Git

官方 [Git Integration / Auto Git](GIT.md) 复用 Workspace、已验收 Task 和私有 Events；默认预览，显式选文件后才创建 `refs/praxismesh/tasks/<task_id>` 隔离成果快照，不移动工作分支或用户暂存区、不自动推送。`task complete --git-path` 在真实验收后触发存档；Git HEAD 事件通过原 AutomationService 按 commit ID 去重，不新建 Agent 管理系统。此源码能力已用临时真实 Git 仓库和独立 CLI 进程验证，不代表生产部署或旧发行包已经包含它。

## 分阶段状态

| 阶段 | 可运行交付 | 未验收或尚未实现 |
|---|---|---|
| P0 | 旧框架源码及专属入口已删除，源码清理不改生产实例 | 三工程逐文件全面审查未完成；未删除旧生产治理 |
| P1 | 六抽象契约、SQLite Workspace/Task/Run/Context/Events、CLI/SDK/API、公开 RuntimeRegistry、显式孤儿状态认领 | 可选扩展而非本轮承诺：跨服务附着及原持有者退出后的旧 PTY 保活未实现；不与已验收的服务内 WebSocket 重连／偏移回放混同 |
| P2 | 有界地图、增量、Python AST、可选 JS/TS Tree-sitter、周期维护、模型语义契约 | 其他语言 AST、真实 Sub/Super 理解与成本收益待验收 |
| P3 | 原生 Runtime、ACP 模型协商及 Worktree、PTY、自适应显式绑定到真实 Run/program；显式 OpenSSH 配置及本机 loopback 实传／主机密钥拒绝 | 真实各 Provider 连接、成本对照、异机 SSH／容器实机仍未验收；本机 Docker socket 权限拒绝，未绕过 |
| P4 | 片内消息、四级 Context、FTS5/RRF、本地 Qdrant；官方 BGE-M3 ONNX CPU 小样本与语义记忆进入实际合成 Run 已实测 | 长文本／大批量资源、通用语义质量和收益、原 SentenceTransformers 真权重路径、全部旧共享池迁移仍未完成 |
| P5 | React 工作台、API/SSE、认证双向 WS 终端，真实网络浏览器合成 PTY／回放／手机布局联调 | 真实原生模型 TUI、生产浏览器验收未完成 |
| P6 | Manifest/SDK、固定版本安装、启停/Profile、声明式能力、显式 Linux 单进程 sandbox | 官方索引仓库、网络／多进程插件尚未实现 |
| P7 | MIT 许可、安装元数据、文档／评测工具、[有界命名评估](NAMING.md) 与分发范围隐私检查 | GitHub 公开创建服务端错误阻塞；正式商标／完整依赖许可审查、真实收益评测未完成 |

这里记录运行边界，不是验收账本。单个组件通过测试不代表平台全部功能或原生产迁移成功。

## 迁移与回退

新开发目录与旧部署实例分离，不自动修改用户全局 settings、Hook、Provider 配置、运行服务或资金授权。开发版新状态使用 `PRAXISMESH_DATA_HOME`，默认目录为 `$XDG_DATA_HOME/praxismesh` 或 `~/.local/share/praxismesh`，不用旧 `AGENTOS_HOME`，项目配置使用 `.praxismesh.toml`。新平台不提供 `agentos` 兼容入口；卸下 `praxismesh` 开发版入口或停止新服务即可回到旧系统，旧实例数据无需回滚。本仓不再提供旧框架部署入口；已有实例的退役需独立授权和保留数据，参见 MIGRATION 文档。
