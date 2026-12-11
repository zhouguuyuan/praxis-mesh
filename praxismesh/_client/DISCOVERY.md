---
name: praxismesh-skills
description: 当用户想发现、安装或排查 agent skills 和 hooks 时，查看本机能力并按上游方式接入；无需组织治理。
---

# Skills 与 Hooks

先复用已经安装的能力，不要另建同功能脚本。只读查看用户及当前项目的技能、Hook 事件和推荐来源：

```bash
{{command}} skills --project .
```

结果只是磁盘配置发现，`client_loaded=unverified` 不代表当前会话加载或 Hook 已执行。不会运行 Hook，不读取 transcript、凭据或模型配置。

## 查找更多技能

优先查看 https://skills.sh/ 的官方来源，再按任务检索：

```bash
npx skills find "testing"
npx skills add vercel-labs/skills --skill find-skills -a claude-code
```

Skills CLI 是上游工具，不随本技能打包。首次 `npx` 可能下载并执行软件，联网前按当前客户端审批流程获取授权；不要使用 `--all`、`--bypass-audit` 或替用户自动授予工具权限。安装前阅读 skill 的 SKILL.md、脚本与许可，核对来源和具体 revision；热度不是安全保证。项目作用域优先；仅用户明确要求全局安装时添加 `-g`；Codex 改用 `-a codex`。不要覆盖同名已有技能。安装后重开客户端，并实际调用所选技能验证。

## Hook 排查

在 Claude Code 原生 `/hooks` 查看实际配置；设置级 Hook 与插件自带 Hook 分别由各自 producer 管理。OMC 等插件按其官方入口维护，不复制整个 cache 或其设置。不因看到声明就宣布 Hook 生效，不执行来自扫描结果的任意命令。

修改自动化行为前，先明确事件、matcher、作用域和实际命令；读取现有设置并合并，保留权限和无关 Hook，用临时目录/合成 stdin 验证真实行为。不要增加默认 Stop 门禁，也不要通过 Hook 扩大原生权限。
