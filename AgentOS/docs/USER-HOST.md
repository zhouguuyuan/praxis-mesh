# 用户级 AgentOS 使用说明

## 解决什么问题

共享基础设施安装到 `~/.claude/AgentOS`，业务仓库留在原位。一级目录只放**注册表与入口**：`<项目名>/project.json` 登记业务根、状态根与配置根，`agentos` 是唯一入口；**框架包归属使用它的项目目录**，默认 `~/.claude/AgentOS/crypto-quant/AgentOS`（包根可按下方规则推导或显式指定）。`llm_gateway` 可作为独立项目接入，也可以完全不使用 AgentOS。

**默认不启用。** 用户级安装、模型别名或网关存在，都不意味着当前项目需要治理。普通任务直接工作；确需持久任务、依赖或跨会话协作时才显式接入，启用本身不要求额外审验。未启用项目的状态查询与发现钩子不得创建任何治理状态。

对象职责、框架/项目运行态与客户端五层证据的边界见 [对象与运行态说明](OBJECT-AND-RUNTIME-BOUNDARIES.md)；该说明只作职责路由，不新增状态、登记或准入门。

## 日常入口

```bash
# 当前目录及其子目录均可查询；未启用返回 enabled=false
python3 ~/.claude/AgentOS/agentos --project "$PWD" status

# 一条命令接入，不手写登记、不抄哈希、不签名
python3 ~/.claude/AgentOS/agentos --project /path/to/project enable --name project-name

# 复用原有 CLI，所选项目与状态由登记派生
python3 ~/.claude/AgentOS/agentos --project /path/to/project exec -- sessions --json
python3 ~/.claude/AgentOS/agentos --project /path/to/project exec -- new --help

# 退出治理但保留登记、状态和证据
python3 ~/.claude/AgentOS/agentos --project /path/to/project disable
```

默认复用业务根下**已有** `.agentos`；新项目的状态默认放 `~/.claude/AgentOS/<项目名>/.agentos`，只在显式执行时创建。已有 `AgentOS/configs` 则引用；否则工具生产最小项目配置，不继承其他项目的能力清单。需要自定义时 `enable` 可显式传 `--state-root`、`--config-dir`；同名不同根、重复身份和多个项目共享状态均拒绝。

嵌套独立 Git 仓库不会误认成父项目；最近的停用登记也不会落回父项目。不要通过复制状态、换名字或手改 JSON 绕过冲突。

## Super / Sub 协作偏好

2026-11-11，用户明确纠正：「角色是行为偏好，不是权限边界。」2026-11-10 的禁止主 Agent 编码、强制逐项派发与全工具角色分类退出运行路径；原文保存在本次清理的 `instruction-backup/USER-HOST.md`，不再作为操作要求。原因是工具升级会使自研分类误拒本可完成的工作；可证伪条件是正常加载 Hook 的新会话仍出现角色拒绝，或主 Agent 无法按原生权限修改代码。

普通任务默认单 Agent 端到端完成，相关测试和必要运行检查通过即交付。需要两个普通宿主会话协作时，直接按以下三步执行：

1. 用原生 `ListAgents` 找到目标会话的精确名称或 ref；完成条件是目标唯一可解析。
2. 用原生 `SendMessage` 定向发送目标、写域和所需结论；完成条件是工具调用接受该精确接收方。
3. 以接收方实际收到并回复为交付证据；`sent`、`queued` 或工具成功本身不算收到。配置或 Hook 变更后，按需运行 `/hooks` 并重新打开会话，不能把旧会话热切换当成生效。

任意普通会话都可负责分工、汇总和交接，无需特殊模型、额外会话或全局 coordinator 授权。`task_slice_id` 只追踪归属并保护显式 slice sandbox 的私有 transcript、邮箱和注册表，不改变普通原生消息权限；可通信也不等于共享这些私有状态。原生审批与接收方策略继续有效，业务发布、下单和调度仍只能由既有授权执行者完成，消息不代表真钱授权。显式 slice sandbox 的固定片隔离和公共依赖适配见 `USER-HOST-TASK-SLICES.md` 与 `TASK-SLICE-BOUNDARY.md`，不作为普通协作前置。

分派尽量短小：明确目标、独占写域、必要结论、聚焦测试和预算。有依赖先完成前置，独立工作按资源预算并行。Worker 不可用或失败时，可由主 Agent 或其他既有授权模型接手；保留原错误和验证结果，不启用未经授权的付费供应商、不改模型池，不把技术失败伪装成权限失败。

宿主 `CLAUDE_CODE_SUBAGENT_MODEL=agentos-subordinate` 与 OMC 角色配置只是默认资源选择；实际 provider/model/usage 继续核实。用户级 `dispatch` 已退休，历史收据和独立 API 保留供溯源，不接管 OMC。

宿主 Hook 承担可选项目发现、原生子 Agent 身份继承、显式 slice sandbox 所需的通信隔离，以及已启用项目的后台交接；不按角色限制编码，不拦截任务完成或会话结束。通用 Stop/TaskCompleted 审验桥与旧 dispatch 包装已删除；真正独立的业务安全保护、Claude Code 原生权限和正常插件不变，不设置 `disableAllHooks`。

声明、安装、客户端加载和行为效果分别取证；配置/Skill 的新会话实测不能冒充旧会话热切换。领域 `exec` 仍按需使用，身份与状态不跨项目冒用。

## 网关关联

AgentOS 生产项目、Mission、Task、run 和执行规格身份；网关生产 request ID，保存实际渠道、模型和 usage。关联字段仅追踪、不授权、不改变路由。没有这些字段的普通请求照常运行，网关不 import AgentOS。

协议与查询见网关的 `scripts/agentos-integration.md`。CLI 自报费用只是估计；缺 usage、缺终态或无账单依据时保持未知，不能填零或冒称真实账单。

## 安装与回退

共享代码通过现有部署入口同步，再按需更新用户级入口、手写 Skill 和必要的发现/隔离 Hook；不会迁移业务源码、复制状态、覆盖网关脏副本或重启网关。命令与源码备份见 [USER-HOST-DEPLOYMENT.md](USER-HOST-DEPLOYMENT.md)。

用户级入口与发现配置安装（首次提供源仓以定位唯一 Skill 正文）：

```bash
python3 -m AgentOS.integrations.claude_code.user_host \
  --home ~/.claude/AgentOS install --source-root /path/to/source-repo --dry-run
# 审查后去掉 --dry-run 执行；AI 完成这些操作，不要求人维护配置文件。
```

**包根推导**（安装器与 `install` 转调共用同一处，无需人手填参数）：`AGENTOS_PACKAGE` > `<HOME>/crypto-quant/AgentOS` > `<HOME>`（旧布局，包就在一级目录）。候选目录必须是 `<HOME>` 内的普通目录且含普通文件 `__init__.py`，否则具名拒绝；其他位置用 `--package-root` 显式指定。入口里写的是相对 `<HOME>` 的 `PACKAGE_REL`（如 `crypto-quant/AgentOS`），⛔ 不写安装时的绝对路径，整个宿主目录可整体搬移。

安装器保留既有 settings 的 env/model/permissions 和其他 hooks；冲突默认拒绝，改动前备份，重复安装不重复注册。既有 `agentos` 入口内容不同时默认拒绝；仅当它确属早期手写 AgentOS 入口（文本含 `AgentOS 用户级入口`）时，才用一次性的 `--adopt-launcher` 收敛到生成器版本，替换记录写入 manifest。回退使用安装结果中的 `INSTALL_ID`，由 AI 读取并调用安装器 `--rollback`；目标发生后改时拒绝覆盖，不能用回退吃掉其他会话工作。

## 显式 Task 的启动与恢复上下文

普通会话仍只执行可选项目发现，不默认扫描 Mission、来源或记忆。需要任务上下文时，原执行者/客户端启动器可在已有 Hook 命令上显式附加 `--mission MID --task TID`：

```text
python3 <已登记宿主>/agentos --home <已登记宿主> --project <原项目> \
  hook --event SessionStart --mission MID --task TID
```

合法输入由原 Task、项目登记及实际原生 `session_id` 产生：原 `task acquire --agent` 使用当前 session 或已登记同片父会话身份作为 owner，并持有有效租约/fencing。环境变量或 Hook payload 自报的 Task 不构成授权；不新增任务绑定表。

验证同片、owner、lease_id、代际及明确 targets/scope 后，复用 `build_task_context` 现读正式权威、必要契约和已发布知识引用。startup/resume/compact 均走现有 `SessionStart`，每次重读正式维护处，不缓存成另一套任务或知识状态；按需重建命令随上下文给出。

Hook 与 `exec -- context build MID --task TID` 均可显式附加 `--budget-bytes 8192 --max-hits 5`；预算范围为4096–32768字节，max_hits为1–25。小预算将可选正文退回引用；需要时用正常重装配命令增至32 KiB上限，不截断必要约束/合同。`--knowledge-socket <路径>` 仅复用已显式启动的固定域共享服务，核对 repo/state/scope/partitions 及实例 ID；异常具名降级，仅退回同 scope lexical，不自动加载模型。项目默认 exact authority + lexical，无 targets 的 legacy 入口兼容原 hybrid。

仅 Hook 支持 `--resume-session <原生session_id>`：先验证来源与当前会话同片，再通过原 coop API 读取具名 checkpoint；不枚举其他会话、不读取 transcript、不执行 next_prompt。checkpoint 标为 `RECOVERY_HINT`、`content_verified=false`、`RECHECK_REQUIRED`，当前 Task、租约及现役文档优先；损坏/过期仅降级 continuity 通道，大件退回准确引用。退出沿用原 SessionEnd enqueue/worker/write_checkpoint，不新增竞争 writer。

缺引用、跨片、租约失效、代际不符、无知识 scope、读取异常或必要事实超出显式预算时，返回具名 `UNAVAILABLE` 与恢复入口，不输出异常正文中的私有路径/片段，不截断合同，也不阻断会话。索引失效可回源读取当前权威，保留降级读数；记忆/经验是精确 scope 的非权威提示，其异常不替代或删除正式合同。

固定 sandbox 不从显式参数扩权；该路径没有受信 Task 映射时仍具名不可用。未增加默认 settings、`PreCompact/PostCompact` 或 Stop Gate。本段说明源码接口；安装、客户端真实加载及 fresh Agent 行为分别验收，真实客户端 Task Hook 事件仍未验证。SessionStart 不发布知识或推进 DONE，发布仍归原 TaskResult/Knowledge Compiler。

## `/clear` 与退出时自动交接

用户级安装器统一注册 `SessionEnd`，只对 `resolve_project` 判定已启用、且有可用 coop 与 handoff skill 的项目启动后台交接。未启用／停用项目及未登记嵌套 Git 仓跳过，不创建项目状态；以后接入的项目自动适用，不必再改项目 settings。安装器同时提供通用用户级 `handoff`，项目同名 skill 优先，不向其他项目复制量化规则。

- 触发：`clear`、`prompt_input_exit`、`other`（包括正常非交互结束／系统退出信号）、`logout`；强杀／断电不保证触发。
- hook 快速返回，不等待模型；后台另一次调用沿用现有模型／网关设置，最长 600 秒，**会消耗模型额度**。仅开放 Read／Skill、禁用外部 MCP，无 Shell／写入／子代理能力，不续做业务。正文由模型实际调用 skill 并读取原会话 I/O 产生，宿主复用 coop producer 落盘并读回验证。
- 身份：checkpoint 始终使用原始 `session_id`，不使用后台新会话 ID。每个来源会话去重，后台自身不再触发交接，不使用 Stop gate。
- 观察：`<state_root>/coop/auto-handoff/<session_id>/receipt.json` 为 `queued/running/completed/failed`；`completed` 才表示 checkpoint 读回成功，其 `checkpoint_path` 是接班入口。`source-io.jsonl` 保存完整可见对话 I/O（不含 thinking），`model.jsonl/model.stderr/worker.log` 保留真实模型调用与错误，均在该会话私有目录；按项目状态保留策略管理，不自动删源 transcript。
- 失败：读 `receipt.json` 与 stderr；修复后用原 `request.json` 中的 `session_id/transcript_path/reason` 和项目 cwd 重放 SessionEnd，并仅在显式重试时设 `AGENTOS_HANDOFF_RETRY=1`。运行中与成功的任务不会重复启动，失败不伪装成成功。
- 停用：从 `/hooks` 移除 AgentOS 的 SessionEnd handler，或启动 Claude 前设置 `AGENTOS_AUTO_HANDOFF=0`；只停用该项目可用既有 `agentos ... disable`，保留历史。新 hook 没有热加载时，打开 `/hooks` 或重启；配置写入不等于当前客户端已消费。

机制 owner 为 `user-host-integration`；防止清空／退出时丢失交接，消费者是接班会话。只有原生客户端提供同等持久化交接且真实消费验证通过时，才移除此适配。

## 失败后的下一步

| 失败 | 含义与下一步 |
|---|---|
| `enabled=false` | 当前项目没有启用；简单项目无需处理，确有协作需求时运行 enable |
| 同名、重复根或状态冲突 | 先 status 核对现有身份，复用正确登记；不复制状态制造另一份真源 |
| 坏登记、配置或符号链接 | 具名失败；核对该登记与来源，修复实际配置，不忽略后落到别的项目 |
| exec 未启用 / dispatch 已退休 | 领域功能按需 enable；协作使用原生 Agent/OMC。不会默认绑定旧项目，也不重新启用旧调度器 |
| 缺验证、越界片段、权限拒绝 | 补真实验收或缩小任务；权限拒绝停止，不换工具、模型或会话绕过 |
| 安装/回退冲突或漂移 | 保留现场与备份，核对差异后合并；不强制覆盖未知改动 |

集成 owner 为 `user-host-integration`；本次观测与验收位置见 [USER-HOST-INTEGRATION.md](USER-HOST-INTEGRATION.md)。共享部署备份保留到明确回退窗口结束；项目状态与证据由所属项目保留策略管理，停用不触发删除。
