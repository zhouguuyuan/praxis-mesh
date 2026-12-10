# 源码仓与部署实例迁移

## 主次关系

- 本仓是 AgentOS 的唯一开发源；GitHub 是正式上游。
- `~/.claude/AgentOS` 是用户级部署实例；不能在安装副本中修复后忘记回写源码。
- `src/agentos/` 是 2.0 平台，`AgentOS/` 是保留的可选兼容框架，`llm_gateway/` 是独立网关源码。
- SeatMux 是外部依赖，通过其已有官方 CLI／ACP 契约适配；账号、状态与源码不被吞并。

新平台状态使用 `AGENTOS_DATA_HOME`，默认 `$XDG_DATA_HOME/agentos` 或 `~/.local/share/agentos`，不复用旧 `AGENTOS_HOME`。旧项目不必迁数据才能继续工作。

## 本次源提取边界

从已安装实例提取通用 Python 源码、JSON Schema、兼容操作文档、网关代码与测试、发布脚本和技能源。旧 `coop/` 仅提取根 Python 文件与 `tools/`、`agentos/` 下源码。

没有提取：

- 业务项目配置、源码数据、运行成果、会话和任务记录；
- live／candidate provider 配置、账号池、token、vault、账本与缓存；
- 旧 `.git` 历史、venv、下载的第三方仓库、构建面板和历史验收结果；
- 用户全局 settings、个人 CLAUDE.md 和其他项目的规则。

旧宿主中的业务包位置只用于向后兼容。安装器现在优先 `shared/AgentOS`，然后才考虑旧布局。默认账号材料位置也改为 XDG 配置目录，可通过实例环境变量指定，源码不携带开发者机器路径。

## 安装与更新

新平台按根 README 安装。需要旧宿主兼容能力时，在源码仓运行：

```bash
python3 scripts/deploy_host.py --home ~/.claude/AgentOS
python3 scripts/deploy_host.py --home ~/.claude/AgentOS --apply
```

第一条计划不写目标；第二条只部署共享兼容包。不修改旧入口、settings、项目注册、网关服务、生产配置或业务状态。

入口／Skill／Hook 切换属于独立安装步骤，见 `AgentOS/docs/USER-HOST-DEPLOYMENT.md`。它会生成带备份和漂移保护的宿主安装记录。不要以“源码已部署”推断“正在运行的实例已加载”。

网关仍从其实际部署实例运行，不从开发工作树启动生产进程。变更源码后先测试，再通过既有发布流程更新实例。不要把本仓示例配置覆盖到 live 配置，也不要重新导入旧实例的 Git 历史。

## 回滚与数据保护

共享包使用现有部署生产者的冲突拒绝、覆盖备份与当前版本回滚。没有为迁移添加另一个复制器或验收账本。安装器的入口／settings 回退与包回退分属各自现有记录。

旧项目登记、协作产物及 `.deployment` 保持原位。本轮没有安排自动删除旧业务目录。即使工作空间归档，也不能自动删除用户源文件、未提交修改或未交付成果。

## 已验证与未验证

`tests/test_source_deployment.py` 和 `AgentOS/tests/test_user_host_install.py` 已在临时宿主通过，验证共享布局优先、旧布局兼容、计划零写、幂等、资源导入、原实例哨兵保留及包回滚。

网关的账号导入、CPA runtime 和 WorkBuddy 移除测试已在本地隔离夹具通过；需要本地私有账号材料的测试明确跳过，不作为生产验收。

这些结果不证明 P0–P7 全部完成，不证明真实 Agent 调用成功，也不证明生产宿主或网关已经切换。平台功能和真实运行结果以根 README、平台文档及实际执行证据为准。
