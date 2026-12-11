# 源码仓与部署实例迁移

## 主次关系

- 本仓是 PraxisMesh 的唯一开发源；GitHub 是正式上游。
- `~/.claude/AgentOS` 是用户级部署实例；不能在安装副本中修复后忘记回写源码。
- `praxismesh/` 是当前平台，`python -m praxismesh` 是源码入口，`scripts/praxismesh` 仅是便捷脚本；`legacy/AgentOS/` 是保留的旧版可选框架，不是嵌套的新平台，`llm_gateway/` 是独立网关源码。
- SeatMux 是外部依赖，通过其已有官方 CLI／ACP 契约适配；账号、状态与源码不被吞并。

新平台的发行包、Python 包和 CLI 统一为 `praxismesh`，旧 `agentos` 平台命令和导入不再提供别名。配置使用 `.praxismesh.toml` 和 `PRAXISMESH_DATA_HOME`，默认 `$XDG_DATA_HOME/praxismesh` 或 `~/.local/share/praxismesh`。旧 `.agentos.toml`、`AGENTOS_DATA_HOME` 与 `AGENTOS_HOME` 不再作为新平台配置入口；旧文件、数据库和生产安装不自动搬迁或删除。需要继续访问已有平台数据库时，显式使用 `praxismesh --data-home /path/to/existing-platform-state ...`，先备份并遵守实际数据库版本约束；这不是导入旧框架或生产实例数据的授权。角色、地图、运行收据等已版本化的 `agentos.* /1` schema 标识保持原值，它们不是 Python 导入或 CLI 兼容层。旧框架与网关的独立接口、配置和部署路径仍按其原契约保留。

## 本次源提取边界

从已安装实例提取通用 Python 源码、JSON Schema、兼容操作文档、网关代码与测试、发布脚本和技能源。旧 `coop/` 仅提取根 Python 文件与 `tools/`、`agentos/` 下源码。

没有提取：

- 业务项目配置、源码数据、运行成果、会话和任务记录；
- live／candidate provider 配置、账号池、token、vault、账本与缓存；
- 旧 `.git` 历史、venv、下载的第三方仓库、构建面板和历史验收结果；
- 用户全局 settings、个人 CLAUDE.md 和其他项目的规则。

旧宿主中的业务包位置只用于向后兼容。安装器现在优先 `shared/AgentOS`，然后才考虑旧布局。默认账号材料位置也改为 XDG 配置目录，可通过实例环境变量指定，源码不携带开发者机器路径。

## 安装与更新

新平台按根 README 安装。需要旧宿主兼容能力时，在源码仓运行：

```bash
python3 scripts/deploy_host.py --home ~/.claude/AgentOS
python3 scripts/deploy_host.py --home ~/.claude/AgentOS --apply
```

第一条计划不写目标；第二条只部署共享兼容包。不修改旧入口、settings、项目注册、网关服务、生产配置或业务状态。

入口／Skill／Hook 切换属于独立安装步骤，见 `legacy/AgentOS/docs/USER-HOST-DEPLOYMENT.md`。它会生成带备份和漂移保护的宿主安装记录。不要以“源码已部署”推断“正在运行的实例已加载”。

网关仍从其实际部署实例运行，不从开发工作树启动生产进程。变更源码后先测试，再通过既有发布流程更新实例。不要把本仓示例配置覆盖到 live 配置，也不要重新导入旧实例的 Git 历史。

## 本机和平交接

本地部署采用先并存、验证后再选择切换的方式，不以安装新包推断旧业务已迁移：

- 新平台安装为独立的 `praxismesh` 工具，使用独立 Python 环境；不覆盖旧 `~/.claude/AgentOS/agentos`，不创建指向新平台的 `agentos` 别名。
- 新状态使用独立的 `PRAXISMESH_DATA_HOME`，默认 `~/.local/share/praxismesh`。不自动导入旧任务、记忆、会话、账号池、凭据或账本；更不能重放结果未知的外部操作。
- 新工作台仅监听 loopback；已有服务占用默认端口时选择空闲端口，例如 `praxismesh serve --port 8766`，不停止或接管旧监听者。若配置用户服务，只管理独立的 `praxismesh.service`。
- 已在旧体系执行的任务继续由原持有者负责，允许自然结束；新安装不会更改既有 Hook、Skill、模型路由、工具权限或业务授权。跨体系任务接管须另行明确归属、保留已交付成果，并核实未决副作用；两套系统不能同时成为同一任务的真源。
- 验证安装后的 CLI、工作台静态资源、未认证 API 拒绝和认证后的只读接口；这些检查不调用模型、不制造示例业务任务，也不宣称真实模型或业务迁移成功。
- 回退只停止新服务、移除新工具安装，保留新旧数据。若本次使用用户级 systemd 与 uv，可执行 `systemctl --user disable --now praxismesh.service` 和 `uv tool uninstall praxismesh`；它们不应删除数据目录、改写旧入口或重启网关。新 unit 文件由其实际部署者单独管理。

## 一级包与旧框架隔离

当前结构采用 flat layout：`praxismesh/` 直接位于仓库根，原 `src/` 源码层已去除；同名根启动文件迁到 `scripts/praxismesh`，避免与包目录冲突。正常使用 `python -m praxismesh` 或安装后的 `praxismesh`；旧框架只在显式选择 `PYTHONPATH=legacy` 时通过 `python -m AgentOS` 使用。旧生成元数据保留在忽略的迁移目录，不作为有效源码。

Setuptools 从 `.` 显式发现且仅包含 `praxismesh` 与 `praxismesh.*`，关闭隐式 namespace 发现；`legacy/`、`llm_gateway/`、应用与测试不混入新平台 wheel。pytest 的 `legacy` 导入根仅供显式旧框架回归使用，不是新 Core 的运行依赖。验证发行物必须在仓库外的独立环境进行，避免 flat layout 的当前目录导入掩盖漏打包。wheel 从新 sdist 构建，不复用历史 `build/lib` 残留。

采用依据：[PyPA：src layout 与 flat layout](https://packaging.python.org/en/latest/discussions/src-layout-vs-flat-layout/) 说明一级包可用及源码导入遮蔽问题；[Setuptools：显式包发现](https://setuptools.pypa.io/en/latest/userguide/pyproject_config.html) 提供发现范围与 namespace 配置。选择一级明确包而非根目录散铺模块，满足源码可见性，同时隔离旧框架和独立网关。

旧框架部署的 `source_root` 始终是仓库根，包根解析优先使用 `legacy/AgentOS/`，并保留旧源码布局解析；符号链接、路径包含关系、显式 apply／rollback 边界不放宽。源码结构调整不改变生产包名、服务、用户设置或数据位置。

## 已核对的旧框架复用边界

- `python -m praxismesh` 直接进入 `praxismesh/cli.py`，不先运行旧 Mission／CAP／协作治理。旧 `python -m AgentOS` 通过 `legacy/AgentOS/interfaces/cli/agentos.py` 独立进入兼容框架；保留源码不等于把它变成新平台的前置条件。
- `legacy/AgentOS/core/process_output.py` 的 `OutputCapture`／`BoundedLog` 保留有界诊断、预算超限和采集失败事实，进程启动、期限及进程组回收仍由调用方拥有。该模块可作为成熟实现参考，不为复用它把整个旧框架引入只依赖 Python／SQLite 的 Core。
- `legacy/AgentOS/knowledge/context.py` 的显式来源、同 scope 降级、来源非验收权威及上下文预算语义保留在兼容路径。其 Mission／CAP／合同／经验／记忆 producer 不与新四级 Context 同时充当同一任务的真源；不批量导入旧记忆、来源台账或交接正文。
- 旧 `legacy/AgentOS/coop.py` 的入口使用独立 LEASE.log／会话登记，其角色标签不承担动作授权。新平台不把这些登记或旧固定角色标签映射为通用工具权限，也不为精简而删除仍有兼容消费者的旧源文件。
- 已核对 `legacy/AgentOS/coop/runner.py` 的终态校验、失败分类、验收与重试分支，以及 `subordinate.py` 的结果出口：进程退出码零不足以交付成功；结构化终态、权限拒绝与独立验收分别消费，权限拒绝／预算终态／外部等待不得换会话重试。旧收据区分 `execution_ok` 与 `acceptance`；不把兼容模式的执行成功映射为新 Task 已验收，也不让旧 Runner 接管新平台原生运行时。已补修流式进程出口：即使未启用可选资源准入，CLI 退出后仍检查并尝试回收本次同进程组后代；发现遗留后代不计成功，不能因后代已关闭 stdio 而漏检。复现与回归使用 `python3 -m pytest legacy/AgentOS/tests/test_runner_process_cleanup.py`，只运行临时本地 Python 进程，不调用模型。
- `legacy/AgentOS/coop/git_workspace.py` 提供 detached worktree 准备及显式文件级 CAS 回源，不是任务验收后的 Git 快照。保留其原有消费者、冲突／部分应用事实及失败候选；不以多文件回源冒充事务或自动提交。新平台隔离 ref 存档不移动工作文件，且保留原生 ref hook，不能直接复用旧模块关闭 hook／全局配置的 Git 命令策略；两者用途和副作用边界不同，见 [Git Integration](GIT.md)。
- `legacy/AgentOS/coop/handoff.py` 的 `RESUMED` 仅记录交接接收，不证明任务完成或获得业务授权；`integrations/claude_code/adapter.py` 的 Agent 标识也不承担授权。保留兼容交接文件，不将其正文自动导入新 Context 或提升为高优先级指令。
- `integrations/claude_code/execution_hooks.py` 的 Stop 适配只处理显式绑定的会话，继续次数有界，读取异常和预算耗尽保留未完成；不把无就绪任务当成验收成功，也不将它安装成新平台的默认 Stop 门禁。`session_brief.py` 仅输出同任务片的 Mission 摘要，未知归属不注入全局进度，身份登记不证明存活。
- `integrations/claude_code/mission_execution.py` 保留旧 Mission 的租约／fencing 发布与文件级 CAS；结果保存及可重建知识投影不自动推进 DONE，未知启动状态不自动重派。其 `verify_only` 只消费已有工件、执行显式独立验收命令，不启动模型。已补修独立命令出口：主进程退出后若仍有同组后代，收据保留真实 `exit_code`，但以 `descendants_at_exit=true`／`PROCESS_GROUP_REMAINED` 返回 FAIL；尝试回收后代不能反向证明验收已完成。原 PolicyEngine 审批、输出预算及输入漂移校验保持不变。
- `integrations/claude_code/communication_hook.py` 的普通入口将 `ListAgents`／`SendMessage` 交还原生协作；只有验证过的显式任务片入口才能启用 `strict_slice`。保留私有上下文路径保护，不把片登记变成所有普通消息的前置条件；返回放行时不输出 `permissionDecision=allow`，避免覆盖原生权限。`pre_tool_use_hook.py` 的旧领域动作分类及 PolicyEngine 仍属可选兼容集成，不充当新 Core 的通用权限引擎，也不是 OS 沙箱。

以上是上述模块的源码链路与保留／隔离决定，不代表三工程已经逐文件全面审查，也不授权部署、迁移业务数据或删除旧生产机制。

旧 Runner 的 `TaskSpec(allowed_tools=[])` 现在保留空集合并可往返序列化；省略或传 None 仍使用既有四工具默认值。Runner 对空集合显式发送 `--tools ""` 并拒绝 `mcp__*`，不派生无用自动审批规则；非空工具面和原有仅权限规则的回退语义保留。`make_sanitized_env` 继承宿主 `CLAUDECODE`，不再清空原生保护；拒绝时不能靠删除标记重试。语义参考 [官方 CLI reference](https://code.claude.com/docs/en/cli-reference)：`--tools` 限制内置工具，`--allowedTools` 是自动审批而非工具白名单，MCP 需另行限制。新增 `legacy/AgentOS/tests/test_runner_tool_scope.py` 初批 9 failed、1 passed 中六项只是夹具未创建显式 state_root；修正夹具后，真实构造／argv／环境反例为 5 failed、5 passed。修后与已有进程清理两文件 14 passed，日志为 `.migration/legacy-runner-tool-scope-before.log`／`legacy-runner-tool-scope-repro.log`／`legacy-runner-tool-scope-fixed.log`。复现命令：`python -m pytest legacy/AgentOS/tests/test_runner_tool_scope.py legacy/AgentOS/tests/test_runner_process_cleanup.py -o addopts= -q`。argv 测试经过实际旧执行器和临时状态，在公开 executor 接缝停止，禁止 Popen，不伪造模型或任务成功；环境只用合成值。没有执行官方 CLI、真实模型、修改用户设置／角色权限或部署，不以参数验证声称实际原生权限或 OS 沙箱验收。

## 新平台原生收据消费修复

`runtime/receipts.py` 校验明确提供的 SeatMux 包装退出字段：只有实际整数零有效，null／布尔／浮点／文本等保持 Unknown；非 null 错误字段不能由成功标记抵消，容器形式的状态／错误码不触发集合哈希异常。新增 `tests/test_receipt_integrity.py` 首批 21 failed、4 passed，包含误成功、错误分类及 TypeError，其中“直接 CLI 缺重复退出字段也必须 Unknown”是错误测试期望，后已撤回，不将它算作产品缺陷。真实临时客户端经 Platform、Task、Run 的四个容器字段反例另有 4 failed、7 passed、18 deselected；SDK 仅将相邻三行的四个常量集合比较改为等价 tuple。中间批次虽有 81／86 passed，但交叉核对 SeatMux `RunResult`／公开契约后，既有直接接入测试暴露新增门禁的 3 failed：CLI 不生产 `seatmux_exit_code`，实际退出码由外层 Runtime 观察，不能要求 JSON 重复自报。修复撤回该门禁，不补造字段；最终新测试、原收据及完整外部接入三文件 83 passed。日志为 `.migration/platform-receipt-integrity-before.log`／`platform-receipt-integrity-fixed.log`／`platform-receipt-observer-before.log`／`platform-receipt-observer-fixed.log`／`platform-receipt-direct-compat-before.log`／`platform-receipt-direct-compat-fixed.log`；中间绿灯不替代最终兼容结论，不累加覆盖数。真实合成客户端的退出码 0、文件、原始收据及权限拒绝均保留，成功仍只到待验收；未改 SDK 其余已有组织逻辑、权限或重试。包装字段是明确模拟数据，不是实际 SeatMux、官方客户端或模型验收，没有改变生产状态、增加费用或更新旧冻结发行包。契约与复现见 [平台收据说明](PLATFORM.md#唯一状态与事务)。

## 隔离工作树成果保留

修复 `WorktreeEnvironment(remove_clean=True)` 将“索引干净”误当“成果可删除”：创建时记录工作树实际 HEAD，清理前 HEAD 已变化则保留目录与新提交，即使提交后没有未提交文件或只是空提交。未变化且无脏／未跟踪／忽略文件的工作树仍可回收；源仓库无关新提交不构成全局阻塞。新 `tests/test_worktree_delivery.py` 修前 3 failed、1 passed，修后与既有四项 Worktree 节点两文件 8 passed；日志为 `.migration/platform-worktree-delivery-before.log`／`platform-worktree-delivery-fixed.log`。使用真实临时 Git 仓库与合成 Runtime，确认实际提交文件、HEAD、原仓库隔离及退出码 0，不提交用户工程；保留文件中已有 SSH 修改，不改 Container 或 Docker 权限。这是有界回收判据修复，不声明并发外部写者的文件系统事务或任务整体验收。使用见 [Workspace 说明](PLATFORM.md#workspace)。

## 已核对的 SeatMux 任务接口边界

已只读追踪其第一方源码的 `/v1/tasks → 共用 Jobs → operations.run_request → Store.reserve → native／ACP → Store.release → RunResult` 链路，以及静态 `contract`、模型／配额数据契约和隔离启动器。此处记录代码保留决定，不是运行账号、登录、额度、模型或服务的验收。

- SeatMux 自己拥有账号／配额／租约的 SQLite 真源。保留原子选号、PID 启动身份判活、认证维护独占和 `max_parallel=0` 的既有含义；平台不复制这些表、不另造账号轮换器，也不把未知／过期／忙碌当成已耗尽。
- 启动前核验可在既有内部准备流程中考察其他合法账号；业务执行不放进该循环。平台消费者保留启动状态和权限拒绝，不因最终收到错误就自动跨账号、模型或通道重放。
- ACP 默认不批准工具；仅消费明确的本次精确工具许可或权限处理器返回的 `allow_once`，不记住永久授权。隔离能力不可用时保留错误，不回退宿主登录态。平台适配契约见 [Organization](ORGANIZATION.md)，不将插件声明冒充 OS 隔离。
- 保留真实 `protocol/auth_method/stop_reason/process_cleanup/native_exit_code`；ACP 的受控 SIGTERM 必须与实际回收结果共同判断，不把任意 `-15` 改成 `0`。`RunResult.model` 不证明实际 served model，运行成功也不自动证明平台 Task 验收。
- Gateway 与 Web 共用 Jobs 和原有检查预算，Host／Origin／请求体预算在挂载服务入口统一实施；不为新平台接线启动另一套 SeatMux 服务或修改其运行配置。CLI `schema` 是静态契约，不证明安装、认证或模型可用性。
- `model_api.py`／`messages.py` 的消息通道复用同一选号与租约入口，只挂载每次会话的临时工作区。工具中继只公布调用方声明的目录，业务调用等待调用方执行并交回结果，不在 SeatMux 本地执行这些工具；工具引用也只从该目录展开。HTTP 单轮回收后返回工具调用，历史工具结果作为对话数据消费，不自动重放历史调用，也不保留另一个粘滞会话池。
- `service.py` 的服务管理继续由 SeatMux 显式入口拥有；已有 unit 的接管需明确参数，更新后不自动重启。已在独立 SeatMux 源码修复更新器的源根识别：只认本包直接 `src/seatmux/service.py` 布局、Git 标记和 `project.name=seatmux`，不将 `.venv/site-packages` 的任意祖先工程当成 SeatMux 源码并对其更新。该改动没有 vendoring 到本仓，也不证明现有安装或运行服务已更新。

- 已补读 `checks.py`／`health.py`／`verification.py`、CLI、登录与浏览器交接、`agy_quota.py`、完整 Web 路由和三个静态界面资源，以及 `seatmux.sh`。保留共享检查预算、同账号同代际合并、认证维护租约、官方 URL 校验和失败退避；安装检测只报告版本，不作为登录或任务成功证明。直查额度只消费所选 managed profile 的有效 access token，不复制、刷新或持久化 token；拒绝／限流／超时保留独立错误，不冒充零额度，`quota_transport=cli` 仍可不读取凭据。
- 已在独立 SeatMux 源码修复额度缓存展示：不能永久沿用响应中的 `fresh`；现有轮询（包括断线分支）按原快照的观测时间、TTL 和全部窗口重置时间更新过期标记，保留上次读数，不另建查询循环、自动重放或账号轮换。`python3 -m pytest tests/test_static_quota.py` 使用已有 Node.js 执行实际页面函数，覆盖期限边界、未来／缺失时间、同一响应随时间过期、重置、断线重绘，以及未知／忙碌／拒绝／真实零值的区分；这不是浏览器或真实额度验收。该界面改动同样没有 vendoring 到本仓或更新正在运行的服务。

上述范围覆盖 SeatMux 的 `src/seatmux` 第一方 Python 模块和静态资源、源码默认配置及启动脚本，不包含真实账号配置、凭据或状态数据，也不以源码阅读代表测试逐项通过。服务生命周期的源码审查与隔离单测不证明真实 systemd 启停、自启或升级已经验收；此局部审查也不代表三工程 P0 整体完成。

## 已核对的网关门面边界

- 已读取 `llm_gateway/app.py`、`policy.py` 和 `core/middleware.py`，并追踪 `Gateway.inspect` 及其生成调用方。`x-agentos-*` 归因头不授予权限或切换模型池；其中角色归因可作为既有 CPA 账号选择的资源偏好（Sub 优先低剩余额度），不是准入或业务授权；模型清单公开可用入口名而不把上游真名伪装为合法 alias。模型／池编辑仍只写既有候选生产者，`published=false` 不等于运行配置热生效。
- 保留既有量化路由策略和可选 IR 改写链；改写中间件失败后跳过的语义只适用于可选改写，不可当成原生权限或业务审批的失败放行机制。平台不复制网关模型池，也不把其配额刷新循环变成 Core 前置依赖。
- 已修复本地 `POST /v1/messages/count_tokens` 的字段转换错误出口：与生成入口一致，将预估器的类型／数值转换异常转成协议形状的 HTTP 400，不回显原始字段值，不让客户端输入错误冒充 HTTP 500。预估仍是既有 chars/4 近似，不是官方 tokenizer 或真实 usage，也不新增模型请求。`python -m pytest tests/test_count_tokens.py tests/test_gateway_translation.py` 可从网关源码目录复验，使用临时空配置／账本和隔离 ASGI／MockTransport，不进入服务生命周期或改变生产实例。

- 已补读完整 `config.py` 与 `types.py`：配置只声明凭据引用，实际环境／账号文件仍由实例生产者拥有；池展开替换模板并重写 alias／group，统一执行目录只派生 HTTP 投影，平台不再另写一份资源池。源码阅读没有调用 live 配置加载或导入真实账号材料。
- 已修复 `PaygLimits` 可接受 `NaN`／无穷值／负数的缺陷：尤其 `cost_first` 下 `spend >= NaN` 永远为假，会使显式硬上限失效。数据构造拒绝非法上限，配置加载将其转换成既有 `ConfigError`，保留 `None`、零上限、默认只告警模式与原钱闸含义，不改运行预算或付费授权。`tests/test_payg_limits.py` 与既有 `test_config.py`／`test_control.py` 三文件批次实际通过。
- 已修复窗口 `limit`／`seconds` 的非有限数值可进入配额／量化路由的问题：`WindowSpec` 保留正数要求并明确有限性，配置层在进入运行时前返回带 provider 上下文的 `ConfigError`。`tests/test_window_spec.py` 与既有 `test_policy.py`／`test_quota.py` 三文件批次实际通过，正控保留原量化容量与完整块数量，不调用上游。

- 已补读 `pool.py`／`accounts_md.py`／`targets.py`／`sub_pool.py`：保留导入器按表头识别、凭据去重、原文件校验和原子写入；执行目录的账号策略引用不是实际选中账号，完整池只在可证明未启动时顺流，不能在权限拒绝或启动未知后重放。未调用这些入口读取实例账号或执行任务。
- 已修复池加载器仅校验 slug、却容许不同 active slug 使用同一裁剪后凭据的问题，避免同一凭据被展开成两份容量；错误只说明冲突 slug，不输出 key，非 active 历史与文件原文保持不变。相关合成测试覆盖配置实际展开、首尾空白、历史顺序与原文件保留，不以不同 key 推断真实独立账号或额度。
- 台账测试原有默认探测真实明文文件的行为已改为显式 `GW_TEST_ACCOUNTS_MD`：默认跳过而不读取实例台账。默认合成回归与显式合成 Markdown 的解析入口均已实测；没有导入真实凭据，也没有把跳过项计为通过。
- 已修复 `sub_executor.py` 的正常退出回收缺口：CLI 关闭 stdio 并退出后，仍检查本次自有进程组，有后代时有界 TERM→KILL，不能因成功 JSON 而计成功；无效 JSON 同样回收，权限拒绝仍优先保留。失败结果保留真实 `native_exit_code`，不把组长零退出码改写成虚假进程失败码。`test_native_sub_cleanup.py`／`test_sub_executor.py`／`test_sub_pool.py` 三文件实际 58 passed，包含忽略 TERM 的真实本地合成后代，不启动官方 CLI 或模型，不证明生产已加载修复。

- 已补读完整 `lifecycle.py` 与 `native_messages.py`，追踪 Router 的续接谓词；修复 `cost_first` 的 PAYG 既有粘滞会话绕过当日硬上限的问题。续接的新请求仍需既有 `PaygLimits.blocks` 检查，不取消已在途请求；默认可用性优先、软限、免费渠道及 Plan 续接规则保留。新增 `test_payg_session_limit.py` 与既有生命周期／瞬时故障付费保护三文件实际 33 passed，真实 Router＋临时账本证实拒绝且不释放在途冻结；未修改运行钱闸或付费授权。原生桥接的源码阅读不等于真实 ACP 验收。
- 已补读完整 `engine.py`，确认内部 thinking-only 预算重试也会新增上游消费；首笔结算后复用现有 PAYG 准入，达到硬上限以 `429/payg_hard_limit` 终止，不转其他目标重放，首笔费用保留。扩展后的钱闸测试与既有协议转换／换路三文件实际 45 passed；修前两个合成反例均继续发出第二次请求。默认模式及未设硬限仍保持原重试行为。此检查不是对在途最终费用的绝对上界保证。文档同时更正过时的八次截断预算及默认硬闸表述；引擎其他既有代码保留，不因源码阅读而声称全引擎运行验收。
- 已补读 `quota/ledger.py`，追踪 `QuotaManager.reserve`／`settle` 的实际调用；新账本写入在开启事务前拒绝非有限金额、时刻、TTL 和溢出的到期时刻，避免 NaN→NULL 导致结算半完成或无穷值污染窗口。默认 TTL 在创建目录／数据库前校验；有限负 TTL、负 epoch、零用量及手工对账的有限调整保留。新增 `test_ledger_numeric.py` 与既有 `test_quota.py` 两文件回归通过，检查拒绝后冻结未变、无在途事务且仍可正常结算；只用临时 SQLite，不读写实例账本或追溯清理历史记录。

- 已补读 `providers/` 四个第一方模块及完整 OpenAI codec，追踪引擎流式消费与结算；修复 `prompt_cache_hit_tokens` 在流式适配器／IR 中未识别、与既有非流式口径不同的问题。两处沿用既有字段优先及标准字段回退，不改价格或原始直通字节。新增 `test_openai_cache_accounting.py` 与既有流式内存／OpenAI codec 三文件实际 47 passed：使用合成 HTTP 响应验证两协议、流式／非流式均按相同缓存拆分结算到临时账本，一次请求一笔结算，重复累计量不加倍；不是实际上游价格或节省收益实测。适配器过时的 LiteLLM 必需说明已更正为现有 Core IR 分工。

- 已修复原生直通的用量转换异常出口：非流式适配器的类型／数值转换错误保留 Unknown 并沿用估计结算；流式累积器遇到错误后丢弃不完整计数，本次后续帧不能将它重新伪装为完整实测。回复正文／原始流字节不重写，持久请求记录为 `usage=null`／`usage_known=false`，不重放生成。新增 `test_invalid_native_usage.py` 与既有流式内存／缓存结算三文件实际 40 passed，合成分块响应验证流关闭、冻结及活动请求释放、单次调用与单次结算；回归为合法 JSON 内非法计数，不声明任意损坏 JSON、严格 IR 或自定义适配器均获此兼容行为。

- 已修复同一 Unknown 在统计 API 被兼容零值掩盖的问题：`RequestRecord` 保留既有计数字典并增加 `usage_known`；`stats.by_provider` 增加已知／未知请求数与 `usage_complete`，token 小计和缓存比率只来自已知子集，无有效输入分母时比率为 `null`，实测有输入但零命中仍为数值 0。`stats.recent` 增加 `usage_known`。新增 `test_usage_statistics.py` 与非法原生用量／活动请求三文件实际 29 passed，真实 `_log`→临时 Ledger→统计消费覆盖未知、实测零、混合及实测零命中；未改数据库 schema，也未把此 API 回归当浏览器验收。

- 已补读完整 `quota/official.py`，修复其数值入口接受 `NaN`／无穷值的问题，避免未知剩余比例被钳制为满额并压过真实低余额账号；超大整数转换失败也归无读数。共享 `parse_moment` 拒绝非有限 epoch 并统一为 `ValueError`，Provider 配置和池加载继续使用既有上下文错误；合法零／负 epoch、ISO、未设置语义保留。新增 `test_official_numeric.py` 与账号池两文件实际 69 passed，合成刷新链证明坏读数不能覆盖或续期上次真实观测。此前官方／配置三文件批次为 102 passed、4 个新 YAML 夹具缺 `cache_domain` 失败；已补字段并在上述受影响文件复验，原失败日志保留，不将其写成三文件整体通过。所有网络调用均为 MockTransport，不查询真实额度、不读实例密钥或修改运行实例。

- 已补读完整 `quota/collectors.py`／`quota/cliproxy.py`：非有限响应头不成为限额或无限冷却，坏 bucket 不污染其他读数，无效 reset 不抹掉有效限额，用量头转换溢出可沿既有顺序回退。CPA 超大整数比例归账号级错误，后继健康账号仍被采集，不标记坏凭据停用、不增加请求重试或改变账号顺序。新增两个数值测试文件修前 18 failed、6 passed；修后与既有 `test_quota.py` 三文件 55 passed，既有 `test_cliproxy_quota.py` 单文件 44 passed。合成双账号链明确核对坏账号三主机、健康账号一次及凭据列表一次，共五个 MockTransport 请求；不访问真实凭据、额度或服务。失败与修后日志分别保留于 `.migration/gateway-header-account-numeric-before.log`、`gateway-header-account-numeric-fixed.log`、`gateway-cliproxy-numeric-regression.log`。

- 已补读完整 `control.py`／`events.py`，沿 `EventBus.errors`→控制面快照／`notify-test` 追踪错误消费。修复桌面通知忽略非零退出、CLI 错报无异常的问题；Telegram 在边界内将可能包含 token／代理凭据的异常文本替换为类型及 HTTP 状态码，不改变默认关闭、显式代理、级别过滤或其他通道的投递，也不自动重试。新增 `test_notifier_failures.py`：首次 14 failed、1 passed 含合成事件零时间被总线补齐导致的比较错误；修正夹具后、产品修复前为 12 failed、3 passed。修后与既有事件／控制面三文件 51 passed，覆盖同步／异步错误隔离、真实零退出正控、HTTP 类别与状态码保留、请求构造错误隐私、响应关闭及 CLI 失败码。仅 monkeypatch 进程／HTTP，不运行真实桌面命令或第三方推送；日志保留在 `.migration/gateway-notifier-failures-before.log`、`gateway-notifier-fixture-fixed-before.log`、`gateway-notifier-failures-fixed.log`。成功入队或无传输异常不等于收件人已收到。

- 沿控制循环的实际等待补修 `_parse_control`：共用数值入口及预警档位拒绝非有限值，转换异常统一为带字段上下文的 `ConfigError`；`tick_s` 必须有限且为正，防止巡检无等待或 `stop.wait` 溢出退出。`null` 标量默认值、有限小数周期、预警排序及零回切停留／间隔的既有语义保留。新增 `test_control_numeric.py` 使用合法合成 YAML 修前 47 failed、7 passed；修后与既有配置／控制面三文件 109 passed，日志为 `.migration/gateway-control-numeric-before.log`／`gateway-control-numeric-fixed.log`。仅验证配置加载与既有控制面行为，不以此宣称生产线程、真实额度刷新或回切已经验收；未更新 live 配置。

- 已补读完整 `core/ir.py`、Anthropic codec、`core/fidelity.py`、`core/stream.py`，沿两个 codec→Collector→引擎结算定位跨协议非法计数问题：Anthropic 原来静默按零，OpenAI 可打断有效回复；流中部分合法读数也不能证明整次用量。现有 `usage` 事件的 `None` 明确标记无效，Collector 清空并保持本次 Unknown，两端 codec 捕获计数转换错误；正文继续转换，既有结算保持 `usage=null`／`usage_known=false`，不重放。新增 `test_invalid_ir_usage.py` 首轮 28 failed、2 passed 中有 12 个合成 provider 漏设 `translate: true` 的夹具失败；只在夹具显式启用后，12 个 Gateway 反例全部真实失败（18 deselected）。修后新文件与两端 codec 三文件 84 passed，覆盖两协议方向／两种模式、真实零与缺失区分、错误前后部分计数不冒充完整、流关闭及一次生成一次估计结算。原失败及修后日志保留在 `.migration/gateway-invalid-ir-usage-before.log`、`gateway-ir-usage-fixture-fixed-before.log`、`gateway-invalid-ir-usage-fixed.log`。不改变翻译默认开关、路由、模型池或实例配置；流式已发计数字段不能回撤，不将协议占位值当账本实测，也不扩大为任意损坏协议兼容承诺。

- 已补读完整 `core/tools.py`／`candidates.py`／`groups.py`／`sessions.py`／`rest.py` 及 codec 公共契约／注册表：保留显式翻译、原生入口优先、现有会话身份与工具配对／ID 处理、统一错误分类及冷却作用域；源码阅读不等于所有边界或生产行为均已验收。修复共享子组递归重算：只在单次 `parse_groups` 内复用完成结果，不缓存未完成节点或跨次载入结果，不改 Router。新增 `test_group_expansion_reuse.py` 修前 5 failed、2 passed，深度 4／7 合成共享图分别重复校验同一叶子 31／255 次；修后均为一次，跨次更改重新解析、旧结果不变，环／非法引用仍失败。新文件与既有组／配置三文件 56 passed，日志为 `.migration/gateway-group-expansion-before.log`／`gateway-group-expansion-fixed.log`。这是有界解析工作量回归，不是代表性生产性能或模型收益证明，无真实模型请求或路由配置变更。

- 已补读完整 `switcher.py`／`server_search.py`／`router/breaker.py`；搜索契约与原生半开探针逻辑保留，阅读没有读取宿主 MCP 设置、联网搜索或探测运行服务。切换器的 `sync_ledger` 改为 SQLite 在线 backup：先保存目标含已提交 WAL 的一致性快照，使用只读来源连接，不逐文件复制 WAL／SHM、不强制 checkpoint、不吞错误；新备份权限 0600，BUSY 进度检查限时 30 秒，失败只清理本次未完成备份，已完成备份保留。无来源／同一本账明确跳过；同步失败返回 5，不继续改服务／设置。账本首轮五失败包含真实缺表备份、打开错误被吞、错误出口及两个新增跳过返回值契约；修后首批 12 passed、63 deselected（含合成锁超时）。服务单元备份失败返回 6，不继续写新单元；探活失败只使用当次备份，不使用旧尝试残留，不把写回／重启请求伪称已恢复健康，角色标签也不再冒充权限隔离。新增状态反例修前 5 failed；最终两个新文件＋既有 `test_cpa_ops.py -k switcher` 三文件 17 passed、63 deselected。所有 DB、settings、unit、systemctl 与探活均为临时材料／替身，没有调用真实切换、修改真实 settings 或重启服务。日志为 `.migration/gateway-switcher-ledger-before.log`／`gateway-switcher-ledger-fixed.log`／`gateway-switcher-state-before.log`／`gateway-switcher-safety-final.log`。这只修复局部数据一致性与真实错误报告；快照后的新增写入、活跃业务排空与整体无损切换仍未验收，不宣称原子回退或零 502，也没有自动晋升／部署授权。

- 已补读完整 `cli.py`（1064 行），修复 `migrate-ledger` 目标主体已有消费／未过期冻结时漏算基数、把正确合并误报失败的问题；现在按原主体基数＋待迁各腿逐主体核对，仍验证具体主体而非无意义的全库总额。`Ledger` 增加实际消费的只读打开选项，仅 dry-run 使用 SQLite `mode=ro`，跳过 mkdir／schema DDL／journal 切换，默认可写路径不变；命令用 closing 保证提前返回也关闭。新增 `test_ledger_migration_cli.py` 两个真实反例修前 2 failed、4 deselected：正确合并为 18.5 却只拿 10 比较，以及 dry-run 改写旧库字节／journal。修后新文件＋账本数值＋既有配额三文件 75 passed，验证旧库字节与目录不变、只读写入被 SQLite 拒绝、不创建缺失父目录、空操作关闭连接、原主体及各腿消费／冻结和不相关主体保留、迁前备份仍能读到原值。日志为 `.migration/gateway-ledger-migration-before.log`／`gateway-ledger-migration-fixed.log`。仅临时合成账本与配置对象，没有执行真实迁移、停起服务、探测模型或读运行账号材料；CLI 其余运行时命令不能因源码已读便算执行验收。

- 已修复 CLI `_probe_one` 在有效正文之后因可选 usage 转换错误抛出、导致 `_gather` 丢掉整批诊断的问题：类型／数值／溢出错误只留下“计数无效，费用未知”，不伪零、不重放已有正文或另探账号；现有无正文／网络失败、账号有界顺序及总期限保留。新增 `test_probe_invalid_usage.py` 修前 12 failed，修后与既有 `test_cli_probe.py` 两文件 22 passed；从 `cmd_probe` 消费两渠道 JSON，覆盖两适配器、三个合法 JSON 内坏计数及 CPA／非 CPA，验证健康行保留、每渠道一次 MockTransport 请求、CPA 只用首个账号、JSON 不创建账本。日志为 `.migration/gateway-probe-invalid-usage-before.log`／`gateway-probe-invalid-usage-fixed.log`。测试未运行真实探测或消费模型额度；这里的探测 OK 只指有效正文，不提升为真实业务任务、完整费用、原生权限或生产 breaker 的成功证明。

- 已补读完整 `router/affinity.py`，沿真实 `/admin/health` 消费发现：择路 `get` 会清除过期项，快照却仍显示它，活跃域也仅过滤而不回收。两观测出口现在复用 `get` 的 TTL 判定清理，不续期或改变降级／失败链；恰好 TTL 有效、超出失效，未过期失败绑定仍为 `reselect`。新增 `test_affinity_expiry.py` 修前 8 failed、1 passed，修后与既有作用域／换路绑定三文件 31 passed；包含真实 ASGI 健康接口、同会话不同 alias、闲置项回收、驻留时钟不变、失败链保留及零账本消费。日志为 `.migration/gateway-affinity-expiry-before.log`／`gateway-affinity-expiry-fixed.log`。没有启动 lifespan、刷新额度或模型调用；仅访问观测出口时清理，不承诺无查询时定期回收，也不把活跃绑定数当执行任务数或实际缓存证明。未改 Router、实例配置或持久 CPA 绑定库。

- 已补读完整 `cpa_accounts.py`／`cliproxy_affinity.py`：保留平台前缀登记、资格筛选、会话哈希持久化、模型级冷却和显式旧库导入，未读取真实 OAuth／账号库。修复可选缓存 mkdir／mkstemp 异常穿透，使成功内存镜像更新后的旧额度读数来不及失效；已有写入错误也不再静默，告警只记类型及处理提示，不输出异常原文。新增 `test_cpa_cache_failure.py` 修前 7 failed、1 passed（四个创建错误穿透，三个缺少告警），修后与既有账号同步两文件 33 passed；五个 IO 阶段验证原缓存保留／临时文件清理，真实 Gateway 刷新消费验证镜像生效、旧读数清空和零账本消费，手工 overlay 写入仍严格报错。日志为 `.migration/gateway-cpa-cache-failure-before.log`／`gateway-cpa-cache-failure-fixed.log`；使用边界及复验命令见 [网关账号镜像说明](../llm_gateway/README.md)。没有真实平台请求、模型调用、服务操作或持久账号绑定库修改；源码阅读不证明所有旧库数据与冷却边界均已运行验收。

- 已补读完整 `model_management.py`：保留候选唯一写入点、CAS／flock、独立 loader 校验、原子替换及 canonical 目录派生规则，不把候选保存当发布。修复 legacy 池 provider 预校验将异常原文放进 HTTP 响应的问题，并将数值转换溢出归入不含原值、带检查提示的 422。新增 `test_model_pool_error_privacy.py` 首轮 8 failed 中两个用量夹具漏 `window_map`，其余四个真实值回显、两个真实 500；补齐夹具后只复跑该用量方向，2 failed、6 deselected，确认原值泄漏。修后新文件＋既有 `test_model_pools.py` 两文件 42 passed：两个角色入口、格式／计量／上下文坏值及溢出均覆盖，候选／源字节、revision、运行快照不变，没有候选临时文件或账本消费。日志为 `.migration/gateway-pool-error-privacy-before.log`／`gateway-pool-error-privacy-fixture-before.log`／`gateway-pool-error-privacy-fixed.log`；没有真实模型、生产配置或发布操作。使用契约与复验命令见 [网关候选编辑说明](../llm_gateway/README.md)。

- 已补读完整旧可选 `account_affinity.mjs`：其持久绑定和旧版冷却契约不与 Python CPA 实现强行合并。修复数值 `remainingFraction` 的非有限值被夹成满额／零或使 NaN 分桶压过健康账号的问题，仅将其标为未知，有限值口径与原选择器回退保留。新增 `test_account_affinity_numeric.mjs` 修前 10 failed、8 passed；修后与既有 Node 亲和两文件 21 passed（Node v22.23.5），覆盖两读数位置、三非有限值、全未知回退、真实零／中间值／满额，既有持久化／旧表／冷却测试仍通过。日志为 `.migration/gateway-legacy-affinity-numeric-before.log`／`gateway-legacy-affinity-numeric-fixed.log`；未重建代理、修改实例绑定库或运行真实账号任务。使用与原部署边界见 [网关可选亲和入口](../llm_gateway/README.md)。

- 已补读完整 `core/usage.py`／`quota/windows.py`／`quota/manager.py`／`mock_upstream.py`：字段搬运、窗口与既有额度单位、隔离假上游保持现有分工。修复官方快照将 `register()` 的空占位当成官方实测 0% 的缺口，空占位现在与缺失读数一致为 Unknown；不改变缺读数不约束、显式不可用拒绝、真实零或 stale 准入策略。新增 `test_official_initialization.py` 修前 2 failed、2 passed，修后与既有官方采集／配额三文件 61 passed，实际从合法配置经 Gateway 注册消费 `/admin/quota`，覆盖首次缺读数、真实零、旧观测、重复注册、清空后注册和显式不可用；合成本地满账不能替代官方读数。日志为 `.migration/gateway-official-initialization-before.log`／`gateway-official-initialization-fixed.log`；没有启动应用 lifespan、真实采集、模型或服务。说明及复验命令见 [网关官方读数契约](../llm_gateway/README.md)。假上游源码只用于隔离测试，不以其中固定成功或充足读数证明真实渠道状态。

- 沿 `dashboard.py` 的额度渲染消费补修多窗口缺读数：原来过滤未知窗口后，摘要仍将其余一窗的 90% 显示为整体正常；现在全部窗口有有效读数才显示确定余量，部分未知复用现有 Unknown 状态，逐窗已知值不丢弃，空窗口项不再打断配额区。未改颜色、布局或后端准入。扩展既有 `test_dashboard_accounts.mjs` 五例，修前 4 failed、1 passed；修后与活动区两文件 22 passed，从真实 HTML 提取脚本而非复制渲染实现。日志为 `.migration/gateway-dashboard-partial-quota-before.log`／`gateway-dashboard-partial-quota-fixed.log`。另以全新 Chromium 用户目录、禁止外部资源的合成页面查看 400 CSS 像素、3 倍分辨率的隔离配额卡片，未知摘要及逐窗标签可见、没有确定余量条；图与浏览器日志为 `.migration/gateway-dashboard-partial-quota-view.png`／`gateway-dashboard-partial-quota-browser.log`。浏览器退出后本次 headless 进程数为 0。此为组件渲染检查，不是完整页面、运行网关、真实账号或额度验收；没有连接用户浏览器或生产服务，当时仅覆盖额度渲染，后续完整阅读与健康消费修复见下。

- 已完成 `dashboard.py` 全文件阅读，并补修后端绑定状态→浏览器消费：`preferred`／`degraded`／`reselect` 分别显示首选、降级、待重选，缺失或未识别状态为未知，不再一律显示健康 Sticky。健康读取失败或超过原有 15 秒期限时，活动／近期调用／会话／熔断视图统一失效，恢复响应后重新展示。配额 Promise 独立于健康接口，HTTP／网络错误或悬而未决均不能阻断配额读取，保留序号淘汰旧响应。扩展 `test_dashboard_activity.mjs` 的状态、失败、等待、过期及恢复／竞态案例，修前 9 failed、11 passed；修后与账号／渠道开关三文件 44 passed，日志为 `.migration/gateway-dashboard-health-boundaries-before.log`／`gateway-dashboard-health-boundaries-fixed.log`。仅复用现有状态样式及原读取期限，未改后端、钱闸、池顺序或运行配置；不以这些合成页面消费测试证明真实模型或生产状态。全新隔离 Chromium 的 1280 像素桌面组件截图已查看，四种状态标签完整显示（`.migration/gateway-dashboard-binding-states-desktop-view.png`）；400 CSS 像素截图保留既有表格横向滚动，但本次截图未显示状态列，不声明手机端全列可见。对应浏览器日志为 `gateway-dashboard-binding-states-browser.log`／`gateway-dashboard-binding-states-desktop-browser.log`，结束后本次 headless 进程数为 0；没有连接运行服务或用户浏览器。

- 已补读完整 `router/router.py`／`external_sub.py`、包初始化模块、`config/providers.mock.yaml` 和可选代理构建／服务脚本。保留路由的唯一半开取号、粘滞／降级恢复、付费准入及错误回灌分工，不因阅读而改变实例路由或宣称真实任务验收；显式切换与转发不改设置的边界、同协议示例与显式 Core IR 翻译的过时注释已更正。未执行外部 Sub、systemd、真实配额或服务入口。
- 修复 `scripts/build_affinity_proxy.mjs` 复制后沿符号链接写穿源文件的问题：补丁文件及父目录在创建副本前检查，发现链接时带处理提示拒绝，不自动解引用整棵依赖。新增 `test_affinity_proxy_build.mjs` 使用构建器补丁声明生成临时最小文本包，不读取或执行已安装代理源码。首轮 5 failed、3 passed 中两个模块注入拒绝断言过严，实测既有 `cpSync` 已安全替换目标链接；改为安全复制正控后、产品修复前为 3 failed、5 passed，三条失败均确认源字节被改。修后三文件（新构建保护＋既有亲和＋数值）29 passed，0 skipped；原日志为 `.migration/gateway-affinity-build-before.log`／`gateway-affinity-build-fixture-before.log`／`gateway-affinity-build-fixed.log`。普通副本内容、原源字节、已有目标保护、错误前无半成品及有效／悬空模块链接均有断言。使用与复验入口见 [可选代理说明](../llm_gateway/scripts/affinity-proxy.md)；此检查不解决并发恶意换链，也不代表真实依赖接线、代理重建部署或模型调用已验收。

- 已补读源码默认 `providers.example.yaml`、流式内存对照／只读 CPA 探针脚本、`external_sub_release.py`、`unified_sub_release.py`／`unified_sub_verify.py` 和纯转换 `cpa_auth.py`，这些入口的真实模型、凭据、发布与服务操作均未执行。沿 `cpa_runtime._collect_codex` 追踪并修复 access-only 快照有效期：数值 epoch 复用有限校验，超大整数统一为 `ValueError`，原收集器可跳过坏文件而不中断健康项；不复制 refresh token，不刷新 OAuth 或改 full 模式。新增 `test_cpa_auth_numeric.py` 修前 8 failed、4 passed：NaN／正无穷被接受、三类转换溢出穿透及真实收集器受影响；修后与既有转换两文件 61 passed（`.migration/gateway-cpa-auth-numeric-before.log`／`gateway-cpa-auth-numeric-fixed.log`）。临时 JSON 验证坏项跳过、后继健康项保留和源目录字节不变，有限有效期与最小窗口边界保留。使用说明及复验入口见 [runtime 快照说明](../llm_gateway/staging/cpa_runtime.md#access-only-快照的有效期)；没有读取真实认证材料、创建 GPG key、运行 prepare/checkpoint 或物化实例。该轮只覆盖转换与收集器；后续 runtime 阅读／收编修复见下。

- 已完整读完 `cpa_runtime.py`／`cpa_release.py`。保留独立 vault、唯一 refresh writer 交接、既有锁与 checkpoint 配置漂移校验、发布证据的依赖范围绑定，不执行这些生产入口。修复离线 `adopt` 从错误顶层字段读取端口：现在消费生成器的 `server.port`，缺失／非法时在探测前拒绝。新增八个反例修前 7 failed、1 passed、84 deselected；自定义端口当时虽被前置检查漏掉，仍被后续漂移检查挡住，不能据此声称曾误写 vault。初修与认证两文件的三文件回归 153 passed（`.migration/gateway-cpa-adopt-port-before.log`／`gateway-cpa-adopt-port-fixed.log`）。进一步闭合自定义端口的合法离线路径：`adopt` 函数及 CLI 传递既有可选 `manifest` 给 checkpoint，不放宽配置比对；缺少接线的两个反例修前均失败，最终三文件 158 passed（`gateway-cpa-adopt-manifest-before.log`／`gateway-cpa-adopt-manifest-fixed.log`）。覆盖 API／CLI 真正收编、监听拒绝、未知端口不探测、三类 manifest 不匹配保留 vault／manifest 字节及敏感输出隔离；只使用假 vault／GPG、临时材料与本地替身，没有实际停起 CPA、读取凭据或修改账号。成功后仍要求重新派生资格 manifest，不把局部单测当真实交接／生产切换验收，使用见 [离线收编说明](../llm_gateway/staging/cpa_runtime.md#新-codex-登录正常使用无需手工收编)。

- 继续修复同一 runtime 的多文件 `handover_codex` 失败出口：原第二份 runtime 文件写失败时，第一份已成完整凭据、vault 却仍是旧快照；加密失败后的回滚错误也被静默吞掉。现在两个失败分支复用交接前字节备份，对本次已尝试文件逆序补偿恢复；任一恢复失败明确提示“恢复未完成、保持停机”，原失败仍不计成功，不自动重放。扩展双文件成功及两失败阶段×恢复成败共五例，修前 3 failed、2 passed、97 deselected；修后 runtime／认证数值／认证转换三文件 163 passed，日志为 `.migration/gateway-cpa-handover-restore-before.log`／`gateway-cpa-handover-restore-fixed.log`。检查假 vault 字节不变、恢复完整或真实残留状态、原加密错误类别保留及诊断不含合成秘密；没有实际 GPG、OAuth、旧源凭据或服务操作。它是有界异常补偿，不是跨文件原子事务或掉电恢复保证；使用与故障处理见 [交接说明](../llm_gateway/staging/cpa_runtime.md)。另已完整只读 `verify_subagent_models.py`／`verify_native_messages.py`，未运行官方客户端或真实桥接验收，不以固定回复、父模型 mock 或 HTTP 状态冒充任务成功。

- 修复离线 `verify_subagent_models.py` 清空宿主 `CLAUDECODE` 嵌套保护标记的问题，只对该明确字段保留继承，不改现有临时 HOME／配置／本地假上游绑定和敏感 provider 环境过滤。新增 `test_offline_subagent_environment.py` 修前 2 failed、2 passed，修后 4 passed，日志为 `.migration/gateway-offline-native-environment-before.log`／`gateway-offline-native-environment-fixed.log`。测试替换官方 CLI 启动，仅向本次临时 loopback 假服务器发送合成请求，检查 force 开关／标记有无、凭据过滤与工作区隔离；这只是环境传递测试，不能证明真实原生权限或子模型调用成功。原生 CLI 如因继承的嵌套保护拒绝，应保留失败，不能为通过探针删除保护；没有运行真实官方 CLI。另已完整只读 `cliproxyapi.py`／`cpa_ops.py`／`cpa_verify.py`，保留固定二进制、隔离失败拒绝和既有 runtime 单写者／发布范围，不执行 binary、Landlock 冒烟、服务或真实模型探针。

- 修复 `cpa_verify._sse_result` 忽略显式错误帧的问题：原“可见文本＋错误＋终止帧”会使两协议逐腿结果错误地 PASS；现在命名事件、`type: error` 与非 null 的 `error` 字段统一返回不含上游正文的 `upstream_sse_error`，不进入既有 HTTP 降级名单。新增 `test_cpa_verify_sse_error.py` 修前 8 failed、2 passed，修后与既有传输／发布绑定三文件 63 passed，日志为 `.migration/gateway-cpa-verify-sse-error-before.log`／`gateway-cpa-verify-sse-error-fixed.log`。从真实 `run_probes` 经 MockTransport 验证持久 FAIL、健康非流式保留、无重放、资源关闭、候选原字节和错误正文隔离；没有真实渠道／推理／服务或晋升操作。说明与复验入口见 [逐腿验证说明](../llm_gateway/staging/cpa_verify.md#pass-判据全部满足)。已完整只读 `stage.sh`，不将其既有“零停机／代码已生效”日志当作本次运行证明；本次未执行 accept／verify／promote／rollback，也未修改生产批准范围。

- 已完整读完 `cpa_native_matrix.py`，修复其 SSE 用例没有消费 `saw_error`／完成原因、usage delta 覆盖起始输入计数的问题：显式错误不被正文及终止帧抵消，普通文本要求 `end_turn`，usage 按字段累计更新而非相加。新增离线 `test_cpa_native_matrix_sse.py` 修前 9 failed、2 passed，修后与既有纯契约 17 passed、3 deselected。进一步用替身 stack 复现清理异常仍保留整体 `ok=true`（1 failed、1 passed、10 deselected），现在异常出口明确置整体失败，保留已完成逐项结果及实际错误。最终两文件受影响范围 18 passed、3 deselected；三项真实 binary 用例明确未运行，不计为通过。日志为 `.migration/gateway-native-matrix-sse-before.log`／`gateway-native-matrix-sse-fixed.log`／`gateway-native-matrix-cleanup-before.log`／`gateway-native-matrix-final.log`。内存 HTTP 替身经真实流读取、用例、聚合及 JSON 落盘验证失败码、健康正控、分帧计数、单次请求和连接关闭；其他九项为明确测试替身，不是整矩阵验收。没有启动 binary／CLI／网络、读取真实账号或改变服务；复验与边界见 [原生矩阵说明](../llm_gateway/staging/cpa_native_matrix.md#仅复验-sse-消费判据不启动-binary)。

- 修复 `cpa_ops._serve_locked` 的信号处理器泄漏：把启动纳入原有清理作用域，并确保终止异常也不会跳过 SIGINT／SIGTERM 恢复；不吞实际异常，不在失败后 checkpoint 或伪报成功。新增 `test_cpa_ops_handlers.py` 修前 2 failed、2 passed；修后与既有受管 wrapper 受影响范围 24 passed、48 deselected，日志为 `.migration/gateway-cpa-ops-handlers-before.log`／`gateway-cpa-ops-handlers-fixed.log`。在独立 pytest 进程检查真实处理器的安装／恢复，runtime、helper、spawn 和终止均为替身，反例自身也在 finally 恢复处理器；没有发送实际信号、启动 CPA／GPG／服务或读取凭据。这不证明真实进程组后代清理与 systemd 生命周期已验收，复验见 [wrapper 说明](../llm_gateway/staging/cpa_ops.md#3-serve受管启动)。

- 修复 `stage.sh` 忽略复制及回滚重启错误的出口：`reset`／`promote` 备份失败不再覆盖，写入失败仅尝试当次备份补偿、非零退出且不请求重启；恢复失败保留未知状态和备份。自动／手动回滚的复制失败均不继续重启，重启失败不能靠旧进程的健康响应伪报恢复，降级记录明确区分失败／仅配置恢复／完整回滚；日志不再以重启命令与 HTTP 200 宣称无损切换或新代码生效。新增十一项临时副本场景，修前 10 failed、1 passed、18 deselected；修后完整晋升用例加仅网关重启的静态契约两文件选定范围 30 passed，`bash -n` 通过，日志为 `.migration/gateway-stage-copy-before.log`／`gateway-stage-copy-fixed.log`。既有回滚成功测试改用“首次重启失败、恢复后第二次成功”，新增“两次均失败”负控，避免用假成功保留旧断言。全部文件、网关、curl 及故障注入都在临时夹具，没有执行真实 promote／rollback／reset、读取 live 或改变批准范围。补偿不是事务／并发隔离／掉电恢复；当时尚未修复的 staging 代码指纹覆盖缺口已由下述独立反例与修复接续，不据此声称整个发布链已验收。使用及故障处理见 [发布说明](../llm_gateway/staging/README.md#产物与回滚)。

- 修复既有 `stage.sh code_sha` 未绑定实际执行的 staging／网关 Shell 入口的缺口：同一指纹生产者现在覆盖包 Python、staging 顶层 Python／Shell 与 `gw.sh`，文件链接按目标内容绑定，固定排序、NUL 分隔保留特殊路径；不扫描结果、runtime、下载树或认证／账本数据。门禁拒绝哈希命令非零返回，即使输出看似有效。新增 `test_staging_code_binding.py` 修前 9 failed、2 passed；修后与既有晋升／CPA 绑定三文件 72 passed，原生范围和 accept 接线两文件另批 28 passed，`bash -n` 通过；日志为 `.migration/gateway-stage-code-binding-before.log`／`gateway-stage-code-binding-fixed.log`／`gateway-stage-code-binding-consumers.log`。旧证据在入口／helper 修改、增删、链接目标变化后拒绝，数据变化正控仍通过；夹具直接调用同一纯指纹函数，构造完假入口才生成假收据，负控不刷新旧证据。没有调用真实 accept／verify／promote、重绑定实际旧收据、启动模型或增加发布批准。它只绑定稳定源码内容，不证明运行版本、并发一致性或文件系统隔离；真实旧证据须重新验收，使用见 [发布绑定范围](../llm_gateway/staging/README.md#同一份代码的绑定范围)。

- 以真实本地合成进程修复 `cpa_ops` 的同组后代遗留：停止现在等待整个自有进程组而非只等组长，TERM 期限后 KILL 并有界确认；组长零退出仍有后代时回收且整轮失败，保留真实组长退出码。轮询／checkpoint 失败与受控停止共用一轮 finally 回收；状态未知或回收未完成为不可自动重试的 `OpsError`，不执行退出 checkpoint，避免未知写者尚在时宣称安全重启。新 `test_cpa_ops_process_cleanup.py` 修前 5 failed、1 passed，修后与信号恢复及既有受管范围三文件 35 passed、48 deselected；夹具 finally 恢复结构调整后，新文件单独 11 passed，日志为 `.migration/gateway-cpa-ops-process-before.log`／`gateway-cpa-ops-process-fixed.log`／`gateway-cpa-ops-process-fixture-final.log`。真实测试覆盖组长已退／仍在、后代响应／忽略 TERM，测试自身接收并 waitpid 本次孤儿后代、回收组长及恢复进程设置；固定假 PID 用例显式替换组探测，不探测其他任务的组。未知状态、回收未完成及无效停止期限用替身验证。没有启动 CPA／官方 CLI、真实账号或服务；不覆盖主动逃离 session 的后代，也不是 OS 沙箱或 systemd 验收。边界与复验见 [wrapper 说明](../llm_gateway/staging/cpa_ops.md#3-serve受管启动)。

- 修复 `verify_native_messages.py` 的文件／搜索闭环 SSE 证据缺口：两种模式均观察完整事件，复用逐腿验证器的 SSE 分帧；命名／typed／非 null 错误、损坏 JSON、缺完整终止帧与观察超限均不验收。观察仅保存稳定错误类别，避免搜索 `stream_errors` 保存上游错误正文；2 MiB 观察预算之外仍完整转发，不重放或重写原字节。新增 `test_native_messages_sse_evidence.py` 首批修前 10 failed、2 passed（其中搜索 malformed 已失败但未记录规范错误、typed 已失败却泄漏正文，并非十项都误成功），缺终止帧另批修前 2 failed、12 deselected；修后与原生发布／代码绑定三文件 51 passed，日志为 `.migration/gateway-native-sse-evidence-before.log`／`gateway-native-sse-eof-before.log`／`gateway-native-sse-evidence-fixed.log`。本次临时 loopback 代理实际消费三次合成子请求，HTTP 上游与 CLI 启动均为替身；验证持久失败、CLI 零退出与逐字文件字段仍如实保留、两模式健康正控、原字节透传、一次请求一次转发及 SSE 错误正文不落盘。没有执行官方 CLI／真实 SeatMux、模型或发布；不以该观测修复宣称原生进程树清理已解决，使用见 [原生流式证据说明](../llm_gateway/staging/README.md#原生验收的流式证据)。

- 修复原生验收器的 CLI 同组后代遗留：用显式 `Popen(start_new_session=True)` 拥有本次 CLI，正常／超时／异常复用已测有界组回收；正常退出观察到后代时即使回收完成仍失败，保留真实退出码及已经取得的原生权限／合成文件字段。两种验收收据均要求明确 `descendants_at_exit=false`，缺字段不视为成功，不允许手工补旧真实收据。新 `test_native_client_process_cleanup.py` 修前 1 failed、1 passed；修后真实合成 CLI 正常／超时用例、原生发布与流式证据三文件 47 passed，日志为 `.migration/gateway-native-client-cleanup-before.log`／`gateway-native-client-cleanup-fixed.log`。合成 CLI 实际执行本地文件操作并产生忽略 TERM 的后台后代，测试接收、杀死并 waitpid 自己的后代，超时保留真实 `-SIGTERM` 而非伪 0；模型／路由判据是明确替身，不是官方 CLI、真实模型或权限验收。没有更改宿主 `CLAUDECODE`／权限环境、启动生产服务或重放任务。共享组回收诊断改为受管进程措辞，以免原生 CLI 错误被误称为 CPA；隔离网关 setup／清理的剩余疑点未由此子范围宣称解决，也不覆盖自行脱离 session 的后代。复验见 [原生客户端生命周期](../llm_gateway/staging/README.md#原生客户端生命周期)。

- 修复原生验收器自建网关的资源所有权：监听 socket、日志、代理服务线程与本次网关由同一资源作用域收尾，自建网关使用独立 session；外部传入的网关不接管。清理错误持久化为失败，两种收据消费者均拒绝 `cleanup_error`，不能靠成功状态或文件字段抵消。新增 `test_native_gateway_cleanup.py` 首批修前 5 failed，其中 session 断言遮蔽的启动失败另以句柄断言确认 2 failed、3 deselected；收据消费负控另有 2 failed、30 deselected，包含临时晋升脚本误接受清理错误。修后与合成 CLI 生命周期、原生发布三文件 40 passed，SSE 单文件回归 14 passed；日志为 `.migration/gateway-native-owned-gateway-before.log`／`gateway-native-owned-setup-before.log`／`gateway-native-cleanup-receipt-before.log`／`gateway-native-owned-gateway-fixed.log`／`gateway-native-owned-sse-regression.log`。网关启动／停止与 CLI 是替身，socket、日志句柄及 loopback SSE 透传是真实本地操作；CLI 生命周期另有本次合成进程验证，不是官方客户端或真实模型验收。早期 setup 失败已验证资源释放，不声称每个早期异常都生成 JSON；也不覆盖所有在途请求线程或主动脱离 session 的后代。没有启动生产服务、部署、重放任务或新增费用，使用见 [验收器资源所有权](../llm_gateway/staging/README.md#验收器自建网关的资源所有权)。

- 修复零凭据隔离工具 `cliproxyapi._stop` 只回收组长、吞停止超时的问题：回收本次独立 session 的整组，TERM 5 秒后必要时 KILL 并确认 2 秒，未知／未完成明确报错。两个 stack 的清理均尝试全部自有资源，清理异常时保留运行目录；冒烟即使四项通过，收尾异常也不能保留整体成功。新 `test_cliproxyapi_process_cleanup.py` 修前 7 failed、1 passed；原生矩阵跳过 mock／日志的独立反例 1 failed、1 passed、9 deselected，冒烟误成功反例 1 failed、1 passed、11 deselected。修后新文件与既有 SHA 拒绝／断流／失败落盘两文件共 17 passed，日志为 `.migration/gateway-isolated-process-before.log`／`gateway-isolated-matrix-cleanup-before.log`／`gateway-isolated-smoke-cleanup-before.log`／`gateway-isolated-process-fixed.log`。四种真实合成进程组合覆盖组长已退／仍在及后代响应／忽略 TERM，复用已有只回收本次后代的 fixture；其他生命周期与聚合分支为明确替身。没有执行 CPA binary、官方 CLI 或真实模型；不新增 wrapper 配置依赖，独立 `-I --help` 入口实测通过，不声明主动脱离 session 的后代或全部日志线程退出已受保证。原有进程组 wrapper／CLI 绿区未重跑，范围与复验见 [零凭据隔离工具](../llm_gateway/staging/cliproxyapi.md#实际约束)。

这是网关已读模块的有限保留／修复决定，不代表全部引擎、Provider、配额与发布代码均已逐项审查；缺少依赖的系统解释器曾收集失败，实际回归复用了已有依赖环境并显式加载本仓源码，没有安装依赖或读取 live 配置。

## 回滚与数据保护

共享包使用现有部署生产者的冲突拒绝、覆盖备份与当前版本回滚。没有为迁移添加另一个复制器或验收账本。安装器的入口／settings 回退与包回退分属各自现有记录。

旧项目登记、协作产物及 `.deployment` 保持原位。本轮没有安排自动删除旧业务目录。即使工作空间归档，也不能自动删除用户源文件、未提交修改或未交付成果。

## 已验证与未验证

`tests/test_source_deployment.py` 和 `legacy/AgentOS/tests/test_user_host_install.py` 已在临时宿主通过，验证共享布局优先、旧布局兼容、计划零写、幂等、资源导入、原实例哨兵保留及包回滚。

旧执行器的权限／发现与进程出口回归可用 `python3 -m pytest legacy/AgentOS/tests/test_dispatch_boundaries.py legacy/AgentOS/tests/test_runner_process_cleanup.py legacy/AgentOS/tests/test_mission_verifier_cleanup.py` 复验：权限拒绝不重试、不转交父验证器；发现文案不按角色授予权限；有／无资源准入的同组后代均不能遗留并计成功；独立验收命令的零退出码不能掩盖尚存同组后代。夹具不读取真实 Provider 配置、不调用模型，不代表生产宿主已加载该修复。已退役的 `hierarchy_guard` 不再是这些测试的导入依赖，也不恢复旧 Super 禁编码断言。

网关的账号导入、CPA runtime 和 WorkBuddy 移除测试已在本地隔离夹具通过；需要本地私有账号材料的测试明确跳过，不作为生产验收。

这些结果不证明 P0–P7 全部完成，不证明真实 Agent 调用成功，也不证明生产宿主或网关已经切换。平台功能和真实运行结果以根 README、平台文档及实际执行证据为准。
