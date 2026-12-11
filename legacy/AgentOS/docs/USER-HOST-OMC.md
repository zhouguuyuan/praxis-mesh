# OMC Super/Sub 协作

## 决策与边界

2026-11-10，用户要求：「下载https://github.com/Yeachan-Heo/oh-my-claudecode并用这个重构咱们的super和sub协作」。

采用官方 [oh-my-claudecode](https://github.com/Yeachan-Heo/oh-my-claudecode) 的原生团队、executor、分阶段交付和独立 verifier；不重写 agent loop，不增加工作流路由器。研究入口：上游 `README.md`、`skills/team/SKILL.md`、`scripts/lib/agent-model-config.mjs`、`scripts/pre-tool-enforcer.mjs`。本次参考版本 **5.8.4**，源码 commit `cd1846b39439957423db5d86759a275924784224`，MIT 许可，原版源码及许可保留。

职责只有一份：OMC 管会话协作与阶段；AgentOS 继续拥有项目登记、领域 Mission/验收、~~既有角色守卫~~（2026-11-11 退休：角色不再裁决工具；正常加载 Hook 的主 Agent 可按原生权限改码）与网关关联证据。OMC 的 `complete` 不能代替领域验收，也不将 AgentOS 的 Mission 状态复制到 `.omc`。

~~不直接运行全量 `omc setup`：它会管理全局 `CLAUDE.md`，与现有三层指令真源冲突。~~（2026-11-11 订正：官方 5.8.4 协调器尊重 `claudeMdEnabled=false`，本机全局 setup 已实测跳过该文件；前后 SHA256 一致可证伪。）保留 `claudeMdEnabled=false`，不覆盖三层指令真源。既有网关供应商、模型池、凭据、权限与生产路由不变。

## 角色映射

| 工作 | OMC 角色 | Claude Code 入口 | 网关职责 |
|---|---|---|---|
| 规划、需求、架构、质疑、独立审验 | planner / analyst / architect / critic / code-reviewer / security-reviewer / verifier | `opus` | `agentos-superior` |
| 实现、基础单测、调试、设计实施、资料查找 | executor / test-engineer / debugger / designer / explore / document-specialist 等 | `haiku` | `agentos-subordinate` |
| 主会话 | orchestrator | `inherit` | 保留当前 Super |

**2026-11-11 政策更正：这些是默认资源偏好，不是权限边界。** `haiku` / `opus` 选择现有网关池，实际供应商和模型池不变；本机 `sonnet` 也指向 Super。优先用便宜 executor 实施、强模型规划与验收，但主 Agent 必要时可编码，Worker 可研究；分派失败可由主 Agent 或其他既有授权模型接手，不启用未经授权的付费回退。配置和角色标签不是实际消费证明，仍核对 provider/model/usage。原强制禁令的原文留在本次清理 `instruction-backup/USER-HOST-OMC.md`，现行契约不再依据角色拒绝工具。

OMC 的 native Agent 配置使用 `agents.<camelCaseName>.model`；CLI team 使用 `team.roleRouting`。两者均配置，避免只配 tmux 路由却误以为原生 Agent 已改变。`OMC_ROUTING_FORCE_INHERIT=false` 防止代理检测把所有角色继承为主会话。

标签还必须接到 Claude Code 原生环境：`ANTHROPIC_DEFAULT_HAIKU_MODEL=agentos-subordinate`；`ANTHROPIC_DEFAULT_OPUS_MODEL` 与 `ANTHROPIC_DEFAULT_FABLE_MODEL` 均为 `agentos-superior`；`CLAUDE_CODE_SUBAGENT_MODEL=agentos-subordinate`。同一安装器生产并校验这四项；缺失或错绑时 `--status` 返回非零，按输出执行同入口 `--apply` 修复。主会话 `model`、`ANTHROPIC_MODEL` 和既有 Sonnet 映射不改；不要只看 `haiku/opus` 标签就宣称池绑定成功。

原生 `/oh-my-claudecode:team 2:executor "任务"` 与独立 CLI 的参数不是同一套：CLI 用 `omc team 2:claude:executor "任务"`，规划席可用 `1:claude:architect`。CLI 角色是上游闭集，不添加 `verifier`；独立验收用原生 `oh-my-claudecode:verifier`。团队人数按资源显式选择，配置的 `maxAgents` 不视为已实测的运行时硬上限。

**消费证据与权限分离。** 2026-11-10 实测 Sub transcript 返回 `gemini-3.8-flash-n`，网关选路 ID 为 `gemini-3.8-flash-high`；这只是具体消费记录，不代表性能等价，也不授予或剥夺工具权限。`hierarchy_guard` 的工具裁决退休；若保留模型诊断兼容 API，也不得接入权限路径。未捕获请求 ID 的 worker 不伪称逐请求关联；费用未知保持未知。

## 日常操作

~~协作入口仍是 `/agentos`~~（2026-11-11 澄清：该 Skill 只负责按需发现与项目接入，不管理会话生命周期；普通未登记目录也能用原生 Agent 完成任务）。普通宿主会话直接用原生 `ListAgents` → 精确名称/ref `SendMessage`，任意会话均可承担分工、汇总和交接；不要求特殊模型、额外会话或全局 coordinator 登记。执行与通信使用原生 Agent / Agent Teams，按需调用官方 `/oh-my-claudecode:team`，不要启动另一套自建编排器。显式 slice sandbox 的固定片和私有状态隔离另见 `USER-HOST-TASK-SLICES.md`，不改变普通原生消息权限。

1. Super 确认目标和可证伪验收，按独占写域、依赖顺序、独立验证拆包。
2. 对应 OMC 阶段为 `team-plan → team-prd → team-exec → team-verify → team-fix`。小任务将 plan/prd 在主会话简短完成，不机械再开规划代理。
3. 实施默认优先 fresh `oh-my-claudecode:executor`，显式 `model="haiku"` 选择便宜池；给出目标、写域、必要步骤和验证预算。不为简单任务强制派发；主 Agent 可直接实施，Worker 可进行必要分析。
4. 不重叠的包按机器资源预算并行，有依赖的包在前置实际验收后运行；共享文件只有一个 owner。
5. Super 独立复跑聚焦验证，必要时使用独立 `oh-my-claudecode:verifier`，显式 `model="opus"`。失败先诊断，再给新的短修复包，不无限扩大旧包。
6. 任务结果、命令读数和证据路径落盘；校验实际 provider/model/usage，再通过既有领域验收。消息 queued/held、工具运行成功、OMC 终态与领域验收分开记录。

旧 `agentos dispatch` 不再是运行入口，避免双套任务调度。OMC MCP 连接失败与本地角色拦截分别排查，保留实际 stderr；可用时复用原生 Agent 继续工作，不冒称已运行不可用的 team/MCP。

## 配置入口与回退

源码中的配置适配器只生产官方支持的配置，不实现调度：

```bash
# 在 AgentOS 源仓运行；缺省只预览
venv/bin/python -m AgentOS.integrations.claude_code.omc_setup
venv/bin/python -m AgentOS.integrations.claude_code.omc_setup --apply \
  --runtime-node-modules ~/.claude/AgentOS/.deployment/omc-runtime-20261110/node_modules
venv/bin/python -m AgentOS.integrations.claude_code.omc_setup --status \
  --runtime-node-modules ~/.claude/AgentOS/.deployment/omc-runtime-20261110/node_modules
# BACKUP_DIR 取 apply 输出，由 AI 记录，不要求人手抄或签名
venv/bin/python -m AgentOS.integrations.claude_code.omc_setup --rollback BACKUP_DIR
```

适配器仅合并上述模型绑定、OMC 路由项及可选 `NODE_PATH`，保留其余 env、permissions、hooks、主会话 model 和无关配置；在用户宿主 `.deployment/omc-setup` 保存备份。回退发现后续漂移时拒绝覆盖，先合并而非强制回滚。配置/Skill 改动由新会话加载，当前会话不能冒称热切换成功。

官方插件使用标准插件管理器安装；安装不等于 MCP 可用。运行依赖来自官方固定版本包，审查安装脚本、不运行不必要的 postinstall/build；下载源码与安装运行目录分离，外网遵守本机代理规则。不删除锁、不关闭依赖一致性检查或权限守卫。

## 失败与可失败验证

| 现象 | 含义与下一步 |
|---|---|
| `CONNECTION_CLOSED` / `Cannot find module` | 插件存在但运行依赖不完整；检查 stderr、修复官方运行包，重新做 MCP initialize/tools/list，不以插件列表代替握手。 |
| Worker 实际模型偏离预期 | 核对调用、默认映射和网关收据；这是资源选择问题，不是角色权限错误。必要时允许既有强模型或主 Agent 接手，不擅自改池。 |
| 配置缺失、损坏、JSONC 不能无损合并 | 明确失败并保留文件，AI 定位实际内容后作最小合并；不能用空对象覆盖。 |
| 权限拒绝、403/503、超时、预算耗尽 | 保存实际错误与部分产物；权限拒绝停止，不换工具或 peer 代做；费用未知保持未知。 |
| OMC 完成但领域验收缺证据 | 任务仍未完成，继续补实际消费与独立验证，不改状态冒充完成。 |

验收至少包括：配置保留性/幂等/回退/漂移与符号链接负控；官方 MCP initialize + tools/list 及隔离状态读写；正常 Hook 加载的新会话中主 Agent 与 fresh executor 均可实际改码、测试并通信；原生权限拒绝仍有效；真实 transcript 与网关实际 provider/model/usage。旧角色拒绝不是成功条件。exit code 1、网络/API 与 Hook 错误分别保存 stdout/stderr 和调用链后回归；未取得的读数明确记未测。

维护 owner：用户级 AgentOS 协作适配。退出条件：若宿主原生提供同等 Super/Sub 角色绑定、短包执行及证据能力，可删除本配置适配器，保留上游插件与历史收据，不保留重复机制。
