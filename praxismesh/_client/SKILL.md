---
name: praxismesh
description: 当用户要持久组织任务、角色接管或共享知识时接入 PraxisMesh；普通任务无需治理。
---

# PraxisMesh 接入路由

仅在用户明确要**持久组织任务、角色接管或共享知识**时使用本技能。普通一次性任务不要求接入治理。

## 可靠起步

先查看实例状态；确认当前目录是用户选择的项目后，再登记工作区；需要组织语义时先看组织命令帮助：

```bash
{{command}} status
{{command}} runtimes --installed
{{command}} workspace list
{{command}} organization --help
```

复用已有 Workspace；仅在用户选择的新项目根执行 `{{command}} workspace attach . --kind persistent`。使用返回的 ID 查看 `map show WORKSPACE_ID` 和 `task list WORKSPACE_ID`，没有地图时可用 `map scan WORKSPACE_ID` 进行本地分析。以上子命令都使用同一实例前缀 `{{command}}`。需要项目说明时先预览 `workspace onboard WORKSPACE_ID`，获准后才加 `--apply`。需要只读 MCP 时使用 `mcp --workspace-id WORKSPACE_ID`；不要自行启用执行或写入客户端配置。

任务、任职、认领或记忆操作都必须先读取对应命令的 `--help`，只使用当前 CLI 实际列出的参数；不要猜参数或把一次执行当成持久任职。`Agent` 是执行实体，`Role` 是持续职责；身份本身不是权限。需要进一步操作时，保留原生审批，并把未知结果如实保留为未知。

## 会话接入边界

默认技能部署不注册 Hook。仅显式安装了 Claude Code SessionStart 接入时，客户端才会调用：

```bash
{{command}} hook --client claude-code
```

它读取客户端原生 stdin 中的 `cwd` 并登记 Workspace，不声称 Agent 已任职、任务已完成或事件已经触发。技能接入不会自动付费、重放、审批或设置 Stop 门禁，也不复制 transcript、凭据或项目设置；不需要时不要主动启用治理。

接入、升级和卸载先运行 `{{command}} integration --help`，再使用只读 `plan`／`status` 检查明确选择的客户端根目录；只有显式 `--apply` 才写配置。普通平台安装不等于安装客户端集成，不能静默覆盖已有接入。
