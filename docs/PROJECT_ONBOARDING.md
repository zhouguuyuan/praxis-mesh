# 持久项目接入说明

目标不只是登记目录，而是让后续人和 Agent 在项目内找到“如何使用 PraxisMesh”的入口。此能力与安装客户端 skill、Hook、Provider 和上线授权分开；普通登记仍不写项目文件，也不调用模型。

## 一条命令接入并写入说明

使用包含此功能的 PraxisMesh 版本，在明确选择的项目目录运行：

```bash
praxismesh workspace attach . --kind persistent --onboard
```

这会登记或复用持久工作空间，并在该项目内：

- 创建缺失的 `docs/PRAXISMESH.md`，说明状态位置、常用入口、任务与 Run 的区别、验收边界和不手抄 ID 的 SDK 用法。
- 向 `AGENTS.md` 追加简短链接，让后续 Agent 能发现这份说明；保留原有内容，不改 `CLAUDE.md`、客户端 settings、Hook 或业务代码。
- 保留已有的不同内容，不将自定义说明覆盖为模板；重复运行不会重复追加相同入口。

默认不创建 Agent 任务，也不执行模型。新文档不包含本机凭据、绝对状态路径或机器绑定的 Workspace ID，是否纳入项目版本控制由项目拥有者决定。

自选实例使用全局参数 `praxismesh --data-home /explicit/data ...`，所有后续操作选同一个实例；不会寻找或迁移旧安装。

## 已登记项目：先看写入计划

```bash
praxismesh workspace list
praxismesh workspace onboard wsp_ID
# 明确应用同一项目的说明
praxismesh workspace onboard wsp_ID --apply
```

预览只读取项目文件和既有工作空间，不写项目说明、不创建任务、不调用 Runtime。JSON 中的 `files` 列出实际目标和动作；项目接入仅接受持久工作空间。临时项目须先明确 `workspace promote wsp_ID`，而不是由接入说明暗中升级策略。

目标经过符号链接、不是普通文件、文件不可读或存在无效内容时明确失败，不以覆盖来修复。多文件操作不是跨文件事务；发生中途失败时保留实际成果，修复报错后再次执行，不能把错误退出当成全部回滚。

## 可选：一次 Agent 项目说明任务

先创建待执行任务，不消费模型额度：

```bash
praxismesh workspace onboard wsp_ID --apply --agent-task
```

若已经获得项目检查、文档写入和 Runtime 资源授权，可以显式执行一次：

```bash
praxismesh workspace onboard wsp_ID --apply --runtime codex
# 或在首次持久接入时同时执行
praxismesh workspace attach . --kind persistent --onboard --runtime claude-code
# 可选参数：--model CONFIRMED_MODEL --timeout 300
```

只有 `--runtime` 才调用 Agent；`--agent-task` 单独使用只准备持久任务。Runtime 必须已安装并完成原生认证，仍保留其审批和费用规则。接入功能不安装客户端、配置 Provider、切换账号或自动付费回退；外部执行器需要额外参数时，使用已有 `praxismesh run --help` 或 SDK 明确提供，不能猜生产配置。

Agent 任务的目标是只新增 `docs/PRAXISMESH_PROJECT.md`，根据项目已有说明记录：

- 真实入口、开发与测试命令，未发现或未验证的内容保持未知。
- 该项目适合如何使用持久任务、角色接管和有来源的记忆。
- 原生权限、资源使用、验收和上线边界，不把接入当作业务授权。

任务要求尊重原有 `AGENTS.md`／`CLAUDE.md`，不读取凭据、`.env` 或生产状态，不改业务代码和原有文档。这些约束是任务契约，不是操作系统沙箱。

同一工作空间的接入任务会复用。已有任何 Run 时，重复执行接入命令不自动重放；已有项目专属说明也不会被接入器覆盖。需要修订、恢复或重新执行时，先检查返回的 Task／Run，再通过现有任务入口明确处理。

## 结果与验收

JSON 中的 `status=ready` 只表示基础说明接入完成，不证明 Agent 任务成功。`task`、`run` 和 `agent_document_present` 分别报告任务、实际运行与文档状态。

- Runtime 失败、未知，或返回成功但没有目标文档时，不应当作项目说明任务完成；显式 Runtime 命令以非零退出码报告这些情况。
- 任务失败保留现有 Task／Run 证据，不自动换模型或重新执行。
- 文件存在不等于内容正确，原生成功收据也不等于用户目标完成。接入器不自动调用 `task complete`，不制造验收证据。

先阅读目标文档并核对命令和边界，再按原任务验收条件提供实际证据。回退时也只处理确认由本次操作新增的文件和入口链接；人工修改和其他项目说明必须保留。

## SDK

```python
from pathlib import Path
from praxismesh.sdk import Platform

with Platform() as platform:
    workspace = platform.workspaces.attach(Path.cwd(), kind='persistent')
    plan = platform.onboard_workspace(workspace.id)
    result = platform.onboard_workspace(workspace.id, apply=True, agent_task=True)
    # 仅在已获得 Runtime 与文档任务授权时：
    # result = platform.onboard_workspace(workspace.id, apply=True, runtime='codex')
```

## 参考与取舍

采用显式接入、链接发现和既有 Task／Run 流程，不复制客户端配置系统，也不另建接入任务状态库：

- [Codex init 的上游提示](https://github.com/openai/codex/blob/main/codex-rs/tui/assets/prompt_for_init_command.md)：已有项目说明不应被静默覆盖。
- [VS Code 项目初始化流程](https://github.com/microsoft/vscode/blob/main/extensions/copilot/assets/prompts/skills/init/SKILL.md)：先发现项目约定，链接既有文档，新增说明保持可操作。

本功能的确定性接入说明不需要模型；只有项目专属内容才允许调用方显式选择一次 Agent。客户端 skill／Hook 的安装、冲突与卸载仍以[客户端接入](CLIENT_INTEGRATION.md)为准。
