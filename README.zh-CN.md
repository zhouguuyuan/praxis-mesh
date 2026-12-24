# PraxisMesh

**Agents act. Roles persist. Humans decide.**

**Agent 执行，角色延续，人类决策。**

[快速开始](#快速开始) · [工作台部署](#agent-一条命令部署) · [组织模型](docs/ORGANIZATION.md) · [参与贡献](CONTRIBUTING.md) · [共建方向](docs/community.md) · [English](README.md)

PraxisMesh 是本机优先的人机协作开发工作台。把现有代码仓接入工作空间，写清任务和验收条件，选择执行环境，再根据运行记录和实际结果决定是否通过。一次安装可连接多个项目，源码留在原处。

## 用一次发布检查认识工作台

1. **定位改动。** 切换到待发布的工作空间，对照项目地图、代码变更和共享记忆，找到受影响的模块。
2. **留下可接手的任务。** 写明“检查发布清单”，把“附测试结果、列出未通过项”作为验收条件。用[角色与检查点](docs/ORGANIZATION.md)交接职责，换会话后也能接着做。
3. **选择执行方式。** 明确选择 Runtime。连接[模型服务](docs/GATEWAY_WORKBENCH.md)后可查看运行中的模型池和已报告的额度。保存候选顺序不会发布配置，创建任务也不会自动调用模型。
4. **核对结果。** 根据运行日志、事件和实际报告的费用检查结果。进程退出不等于完成验收，未上报的费用不当作零。

CLI、Python SDK、[本机 API](docs/API.md) 和 MCP 共用平台服务。受管作业共享 CPU 和内存预算，查看可用量不等于预留资源。

![工作台概览：当前任务、最近运行、本机可用算力和模型池](docs/images/workbench-overview.png)

*截图均为合成示例数据。[查看手机浅色布局](docs/images/workbench-mobile.png)。*

已有实例直接运行 `praxismesh open`。按 **Ctrl / ⌘ + K** 搜索页面、任务和目录；用工作空间选择器可以留在当前页切换项目。任务列表每页 30 项，搜索覆盖目标、ID 和验收条件，状态统计覆盖整个工作空间。

GitHub 源码仓库为 [**`zhouguuyuan/praxis-mesh`**](https://github.com/zhouguuyuan/praxis-mesh)，自有源码采用 [MIT License](LICENSE)。第三方组件保留各自许可，见 [第三方声明](THIRD_PARTY_NOTICES.md)。公开前检查与实际发布边界见 [公开仓准备](docs/PUBLISHING.md)。

包名、Python 导入和命令行入口统一为 `praxismesh`。项目通过全局工作空间连接源码，持续职责与任务记录保存在本机。已有旧版安装请先阅读[迁移指南](docs/MIGRATION.md)；旧数据与配置保留原处，迁移由使用者明确选择。

**当前为开发版。** 已实现全局 Workspace、统一 Task/Run/Events、公开 Runtime 注册、显式派工、周期地图与安全回收、可选 JS/TS AST 和本地向量检索，以及插件进程和双向终端工作台。真实模型与 Embedding 表现、跨 Provider 成本收益、生产兼容性仍需独立验证，范围见[平台说明](docs/PLATFORM.md)。

## 源码布局

```text
PraxisMesh/
├── praxismesh/        # 当前平台 Python 包，不再套 src/
│   └── plugins/       # 固定版本市场索引与生命周期，不捆绑插件实现
├── apps/              # 工作台等应用
├── tests/
├── docs/
├── scripts/           # 源码便捷入口与显式部署工具
└── pyproject.toml
```

常规入口是 `python -m praxismesh` 和安装后的 `praxismesh`，不是执行同名目录。[Orchestra 网关](packages/orchestra/)与 [MachinePilot 主机维护](packages/machinepilot/)在本仓维护。进入各自子目录按说明安装 `orchestra` 和 `mach`，平台 wheel 不包含这两个包。三者的配置、权限、运行数据和服务生命周期保持独立。客户端技能、可选 Hook 的安装、升级、冲突处理和卸载见 [客户端接入](docs/CLIENT_INTEGRATION.md)。

## Agent 一条命令部署

完整源码部署需要 Linux、Python 3.11+（含 venv）、Node.js 22.12+ 和 npm。先检出源码：

```bash
git clone --branch perf/local-cost-20261215 https://github.com/zhouguuyuan/praxis-mesh.git
cd praxis-mesh
# 平台和工作台；本机桌面自动登录；如不安装客户端技能，加 --no-client-skills
python3 scripts/bootstrap.py --open-browser
# 或者：同时登记指定项目、写入说明并建图；已安装 Claude Code 时可选加 --with-client-hooks
python3 scripts/bootstrap.py --open-browser --project /path/to/project
```

它在独立实例中安装、构建工作台并以前台进程启动，只监听本机空闲端口；认证、数据库、首页及所选客户端接入全部成功后输出 `ready` JSON，token 只交给私有文件，不进入日志。完整安装包含 MCP、ACP、插件管理依赖和 JS/TS 解析器。传入 `--project` 时会写入项目指南及 AGENTS.md 引用，输出只读 MCP 启动参数，不自动改写 MCP 客户端。默认向检测到的客户端部署 `praxismesh` 和 `praxismesh-skills`，重开客户端会话后使用。加 `--no-client-skills` 可跳过；显式 `--client` 改为只安装指定目标的两份技能与受支持的 Hook。不会接管已有服务或调用真实模型，模型调度执行器从[服务连接](docs/PLUGINS.md#orchestra-可选插件)另行安装，不是平台内置组件。源码完整部署需要 Linux、Python ≥3.11（含 venv）、Node ≥22.12 和 npm；`--wheel` 可使用可信的本地含 UI 安装包而无需 Node，`--api-only` 明确选择仅 Core/API。

Agent 的发现入口是 [AGENTS.md](AGENTS.md)；参数、前台进程管理、JSON 契约与失败恢复见 [部署说明](docs/AGENT_DEPLOYMENT.md)。

## 快速开始

当前面向 Linux，Python 3.11+；最小 Core 无第三方运行依赖，SQLite 需启用 FTS5。

```bash
# 全局工具安装：在独立环境中安装，不要求目标项目部署 PraxisMesh
uv tool install .
# 或在自选虚拟环境中
python -m pip install -e '.[dev,api,plugins]'

# 无需安装：在仓库根目录使用一级包
python3 -m praxismesh --help
# 从其他目录使用源码便捷脚本（请填写实际检出路径）
python3 /path/to/PraxisMesh/scripts/praxismesh --help
```

工作目录在其他项目中时，直接调用已全局安装的 `praxismesh`。默认状态位于 `$XDG_DATA_HOME/praxismesh` 或 `~/.local/share/praxismesh`，可用 `PRAXISMESH_DATA_HOME` 或 `--data-home` 覆盖。此目录与旧版 `AGENTOS_HOME` 分离，不自动迁移或修改旧生产实例。

```bash
praxismesh workspace attach /path/to/project --kind persistent
praxismesh workspace list
# 下列 ID 来自上一条 JSON 输出，也可用 SDK 无需人工搬运
praxismesh map scan wsp_ID
praxismesh task create wsp_ID '修复指定问题' --accept '相关回归测试通过'
praxismesh runtimes
# 显式执行，会调用已配置的原生服务，可能消费其额度
praxismesh run task_ID --runtime claude-code
praxismesh task runs task_ID
praxismesh events wsp_ID --task-id task_ID
```

`Run succeeded` 只表示已识别原生成功收据，Task 进入 `awaiting_acceptance`。调用方提供每条验收条件的实际证据后，才能使用 `task complete --evidence evidence.json`；平台将其明确记录为调用方验收声明，不冒充独立验证或实盘授权。退出码 0、正文非空、`end_turn` 不能单独证明用户任务完成。Command 幂等、ExecutionGrant、RunAttempt、Observation、Receipt 与 Attestation 的边界见[执行协议](docs/PROTOCOL.md)。

## 持久项目：接入后知道怎么用

```bash
# 登记持久空间，并在项目内写入可发现的使用说明；不调用模型
praxismesh workspace attach /path/to/project --kind persistent --onboard
# 已获授权时，可显式调用一次 Agent 补充项目专属说明
praxismesh workspace attach /path/to/project --kind persistent --onboard --runtime codex
```

基础接入创建缺失的 `docs/PRAXISMESH.md`，并向 `AGENTS.md` 追加链接，保留已有文档与配置。可选 Agent 任务只负责新增 `docs/PRAXISMESH_PROJECT.md`，通过现有 Task／Run 跟踪实际结果；重复接入不自动重放，文件存在或模型结束都不等于目标验收。已登记项目可先用 `workspace onboard wsp_ID` 预览，`--apply` 才写项目。参数、边界、失败恢复和 SDK 见[持久项目接入](docs/PROJECT_ONBOARDING.md)。

## SDK：不复制 ID

```python
from praxismesh.sdk import Platform

with Platform() as platform:
    workspace = platform.workspaces.attach('/path/to/project', kind='persistent')
    project_map = platform.scan(workspace.id)
    task = platform.create_task(
        workspace.id, '修复指定问题',
        context='只修改目标模块，不触碰生产配置',
        constraints=('保留已有未提交修改',),
        acceptance=('目标回归通过',),
    )
    # 只有已获任务执行与资源授权时才调用：
    # run = platform.run(task.id, 'claude-code')
```

CLI、API 和 MCP 适配同一 `Platform`，不各建任务状态。`platform.create_task()` 为新用户工作建立持久角色归属；明确角色时使用 `platform.organization.create_task()`。底层 `platform.tasks.create()` 只用于历史兼容与 operational 跟踪，不作为新组织工作的默认入口。Core 不导入 Provider、具体客户端、前端或插件实现。

组织层将具体 Agent、持续 Role 与动态 Appointment 分开：`platform.organization` 管理任职、任务认领、检查点、收件箱与记忆；`platform.organization_router()` 提供人类通用接入。无语义解析器时保留待定原话，不默认调用模型。[完整本地示例与边界](docs/ORGANIZATION.md)。

## 配置、Hook 与外部资源

配置优先级为默认值 → 数据目录 `config.toml` → 项目可选 `.praxismesh.toml` → 显式参数。仅允许 `runtime`、`model`、`timeout`；项目配置不能声明权限、凭据、命令或上线授权。没有配置也可直接执行所有基础功能。

```toml
runtime = "claude-code"
timeout = 600
```

`praxismesh hook` 接受 stdin JSON 中的明确 `cwd` 并登记工作空间，`--client claude-code` 生成可选 SessionStart 上下文；不读取 transcript、不修改或自动安装用户 Hook/settings。既有 Hook 保持原样，普通项目不要求开启治理。

```bash
# 直接用原生服务，可不经过网关
praxismesh run task_ID --runtime codex --access read-only
# 显式选择已安装的资源执行器；账号、池顺序、认证和重试仍由外部系统负责
# 仅安装并启用市场插件后，使用插件提供的显式宿主入口
praxismesh run task_ID --runtime orchestra --gateway-config /path/to/providers.yaml
praxismesh run task_ID --runtime seatmux --seatmux-agent agy --model CONFIRMED_NATIVE_MODEL
# 可选隔离，不复制未提交修改，不自动回收脏成果
praxismesh run task_ID --runtime claude-code --environment worktree --worktree-parent /path/to/isolated-worktrees
```

在「模型调度 → 服务连接」部署执行器后，可检查服务状态。仅平台自管的服务可在此启停或切换版本。显式提供网关路径时使用当前宿主已有配置，不把生产配置内容复制进平台。外部适配器不自动增加 `--allow-tool`，不在失败后换通道重派；能力不支持时明确拒绝。

## MCP

完整部署已包含 MCP（单装 Core 时需补装 `.[mcp]`），使用 `praxismesh mcp --workspace-id wsp_ID` 启动官方 SDK 的 stdio 服务。默认只读、固定工作空间；`--task-id task_ID` 才能读取该任务运行，任务记忆不跨片查询。只有显式 `--enable-execution` 且已选定 Task，才开放执行与取消工具。协议请求取消不自动等于原生 Run 已取消，实际回收仍以 Run 事件为准。[MCP 使用文档](docs/MCP.md)

## 工作台

包含已构建工作台的发行 wheel 安装后只需 Python；启动时不运行 Node、不下载资源：

```bash
python -m pip install './praxismesh-2.0.0a1-py3-none-any.whl[api]'
praxismesh serve --port 8766 --open-browser
# 已启动的服务：另开本机桌面终端执行，无需手填 Bearer
praxismesh open
# 自定义实例使用与 serve 相同的 --data-home；也可显式指定 open --url / --token-file
```

本机启动器读取私有凭据，通过 60 秒内有效、仅可兑换一次的链接建立 8 小时浏览器会话；链接兑换前即清除 fragment，长期 Bearer 不进入 URL、日志或浏览器存储。刷新沿用当前标签页会话，关闭标签页／会话到期后重新运行 `praxismesh open`。工作台设置中的手填 Bearer 仅保留为高级备用。无桌面环境时不加 `--open-browser`，不会因此关闭认证；直接访问未登录的首页也不会公开本机凭据。

源码开发仍可使用独立 Vite 服务（跨端口开发使用设置中的备用 Bearer，自动登录仅面向同源工作台）：

```bash
python -m pip install -e '.[api]'
praxismesh serve --port 8766 --allow-origin http://127.0.0.1:5173
npm --prefix apps/web ci
PRAXISMESH_API_TARGET=http://127.0.0.1:8766 npm --prefix apps/web run dev -- --host 127.0.0.1
```

构建带工作台的发行包时，在选定的独立源码候选中执行 `npm --prefix apps/web ci`、`npm --prefix apps/web run build`，再执行 `python3 -I tools/prepare_web.py --dist apps/web/dist --package-root praxismesh`，之后按正常流程构建 wheel／sdist。准备工具只读取显式 dist 及其父工程的 package-lock／已安装运行时依赖 LICENSE 文本，不运行 Node 或输入目录中的脚本；生成的 `praxismesh/_web/` 不提交 Git。未标记的同名目标保留不覆盖，输入校验失败在替换目标前给出原因。发布资产保留第三方许可证，不由项目 MIT 许可证重新授权。若未准备 bundle，根页面明确返回 `workbench_not_bundled`，API 仍可正常使用；不从当前目录猜测或暴露任意项目文件。

在工作台点击“接入目录”，登记成功会自动关闭弹窗、进入项目认知并做一次本地只读识别：默认展示模块列表，排除安装、独立仓库及文档审计快照；不写项目说明或调用模型。完整流程见[项目接入](docs/PROJECT_ONBOARDING.md)。“网关”页支持 Super/Sub 候选成员增删排序，运行配置仍由既有发布流程应用，见[模型与网关](docs/GATEWAY_WORKBENCH.md)。点击“新任务”填写目标、可选背景资料、逐行执行约束和验收条件，创建成功后直接查看该任务，不会自动调用模型。提交失败保留全部输入，可修正后手动重试；任务与执行记录的读取失败分别显示错误和重试入口，不会伪装成空列表。

已选任务可展开已保存的任务定义，并“用作新任务草稿”：仅预填可编辑文本，确认创建后才生成独立任务，不恢复旧 Session 或自动执行。未提交草稿按工作空间隔离，仅留在当前页面内存；替换已有草稿须确认，刷新或退出登录会清空。[完整字段、复用边界与使用说明](docs/TASK_DRAFTS.md)。

任务列表支持按目标、ID、验收条件搜索，按实际状态筛选，并按创建时间排序；无匹配时可清除筛选，不会取消当前任务选择。执行、取消和验收请求按任务分别显示状态与错误，切换任务不会把原操作的返回写到新任务上。

每个 Run 可直接“查看原始日志”，按字节分块读取已保存的 stdout/stderr，不必打开 PTY 或重新执行。缺失、空日志和读取失败分别显示；每次最多 32 KiB，手动继续或从头重读，切换任务不混用输出。日志内容和 EOF 不代表目标验收通过。[SDK、认证 API 与排障说明](docs/RUN_LOGS.md)。

失败或取消的任务可在支持恢复的 Runtime 上“恢复此 Session”，确认后新建一次 Run；宿主崩溃留下的运行中记录，在确认原宿主已停止后可“标为未知”以释放任务，不会结束原生进程或自动重放。[恢复条件与 CLI／API 对照](docs/RUN_RECOVERY.md)。

页面、工作空间和选中任务保存在 URL 的 `page`／`workspace`／`task` 参数中，刷新、浏览器前进／后退均恢复当前位置；链接不包含目录路径、任务正文或凭据，也不提供登录授权。失效空间或不匹配的任务链接会明确提示，不会静默切到其他任务。浅色／深色主题仅将偏好保存在本机浏览器中；禁用浏览器存储时仍可在当前页面切换。

工作台从同一个后端读取真实数据；没有数据时显示 Unknown，不生成示例成本或成功率。API 只监听 loopback，校验 Bearer 或短会话、Host 和 Origin；不会为了接入网页开放公网或修改原生客户端认证。原生 PTY 需显式选择，批处理 Run 不会被伪装为交互式 Shell；终端内容也不是结构化成功收据。

### 模型调度与服务连接

使用 `praxismesh open` 进入工作台。「本机算力」展示共享预算与资源余量。「模型调度」集中展示运行池、额度来源、当前／最近调用和已报告用量，可编辑候选顺序、选取任务执行目标、检查服务连接。候选保存不会发布，选择目标不会发起调用。网关地址由启动参数 `--gateway-url` 指定，不自动启动或重启已有服务。未知、过期和未计量的额度不会被显示成充足，失败来源也不会被伪装为空闲。连接方法、脱敏范围和验证边界见[模型调度](docs/GATEWAY_WORKBENCH.md)。

## 安全回收

```bash
praxismesh workspace state wsp_ID idle
praxismesh workspace recycle wsp_ID             # dry-run
praxismesh workspace recycle wsp_ID --apply     # 只清可重建地图
praxismesh workspace promote wsp_ID             # 转为持久工作空间
praxismesh workspace maintain --dry-run         # 生命周期维护预览
praxismesh workspace maintain                   # 显式执行生命周期维护
praxismesh workspace cleanup-schedule wsp_ID     # 默认禁用、仅预览的周期维护计划
praxismesh workspace cleanup-status wsp_ID
```

回收**不删除源文件、Git 修改、Run 日志、Task 记录、记忆或成果**，不会清理用户目录。存在未交付任务时拒绝回收。持久或外部工作空间不自动回收。地图缺失或过时不阻塞正常任务。

## 协作、自动化与插件

`task message` 只在同片传递；`task depend TARGET SOURCE SUMMARY` 允许 Coordinator 显式转交必要依赖摘要，不自动读取或广播源片私有上下文。只有显式声明的依赖会约束启动；源任务有合法验收交付后，依赖任务即可运行，不引入固定审查链。

```bash
praxismesh automation create job_ID wsp_ID --config job.json --trigger manual
praxismesh automation enable job_ID
praxismesh automation manual job_ID --request-id REQUEST_ID
praxismesh automation tick                    # 显式执行已启用任务，可能调用模型
praxismesh plugin install examples/plugin
praxismesh plugin list
praxismesh plugin profile Minimal            # 停用非核心插件，Core 仍可运行
```

自动化默认 disabled；去重、dispatching、dispatch 与用户 Task 终态分开，不重放崩溃中副作用未知的执行。配置仅引用可信已注册能力，高风险任务必须保留真实领域授权；内置普通 `agent_task` 不授予实盘许可。

插件安装默认 disabled，启用需要显式权限，版本不自动覆盖。`plugin registry --index index.json` 只读索引，`plugin install-index ID --index index.json` 安装固定版本；`plugin invoke ID EXTENSION --arguments args.json` 调用已启用扩展。可执行插件需可信宿主显式注入 Linux Bubblewrap/seccomp 沙箱：CLI 使用 `plugin --process-sandbox …`，API 默认不执行第三方进程。已支持单进程 JSON 协议、只读快照与显式 Workspace 授权；网络、线程及多进程保持 Unsupported。完整 Manifest、示例与限制以 [Plugin SDK](docs/PLUGINS.md) 为准。

## Runtime 与能力边界

首次启动自动识别当前用户安装的 Claude Code、Codex、OpenCode 和 DeepSeek Harness（`dsh`），无需手工注册。安装输出的 `installed_runtimes` 是当时的快照；工作台加载时重新检测，选中任务即可选择已安装的 Runtime。没装 Agent 也能使用平台。发现不等于授权，不改默认路由、账号或工具权限。

- `praxismesh runtimes --installed` 查看当前可检测到的入口；`praxismesh run TASK_ID --runtime dsh` 才启动一次原生任务，可能消耗额度。
- Claude Code、Codex、OpenCode、dsh：复用原生 CLI，不重写 Harness，不注入 bypass flags。
- ACP：可选 `.[acp]`，复用官方 SDK；Agent 需显式提供。权限请求保持拒绝，能力未提供时返回 Unsupported。
- 支持本机及按需 Worktree、SSH、Container；只有实际完成测试的范围才能视为可用，远端进程清理不能从本机 SSH 退出推断。
- 已识别 Claude/SeatMux 收据与普通未知结果分开；未识别协议保留 Unknown。
- `praxismesh run TASK_ID --runtime codex --terminal` 提供显式 POSIX PTY；需要真实 TTY，`Ctrl-]` 取消。SDK 支持同服务活跃 Run 的 send/resize 与偏移日志回放；batch/ACP 不支持终端 send，PTY 退出 0 仍可能是 Unknown。
- Workspace 访问策略、任务片过滤及插件声明**不是 OS 级沙箱或不同 Unix 用户间权限边界**。同一账号能读取数据目录的进程被视为可信宿主。
- 不修改生产模型池、不擅自启用付费回退。原生权限、服务商条款及真实资金／上线授权继续生效。

## 文档

- [组织哲学：Agents act. Roles persist. Humans decide.](PHILOSOPHY.md)
- [组织核心：使用、迁移与能力边界](docs/ORGANIZATION.md)
- [平台结构与当前边界](docs/PLATFORM.md)
- [API](docs/API.md) · [Runtime](praxismesh/runtime/README.md)
- [Context](docs/CONTEXT.md) · [模型需求与路由](docs/ORCHESTRATION.md)
- [插件 SDK](docs/PLUGINS.md) · [Automation](docs/AUTOMATION.md)
- [旧版源码及部署迁移](docs/MIGRATION.md)

## 验证

每批最多三个测试文件，不对包含旧生产框架的整仓做无界测试扫荡。

```bash
python3 -m pytest tests/test_core.py tests/test_receipts.py tests/test_platform.py -q
python3 -m pytest tests/test_server.py tests/test_context.py -q
python3 -m pytest tests/test_runtime.py tests/test_runtime_extensions.py -q
python3 -m pytest tests/test_intelligence.py tests/test_intelligence_models.py tests/test_plugins.py -q
```

测试包含临时 SQLite、真实本机子进程、合成原生事件和临时 Git 仓库。合成 Agent 只证明平台接线，不证明真实模型、订阅、SSH、Docker 或生产任务成功。可复现原生对照评测工具与未测项见后续专项文档；没有测量就不宣称收益。

## 复用与许可研究

- [Aider Repo Map](https://github.com/Aider-AI/aider/blob/main/aider/repomap.py)：参考符号、依赖与预算策略，不搬入整套 Agent。
- [Repomix](https://github.com/yamadashy/repomix)：参考压缩投影与忽略边界，不把全部项目打包进长期记忆。
- [Serena](https://github.com/oraios/serena)：应用为 GPL-3.0-or-later，SolidLSP 为 MIT；仅作设计参考，不复制应用代码。
- [Tree-sitter](https://github.com/tree-sitter/py-tree-sitter)：`.[intelligence]` 可选 JS/TS AST，精确固定已测试版本；Python AST 默认离线可用。细节见 [项目认知](docs/PROJECT_INTELLIGENCE.md)。
- [ACP Python SDK](https://github.com/agentclientprotocol/python-sdk)：复用公开协议实现，避免自写 JSON-RPC 传输。

自有源码采用 [MIT License](LICENSE)，第三方依赖与参考边界见 [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES.md)。[名称评估](docs/NAMING.md) 已确认多个 AgentOS 同名上游，不能宣称名称唯一或包名已预留；商标清权、完整依赖许可与隐私审查、官方索引和正式发布仍须分别验收。GitHub 源码仓已按 PraxisMesh 名称创建；提交上传、CI、GitHub Release 与包索引发布仍分别以实际结果为准，不能由本地构建推断。
