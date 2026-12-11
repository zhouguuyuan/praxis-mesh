---
name: agentos
description: 用户级 AgentOS 能力发现与完整异构 Sub 池。原生 Agent/Workflow 的 agentos-subordinate 通过网关 ACP/MCP 桥接实际调用 SeatMux，不跳过 Gemini；独立任务也可用 gw.sh sub --cwd "$PWD"（stdin heredoc）。目标及顺序只读生产 canonical 配置，不要求启用项目治理。
argument-hint: "[任务目标]"
---

# 用户级 AgentOS

本 Skill 仅描述旧版 AgentOS 的可选兼容宿主与既有网关派工，不是 PraxisMesh 平台运行的前置条件，也不是新平台的 `agentos` 命令别名。新平台的发行包、Python 导入和 CLI 均为 `praxismesh`，实际支持命令见仓库根 README；不要用本文旧宿主的 `--project` 接口替代新平台入口。平台源码、技能源及部署说明以本仓为上游；用户目录只保留安装投影与实例状态，不作为开发真源。

## 完整异构 Sub 池（原生 Agent / Workflow 与 CLI）

Super 留在主会话负责理解任务、划分独占文件范围与整合结果。正常使用原生 Agent / Workflow，其 `agentos-subordinate` 请求由网关按完整 canonical 池派工，SeatMux 通过官方 ACP 会话与 MCP 客户端工具中继参与执行。独立无头任务也可使用 `~/.claude/AgentOS/llm_gateway/gw.sh sub --cwd "$PWD"`；不再按模型手工拆通道。

- **生产模型目录与顺序**：以 `~/.claude/AgentOS/llm_gateway/config/providers.live.yaml` 的 `execution_targets` 和 `model_pools.agentos-subordinate` 为准（当前顺序 `hydrogen4` → `cpa-luna`）；模型顺序以配置为准，不在文档另建模型池。只查模型候选，不输出认证配置。
- **入口边界**：完整池的 Messages 请求直接消费全部 canonical 目标，不用 HTTP projection 冒充完整池。SeatMux 原生桥接只挂载临时目录；工具仍由调用方原生权限系统执行，结果交回同一 ACP 会话。旧版无条件 `409/task_dispatch_required` 的架构已废弃；生产仍返回该错误表示新网关尚未部署，不代表可以跳过 SeatMux，代码验收与上线批准必须分开。
- **前置要求**：无需为派工启用 AgentOS 项目治理、登录、打开 Web 页面或复制 token。

### 默认派工调用与验收

1. **准备任务与工作目录**：任务 brief 从 stdin（heredoc）提供，只包含本任务目标、必要上下文、独占文件范围和验收命令，不附带其他会话 transcript 或凭证。`--cwd "$PWD"` 必须是具体项目目录，不能是 `HOME`、根目录或 SeatMux 状态目录。
2. **执行 `gw.sh sub`**：默认不传 `--model`，由生产池按配置顺序派工；只有明确固定目标时才加 `--model hydrogen4` 或 `--model cpa-luna`。默认 SeatMux → 原生 `agy` 路径由既有 `auto` 自行刷新、原子选号，不在主会话再实现账号轮换。`gw.sh sub --status` 仅只读，不能当任务或额度验收。长任务用 `Bash` 的 `run_in_background`，等待完成通知后读取 JSON/stderr，不轮询后台输出、不把 queued/held 当执行。Super 同时推进非重叠工作，验收子任务真实产物后完成整体目标。

   以下为真实独立任务 brief 的 heredoc 用法（按实际任务替换目标、独占范围与验证命令，不做固定 `OK` 连通生成）：

   ```bash
   ~/.claude/AgentOS/llm_gateway/gw.sh sub --cwd "$PWD" <<'TASK'
   目标：为指定模块补充边界条件处理并运行对应单测，不修改其他无关文件。
   独占范围：仅限 <target_file> 与 <target_test_file>。
   要求：
   1. 阅读上述文件，定位缺失的边界条件并做最小改动修复。
   2. 运行 <specific_test_command> 验证修改通过。
   3. 输出改动摘要、实测命令与结果。
   TASK
   ```

3. **并行与并发边界**：并行派工可使用多个后台 `Bash` 调用并划分独占写入范围，不新建调度器。按 SeatMux `agy` 账号级契约，`max_parallel=0` 表示 `unlimited`，正整数为显式限制，无 `2/4/8` 硬上限；可通过 CLI `accounts set-parallel NAME unlimited` 切换并可恢复为正整数，降低上限不杀在途任务。保留 OAuth-only、每任务私有会话视图、登录/核验维护独占及原子租约约束；仍遵守现场机器（CPU/RAM/swap）与官方额度预算，不把界面数字或账号数当并行验收，也不要求把所有账号槽位同时跑满。
4. **结果核验与失败处理**：
   - **成功判据**：必须外层命令退出码 `0`、`status=success`，并核实真实文件/任务产物。SeatMux 新 ACP 路径须 `seatmux_exit_code=0`、`protocol=acp`、`auth_method=oauth-personal`、`stop_reason=end_turn`、无 error 或权限拒绝，且满足 `process_cleanup=exited` 配 `native_exit_code=0` 或 `process_cleanup=terminated` 配 `native_exit_code=-15`（受控 SIGTERM）；必须保留真实退出码，不把任意 `-15` 当成功。legacy 未声明 `protocol` 的单次 CLI 仍须 `native_exit_code=0`；Claude Code 路径仍须 `native_exit_code=0`、`subtype=success`、`is_error=false` 且无 `permission_denials`。
   - **字段口径**：实际选择以 `target_id`、`requested_model`、`selection` 为准，`selected_account` 是真实账号，`account` 是选择策略与稳定引用；保留原始 `usage/error/duration_seconds`。`served_model` 或实际账号未返回时保持未知，不从配置、alias、标签或请求模型推断。
   - **失败纪律**：启动前目标不可用由完整池按 canonical 顺序继续下一项，不因首项失败就让主会话接管。已启动、部分执行、启动状态不明或权限拒绝时保留 stderr 与错误分类，不跨模型/账号/通道自动重放，不绕过权限，不新增费用。

HTTP 目标的启动前可用性复用运行网关 `/admin/sub-admission`，不另建熔断器、不预留任务额度、不拿完整任务做半开恢复探针。SeatMux 的 `run --account auto` 自行刷新过期官方配额并原子选号；过期、未知、忙碌或刷新失败不等于耗尽。SeatMux 明确返回启动前无可用账号（`no_eligible_account`），或入口未配置/无法启动时，完整池继续考察下一目标，不再要求全部账号均有新鲜官方零余额；CLI 与原生 Messages 共用这一判定。`selection.skipped`/网关日志保留实际不可用原因，不伪称额度耗尽。原生 `native_started=false` 是未启动证明；legacy CLI 仅在原子选号失败、SeatMux 非零退出且无实际账号/原生退出码/响应时接受同等证明。任务已启动、启动状态不明及权限拒绝仍不跨目标重放。

`CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1` 保证原生子请求选择完整池；SeatMux 的实际执行由网关 ACP/MCP 后端完成，不靠改全局 settings 或新增 Hook。`OMC_ROUTING_FORCE_INHERIT` 是另一开关。默认继承主模型的 fork/Workflow 不算已调用配置的 Sub 或 Hydrogen；不要编造工具 schema 没有的模型参数。原生验收使用网关仓库 `staging/verify_native_messages.py --output <结果路径>`，要求真实子请求命中 SeatMux、无权限拒绝并完成逐字文件工具往返，不以父模型 mock 或 HTTP 200 单独证明成功。

## 先判断是否需要

AgentOS 是用户级可选的最小任务协调工具，不是每个项目的前置依赖。普通任务默认由单 Agent 定位、实施、针对性验证并交付；仅有持久任务、依赖或实际并行收益时才使用 Mission 和协作，不为使用工具建立团队或门禁。网关可以独立运行；角色模型别名不代表项目已经启用 AgentOS。

共享入口默认 `~/.claude/AgentOS/agentos`。先查当前项目，不扫描整个仓库、不全量加载基础设施文档：

```bash
python3 ~/.claude/AgentOS/agentos --project "$PWD" status
```

未启用时不注入治理上下文、不创建项目治理状态。全局原生生命周期仍可登记最小宿主通信身份，让普通会话与其子 Agent 正常片内通信；身份登记不代表项目启用或业务授权。用户要求复杂项目协作且需要这些能力时，由 AI 一条命令完成接入，不要求用户手写配置、抄路径或签名：

```bash
python3 ~/.claude/AgentOS/agentos --project /path/to/project enable --name project-name
```

业务源码留原位。已有项目状态直接引用，不复制后分叉。不同项目有独立登记、配置与状态；嵌套独立仓不能冒用父项目身份。停用保留历史，不删除证据：

```bash
python3 ~/.claude/AgentOS/agentos --project /path/to/project disable
```

## 启用后按需使用

AgentOS 提供可选的项目身份与领域验收，复用 Claude Code / OMC 原生 Agent 和任务生命周期，不建立第二套编排器。普通宿主会话直接使用原生 `ListAgents` 和定向 `SendMessage`；`task_slice_id` 只追踪任务归属并保护片内私有 transcript、邮箱和注册表，不是普通原生消息权限。任意普通会话都可承担分工、汇总和交接职责，无需特殊模型、额外会话或 `coordinator=true` 授权；`coordinator=true` 仅是显式 slice sandbox 适配公共依赖的内部标记，正式生产路径不提供该角色登记，也不得把寻找全局协调者作为普通协作前置。显式 slice sandbox 仍保持固定片与现有私有状态隔离；需要公共依赖时复用现有 Mission dependency 与精确版本公开契约。原生审批与接收方策略、业务发布/下单/调度唯一授权执行者继续有效，消息本身不代表真钱授权。强隔离必须由任务片启动器提供；Hook 不是 Shell/文件系统沙箱，普通会话不能冒充已迁移。领域需要时使用原有 `exec -- context build …`、`exec -- finalize …`，具体语法查相应 `--help`；未登记项目不冒用旧项目身份。启动、迁移、回退和实测边界见 `legacy/AgentOS/docs/USER-HOST-TASK-SLICES.md`。

## 角色偏好与原生协作

2026-11-11 用户纠正：「角色是行为偏好，不是权限边界。」旧的 Super 禁止编码、未知工具拒绝和强制逐项派发规则退休；原文保存在本次清理的 `instruction-backup/agentos-SKILL.md`，不能作为现行限制。可证伪验收是：正常 Hook 加载的新会话中，主 Agent 可以按原生权限修改代码，正常调用技能、搜索、消息和任务工具。

- 普通任务由单 Agent 端到端完成。确有并行收益时使用便宜 Worker；主 Agent 和 Worker 均可在原生权限内规划、编码、调试和测试。独立复核仅用于明确要求、真实高风险或尚未解决的具体疑点。
- 分清普通原生协作与完整异构 Sub 派工：普通原生协作复用 `Agent` / Agent Teams 与官方 `/oh-my-claudecode:team`，完整异构 Sub 任务由已绑定完整池的原生请求或上文 `gw.sh sub` 执行；不创建第二套编排器、任务镜像或通信审批。显式 slice sandbox 内一个任务片一个原生 Team：使用任务片启动器 `--native-team` 进入交互会话，再以带 `name` 的原生 `Agent` 启动 teammate，不用 `fork` 或调用级 `isolation`。当前 Claude Code 已取消显式 `TeamCreate/TeamDelete`，自动维护会话唯一 Team；`-p`/SDK 只启动普通 subagent，不作为 Team 验收，不手写运行配置。普通宿主会话直接按 `ListAgents` → 精确名称/ref `SendMessage` 协作，不受固定片 Team 规则限制。优先独立执行，不询问日常进度；发送、交付和实际完成分别取证。
- 原生 `Agent`/Workflow 的完整池请求和 `~/.claude/AgentOS/llm_gateway/gw.sh sub --cwd "$PWD"` 均按 `providers.live.yaml` 的 canonical 顺序执行；别名或角色标签本身不证明实际调用，必须核对 SeatMux 目标、真实账号和产物。CLI 仅明确固定目标时加 `--model <target-id>`，不静默跳过 Gemini；普通原生协作继续复用客户端工具（角色偏好不当权限门禁）。完整池首项在启动前不可用时，由池内顺流尝试后继，不等于整个 Sub 池失败，也不应直接让主 Agent 接管。已启动、部分执行、启动状态不明或权限拒绝时，主 Agent 不跨模型/账号/通道自动重放，不绕过权限，不擅自启用付费回退或修改模型池。
- 给 Worker 明确目标、独占文件、必要结论、验证命令和适度预算；独立工作按资源预算并行。小任务不机械开团队，依赖前置实际完成后再执行。
- 以代码、实际测试和消费证据验收，不以角色标签、queued/held 消息或 OMC 终态替代成果。403/503、超时、exit code 1 分别保存 stderr 并诊断，不吞错误。
- 原生安全权限、真正的业务铁律和资源/费用边界保持。不得通过换工具、换会话或委托绕过实际权限拒绝；角色偏好本身不得拒绝正常工具。

用户级旧 `dispatch` 已退出默认运行入口；历史独立 API/收据保留，不用于接管 OMC。详细说明见源码的 `legacy/AgentOS/docs/USER-HOST-OMC.md`；新安装的兼容包文档位于 `~/.claude/AgentOS/shared/AgentOS/docs/`，旧实例在切换前仍可能从其原业务目录加载。派工参数与故障处理按需读 `~/.claude/AgentOS/llm_gateway/README.md`，不全量加载框架文档。

## 证据与边界

安装代码、业务项目、项目配置、运行状态分别定位。`project/task/mission/run` 是追踪身份，不是权限证明；实际 provider/model/usage 以运行收据与网关记录为准，费用未知不得填零。网关接口、普通 HTTP 请求和没有 AgentOS 的项目都不依赖本 Skill。

以用户目标、真实产物和必要的行为验证判断完成，不以状态绿色代替实际结果。充分验证通过即交付，不默认追加独立审验、SHA/Manifest 或重复状态证明；只有明确完整性、可信发布或业务风险需要时才保留对应检查。权限拒绝、失败、未测和预算耗尽如实报告，不能记为成功；不为这些情况新增治理系统。

安装、备份与回退细则按需读取共享宿主的 `docs/USER-HOST.md`、`docs/USER-HOST-DEPLOYMENT.md`；不要把某业务项目的规则提升成用户级通用政策。
