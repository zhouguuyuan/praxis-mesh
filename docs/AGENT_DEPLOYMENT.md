# Agent 一条命令部署

Agent 拿到源码后，可以用一条无交互命令完成独立安装、工作台构建和本机启动；真实认证与数据库检查通过后，才会收到 `ready` JSON。无需模型账号、付费调用、sudo、全局 Python 安装或 Claude Code 专属配置。

## 最短路径

前置条件：Linux、Python ≥3.11（含 `venv`／`ensurepip`），以及完整源码部署所需的 Node ≥22.12 和 npm。首次安装需要访问 Python／npm 依赖源；代理沿用操作者环境。

在源码根目录运行：

```bash
python3 scripts/bootstrap.py
```

默认实例目录为 `$XDG_DATA_HOME/praxismesh/instances/local`，未设置 XDG 时为 `~/.local/share/praxismesh/instances/local`。它与平台默认数据库、其他安装和用户项目分离。服务只监听 `127.0.0.1`，自动选择空闲端口。

**这是前台服务，不是隐式安装的系统服务。** Agent 应使用自身的长任务／后台终端能力运行该命令；命令会在服务存活期间持续运行。停止该前台任务会清理它启动的服务，不会停止其他实例。不修改 systemd、PATH、shell profile、原生客户端权限或模型路由。

成功输出示例（路径、PID、端口和版本由实际运行生成）：

```json
{"status":"ready","url":"http://127.0.0.1:49152","prefix":"/path/to/instance","data_home":"/path/to/instance/data","token_file":"/path/to/instance/api-token","pid":12345,"version":"2.0.0a1","workbench_bundled":true,"installed_runtimes":["codex","dsh"]}
```

首次安装和重新安装都会在 `installed` 或 `ready` 中返回 `installed_runtimes`，示例仅表示这台机器恰好检测到两个入口。空数组不阻断启动。工作台通过 `GET /api/runtimes` 实时重新发现，不依赖安装快照；无需传 `--client`。检测不启动模型、不写客户端配置、不分配角色。仅在用户选择执行任务后才按正常流程登记 Agent 并派工。详见[本机发现](../praxismesh/runtime/README.md#本机发现)。

stdout 只承载 JSON 状态行；安装、构建和服务日志在 stderr。`ready` 表示此刻已经通过认证 HTTP、真实数据库和工作台首页检查，不是整个后续生命周期不会故障的保证；Agent 仍须保留前台进程并观察其最终退出码。

## 同一命令接入工作项目

完整安装除了工作台和 API，还安装并检查官方 [MCP](https://github.com/modelcontextprotocol/python-sdk) 和 [ACP](https://github.com/agentclientprotocol/python-sdk) SDK、插件管理所需的 packaging、JS/TS/TSX 解析器。复用项目已有 extras，不再要求用户另装协议桥接器。返回的 `installed_extras` 表示可导入的组件，不代表客户端已连接；`cli` 是绑定此实例的命令参数数组。新建 `--api-only` 实例不要求这些额外依赖。模型权重、向量后端和外部插件不是默认安装项。

```bash
python3 scripts/bootstrap.py --open-browser --project /absolute/path/to/project
```

`--project` 是对该项目写入的明确选择，不能指定 HOME、实例目录、仓库子目录或已登记的外部工作空间。安装器复用持久登记和[项目接入](PROJECT_ONBOARDING.md)，创建或保留 `docs/PRAXISMESH.md`、在 `AGENTS.md` 缺少引用时追加，然后进行本地扫描；不生成模型说明、不派工。省略时不猜测项目。重复执行复用 Workspace，已完成的项目写入不会因之后的服务启动失败而自动删除。

检查 `project.files` 和 `project.map_status`（`partial` 不是完整地图）。支持 MCP 时，`project.mcp_server` 返回可直接交给 stdio 客户端的 `command` 和 `args`，固定到此实例和工作空间，不开放执行、不改写全局 MCP 配置。撤销项目说明时只移除本次新增的引用与未被修改的自有指南；停止服务不会删除项目或工作空间。

## 选择实例或安装包

```bash
# 并存实例：不接管已有目录或占用中的端口。
python3 scripts/bootstrap.py --prefix /path/to/new-instance --port 8877

# 已取得明确可信的本地发行 wheel：不需要 Node，也不自动寻找/下载 Release。
python3 scripts/bootstrap.py --wheel /path/to/praxismesh-2.0.0a1-py3-none-any.whl

# 明确只需要 Core/API，不构建或要求工作台。
python3 scripts/bootstrap.py --api-only

# 只安装并检查导入和打包资源；不会输出 ready 或假装服务已运行。
python3 scripts/bootstrap.py --no-serve
```

完整源码路径只复制 Python 打包输入和前端源码到临时构建目录，复用 `tools/prepare_web.py` 生成含许可证的工作台，不改 checkout 的 `node_modules`／`dist`／`_web`，不复制 `.git`、项目配置、用户环境文件或部署状态。仅缺少 UI 的 wheel 默认拒绝记为完整安装；`--api-only` 必须显式选择。

已有自有实例可在停止其前台进程后重复执行：重新安装选定源码或 wheel，保留 `data/` 和已有私有 token；这不是数据库降级或业务迁移工具。Python 依赖按项目声明解析，不声称已完全锁定所有传递依赖。

## 自动部署本机技能

默认命令在服务健康检查通过后（`--no-serve` 时为安装检查后）调用已安装实例，将 `praxismesh` 和 `praxismesh-skills` 绑定到该实例。Claude Code 使用 `~/.claude/skills`，Codex、OpenCode 和 dsh 共用 `~/.agents/skills`。未识别到支持的客户端时不写技能。新装客户端后重新运行 bootstrap 才会补装，刷新工作台只刷新发现列表。

检查 JSON 的 `client_skills`：每个目录、每个 bundle 一条，`runtimes` 是命中的客户端。`installed` / `unchanged` 表示已落盘，重开客户端会话验证加载。`conflict` / `error` 保留冲突说明，不阻断服务；`ready` 不保证每份技能安装成功。使用 `--no-client-skills` 跳过写入，不卸载旧技能。卸载前按[客户端接入](CLIENT_INTEGRATION.md)核对所属实例。

如果还需要 Claude Code 启动时自动登记工作区，可在同一命令加 `--with-client-hooks`。这会保留所有检测到的客户端技能并合并一条 SessionStart；未检测到 Claude Code 或 Hook 注册失败则明确报错。它与 `--client`、`--no-client-skills` 互斥。重开会话验证，卸载见[客户端接入](CLIENT_INTEGRATION.md#验证升级与卸载)。

## 个人部署：仅接入指定客户端

一个完整的 Claude Code 个人接入命令为：

```bash
python3 scripts/bootstrap.py --client claude-code --client-home "$HOME"
```

`--client-home` 是**已存在的用户 HOME 或项目根**，不是 `~/.claude`／`~/.agents`；安装 producer 会按客户端自动追加标准目录。必须同时指定 `--client` 与 `--client-home`，避免猜测当前机器的配置目标。默认 `--client-scope user`；项目本地接入另加 `--client-scope project` 并把项目根传给 `--client-home`。

两种目标都安装 platform 和 skills 两个 bundle。Claude Code 还会获得受限的 SessionStart hook；Codex 可改用 `--client codex`，不伪造 hooks。bootstrap 只调用已安装平台的唯一 `integration` producer，不另写 settings 合并器。所选客户端接入失败时不会输出 ready，也会停止本次启动的 API 子进程。

返回的 `client` 对象保留 producer 的 `installed`／`unchanged` 和 `activation=next_session`：配置注册成功不代表当前会话已经重新加载，也不代表事件已触发。应重开对应客户端会话；hook 只负责真实工作区注册，不读取 transcript、不自动创建业务授权或宣布 Task Done。

配置保护、幂等升级、冲突与卸载统一见 [客户端接入](CLIENT_INTEGRATION.md)。已有无关 hooks、权限、模型和环境配置会保留；同名资源漂移或绑定其他实例时明确拒绝，不自动抹掉旧接入。

## 同仓组件：按需安装

平台 wheel 不包含 Orchestra 依赖或内置 Runtime；bootstrap 不再接受 `--with-gateway`。从工作台“扩展”的市场中选择 Orchestra，检查权限后“部署并启用”，可完成隔离安装、常驻服务与 Runtime 接线。CLI 入口与边界见[插件说明](PLUGINS.md#orchestra-可选插件)，固定来源见[市场索引](../praxismesh/plugins/index.json)。

源码与许可位于 [orchestra](../packages/orchestra/)；[machinepilot](../packages/machinepilot/) 从自己的子目录安装，不自动开启主机维护。常用服务命令为 `praxismesh orchestra on / off / status`；Provider 认证和模型任务验收仍单独处理，不自动接管生产配置或既有服务。

## Agent 如何判定成功

1. 从 stdout 解析状态，只有 `status=ready` 才表示服务已通过运行检查；`installed` 只表示安装检查通过，`error` 是失败。
2. 用本机脚本在进程内读取 `token_file` 并构造认证头；不要使用会把文件内容回显进 Agent 会话的工具来读取 Bearer。不要把 token 放进 URL、命令行参数、聊天记录、普通日志或仓库。默认创建权限为 `0600`；已有公开权限、符号链接、非普通文件或无效内容会拒绝，脚本不擅自修复用户文件。
3. 必要时用 `Authorization: Bearer …` 请求 `url + /api/health`：应为 HTTP 200、`status=ready`、`database=ok`；完整工作台还要求 `workbench_bundled=true`。不带认证或把 token 放在 query string 中应为 401。回环认证请求应绕过 HTTP 代理。
4. 业务工作仍须单独验证。HTTP 就绪不证明模型可用、原生 Runtime 已登录、业务任务 Done 或生产部署完成。

其他命令使用实例自身的入口，显式选择同一 `data_home`：

```bash
/path/to/instance/venv/bin/praxismesh --data-home /path/to/instance/data --help
```

## 无需手填凭据地打开工作台

本机桌面首次部署可加 `python3 scripts/bootstrap.py --open-browser`：就绪检查通过后，调用已安装的 `praxismesh open`，不要求用户读取或粘贴 Bearer。该参数不能与 `--no-serve`／`--api-only` 同用；无桌面的 Agent 部署不加此参数。

已运行的实例在桌面终端执行：

```bash
/path/to/instance/venv/bin/praxismesh --data-home /path/to/instance/data open
```

`serve` 会保存私有连接描述，`open` 读取同一实例的凭据，拒绝非回环地址及重定向。一次性 fragment 链接 60 秒过期，兑换前即从地址栏清除；长期 Bearer 不交给前端。浏览器使用 HttpOnly／SameSite=Strict cookie 与独立的标签页短会话 nonce，两者缺一不可（本机 cookie 本身不按端口隔离）。nonce 只保存在 sessionStorage，刷新可继续使用，最长 8 小时；长期 Bearer 和一次性 ticket 不进入 Web Storage。设置中可退出当前页，手填 Bearer 只作高级备用。禁用 sessionStorage 时仅当前页面内存有效，刷新需重新打开。

`opened=true` 仅说明系统接受了打开浏览器的请求，不代替真实页面加载或业务验收；无桌面时启动器失败不会关闭认证，也不会把 ticket 打进日志。直接在新标签页输入基础 URL 不会自动公开本机凭据。

手动重启而不重新安装时，可复用已有 token 文件：

```bash
/path/to/instance/venv/bin/praxismesh --data-home /path/to/instance/data serve \
  --port 8877 --token-file /path/to/instance/api-token
```

## 失败与恢复

| 结果 | 下一步 |
| --- | --- |
| 未知 prefix／符号链接／目录权限不安全 | 选择新的实例路径；不会覆盖或自动改权限。不要用生产目录试装。 |
| 实例正在安装或运行 | 停止自己启动的前台进程后重试；实例锁随进程释放，不依靠持久 PID 杀进程。 |
| `venv`／`ensurepip` 不可用 | 安装系统提供的 Python venv 组件后，选择新 prefix 重试；不替你运行 sudo。 |
| Node/npm 缺失或构建失败 | 安装要求的版本，或用可信的含 UI wheel；只需要 API 时显式 `--api-only`。 |
| pip／网络失败 | 查看 stderr，修复依赖源／代理后重试；不切换模型、账号或隐藏付费回退。 |
| 指定端口占用 | 换端口或使用 `--port 0`；不会停止原服务。自动选端口的竞争若导致启动失败也会如实失败。 |
| 服务退出／就绪超时／数据库不能打开 | 输出失败而非 ready，结束本次子进程，保留实例和错误现场。 |

安装或就绪失败退出码为 `2`；中断前台入口为 `130`；已启动服务的普通退出保留其退出码，信号退出映射为 `128 + signal`。失败不删除已有数据；临时构建目录会清理。卸载没有隐式全局动作：先停自己的前台进程；若已安装客户端接入，**在删除 venv 前先通过该实例的 `integration uninstall --apply` 撤销自有 skill/hook**，按 [客户端接入](CLIENT_INTEGRATION.md#验证升级与卸载) 核对结果，避免留下指向已删除解释器的 hook。接着备份 `data/`，再由操作者决定是否删除明确选定的实例目录。停止服务本身不会自动卸载客户端或删除业务数据。

## 开发验证与参考

对应回归测试：

```bash
python -m pytest tests/test_bootstrap.py tests/test_serve_credentials.py tests/test_health_api.py -q
```

源码入口与发行构建共享同一打包资源契约；自动构建见 [发行说明](PUBLISHING.md#github-actions-发行构建仅可下载产物)。当前仍是 Alpha，不自动发布 PyPI／GitHub Release，也不迁移生产实例。

设计复用而非另造部署平台：[uv 官方项目指南](https://github.com/astral-sh/uv/blob/main/docs/guides/projects.md) 的隔离环境原则用标准库 `venv` 实现，避免为 bootstrap 再强制安装工具；[通用 AGENTS.md 实例](https://github.com/universal-mcp/universal-mcp/blob/master/AGENTS.md) 用于参考可发现的具体命令组织方式；[Fraisier 部署指南](https://github.com/fraiseql/fraisier/blob/main/docs/deployment-guide.md) 的安装→启动→健康检查顺序得到保留，但不引入其 sudo／systemd 接管流程。
