# AgentOS 2

本地优先、插件化、与模型无关的 Agent 工作平台。一次安装连接多个项目，源码留在原处；平台状态集中存储，默认不上传项目、会话或记忆。

**当前是开发版，不是完整 P0–P7 验收或生产迁移完成证明。** 已实现全局 Workspace、统一 Task/Run/Events、公开 Runtime 注册、自适应显式派工、周期地图／安全回收、可选 JS/TS AST 与本地向量检索、受限插件进程及双向终端工作台。真实模型／Embedding 表现、跨 Provider 成本收益、生产兼容和公开发布仍须分别验收。

## 快速开始

当前面向 Linux，Python 3.11+；最小 Core 无第三方运行依赖，SQLite 需启用 FTS5。

```bash
# 全局工具安装：在独立环境中安装，不要求目标项目部署 AgentOS
uv tool install .
# 或在自选虚拟环境中
python -m pip install -e '.[dev,api,plugins]'

# 无需安装的源码入口
python3 agentos --help
```

工作目录在其他项目中时，直接调用已全局安装的 `agentos`。默认状态位于 `$XDG_DATA_HOME/agentos` 或 `~/.local/share/agentos`，可用 `AGENTOS_DATA_HOME` 或 `--data-home` 覆盖。此目录与旧版 `AGENTOS_HOME` 分离，不自动迁移或修改旧生产实例。

```bash
agentos workspace attach /path/to/project --kind persistent
agentos workspace list
# 下列 ID 来自上一条 JSON 输出，也可用 SDK 无需人工搬运
agentos map scan wsp_ID
agentos task create wsp_ID '修复指定问题' --accept '相关回归测试通过'
agentos runtimes
# 显式执行，会调用已配置的原生服务，可能消费其额度
agentos run task_ID --runtime claude-code
agentos task runs task_ID
agentos events wsp_ID --task-id task_ID
```

`Run succeeded` 只表示已识别原生成功收据，Task 进入 `awaiting_acceptance`。调用方提供每条验收条件的实际证据后，才能使用 `task complete --evidence evidence.json`；平台将其明确记录为调用方验收声明，不冒充独立验证或实盘授权。退出码 0、正文非空、`end_turn` 不能单独证明用户任务完成。

## SDK：不复制 ID

```python
from agentos.sdk import Platform

with Platform() as platform:
    workspace = platform.workspaces.attach('/path/to/project', kind='persistent')
    project_map = platform.scan(workspace.id)
    task = platform.tasks.create(
        workspace.id, '修复指定问题',
        context='只修改目标模块，不触碰生产配置',
        constraints=('保留已有未提交修改',),
        acceptance=('目标回归通过',),
    )
    # 只有已获任务执行与资源授权时才调用：
    # run = platform.run(task.id, 'claude-code')
```

CLI、API 和 MCP 适配同一 `Platform`，不各建任务状态。Core 不导入 Provider、具体客户端、前端或插件实现。

## 配置、Hook 与外部资源

配置优先级为默认值 → 数据目录 `config.toml` → 项目可选 `.agentos.toml` → 显式参数。仅允许 `runtime`、`model`、`timeout`；项目配置不能声明权限、凭据、命令或上线授权。没有配置也可直接执行所有基础功能。

```toml
runtime = "claude-code"
timeout = 600
```

`agentos hook` 接受 stdin JSON 中的明确 `cwd` 并登记工作空间，`--client claude-code` 生成可选 SessionStart 上下文；不读取 transcript、不修改或自动安装用户 Hook/settings。既有 Hook 保持原样，普通项目不要求开启治理。

```bash
# 直接用原生服务，可不经过网关
agentos run task_ID --runtime codex --access read-only
# 显式选择已安装的资源执行器；账号、池顺序、认证和重试仍由外部系统负责
agentos run task_ID --runtime llm-gateway --gateway-config /path/to/providers.yaml
agentos run task_ID --runtime seatmux --seatmux-agent agy --model CONFIRMED_NATIVE_MODEL
# 可选隔离，不复制未提交修改，不自动回收脏成果
agentos run task_ID --runtime claude-code --environment worktree --worktree-parent /path/to/isolated-worktrees
```

网关路径是当前宿主已有配置的位置，不把生产配置内容复制进平台。外部适配器不自动增加 `--allow-tool`，不在失败后换通道重派；能力不支持时明确拒绝。

## MCP

安装可选 `.[mcp]` 后，使用 `agentos mcp --workspace-id wsp_ID` 启动官方 SDK 的 stdio 服务。默认只读、固定工作空间；`--task-id task_ID` 才能读取该任务运行，任务记忆不跨片查询。只有显式 `--enable-execution` 且已选定 Task，才开放执行与取消工具。协议请求取消不自动等于原生 Run 已取消，实际回收仍以 Run 事件为准。[MCP 使用文档](docs/MCP.md)

## 工作台

```bash
python -m pip install -e '.[api]'
agentos serve --port 8766 --allow-origin http://127.0.0.1:5173
# 本机终端显示 Bearer token；只交给本机工作台，不放 URL、日志或仓库
npm --prefix apps/web ci
AGENTOS_API_TARGET=http://127.0.0.1:8766 npm --prefix apps/web run dev -- --host 127.0.0.1
```

工作台从同一个后端读取真实数据；没有数据时显示 Unknown，不生成示例成本或成功率。API 只监听 loopback，校验 Bearer、Host 和 Origin；不会为了接入网页开放公网或修改原生客户端认证。原生 PTY 需显式选择，批处理 Run 不会被伪装为交互式 Shell；终端内容也不是结构化成功收据。

## 安全回收

```bash
agentos workspace state wsp_ID idle
agentos workspace recycle wsp_ID             # dry-run
agentos workspace recycle wsp_ID --apply     # 只清可重建地图
agentos workspace promote wsp_ID             # 转为持久工作空间
agentos workspace maintain --dry-run         # 生命周期维护预览
agentos workspace maintain                   # 显式执行生命周期维护
agentos workspace cleanup-schedule wsp_ID     # 默认禁用、仅预览的周期维护计划
agentos workspace cleanup-status wsp_ID
```

回收**不删除源文件、Git 修改、Run 日志、Task 记录、记忆或成果**，不会清理用户目录。存在未交付任务时拒绝回收。持久或外部工作空间不自动回收。地图缺失或过时不阻塞正常任务。

## 协作、自动化与插件

`task message` 只在同片传递；`task depend TARGET SOURCE SUMMARY` 允许 Coordinator 显式转交必要依赖摘要，不自动读取或广播源片私有上下文。只有显式声明的依赖会约束启动；源任务有合法验收交付后，依赖任务即可运行，不引入固定审查链。

```bash
agentos automation create job_ID wsp_ID --config job.json --trigger manual
agentos automation enable job_ID
agentos automation manual job_ID --request-id REQUEST_ID
agentos automation tick                    # 显式执行已启用任务，可能调用模型
agentos plugin install examples/plugin
agentos plugin list
agentos plugin profile Minimal            # 停用非核心插件，Core 仍可运行
```

自动化默认 disabled；去重、dispatching、dispatch 与用户 Task 终态分开，不重放崩溃中副作用未知的执行。配置仅引用可信已注册能力，高风险任务必须保留真实领域授权；内置普通 `agent_task` 不授予实盘许可。

插件安装默认 disabled，启用需要显式权限，版本不自动覆盖。`plugin registry --index index.json` 只读索引，`plugin install-index ID --index index.json` 安装固定版本；`plugin invoke ID EXTENSION --arguments args.json` 调用已启用扩展。可执行插件需可信宿主显式注入 Linux Bubblewrap/seccomp 沙箱：CLI 使用 `plugin --process-sandbox …`，API 默认不执行第三方进程。已支持单进程 JSON 协议、只读快照与显式 Workspace 授权；网络、线程及多进程保持 Unsupported。完整 Manifest、示例与限制以 [Plugin SDK](docs/PLUGINS.md) 为准。

## Runtime 与能力边界

- Claude Code、Codex、OpenCode：复用原生 CLI，不重写 Harness，不注入 bypass flags。
- ACP：可选 `.[acp]`，复用官方 SDK；Agent 需显式提供。权限请求保持拒绝，能力未提供时返回 Unsupported。
- 支持本机及按需 Worktree、SSH、Container；只有实际完成测试的范围才能视为可用，远端进程清理不能从本机 SSH 退出推断。
- 已识别 Claude/SeatMux 收据与普通未知结果分开；未识别协议保留 Unknown。
- `agentos run TASK_ID --runtime codex --terminal` 提供显式 POSIX PTY；需要真实 TTY，`Ctrl-]` 取消。SDK 支持同服务活跃 Run 的 send/resize 与偏移日志回放；batch/ACP 不支持终端 send，PTY 退出 0 仍可能是 Unknown。
- Workspace 访问策略、任务片过滤及插件声明**不是 OS 级沙箱或不同 Unix 用户间权限边界**。同一账号能读取数据目录的进程被视为可信宿主。
- 不修改生产模型池、不擅自启用付费回退。原生权限、服务商条款及真实资金／上线授权继续生效。

## 文档

- [平台结构与当前边界](docs/PLATFORM.md)
- [API](docs/API.md) · [Runtime](src/agentos/runtime/README.md)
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

自有源码采用 [MIT License](LICENSE)，第三方依赖与参考边界见 [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES.md)。[名称评估](docs/NAMING.md) 已确认多个 AgentOS 同名上游，不能宣称名称唯一或包名已预留；商标清权、完整依赖许可与隐私审查、官方索引和正式发布仍须分别验收。GitHub 公开创建曾返回服务端错误，不能把本地构建当作公开成功。
