# 客户端接入

PraxisMesh 的客户端接入是一个**显式、可计划、可回退**的本地配置动作。它把内置 `praxismesh` skill 和一个受限的 Claude Code SessionStart hook 接到指定客户端；不会替换客户端的原生审批、权限、模型或环境，也不会上传项目内容。

项目内的使用说明与客户端配置是两件事：持久项目可以显式使用 `workspace attach ... --kind persistent --onboard` 写入说明及 `AGENTS.md` 引用，也可选择一次 Agent 项目说明任务；该操作不安装 skill／Hook。预览、文件保护、参数及验收边界见[持久项目接入](PROJECT_ONBOARDING.md)。

## 适用范围

只有明确选择客户端和实例才会触碰客户端文件。平台默认安装、普通 `praxismesh` 使用和未指定 `integration` 的命令都不安装客户端接入。客户端接入不要求普通任务启用组织治理。

接入可以提前部署配置，但不会安装或登录 Claude Code／Codex，不下载模型、不配置账号或授予工具权限。开始真实任务前，使用同一实例的 `praxismesh runtimes` 和客户端自己的安装／登录检查确认执行条件；配置已注册、CLI 存在或 Runtime 能力声明都不等于真实账号、配额和业务任务已经验收。

当前契约为：

```text
praxismesh --data-home /instance/data integration plan|install|status|uninstall \
  --client claude-code|codex --client-home /explicit/root \
  [--scope user|project] [--apply]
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
