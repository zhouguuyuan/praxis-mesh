# 客户端接入

PraxisMesh 的客户端接入是一个**显式、可计划、可回退**的本地配置动作。它把内置 `praxismesh` skill 和一个受限的 Claude Code SessionStart hook 接到指定客户端；不会替换客户端的原生审批、权限、模型或环境，也不会上传项目内容。

项目内的使用说明与客户端配置是两件事：持久项目可以显式使用 `workspace attach ... --kind persistent --onboard` 写入说明及 `AGENTS.md` 引用，也可选择一次 Agent 项目说明任务；该操作不安装 skill／Hook。预览、文件保护、参数及验收边界见[持久项目接入](PROJECT_ONBOARDING.md)。

## 工作台：选择本机 Agent

完整安装 `python3 scripts/bootstrap.py --open-browser` 后，选择一个已登记的工作空间，打开 **扩展 → 部署到本机 Agent**。检测针对服务所在电脑，不启动 CLI。点「选择部署」核对用户级文件和工作空间，再「确认部署」。没有账号或模型调用步骤。缺少客户端时，安装后点「重新检测」。

- Claude Code：合并两份内置技能、`~/.claude/settings.json` 的 SessionStart（只登记工作区），以及 `~/.claude.json` 的 `mcpServers.praxismesh`。自定义 `CLAUDE_CONFIG_DIR` 时不猜测路径。
- Codex：两份共享技能及 `${CODEX_HOME:-~/.codex}/config.toml` 的 `mcp_servers.praxismesh`。OpenCode 和 dsh 只接入两份共享技能，不写 Codex 配置。它们共享 `~/.agents`，选择 Codex 部署后无需再装一遍；切换管理入口前先从原入口撤销。
- MCP 固定到该实例和选定工作空间，**用户的其他项目会话也可读取此工作空间**，不开放任务执行。只需项目级技能时用下方单项预览，不选择整套部署。重开会话验证技能、`/hooks`（Claude Code）及 MCP 的 `workspace_get`，检查返回的工作空间 ID。

在同一入口「撤销部署 → 确认撤销」，然后重开会话。撤销保留原有 bootstrap 技能及其他无关配置；修改已有配置前在原目录生成私有 `.praxismesh-settings-backup-*`，不要上传。自有内容漂移、同名 MCP、跨实例绑定均停止写入。先核对备份，不要用整份旧文件覆盖后续修改。删除实例前先撤销，再按需卸载 bootstrap 的单项接入。

实现沿用 Runtime 发现和 `integration` 的计划、锁与补偿，参考 [Claude Code MCP 作用域](https://code.claude.com/docs/en/mcp) 和 [Codex 配置](https://developers.openai.com/codex/mcp/)。采用 MIT 的 [TOML Kit](https://github.com/python-poetry/tomlkit) 保留无关注释，不引入另一套 [Skills CLI](https://github.com/vercel-labs/skills) 安装器。验证：在已安装 `.[dev,api,mcp]` 的环境执行 `python -m pytest tests/test_agent_setup.py -q`。

## 适用范围

一键部署 `python3 scripts/bootstrap.py` 默认安装两个内置技能，不注册 Hook、不写 settings。加 `--no-client-skills` 跳过；加 `--with-client-hooks` 会为检测到的 Claude Code 合并 SessionStart，同时保留其他客户端的技能。指定 `--client` 与 `--client-home` 则替代自动部署，仅对该目标部署 platform 和 skills 两个 bundle，包括受支持的 Hook。普通 CLI 使用和工作台刷新不自动写入客户端。

Claude Code 使用 `~/.claude/skills`；Codex、[OpenCode](https://opencode.ai/docs/skills/) 和 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/subsystems/skills.md) 共用默认的 `~/.agents/skills`。不推测自定义目录。共享目录沿用 `--client codex` 的收据，即使只检测到 dsh 也一样。重开会话后检查 `praxismesh` 与 `praxismesh-skills`。若要移除自动安装的技能，先用下方 `status` 确认 `data_home` 和 `hook_registered`，再按实际目录分别执行 `uninstall --apply`，两次分别指定 `--bundle platform` 和 `--bundle skills`。显式安装过的 Claude Code 平台接入卸载时也会移除其自有 Hook。

**Pi 和其他客户端。** 平台 CLI、API、MCP 和 `hook --client generic` 不要求安装 Pi 或 Orchestra。技能接入、会话事件与实际任务执行是独立能力。Pi 可显式使用下列命令；它们只管理两个内置技能，不写 Pi 设置、不安装插件、不替其他客户端打开权限。默认布局参考 [Pi Skills](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/skills.md)。自定义 `PI_CODING_AGENT_DIR` 不自动猜测；项目级把 `user` 换为 `project`，`--client-home` 指向项目根。已有同名自定义文件时先保留原件，不会自动接管。

```bash
praxismesh integration plan --client pi --client-home "$HOME" --scope user --bundle platform
praxismesh integration install --client pi --client-home "$HOME" --scope user --bundle platform --apply
praxismesh integration status --client pi --client-home "$HOME" --scope user --bundle platform
```

第二份技能改用 `--bundle skills`。重开 Pi 验证 `/skill:praxismesh`；撤回用 `uninstall` 及相同参数和 `--apply`。需要 Pi 无头派工时另选 [Orchestra 扩展](../packages/orchestra/docs/pi.md)。本层不需要 ACP 桥接进程；[pi-acp](https://github.com/svkozak/pi-acp)（MIT）解决的是编辑器协议转换，而不是技能安装。

接入可以提前部署配置，但不会安装或登录 Claude Code／Codex，不下载模型、不配置账号或授予工具权限。开始真实任务前，使用同一实例的 `praxismesh runtimes` 和客户端自己的安装／登录检查确认执行条件；配置已注册、CLI 存在或 Runtime 能力声明都不等于真实账号、配额和业务任务已经验收。

当前契约为：

```text
praxismesh --data-home /instance/data integration plan|install|status|uninstall \
  --client claude-code|codex|pi --client-home /explicit/root \
  [--scope user|project] [--bundle platform|skills] [--apply]
```

`--scope` 默认是 `user`。`plan` 和 `status` 只读；`install`、`uninstall` 不带 `--apply` 也只生成计划，不落库、不写配置。只有显式 `--apply` 才能执行安装或卸载。

示例中的 `/instance/data` 和 `/explicit/root` 必须替换为调用方明确选定的绝对路径。`--data-home` 决定绑定的 PraxisMesh 实例，`--client-home` 是用户目录或项目根，**不是** `.claude`／`.agents` 目录：用户级接入可传 `--client-home "$HOME"`，安装器自行添加客户端子目录，避免出现 `.claude/.claude`。它不会自动寻找其他安装或接管正在使用的实例。

## 最短安装路径

先做只读计划，确认目标、scope、文件动作和冲突结果：

```bash
praxismesh --data-home /instance/data integration plan \
  --client claude-code --client-home /explicit/root --scope user
```

计划无冲突后再应用：

```bash
praxismesh --data-home /instance/data integration install \
  --client claude-code --client-home /explicit/root --scope user --apply
```

安装结果报告 `installed` 或 `unchanged`，并报告 `activation=next_session`。这只表示注册配置和自有资源已经写入或保持不变，不证明客户端已经加载 skill，也不证明 SessionStart 已经触发；应用后重新打开对应客户端会话。

## Skills 与 Hooks：先发现，再接入

工作台的“扩展”页默认展示用户目录与当前工作空间中的技能，可按名称、用途、客户端和作用域筛选；Hooks 页列出事件、matcher、类型与来源，包含已声明启用插件的标准安装记录。不会返回 Hook command／prompt／URL／headers，也不会运行它们。插件仍由原生客户端和上游 producer 管理，不复制缓存、不接管 OMC 配置。

相同的只读 CLI，无需创建数据库或开启组织治理：

```bash
praxismesh skills --project .
# 检查另一明确客户端根目录，而不是扫描整机。
praxismesh skills --user-home /explicit/home --project /explicit/project
```

范围仅限 `.claude/skills`、`.agents/skills`、Pi 用户级 `.pi/agent/skills` 和项目级 `.pi/skills`、明确 settings 和启用插件安装记录指向的 `skills/`、`hooks/hooks.json`。允许标准技能目录链接；不递归 vendor 树，不读取会话、凭据或 Provider 配置。每个文件最多读取 256KiB，每个目录／配置列表最多 256 条，格式错误、不可读或截断会保留 `warnings`。只投影技能前言中的名称与用途，不返回技能正文。`client_loaded=unverified` 始终保留：不覆盖 managed／CLI 临时层，也不把静态声明当成运行验证。请在原生客户端实际调用技能、查看 `/hooks` 并验证行为。

### 可单独安装的技能发现指南

`--bundle platform` 是原有默认接入；新增 `--bundle skills` **只部署 `/praxismesh-skills` 指南，不写 settings、不注册 Hook、不联网安装第三方包**。此指南教 Agent 先查本机已有能力，再按上游 Skills CLI 发现新技能，普通任务无需治理：

```bash
praxismesh --data-home /instance/data integration plan \
  --client claude-code --client-home /explicit/project --scope project --bundle skills
praxismesh --data-home /instance/data integration install \
  --client claude-code --client-home /explicit/project --scope project --bundle skills --apply
# 回退只移除这份自有指南，不影响平台 Hook 或上游技能。
praxismesh --data-home /instance/data integration uninstall \
  --client claude-code --client-home /explicit/project --scope project --bundle skills --apply
```

路径为客户端标准技能目录的 `praxismesh-skills/SKILL.md`，所有权记录为 `.praxismesh-skills.json`。两种 bundle 可共存、分别预览、升级和卸载，沿用已有内容漂移保护与本地 Git 忽略机制。`status`／`uninstall` 必须选择同一 `--bundle`。工作台同样提供预览→确认流程，项目级目标只能是已登记的所选工作空间，用户级目标固定为当前 HOME，不接受任意写入路径。未点击确认不写入；写入成功仍须重开客户端验证。

### find-skills 和本机实用能力的上游入口

“发现更多”提供 `find-skills`、`frontend-design`、OMC 的官方源码、说明与可复制命令；已发现同名声明时提示优先复用，不重复部署。推荐不是许可或安全背书，不编造安装热度。上游 `/find-skills` 与平台指南 `/praxismesh-skills` 是两个独立技能。

在所选项目根手动安装上游 `find-skills` 的示例：

```bash
npx skills add vercel-labs/skills --skill find-skills -a claude-code
# Codex 使用 -a codex；只有明确要用户级安装时才加 -g。
npx skills find testing
```

首次 `npx` 会下载并执行软件，应先审阅上游代码、SKILL.md、脚本、许可和具体 revision，按客户端原生权限批准联网／执行。不自动安装整个技能包，不使用 `--all` 或 `--bypass-audit`。Hook 修改应先明确事件／matcher／命令／作用域、保留已有配置，在临时输入上验证，不新增默认 Stop 门禁。

取舍：复用 [Vercel Skills CLI](https://github.com/vercel-labs/skills) 与 [skills.sh](https://skills.sh/) 作为发现生态，避免再造远程市场／下载执行器；[frontend-design 官方插件](https://github.com/anthropics/claude-plugins-official/tree/main/plugins/frontend-design) 保持其原生分发和许可；[OMC 官方参考](https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/REFERENCE.md) 继续拥有自己的 skills 与 hooks。只提供入口和只读 metadata，不把本机安装当作源码或许可证来源。

## 写入边界

### Claude Code

- `user` scope 使用 `<client-home>/.claude/settings.json`，并安装 `<client-home>/.claude/skills/praxismesh/SKILL.md`。
- `project` scope 的设置文件仅为目标项目的 `.claude/settings.local.json`，不写项目 `settings.json`；skill 放在该项目标准的 `.claude/skills/praxismesh/SKILL.md`。
- 只合并一条既有能力的 `SessionStart` hook：调用已存在的 `praxismesh hook --client claude-code`，由原生 stdin 提供 `cwd` 并注册 Workspace。
- 不添加 `PreToolUse`、`Stop`、自动审批、自动付费或回放逻辑，也不伪造 Claude hooks。

项目级接入还保护本机生成文件不被普通 Git 暂存误收集：Git 项目向本地 `info/exclude` 追加精确规则；非 Git 项目只向客户端目录的 `.gitignore` 追加同样窄的规则，之后 `git init` 仍有效。不忽略其他技能或共享 `settings.json`，不覆盖已有忽略规则。若目标机器文件已被 Git 跟踪，安装会拒绝，因为忽略规则不能保护索引中的文件；调用方须先保留内容并明确处理索引。敏感设置备份、锁和机器绑定规则在卸载后仍受这些规则保护，避免卸载反而暴露备份；这不代表仍有客户端 Hook 在运行。

### Codex

- 标准 skill 路径为 `<client-home>/.agents/skills/praxismesh/SKILL.md`。
- 本轮不为 Codex 伪造 Claude Code hooks；Codex 接入只安装标准 skill。

写入时保留其他 settings、权限、model、env 和 hooks。只读计划不创建数据库；实际修改前检查所有权与内容漂移，并用客户端目录中的专用锁协调本安装器。替换设置前保留权限为 `0600` 的原字节备份，路径出现在 `settings_backups`；中途失败只对仍等于本次写入的文件作条件补偿，外部新增修改不会被旧备份覆盖。该补偿不是跨文件事务，也不声称能隔离任意同 UID 外部写者。JSON 重复键、格式错误和符号链接不会被静默规范化或覆盖。

SessionStart 注册 Workspace 不代表 Agent 已任职、任务已完成、真实客户端已加载或某个事件已发生。Hook 不读取 transcript，不复制凭据。在 HOME、文件系统根或与平台数据目录重叠的位置启动会话时，自动 Hook 正常跳过登记，不阻断普通会话；进入项目后照常登记。显式 `workspace attach` 仍拒绝这些目录，其他真实输入或登记错误不会被跳过处理掩盖。

## 验证、升级与卸载

应用后先查看只读状态：

```bash
praxismesh --data-home /instance/data integration status \
  --client claude-code --client-home /explicit/root --scope user
```

再在客户端原生界面检查已发现的 skill 和 hooks，并重开会话；注册状态不能替代客户端自己的加载或事件证据。无法承诺跨所有 managed、global 或 plugin 层发现冲突，必要时以客户端原生 `/hooks`、插件查看和新会话结果为准。

使用同一个 `--data-home` 再次安装是幂等升级：已有且未漂移的自有资源返回 `unchanged`，内容更新只在资源仍由本接入拥有时进行。若要改变绑定实例，先对旧接入显式卸载，再对新实例执行计划和安装；不要直接覆盖旧绑定。

卸载先计划，再应用：

```bash
praxismesh --data-home /instance/data integration uninstall \
  --client claude-code --client-home /explicit/root --scope user

praxismesh --data-home /instance/data integration uninstall \
  --client claude-code --client-home /explicit/root --scope user --apply
```

卸载只删除本接入创建且仍未漂移的 skill、hook 和所有权记录；不按旧备份整份恢复 settings。用户修改过的自有文件会导致冲突并保留现场，用户新增内容、同一分组的其他 Hook、其他 settings/权限以及平台业务数据均不删除。为便于排错，原设置备份、空配置文件和安装器锁文件可保留，它们不是另一套运行框架。停止对应客户端接入**不等于删除 Workspace、Task、Run、Role、记忆或其他平台业务数据**。

## 冲突处理

遇到以下任一情况，计划或应用必须拒绝而不是覆盖：

- 目标配置绑定了不同的 PraxisMesh 实例；
- 存在未知来源的同名 `praxismesh` skill；
- 本接入拥有的 skill、配置片段或 hook 已被修改；
- 已启用同名插件、已知重复平台 Hook，或尚未退役的旧 `agentos ... hook`；
- 配置显式禁用 Hook 或只允许管理端／插件定制，不自动改变这些策略。

旧 Hook 与旧环境路径的退役属于已有安装的迁移操作，必须由其拥有者显式处理和验证；普通新接入不通过字符串全局替换或删除未知命令来“解决”冲突。

先保留原文件和其他设置，使用只读状态与客户端原生检查确定归属；不要用覆盖、删除用户内容或改全局设置来绕过冲突。冲突修复后重新运行 `plan`，确认结果后再加 `--apply`。

## 研究取舍

本实现采用 Agent Skills 开放格式的标准 `SKILL.md`，并保守复用一条已有的 Claude Code `SessionStart` hook。这样轻量 CLI 不必强制引入 marketplace 或插件生命周期：skill 负责按需路由，hook 只做确定性的 Workspace 注册，原生审批和权限仍由客户端负责。Codex 同样使用标准 skills 目录，不伪造另一客户端的 hook 机制。

参考的官方资料：

- [Claude Code skills](https://code.claude.com/docs/en/skills)：skill 是带 YAML 前言的 `SKILL.md`，按需发现和加载。
- [Claude Code hooks](https://code.claude.com/docs/en/hooks)：hooks 绑定客户端生命周期；本接入只使用 SessionStart，不把提示文本当作强制权限边界。
- [Claude Code plugin components](https://code.claude.com/docs/en/plugins/components)：插件可以承载 skills 和 hooks，但本轮不把轻量客户端接入升级为插件安装与 marketplace 生命周期。
- [OpenAI CLI reference](https://developers.openai.com/api/reference/cli/index.md)：作为 Codex 官方 CLI 入口参考；本轮沿用其标准 skills 目录约定，而不是复制 Claude 专属 hooks。

这些资料不足以证明所有 managed、global、plugin 层都已被扫描，也不足以证明真实客户端加载或事件触发；因此安装输出只承诺写入结果和 `activation=next_session`，验证仍需客户端原生查看并重开会话。
