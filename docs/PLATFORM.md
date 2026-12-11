# 平台核心与实施边界

新平台正式名称为 **PraxisMesh**，发行包、Python 导入、CLI 与 `python -m` 入口均为 `praxismesh`。一级 `praxismesh/` 是平台 Python 包，源码通过 `python -m praxismesh` 启动；`legacy/AgentOS/` 仅是保留原名及自身接口的 legacy/opt-in 旧框架，不是新 Core 的前置。旧生产安装 `~/.claude/AgentOS` 不在本平台源码迁移范围内。

## 单一运行链路

`CLI / SDK / API / MCP → Platform → WorkspaceManager / TaskManager / ContextEngine / Analyzer → Runtime Adapter → 原生 Agent`

Core 仅包含纯数据对象和 SQLite。Workspace、Task、Run、Agent、Context、Capability 分别表达项目身份、用户目标、一次执行、逻辑执行者、作用域资料及可协商能力。Coordinator/Worker 是逻辑分工，不是自动授权。API 与 MCP 是薄适配，不维护任务镜像。

## 唯一状态与事务

- `platform.sqlite3` 保存工作空间、任务、运行、事件、显式记忆和项目地图。领域写入与事件同事务提交。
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

Physical、确定性 AST 观察与 Operational 信息由标准库分析器维护，模型局部和全局理解由显式回调与 Runtime 服务执行。稳定 ID 不依赖扫描时间，缓存按 Workspace 分区。最新 partial 地图用于展示，last complete 另存基线，未观测不等同删除。

上下文来自 Global、Workspace、Task、Session；Task 片内共享，片间临时信息隔离。Session 作用域从真实 Run 推导，不接受调用方仅凭自报 slice 就获得其他片记忆。检索保留来源、范围、失效状态和 `data_only` 标签；资料不能覆盖目标或权限。项目级显式知识可共享，不导入全量历史 transcript。

## Git 与 Auto Git

官方 [Git Integration / Auto Git](GIT.md) 复用 Workspace、已验收 Task 和私有 Events；默认预览，显式选文件后才创建 `refs/praxismesh/tasks/<task_id>` 隔离成果快照，不移动工作分支或用户暂存区、不自动推送。`task complete --git-path` 在真实验收后触发存档；Git HEAD 事件通过原 AutomationService 按 commit ID 去重，不新建 Agent 管理系统。此源码能力已用临时真实 Git 仓库和独立 CLI 进程验证，不代表生产部署或旧发行包已经包含它。

## 分阶段状态

| 阶段 | 可运行交付 | 未验收或尚未实现 |
|---|---|---|
| P0 | 旧源码独立保留、生产实例不变、关键链路与终态缺陷定位 | 三工程逐文件全面审查未完成；未删除旧生产治理 |
| P1 | 六抽象契约、SQLite Workspace/Task/Run/Context/Events、CLI/SDK/API、公开 RuntimeRegistry、显式孤儿状态认领 | 可选扩展而非本轮承诺：跨服务附着及原持有者退出后的旧 PTY 保活未实现；不与已验收的服务内 WebSocket 重连／偏移回放混同 |
| P2 | 有界地图、增量、Python AST、可选 JS/TS Tree-sitter、周期维护、模型语义契约 | 其他语言 AST、真实 Sub/Super 理解与成本收益待验收 |
| P3 | 原生 Runtime、ACP 模型协商及 Worktree、PTY、自适应显式绑定到真实 Run/program；显式 OpenSSH 配置及本机 loopback 实传／主机密钥拒绝 | 真实各 Provider 连接、成本对照、异机 SSH／容器实机仍未验收；本机 Docker socket 权限拒绝，未绕过 |
| P4 | 片内消息、四级 Context、FTS5/RRF、本地 Qdrant；官方 BGE-M3 ONNX CPU 小样本与语义记忆进入实际合成 Run 已实测 | 长文本／大批量资源、通用语义质量和收益、原 SentenceTransformers 真权重路径、全部旧共享池迁移仍未完成 |
| P5 | React 工作台、API/SSE、认证双向 WS 终端，真实网络浏览器合成 PTY／回放／手机布局联调 | 真实原生模型 TUI、生产浏览器验收未完成 |
| P6 | Manifest/SDK、固定版本安装、启停/Profile、声明式能力、显式 Linux 单进程 sandbox | 官方索引仓库、网络／多进程插件尚未实现 |
| P7 | MIT 许可、安装元数据、文档／评测工具、[有界命名评估](NAMING.md) 与分发范围隐私检查 | GitHub 公开创建服务端错误阻塞；正式商标／完整依赖许可审查、真实收益评测未完成 |

这里记录运行边界，不是验收账本。单个组件通过测试不代表平台全部功能或原生产迁移成功。

## 迁移与回退

新开发目录与旧部署实例分离，不自动修改用户全局 settings、Hook、Provider 配置、运行服务或资金授权。开发版新状态使用 `PRAXISMESH_DATA_HOME`，默认目录为 `$XDG_DATA_HOME/praxismesh` 或 `~/.local/share/praxismesh`，不用旧 `AGENTOS_HOME`，项目配置使用 `.praxismesh.toml`。新平台不提供 `agentos` 兼容入口；卸下 `praxismesh` 开发版入口或停止新服务即可回到旧系统，旧实例数据无需回滚。旧框架部署仍由原部署生产者负责，参见 MIGRATION 文档。
