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
{{command}} workspace attach . --kind persistent
{{command}} organization --help
```

任务、任职、认领或记忆操作都必须先读取对应命令的 `--help`，只使用当前 CLI 实际列出的参数；不要猜参数或把一次执行当成持久任职。`Agent` 是执行实体，`Role` 是持续职责；身份本身不是权限。需要进一步操作时，保留原生审批，并把未知结果如实保留为未知。

## 会话接入边界

默认技能部署不注册 Hook。仅显式安装了 Claude Code SessionStart 接入时，客户端才会调用：

```bash
{{command}} hook --client claude-code
```

它读取客户端原生 stdin 中的 `cwd` 并登记 Workspace，不声称 Agent 已任职、任务已完成或事件已经触发。技能接入不会自动付费、重放、审批或设置 Stop 门禁，也不复制 transcript、凭据或项目设置；不需要时不要主动启用治理。

接入、升级和卸载先运行 `{{command}} integration --help`，再使用只读 `plan`／`status` 检查明确选择的客户端根目录；只有显式 `--apply` 才写配置。普通平台安装不等于安装客户端集成，不能静默覆盖已有接入。
