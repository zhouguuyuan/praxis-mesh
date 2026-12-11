# 持久项目接入说明

目标不只是登记目录，而是让后续人和 Agent 在项目内找到“如何使用 PraxisMesh”的入口。此能力与安装客户端 skill、Hook、Provider 和上线授权分开；普通登记仍不写项目文件，也不调用模型。

## 工作台：接入后自动认识项目

通过 `praxismesh open` 打开认证工作台，在“工作空间 → 接入目录”填写本机绝对路径。登记成功后自动进入“项目认知”并做一次只读本地识别，不再需要另找扫描按钮；不写项目说明、不执行项目命令、不创建模型任务。之后“一键识别项目”可更新结果。

默认先看模块列表：语言、真实文件数量、模块路径、配置中声明的入口和测试方式。点击模块查看文件，输入关键词筛选；关系图、表格、扫描限制及分析依据按需打开。手机和桌面使用同一数据，活动栏默认折叠，事件仅显示摘要，原始数据可展开。

扫描遵循 Git 忽略规则并保留已追踪文件；不跟随符号链接。依赖、构建产物、虚拟环境、独立子仓库、由组合标记确认的旧部署、运行记录和文档中的审计源码快照不混入当前源码图。不会仅因目录名叫 `AgentOS` 就排除合法源码，也不会删除或移动这些目录。排除列表说明原因；独立子仓库可点击“接入”另建范围并自动识别。

目录清单与代码解析分别报告：单个文件过大、语法错误或读取预算不足时，保留已发现路径，不将整个增量缓存作废；目录未完整发现时，不把未观测路径宣称为删除。新忽略规则排除的仍存在文件也不算物理删除。默认上限是有界安全策略，不代表项目最多只能有这些文件；达到上限会保留具体诊断而非伪造完整结果。

本地结构摘要不冒充职责、风险或运行证明。需要进一步解释时才选择“AI 深入理解”：默认使用已安装且支持原生只读的 Runtime，保留原生模型配置，必须确认外部发送/额度后才执行。高级参数折叠但仍可调整，不静默换账号、模型、权限或付费兜底。此入口不是“通过网关运行池自动派工”的承诺。

首次接入不生成项目文档。需要让后续 Agent 发现使用说明时，再使用下面的显式 `--onboard` 流程；客户端 Skills/Hooks 的发现和安装是另一项显式操作。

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

源码识别参考了 [CodeIndex](https://github.com/maxgfr/codeindex/blob/main/README.md)、[CodeGraph 的范围定义](https://github.com/lzehrung/codegraph/blob/main/docs/cli.md) 和 [Codegrapher 的忽略规则](https://github.com/specscore/codegrapher/blob/v0.17.1/indexer/scan.go)：采用忽略规则、仓库边界和模块阅读优先的原则；未复制第三方实现，确定性发现仍以标准库、Git 和既有可选解析器完成，不引入另一个索引服务。

本功能的确定性接入说明不需要模型；只有项目专属内容才允许调用方显式选择一次 Agent。客户端 skill／Hook 的安装、冲突与卸载仍以[客户端接入](CLIENT_INTEGRATION.md)为准。
