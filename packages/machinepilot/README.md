# MachinePilot

本地优先、插件化的电脑维护平台。统一入口 **`mach`**，统一 Web 控制台覆盖资源、自动化、八个管理插件、扩展市场、Runtime/provider、活动与设置。AI 在 Bootstrap / Operate / Reconcile 阶段按需参与；持久策略、资源授权、执行隔离、历史与调度由程序实施。不是不受约束的通用桌面 Agent。

## 能力与边界

- **完整 Clean**：集中策略登记、离线探测/显式 advisor、专业会话成组清理、活动引用保护、原生缓存清理、领域 GC 受限服务、Web 管理、系统维护安装/状态修复及部署回退。
- **完整 Git**：发现、逐仓 disabled/review/maintain、只读快照审查、独立发布 clone/worktree、修复/PR、同 HEAD 非空成功 CI 门禁、严格合并、同 merge SHA 部署适配。保留权限失败冻结、预算、配额及未完成任务；没有隐式模型/账号回退。
- **普通临时目录**：原子隔离、冲突不覆盖恢复、SQLite 历史；与完整 Clean 的永久清理明确分离。
- **八个管理插件**：Clean、Git、Backup、Health、Service、Organizer、Dependency、Workspace。备份复用 restic，服务复用 systemd user / 已部署 rootless Compose 容器，项目依赖更新在独立候选副本验证后写回声明与锁文件。
- **可替换 Runtime**：MicroAgent、Claude Code、Codex、OpenCode、External JSON；模型 provider 独立配置 Anthropic、OpenAI-compatible、Ollama。能力不足时明确阻断，不伪装适配。现役 Git 写维护继续使用成熟领域 owner；新 YAML Git 资源的 `maintain` Runtime/角色/认证委托尚未实现，明确返回 `blocked`，通用只读 review 可换 Harness。
- **扩展**：本地目录、GitHub 固定 ref、内置示例插件/Runtime/策略包；真实安装、禁用升级、启停、回退、卸载和保留版本恢复。尚无公共市场服务。

新资源默认 disabled，不自动获得删除、AI、合并或部署授权。`deploy.approved=false` 仍会拒绝部署。现役 Clean/Git 直接读取原 JSON 策略与状态，不复制第二份授权，不新增重复 timer 或解除冻结。不包含通用桌面控制或自动永久清空普通回收区。

基础兼容 CLI：Linux、Python >=3.12 标准库。统一平台安装 `platform` extras；模型 SDK 安装 `models` extras；第三方与新资源执行需要 bwrap。Git 完整维护另需独立 Python 3.15、git/gh/claude 等依赖。Clean 现役引擎依赖 systemd 用户服务；root 系统维护仍要求真实终端中的管理员认证。

## 入口与安装

```bash
# 源码运行
python3 -I mach.py --help
python3 -I mach.py plugins

# 可选择安装（不会自动安装/启用业务 timer）
uv tool install '.[platform,models]'
mach --help
```

`machinepilot` 作为兼容入口保留。迁移工具检查旧入口归属后，安装 `~/.local/bin/mach`，并将 `t-c`、`git-steward` 改为转发 `mach clean`、`mach git`。旧项目源码保留作回退，不再是新部署的运行依赖。源码安装后不要移动 MachinePilot 目录；若要移动，应重新生成入口、服务和验证 hook。

### Git 独立运行时

```bash
# 使用本机已经存在的解释器；uv 仅离线创建独立 venv
mach migrate runtime --python /absolute/path/to/python3.15
```

不复制旧 venv，不升级系统 Python，不自动下载解释器，不静默调用原 T-G 运行时。独立解释器通过当前 MachinePilot 安装树的 bootstrap 运行，wheel 与源码均可使用。

## 统一控制台与新资源

```bash
# 项目专用环境；不改系统 Python，不启用业务自动化
python3 -m venv .venv
uv pip install --python .venv/bin/python '.[platform,models]'
# wheel 安装则使用 machinepilot[platform,models]
.venv/bin/python -I mach.py serve --port 8787
```

打开 **http://127.0.0.1:8787/**。八个页面读取同一后端；新安装为空状态，指标取自真实主机，费用缺失显示未知。默认运行平台 Scheduler，但仅消费明确 `enabled=true, schedule.owner=daemon` 的新资源；现役 Clean/Git 保持 systemd owner。

已有服务占用端口时，先用临时端口与 `--home` 验证，不要同时启动两个相同 owner。需要持久运行时，明确执行：

```bash
mach console install          # 只切换/启用 Web unit，不改业务 timer
mach console status
mach console rollback         # 恢复切换前的 Web unit；在途平台任务会阻断回退
```

统一 Web 复用 `mach-clean-web.service`，通过唯一 unit 生产者保证之后 `mach clean install` 不会覆盖回旧网页。主进程保留 `ProtectSystem=strict`，只写平台配置/状态/扩展；资源 worker 由独立 transient user unit 启动 bwrap，使用资源授权的有限挂载。CLI Harness 由独立无资源挂载的沙箱执行，不要求 worker 内嵌套 user namespace，不放宽宿主限制。旧 Clean 页面在 `/legacy/clean`，原 `/api/state/preview/run/toggle/save/enroll` 保留，同源及 token 仍必需。

### 最短合法资源链

在“资源”页选择插件 → 填路径与 Schema 策略 → 按资源授权 → 登记禁用资源 → 探测 → 明确启用 → 预览 → 执行。Bootstrap/Reconcile 只提出策略，不自动保存、启用或更改权限。新目录结构批准只扩大已声明规则的适用目录，批准后仍须重新预览。

同一份 YAML 可由 CLI 消费：

```bash
mach plugin enable smart-health
mach resource create --file resource.yaml
mach resource discover RESOURCE_ID
mach resource enable RESOURCE_ID
mach plan RESOURCE_ID
mach run RESOURCE_ID --apply
mach history
mach task show RUN_ID
mach task cancel RUN_ID
mach task undo RUN_ID --resource RESOURCE_ID  # 仅支持具有可恢复记录的插件
```

资源保存带 revision 乐观并发校验。预览后的策略、插件或选用 Runtime/provider 变化会使旧计划失效；排队期间变化则阻断执行。目录祖先/后代写互斥，读可并行。取消会清理所属 worker/子进程，但不能撤销已提交给 systemd/远端发布方的动作；这类结果保持 unknown，以领域最终结果为准。

配置范例、各插件限制和扩展协议见 [平台使用与 SDK](docs/platform.md)。不要把示例的协议 fixture 当成真实模型、Docker daemon 或生产部署验收。

## 完整 Clean

```bash
mach clean --help
mach clean list
mach clean status
mach clean schema
mach clean preview POLICY_ID
mach plan clean:POLICY_ID

# 真实清理：仅对既有已启用策略执行；可能永久删除
mach clean run POLICY_ID --apply
# 等价统一路由
mach run clean:POLICY_ID --apply

# 探测只生成 disabled 提案；不隐式启用或调用模型
mach clean enroll /exact/cache/path
mach clean enroll /exact/cache/path --register
mach clean enable POLICY_ID
mach clean enable POLICY_ID --off
```

`mach clean --help` 列出所有公开命令，包括 install/restore、dispatch、activity、refresh、serve 及系统维护命令。Web 默认位于 **http://127.0.0.1:8787/**，保留同源/token 防护；网页操作通过受限服务消费请求，不直接获得受管目录的写权限。timer 每分钟分派，到期规则使用同一登记表；预览不推迟真正清理时间。

**完整 Clean 的会话、缓存及领域清理多数是永久删除。`mach clean restore` 恢复的是部署，不恢复已删文件。** 普通可恢复隔离请使用后面的普通资源接口。

系统维护只从 MachinePilot 包中获取安装脚本，仍管理既有 root-owned `/usr/local/libexec/t-c-system`、`/etc/t-c`、`/var/lib/t-c` 和 `t-c-system.*`。兼容路径不是对旧源码的依赖。不要为了改名重新安装或重复首次回收。

```bash
# 仅首次安装、且确实授权一次性回收时使用
mach clean system-install
# 首次回收已经发生后：仅修复读取权限/盘点，不重复回收
mach clean system-finish
```

安装标记存在不等于本次回收成功或 timer 正在运行；标记不可读时保持 unverified。管理员认证必须在真实终端完成，不能把密码交给模型。

## 完整 Git

```bash
mach git --help
mach git status
mach git service-status
mach git logs
mach git run --dry-run
mach plan git:owner/repo
mach git pause
mach git resume

# 会按逐仓策略调用真实模型，maintain 可能创建/合并 PR
mach git run --repo owner/repo
# 等价明确执行路由
mach run git:owner/repo --apply
```

`init`、`discover`、`doctor`、`verify` 等原公开功能也在 `mach git` 下。`config-refresh` 只从已有 policy 生成 TOML 和验证 hook，不做发现或重建授权。不要用 `init` 代替迁移。

策略真源是 `git/policy.json`；生成的 `baton.toml`、`publish-baton.toml` 和 `verify/*.sh` 不应手工维护。验证 hook 进入 `mach git verify`，受管 clone/worktree、默认分支、允许路径、publisher、CI 和部署 SHA 校验沿用成熟状态机。默认 native Bash sandbox 与显式逐仓 opt-out 保持不变。权限拒绝保持冻结，不自动重试或切换提供方。

`run --dry-run` 只证明配置能被真实引擎读取并列出计划，不证明修复、CI、合并或生产部署成功。真实服务调度也不等于业务接受。

## 配置与状态

| 内容 | 默认位置 |
| --- | --- |
| 新平台资源 / Runtime / provider | `~/.config/machinepilot/resources/*.yaml`、`runtimes.yaml` |
| 扩展安装 / 启用状态 | `~/.local/share/machinepilot/extensions/`、`~/.config/machinepilot/extensions.json` |
| 平台队列 / 历史 / 指标 | `~/.local/state/machinepilot/runs.sqlite3` |
| 每资源私有状态 / 撤销日志 | `~/.local/state/machinepilot/resources/RESOURCE_ID/` |
| v0.1 兼容隔离/简化审查资源 | `~/.config/machinepilot/registry.json` |
| 完整 Clean 唯一策略源 | `~/.config/machinepilot/clean/registry.json` |
| 完整 Git 唯一策略源 | `~/.config/machinepilot/git/policy.json` |
| Clean 状态 | `~/.local/state/machinepilot/clean/` |
| Git 状态、任务、预算和工作树 | `~/.local/state/machinepilot/git/` |
| Git 独立运行时 | `~/.local/share/machinepilot/runtimes/git/` |
| 迁移/回退记录 | `~/.local/state/machinepilot/migration.json` |

遵守 XDG_CONFIG_HOME / XDG_STATE_HOME / XDG_DATA_HOME。`--home DIR` 将配置、状态、运行时隔离到 `DIR/config`、`DIR/state`、`DIR/data`；供测试/演示使用。不要将私有配置、日志、凭据、clones 或模型认证提交到源码。

```bash
mach status
mach resource list
```

完整策略通过 `clean:ID`、`git:owner/repo` 派生资源视图，不再复制成另一份可编辑简化策略。已由完整插件管理的路径不能再次加入普通资源队列，也不能通过遗留资源启动第二条审查/清理调度。

## 从既有 T-C / T-G 完整迁移

已有本机完整部署可执行下列命令；源码入口用 `python3 -I mach.py` 替代 `mach`：

```bash
mach migrate preview --tc-root /path/to/T-C --tg-root /path/to/T-G
mach migrate apply --tc-root /path/to/T-C --tg-root /path/to/T-G
mach migrate status
mach migrate rollback
```

`preview` 不修改服务。`apply` 会真实切换：

1. 检查目标冲突、原入口/单元归属和平台 Git 运行时，保存原调度与恢复所需内容。
2. 停用旧 `t-c-cleanup.timer`、`git-steward.timer` 并停止旧 Web。活动业务/锁冲突则拒绝搬迁，不强杀可能正在发布的任务。
3. 同盘 rename 策略/状态；保留到期、预算、冻结、issue/PR/部署意图。用 `git worktree repair` 修复受管指针，定向重定位活动 draft 字段，不改历史日志或幂等标记。
4. 生成 Git 配置和新 `mach-clean-*` / `mach-git.*` 单元，校验语法；迁移原领域 GC helper 的精确命令和沙箱，保留 root 系统维护设施。
5. 安装统一入口、检查只读 Web 与 Git dry-run；复制原 Git persistent timer 时间戳，按原启用状态恢复等价新调度，避免双调度。迁移本身不手动触发清理、模型、Push 或部署。

自动迁移目前要求已有完整的 T-C timer/Web 和 T-G service/timer、默认用户 unit 目录、同盘状态。不同布局会明确阻断，不猜改。目标已存在时拒绝覆盖。隔离 `--home` 的 apply/rollback 必须另给 `--user-root`，避免误改真实用户服务。

失败会保留错误并尝试回退。`rollback` 不回滚业务提交、不重试部署、不抹掉任务；新业务仍在运行或入口/unit 归属改变时会拒绝破坏性回退，需等任务结束/核实后再执行。成功回退后允许重新 apply，旧失败记录另存。旧源码保留，但原配置/状态已搬走，日常只能使用 mach 或兼容转发命令。

### 首次接入尚未启用的领域策略

原 owner 完成在途任务并交付正式、inactive、受限的领域 unit 后，使用：

```bash
mach clean prepare DOMAIN_ID
mach clean enable DOMAIN_ID
mach clean install
```

`prepare` 只准备已登记且 disabled 的领域 apply/preview helper，不执行 helper、不启用策略、不停止旧 timer、不写接管记录。它拒绝活动服务、一次性名单、宽泛可写范围及额外执行 hook。随后 `enable` 仍须真实预览成功，`install` 才接管调度。不要在原 owner 的在途任务中执行这组命令。

统一控制台请求现役 Clean 执行时使用 `mach clean request ID [--apply]`，复用受限 systemd 执行器，不在 Web 进程运行删除。

## 普通临时目录：可恢复隔离

以下演示只处理新建临时目录：

```bash
DEMO=$(mktemp -d)
mkdir "$DEMO/tmp"
printf '可以恢复的演示文件\n' > "$DEMO/tmp/example.txt"
touch -d '20 days ago' "$DEMO/tmp/example.txt"
mach --home "$DEMO/control" init
mach --home "$DEMO/control" resource add clean demo "$DEMO/tmp"
mach --home "$DEMO/control" plan demo
mach --home "$DEMO/control" resource authorize demo --trash
mach --home "$DEMO/control" resource enable demo
mach --home "$DEMO/control" run demo --apply > "$DEMO/run.json"
mach --home "$DEMO/control" history
RUN_ID=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$DEMO/run.json")
mach --home "$DEMO/control" restore "$RUN_ID"
```

不带 `--apply` 仅预览。普通文件原子移动到根内私有 `.machinepilot-trash/<run_id>/`，不跨盘复制再删、不递归删目录、不覆盖恢复目标。跳过 symlink/hardlink、常见凭据、数据库及特殊文件；只登记业务上明确允许隔离的临时目录，不能登记项目根、整个 HOME 或生产数据。

**同盘隔离不释放空间，当前不自动永久清空回收区。** 中断后用原清理 run_id 恢复并核对对象身份；partial/incomplete 不冒充完成。SQLite 只保存历史、缓存和隔离事实，JSON 是策略真源。

`policy propose ID` 离线生成 disabled 草稿；`policy accept ID FILE` 校验后仍禁用，需重新启用。选择 Runtime 后，提案只传聚合元数据，不传路径/正文，只允许建议保留天数。

## v0.1 普通 JSON 资源兼容入口：Runtime 与简化只读审查

仅用于未被完整 Git 插件接管的临时/独立仓库，不是生产维护的第二入口。

```bash
# 外部协议演示，不调用真实模型
python3 -I -c 'import json,sys; from pathlib import Path; print(json.dumps({"kind":"external","argv":[sys.executable,"-I",str(Path("examples/fake_runtime.py").resolve())]}))' > "$DEMO/runtime.json"
mach --home "$DEMO/control" runtime add fixture --config "$DEMO/runtime.json"
mach --home "$DEMO/control" resource add git demo-repo /exact/test/repo --runtime fixture
mach --home "$DEMO/control" resource authorize demo-repo --ai
mach --home "$DEMO/control" resource enable demo-repo
mach --home "$DEMO/control" run demo-repo --apply
```

外部 Runtime stdin 为 `{task, context, output_schema}`；stdout 为单个 JSON 对象，必需 `output`，可选 `provider/model/usage/cost_usd`。日志写 stderr，缺用量保持 null。超时清理整个进程组，失败不自动换账号/模型重放。本节旧 JSON 兼容入口的 external 程序拥有当前用户权限，不是 OS 沙箱；新的 YAML 平台资源通过独立 bwrap Harness 沙箱执行，两者不可混淆。

Claude Code 配置可用 `{"kind":"claude","timeout_seconds":120}`，沿用已有 CLI 认证，不复制凭据；普通适配器关闭工具、额外 MCP 与自定义能力，检查真实成功、结构化输出和权限拒绝。`--ai` 明确授权输入外发，不代表免费；常见凭据过滤不是完备 DLP。

简化审查仅审最近提交和跟踪文件相对 HEAD 的差异，不做历史全审、测试或发布。超预算返回 incomplete，运行期间输入变化返回 stale，不变输入可缓存。fake Runtime 通过不等于真实 AI 审查通过。

首轮 `import tc/tg` 与 `policy propose --tc-tool` 仅保留离线兼容用途；**不用于此次完整迁移后的生产资源**。它们不会接管完整维护状态机或放大权限。

## 调度与失败处理

完整插件迁移后使用 `mach-clean-cleanup.timer`、`mach-clean-web.service`、`mach-git.timer` 等新服务。Git 保留原周期、随机延迟、资源限制和超时；领域原独立 timer 不重新启用。

普通资源可 `mach schedule render ID --output DIR`；只渲染，不自动安装/启用。不要给完整插件接管的路径再装普通 timer。新增真实调度、付费模型、远端发布或删除范围仍须明确授权。

- `partial`：已保留数据，检查冲突与 history。
- `incomplete`：预算不足，缩小范围或明确调整预算，不静默截断。
- 退出码 75：资源/锁阻断，保持现状。
- `unverified` / `blocked`：不是成功，也不是不存在；按实际错误处理，不靠重复执行或关闭沙箱消除状态。

## 针对性验证

每批最多 3 个测试文件，不运行上游并行全套：

```bash
python3 -m pytest tests/test_core_clean.py tests/test_runtime_git.py tests/test_migration.py --basetemp="$(mktemp -d /tmp/mach-test.XXXXXX)/cases"
python3 -m pytest tests/smart_clean/test_core.py tests/smart_clean/test_management.py tests/smart_clean/test_web.py --basetemp="$(mktemp -d /tmp/mach-clean.XXXXXX)/cases"
python3 -m pytest tests/test_legacy_schedule.py --basetemp="$(mktemp -d /tmp/mach-legacy.XXXXXX)/cases"
# Git 回归使用 Python3.15，单文件 unittest；显式加入本项目 src，而非旧 T-G 源码
python3.15 -I -c 'import sys,runpy;sys.path.insert(0,"src");sys.argv=["tests/smart_git/test_deploy.py","-v"];runpy.run_path(sys.argv[0],run_name="__main__")'
```

测试覆盖真实临时 tmpfiles、会话/活动保护、系统管理员三态、Web 同源、权限冻结、严格合并、SHA 部署、真实 linked worktree 搬迁/回退、配置冲突与失败恢复、普通隔离/恢复和 Runtime。测试不清理真实数据、不调用付费模型、不执行真实发布。宿主 `.claude` 临时路径受保护，测试使用新建 `/tmp` 目录，不放宽保护规则。

上游版本、许可证和补丁说明见 [THIRD_PARTY.md](THIRD_PARTY.md)。本仓库没有自动提交、推送、发布 GitHub 或启用市场。
