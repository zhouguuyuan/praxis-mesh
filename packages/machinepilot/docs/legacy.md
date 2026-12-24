# 成熟引擎、迁移与兼容入口

[返回 README](../README.md) · [平台与 SDK](platform.md)

这里面向已有 Clean/Git 部署或需要兼容接口的用户。新安装请先走 README 的只读健康示例，不需要先安装 T-C/T-G 或执行迁移。涉及删除、发布与部署的命令必须由相应资源授权。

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

`mach history` 同时返回新字段 `activity` 与兼容字段 `runs`，二者来自同一历史视图，不复制运行事实。CLI 的 `--limit` 保留 `1–1000`，越界明确拒绝；Web API 仍限制为最多 500 条。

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

上游版本、许可证和补丁说明见 [THIRD_PARTY.md](../THIRD_PARTY.md)。本仓库没有自动提交、推送、发布 GitHub 或启用市场。
