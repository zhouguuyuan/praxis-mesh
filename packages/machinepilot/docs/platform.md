# 平台使用与扩展 SDK

[返回 README](../README.md) · [成熟引擎与迁移](legacy.md) · [贡献指南](../CONTRIBUTING.md)

## 安装部署与常见问题

新安装先按 [README 快速开始](../README.md#快速开始)使用专用虚拟环境和隔离 `--home`。不要先迁移、安装 systemd 服务或配置模型。`examples/resources/host-health.yaml` 可直接登记；CLI 与 Web 必须指向同一 `--home` 才共享资源。

| 现象 | 下一步 |
| --- | --- |
| `mach` 不存在 | 源码安装后使用 `.venv/bin/mach`，或先激活专用虚拟环境；不用 sudo pip |
| 界面打开但资源不可执行 | 插件启用、资源启用是两步；检查活动结果、缺失命令和沙箱，不把 Web 可访问当成执行验收 |
| `bwrap` 不存在 | 安装发行版的 bubblewrap；例如 Debian/Ubuntu 的 `sudo apt install bubblewrap`，由用户自行确认系统包安装 |
| 系统拒绝创建 namespace | 使用支持非特权 bwrap 的运行环境，检查发行版/AppArmor/容器限制；不关闭安全机制或退回无隔离执行 |
| 端口已占用 | 换一个未占用的回环端口，并在浏览器访问该端口；不要停止不相关服务 |
| 资源已存在 | 检查当前 `--home`，不要重复 `create`；编辑使用带 revision 的 `save` |
| 旧预览失效 | 配置、插件/Runtime 或对象身份已变；重新预览再明确执行 |
| 没有模型或不想付费 | 只读健康、确定性规则不要求模型；不要在 Runtime 中填假凭据来通过检查 |

确认要接管默认用户布局的 Web 后，再运行以下命令；这是显式部署，不属于隔离演示：

```bash
mach console install
mach console status
mach console rollback
```

安装只管理 Web unit 和部署回退点，不自动启用新业务 timer。已有部署、Clean/Git 策略与恢复语义见[成熟引擎说明](legacy.md)。不要给隔离测试配置执行真实用户服务安装。

## 先跑一条只读路径

统一平台 CLI 会在加载应用前检查完整的 `platform` 依赖；环境中仅有 FastAPI/Pydantic 不代表安装完整。缺少依赖时会列出模块名并返回失败，不创建配置或启动任务。请按原安装来源补齐 `[platform]`：源码目录使用 `python -m pip install '.[platform]'`，wheel 安装则在原 wheel 路径后加 `[platform]`。基础版本/帮助与旧 Clean 入口不要求安装平台 extras。

在安装 `platform` extras 后，保存 `host.yaml`：

```yaml
id: host
name: 本机健康
plugin: smart-health
enabled: false
policy:
  consecutive_samples: 3
permissions: {}
schedule:
  owner: manual
  trigger: manual
runtimes: {}
```

```bash
mach plugin enable smart-health
mach resource create --file host.yaml
mach resource discover host
mach resource enable host
mach plan host
mach run host --apply
mach task show RUN_ID
```

也可在 Web 四步向导中登记同一资源。运行记录中 `sample.producer=host-psutil` 表示由宿主只读采样后送入隔离 worker；PID/network namespace 内视图不冒称宿主进程或端口。SMART 未授权时显示 unavailable，不以零值冒充可用。

资源配置是 YAML 真源。保存现有资源使用 `mach resource save --file host.yaml --revision N`；Web 保存自动携带读取时的 revision。`runtimes` 是阶段到已配置 Runtime 名称的映射，不是模型名。

配置目录内的 `resources/ID.yaml` 必须声明同一个 `id: ID`；不一致时读取和写回均明确阻断，不自动重命名或迁移资源。资源名称不能只包含空白字符，非空白名称原样保留。

YAML 文件须为 UTF-8，文件本身和展开后的 JSON 数据均不超过 2 MiB；允许普通共享别名，不接受递归别名、重复字段或非有限数值。JSON 同样拒绝非有限数值，包括指数溢出的 `1e400`。浏览器在发送请求前拒绝这类数值，不会把溢出静默转换成 `null`；输入保留在原表单中供修正。JSON/YAML 配置写入明确使用 UTF-8，不依赖系统 locale；YAML 在原子替换前通过同一读取契约校验，不能把不可读取、超限或含非 JSON 类型的数据发布为配置。失败不替换原文件，并清理临时文件。格式错误会指出文件及可用的行列位置；修正该文件后重试即可，无需重启服务。

界面设置 `settings.yaml` 的读取与 API/CLI 保存共用严格 Schema：`theme` 为 `system`/`light`/`dark`，`notifications` 必须为布尔值，`locale` 仅支持 `zh-CN`（省略时补默认值）。缺失文件使用默认值但不创建文件；坏文件不会被自动覆盖。可用正确的 JSON/YAML 执行 `mach console set-settings --file settings.json` 修复，再刷新页面。API 与平台 CLI 的 Schema 错误只显示字段和原因，不回显被拒绝的输入值。

控制台按模块即时展示读取结果：慢接口不阻塞其他已就绪页面，等待中的页面显示“读取中”，不冒充失败。资源列表可先于插件列表展示，但添加资源须等插件列表读取成功。失败页面不保留旧操作表单，也不把读取失败显示成“没有资源”；修正后点击“重新读取”恢复。新刷新取消上一轮读取及过期总览采样，写请求不参与取消或自动重放；已确认的保存或启用操作不等待无关接口才关闭详情。总览轮询不重叠，连续刷新以最后发起的刷新为准，较慢的旧响应不能覆盖新结果。

未分类的服务内部异常返回 HTTP 500 与通用 JSON 错误，不把原始异常或输入值回显到浏览器；完整异常仍由 ASGI 服务记录到本机日志。500 响应同样禁止缓存并保留安全响应头。浏览器收到非 JSON 错误响应时显示实际 HTTP 状态，不显示原始 HTML/纯文本正文；成功状态却不是 JSON 时明确报告响应格式错误。读取失败不会自动重放写请求，先核对操作结果再决定是否重试。原有配置错误 400、忙碌 409 和 Schema 错误 422 的语义不变。

## 八插件的权限与恢复边界

| 插件 | 最小主路径 | 重要边界 |
| --- | --- | --- |
| SmartClean | 临时文件 → 有界预览 → trash 或 archive → 按原 run 撤销 | trash 需 trash；archive 需 archive+write；撤销需 restore；未知新目录局部扣留，明确批准后重新预览；同盘移动不释放空间。现役永久清理仍走原 systemd helper。 |
| SmartGit | 登记仓库 → 只读 diff → 指定 Runtime review → 输入不变跳过 | review 需 read_content+ai，联网 Runtime 另需 network；linked worktree 必须独立授权主仓库 `.git` read_paths。写维护只通过成熟领域策略及统一 `git:owner/repo` 资源，保留权限、冻结、验证与 SHA 门。新 YAML maintain 的 Runtime 委托契约尚未实现，预览 blocked，不忽略所选 Runtime 或复制第二套策略。 |
| SmartBackup | init → 备份 → check → snapshots → restore 到新目录 | repository 与现有目标父目录必须明确，password_env 仅凭据引用；源只读、目标读写独立授权；SQLite 在线 backup，DuckDB 无一致性契约则阻断；retain/prune 另需永久删除授权。 |
| SmartHealth | 宿主采样 → 持续阈值 / EWMA → 指标历史 | 正常零模型调用；诊断需 ai/network、diagnose 与 operate Runtime；同一持续异常只尝试一次，恢复后再出现可重新诊断；诊断失败不阻断采集，不杀进程。 |
| SmartService | 登记 user unit 或已有 rootless Compose service → 预期状态 → 受限恢复 | 恢复需 service_restart、冷却与次数预算。未知 unit 不创建；Compose 只启动/停止/重启已有容器，不执行 up/build/exec，不向 worker 暴露 Docker/D-Bus socket。 |
| SmartOrganizer | 有界元数据规则 → 未知项可选分类 → 根内 no-replace 移动 → 撤销 | 需 write，撤销另需 restore；模型只提根内移动；正文另需 read_content；冲突/身份变化留原位，不跨盘复制再删。 |
| SmartDependency | 只读盘点 → uv/pip/npm 独立候选环境 → 登记验证 → 写回声明/lock → 撤销 | 项目更新需 read_content+dependency_update；联网解析另需 network；不替换生产 venv，不默认更新系统包。apt/未知 CLI 无安装者契约时只读盘点/明确阻断，不声称已升级。 |
| SmartWorkspace | 有界关联项目 / venv / worktree / 宿主端口 → 生成接收方资源 | 年龄不证明闲置或任务结束；新 Git/Clean/Backup 资源始终禁用、无继承权限。Agent 状态文件正文需独立 read_content 与读取路径。 |

所有策略字段以插件页可读取的 JSON Schema 为准；可用 `mach plugin schema smart-backup` 查看，不要在策略内塞权限、shell 字符串或凭据。

### 备份范例（仅在明确授权目标后）

```yaml
id: project-backup
name: 项目备份
plugin: smart-backup
path: /absolute/project
enabled: false
policy:
  repository: /absolute/backup-parent/repository
  password_env: MACH_BACKUP_PASSWORD
  database_mode: sqlite-online
  restore_directory: /absolute/restore-parent/new-restored-directory
permissions:
  backup: true
  restore: true
  read_paths: [/absolute/backup-parent]
  write_paths: [/absolute/backup-parent, /absolute/restore-parent]
```

`write_paths` 选择已存在的精确父目录；恢复目录本身必须尚不存在。运行 `mach plan project-backup --action init` / `mach run project-backup --action init --apply` 初始化；随后默认 operate。restore 可在策略 `snapshot_id` 选择已记录 snapshot 的唯一十六进制前缀。密码由宿主环境提供，不进入配置、argv 或 Web 响应。远端 backend 的真实凭据、网络和一致性仍需单独验证，不能拿本地 fixture 通过代表云端验收。

### Compose 窄接口

策略需 `backend=compose`、`compose_file`、`compose_project`、`service`、`docker_host=unix:///run/user/UID/docker.sock`。文件位于资源授权路径且 read_content 已授权；socket 必须属于当前用户并且 daemon 的 SecurityOptions 证明 rootless。现有容器的 project/service/config_files 标签必须与登记精确一致。

宿主以空 Docker config 和明确 host 查询标签/身份，恢复前重新检查，再仅对这些完整 container ID 操作。不会解析 Compose 文件的 include/env_file，不拉镜像、不部署容器、不接受 rootful/TCP socket。仅有协议 fixture 验证不等于本机已安装或启动 rootless Docker；依赖缺失会明确失败。

## 调度、取消与版本

资源的 `schedule.owner` 是 manual / daemon / systemd。daemon 可用 interval、五字段 cron+timezone、file 去抖、anomaly（event_source 指向 Health 资源）。manual 不启动内部定时器；systemd owner 不加入 APScheduler。已有 Clean/Git 保留原周期和预算，统一页面只展示并请求原入口。

保存前会校验五字段 Cron、`local` 或有效 IANA 时区、异常来源 id 格式及非空 systemd unit；异常触发不能省略 `event_source`。错误会在页面指出字段与原因，拒绝的保存不改变已有 revision。Cron 沿用 APScheduler 3 的语义：星期数字 `0` 为周一、`6` 为周日，与传统 crontab 不同，建议使用 `mon`、`sun`、`mon-fri` 等明确名称；不会自动重新解释既有表达式。

`mach daemon` / `mach serve` 启动同一应用服务，默认带 Scheduler；`--no-scheduler` 适合只开临时 Web。状态库控制单实例、输入去重、路径租约和队列；pending 可恢复，执行者已死的 running 标 unknown、不重放。递交前的安全预检故障最多在后续触发中尝试 3 次；进入递交后结果未确认则阻断，不自动重放。错误原因、尝试次数和是否需显式修正保留在 Scheduler 状态。

`mach task cancel RUN_ID` 可以由另一个进程递交，执行者读取同一队列取消位。transient worker 随所属 daemon 停止；独立进程组和 bwrap 清理子进程。取消并非撤销，已有移动用原运行的恢复接口，已提交的 systemd/远端动作以领域结果为准。

预览和队列绑定资源 revision、插件目录/manifest、选中 Runtime/provider 与 Runtime 扩展版本。变化必须重新预览；排队/运行任务引用的扩展不能停用、升级、卸载或回退。版本目录保留，卸载不删资源/历史；`mach plugin restore EXTENSION_ID` 仅恢复保留版本的安装记录，仍禁用。

## Harness 与模型 provider

保存完整配置：

```json
{
  "providers": {
    "local": {"kind":"ollama","base_url":"http://127.0.0.1:11434","model":"明确填写本机已有模型"}
  },
  "runtimes": {
    "local_agent": {"kind":"microagent","provider":"local","max_turns":8,"timeout_seconds":120},
    "review_codex": {"kind":"codex","model":"明确填写已有权限的模型"}
  }
}
```

`mach console set-runtimes --file runtimes.json` 或 Runtime 页保存；密钥仅 `api_key_env` / `env_refs` 引用。保存不调用模型。读取手工编辑的 `runtimes.yaml` 与 API/CLI 保存共用同一套校验：缺失映射、不存在的 provider、不支持的组合及明文凭据均拒绝；读取不会自动重写文件。文件无效时可用正确配置执行上述命令修复，无需调用模型。`mach console probe-provider NAME` / “读取模型列表”只请求官方 SDK 的列表接口（Ollama 为本机 tags），不请求模型生成；列表成功不证明推理/余额/模型访问正常，失败也不证明兼容服务的推理不可用。认证未知、费用未知保持未知。

MicroAgent 支持有界多轮，只开放 list_directory/stat_file/read_file/search_files/get_resource_state/get_policy 六个只读工具；路径、正文授权、符号链接、凭据、输入/输出字节与 token/轮数由宿主检查。无任意 shell。

Claude CLI 使用 no-tools/strict MCP/safe-mode/dontAsk 并校验成功与 permission_denials；Codex 使用 exec JSONL/read-only/ephemeral；OpenCode 使用 run JSON 与全部工具 deny；External 使用单 JSON stdin/stdout。后三者没有统一的原生 max_turns，界面如实展示能力限制。平台 `provider` 映射目前只由 MicroAgent 消费；CLI/External 配置顶层 provider 会在保存时明确拒绝，避免静默改用默认服务。CLI 使用其自身认证与明确 model；External 通过请求 model 接收选择，Runtime 扩展则使用其 config 的 endpoint/model/凭据引用。未安装命令、不兼容协议或认证失败会阻断，不静默放权/换 provider。CLI Harness 不挂载受管资源目录，只看到明确提供的上下文；需要受控文件工具时使用 MicroAgent。真实模型验证会消耗额度，不能为验证接通擅自调用。

### 网络与代理

当前部分联网适配沿用 `127.0.0.1:7890` 本地代理约定（例如项目依赖联网更新及 MicroAgent 的部分外部 provider 路径），这不是所有 Linux 用户默认都有的网络条件。平台不会替你安装或启动代理；没有相应代理时不要启用依赖该约定的联网任务。只读健康示例不联网，本地 provider 的回环连接直连。外部 CLI 使用其自身网络配置；远程执行主机不能把本机回环代理当远端可用地址。通用可配置代理尚未覆盖所有适配器，不能把设置一个环境变量宣称为全平台已支持。

## 三类扩展 SDK

扩展是目录：`plugin.toml`、`policy.schema.json`、入口 `plugin.py`（策略包只含数据）。安装从 manifest/schema 读取，不 import 扩展，不执行 setup/npm 脚本；拒绝 symlink、上跳和大小超预算。远程仅 GitHub HTTPS + 固定 ref，记录真实 commit，安装/升级后禁用。

```toml
[plugin]
id = "smart-directory-count"
name = "目录数量"
version = "1.0.0"
api_version = 1
type = "management-plugin"
entrypoint = "plugin.py"
permissions = []
```

完整示例随包提供：

```bash
mach plugin install bundled:plugins/directory-count
mach plugin enable smart-directory-count
mach plugin install bundled:policy-packs/host-health
mach plugin install bundled:runtimes/openai-json --grant network
mach plugin rollback EXTENSION_ID
mach plugin uninstall EXTENSION_ID
mach plugin restore EXTENSION_ID
```

- **management-plugin**：stdin `{resource, operation, run_id, state_dir, ...}`，operation 为 discover/plan/execute/undo 等；stdout `{ok:true,result:...}`，失败 `{ok:false,error:"可操作说明"}`。plan 返回 ActionPlan：resource_id/plugin/action/configuration/snapshot/actions/required_permissions/status。execute 返回 ExecutionResult：status/message/data/undo_available。入口在独立 bwrap 中，不得假定 HOME、网络或源目录可写。
- **runtime-provider**：配置为 Runtime `kind=external, extension=EXTENSION_ID, config={...}`；manifest 权限必须同时获得安装 grant 和资源许可。stdin 为 AgentRequest（task/context/output_schema/预算），stdout `{status:"success",output:{...},model,usage,cost_usd}`；独立沙箱只挂选定入口与运行依赖，无资源目录或平台全局配置。例子通过官方 OpenAI SDK 单轮调用，支持更换明确 endpoint/model/凭据引用，不自动选付费模型。
- **policy-pack**：`pack.json` 的 resources 数组只产生禁用资源提案；不携带权限、凭据、脚本、绝对私人路径或隐式启用。Web 必须先审阅再登记，接收插件重新校验自己的 Schema。登记部分失败会保留成功部分并明示 partial，不假装原子完成。

示例源码位于安装包 `machinepilot/marketplace/examples/`。`marketplace/index.json` 是本地示例索引，不代表已有公共 Registry。发布/收费/自动信任外部索引不在默认授权内。

## 构建与验证

前端：`npm --prefix frontend ci`，然后 `npm --prefix frontend run build`；生产运行不需要 Node。Python wheel 包含静态 JS/CSS、八插件 manifest/schema、示例扩展及上游 NOTICE。

测试每批不超过三个文件。Clean 的测试数据不能放在 `.claude` / 生产项目等受保护祖先下，使用自己创建的 `/tmp` basetemp；不要修改生产保护规则来迎合测试。实际模型和云备份/生产服务/系统升级的验收须另有授权，fake HTTP/CLI 仅证明协议与权限边界。
