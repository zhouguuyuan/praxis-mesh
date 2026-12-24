# 模型协同：需求归平台，服务选路归网关

`praxismesh.orchestration` 使用标准库提出 `deterministic / sub / super` 能力需求、检查公开候选元数据并给出恢复建议。`propose` 本身没有执行副作用；显式 `execute_proposal` 将需求交给同一个 Platform 一次执行，不维护第二套任务或推理循环。模块不管理账号、不新增重试／熔断／模型池、不改变生产 canonical 顺序，也不是任务完成判定器。

## 最短使用路径

```python
import json
from praxismesh.orchestration import ModelProfile, TaskFeatures, propose

# 以下是合成示例，不代表实际生产模型、价格、能力或可用性。
profiles = [
    ModelProfile(
        id="example-sub", tier="sub", capabilities={"coding", "tools"},
        context_limit=32000,
        pricing={"input_per_million": 1.0, "output_per_million": 4.0},
        availability="available",
    ),
]
proposal = propose(
    TaskFeatures(
        complexity="medium", risk="low", required_capabilities={"coding"},
        context_tokens=8000, budget_usd=0.10,
        estimated_input_tokens=6000, estimated_output_tokens=1000,
    ),
    profiles=profiles,
)
print(json.dumps(proposal.to_dict(), ensure_ascii=False, indent=2))
```

`ModelProfile` 提供 `id / tier / capabilities / context_limit / pricing / availability`。缺少的能力、窗口、价格、可用性保持 `None` 或 `unknown`，不是不支持、耗尽或免费。`context_tokens` 是调用方提供的完整窗口需求；本模块不猜 tokenizer，也不把价格估算 token 数当作完整上下文需求。

`proposal.requirement` 可以交给已有的模型服务适配器。`proposal.matches` 只列出公开候选的兼容性，不选定实际 provider／账号／模型，不授权执行。`ModelRequirement` 也可由已获授权的新任务直接显式构建；不需要伪造复杂度或改写先前启动事实来请求 Super。

## 从 Task 到真实执行

`execute_proposal` 只供已获任务与资源授权的宿主调用。它读取真实 Task、调用同一 `propose`，按所需等级读取显式绑定，再调用一次 `Platform.run` 或 `Platform.program`。不会遍历候选执行、创建模型池或在失败后自行换目标。

```python
from praxismesh.orchestration import RuntimeBinding, TaskFeatures, execute_proposal

# platform 和 task 来自正常 SDK 工作流；不是新建一套任务状态。
# 此调用会启动原生 Agent，可能消耗额度，不是 dry-run。
run = execute_proposal(
    platform,
    task.id,
    TaskFeatures(complexity="medium", risk="low"),
    bindings={
        "sub": RuntimeBinding("codex", options={"timeout": 600}),
        "super": RuntimeBinding("claude-code", options={"timeout": 600}),
    },
    transport="native",
)
```

这是**配置绑定示例**，不宣称 Codex 等于 Sub、Claude Code 等于 Super；它们可以互换，也可在同一 Runtime 下显式设置不同模型。模型等级由宿主配置生产者提供，不从 Runtime、角色或 alias 推断。现有 gateway 和 SeatMux 也只是 RuntimeBinding 的显式目标，账号、具体服务和 canonical 顺序仍归原有系统。

- `RuntimeBinding(runtime, model=None, profile_id=None, options={})`：模型可以保留原生默认值；已选目录元数据用显式 `profile_id` 关联，不以模型名字碰撞猜测。options 不得覆盖 Task、runtime、model 或隐式 session 恢复；私有连接参数不写入路由事件。
- `ProgramBinding(operation, callback)`：确定性操作复用 `Platform.program`；callback 仅来自可信宿主，不从项目配置、模型文本或插件声明动态导入。
- 缺少所需等级的绑定会明确拒绝，不降级、不拿另一个 Runtime 或账号补位。已知能力／窗口／预算不符或明确不可用不执行；缺失元数据和可用性保持 `unknown`，不是虚构“资源耗尽”。
- 明确预算需要关联 profile、输入／输出单价和 token 估算。未知或估算超预算不执行；估算不是供应商账单硬上限，实际成本仍从原生证据读取。
- 本 Task 的历史包含权限拒绝、已启动、启动未知或局部成果时，不以换模型重放。明确未启动的能力不足可建议升级，但执行升级还需要 `allow_upgrade=True` 承接宿主的**真实既有批准**；这个参数本身不授权新增费用、权限或生产操作。
- native 路径完全绕过 GatewayDiscovery；deterministic 路径不发现模型。gateway 目录只读取一次，保留其顺序，不建立第二套池。

Task 作用域的 `route.proposed / route.selected / route.dispatched / route.rejected / route.failed` 事件记录同一 `route_id`，派工返回后关联真实 Run ID。`route.dispatched` 只表示调用已返回真实 Run；其中 `run_status` 可为 failed、blocked 或 unknown，不能把它解释为用户目标已完成。异常保留并向调用方传播，不自动再派一次。

`execute_proposal` 返回 Core 实际持久化的 Run，不改写原生收据、不镜像任务状态、不自动验收。需要恢复已执行会话时使用现有显式恢复入口，先核实原运行事实。

### CLI 与 SDK 薄入口

```bash
praxismesh run-adaptive TASK_ID \
  --features features.json \
  --bindings bindings.json \
  --transport native
# 如已有公开目录快照，再传 --profiles profiles.json；gateway 按需显式选择。
```

`features.json` 使用 TaskFeatures 字段，例如 `{"complexity":"medium","risk":"low"}`。`bindings.json` 示例：

```json
{"sub":{"runtime":"codex","model":null,"options":{"timeout":300}}}
```

这些是宿主为具体任务提供的显式能力需求与执行配置，不取代 gateway canonical 池。需要 Super 而没有相应绑定时明确拒绝，不拿 Sub 填补。CLI 不提供 `allow_upgrade`，不导入 callable 或 executable，不支持通过此入口启动交互 PTY。需要确定性 callable 或已有真实升级批准时，可信宿主使用 SDK；配置文件不是权限或付费批准。

`Platform.run_adaptive(task_id, features, *, bindings=..., profiles=..., discovery=..., transport=..., allow_upgrade=...)` 与公开 `execute_proposal` 参数相同，仅薄转调，结果和事件仍为同一份 Core 数据。普通原生 `run` 入口不以这些高级配置为前置条件。

### 从已部署的 Orchestra 直接派工

在已授予所需权限、服务可用的[可选插件](PLUGINS.md#orchestra-可选插件)上，可以省掉手写 `bindings.json` 和目录副本。源码工作区将下列 `praxismesh` 替换为 `python3 -m praxismesh`。先只读查看，再由宿主明确选择目标：

```bash
praxismesh orchestra targets
# 以下命令会实际派工，可能消耗已配置服务的额度；ID 从上一条输出获取。
praxismesh run-adaptive TASK_ID --features features.json \
  --orchestra-sub SUB_TARGET_ID --orchestra-super SUPER_TARGET_ID
```

- 可只给一个等级。Sub 读取 `default_pool.targets`，Super 读取 `targets[].super_member`；两者都须支持无头任务。Super 是认知等级，不是打开交互式 Super 会话。托管执行向 `orchestra sub --model` 传**目标 ID**，不是目录里的模型名；不会按同名模型匹配、换池、补选账号或自动重放。仅通过本地前提检查时，`fit_status` 仍是 `unknown`。公开目录没有价格，带明确费用上限的任务在估算未知时拒绝。
- SDK 为 `platform.run_orchestra(task.id, features, sub=..., super_target=..., compute=...)`。新入口默认使用共享池 1 CPU、1024 MiB，忙时立即返回；SDK 可传 `ComputeRequest`。角色任务须提供已认领的 `execution_id`、`token`（CLI `--execution-id`、`--token`）。仅在获得预算后读取一次已部署服务的公开目录，仍走 `run_adaptive → Platform.run` 的授权和 Attempt；拒绝后不会生成替代 Run。
- 不与 `--bindings`、`--profiles`、`--transport native` 混用。缺目录、插件未启用或状态陈旧时停止；检查插件自有服务或[显式绑定的独立实例](PLUGINS.md#工作台选择执行目标与本次参数)，不能把其他实例当作回退。原来的显式绑定及原生入口保持不变。平台不读取账号、密钥或私有配置，也不接管独立服务。要撤回此次接线，改用原来的 `--bindings` 即可。

## 需求规则

| 明确输入 | 建议 |
|---|---|
| 可由普通程序完成的已知操作：`deterministic=True` | deterministic，不做模型发现 |
| 有界局部认知，普通风险 | Sub |
| 高复杂度或高风险 | Super |
| 当前提供的公开目录中，只有 Super 明确满足所需能力或窗口 | 建议 Super，保留该建议的来源理由 |
| Sub 元数据缺失 | 保持未知，不把未知当能力不足 |
| 最近一次有依据、明确未启动、无局部产物的 capacity 故障 | 建议 Super，但不执行升级或重放 |
| 预算不足以覆盖所需 Super 的估算 | 显示 `over_budget`，不静默降到 Sub |

角色、Runtime、Provider 不是这些规则的输入。Worker 可以提出 Super 需求，Coordinator 也可只需 Sub；模块不将角色作为权限边界。

这些是可解释的初始启发式，不是经实证证明的最优选路策略。没有模型基准结果时，不宣称降低了成功任务成本或提高了完成率。

## GatewayDiscovery 与 native bypass

外部适配器可实现 `GatewayDiscovery.model_profiles()`，返回公开 `ModelProfile` 快照，然后通过 `propose(features, discovery=adapter)` 消费。显式传入 `profiles` 和 discovery 二选一，避免双重目录真源。

已有 gateway 的 `ExecutionTarget.to_dict()` 公开快照可以通过以下函数适配：

```python
from praxismesh.orchestration import profiles_from_gateway_targets

profiles = profiles_from_gateway_targets(
    public_targets_in_canonical_order,
    tiers=explicit_tier_by_target,
    metadata=public_capacity_pricing_availability_by_target,
)
```

当前 `ExecutionTarget` 公开接口有 `id / agent / gateway / model / account / provider / capabilities / alias`，**没有**认知等级、窗口、价格或新鲜可用性。等级映射必须由现有配置生产者显式提供，不从名字或模型 alias 推断。公开 target 的 capability 字符串只代表其声明的服务能力，不证明模型智力或真实执行成功。此适配函数不读取 live 配置／凭据，不执行任务，输出保持原目录顺序。

使用原生 Agent 服务：

```python
proposal = propose(TaskFeatures(complexity="high"), transport="native")
```

native 模式完全绕过 GatewayDiscovery；网关未运行或目录未知不应成为使用原生 Agent 的前置门禁。具体模型、provider、账号、重试和可用性仍归原生 Runtime 或已有 gateway。

## 预算与真实用量

估算仅在输入／输出 token 估计和 `input_per_million / output_per_million` 两项单价均明确时计算；不完整则为 `None`。它不计缓存、订阅摊销、工具、运行环境、税费和重试，不是实际账单或强制支出上限。

`RouteProposal.served_model / usage / cost_usd` 始终为 `None`，因为选路建议还没有发生推理。真实数据继续由实际 gateway／Runtime 记录所有；不能从候选 ID、请求模型、角色或 alias 推断。明确给出的免费单价可产生零估算，但不能因此把真实费用填零。

## 协议与派工

`sub` / `super` 是默认需求策略，不是授权或实际服务模型的证明。模型派工经 `Platform.run()` 写入[执行协议](PROTOCOL.md)，组织服务核验 Execution、Task、登记的 Runtime 和 fencing token。一次授权最多消费一次；Runtime 请求包含任务定义、Run 上下文引用和授权 ID，外部适配器仍可只读兼容 prompt。预算或能力要求若不能由 Runtime 强制执行，不会被记作已经生效的授权。

`automation tick --idempotency-key <批次键>` 可重取同一批结果而不消费下一批。下一次主动调度要用新键；无键轮询仍使用原有 Trigger 认领和去重，不产生空轮询命令。批次已应用不代表其 Trigger 全部成功，更不代表任务通过验收。

## 故障恢复不自动重放

```python
from praxismesh.orchestration import Failure, advise_recovery

advice = advise_recovery(
    "sub",
    Failure("environment", native_started=False, evidence="已保存的缺失依赖错误"),
)
assert advice.action == "repair_environment"
assert advice.suggested_tier is None
assert advice.can_replay is False
```

- `permission`：停止，不换模型／账号／通道绕过。
- 已启动、启动状态未知或有局部成果：先检查当前执行与成果，不跨模型重放，也不擅自把 `native_started` 改为 false。
- 有依据且明确未启动的 `capacity`：可建议升级；仍由实际执行入口遵守预算与授权。
- `environment`：修环境，不升级。
- `timeout / rate_limit / unknown`：保留故障类型，交回相应所有者，不推断能力不足。
- `task_unclear`：请求必要的目标信息。

所有建议的 `can_replay=False`。这不是要求日常环境修复逐次审批；技术检查和安全修复可以直接继续。`requires_approval` 只用于真实权限、可能新增支出的升级或必须由用户补充的信息，不建立新的执行资格门禁。

本模块不解析任务收据或重做被拒绝的收据判定任务，也不负责把 Task 标成成功。

## 本机计算与统一资源池

`praxismesh compute status` 直接读取 `resource_budget` 的 CPU、RAM、PSI 和活动租约，不创建平台数据库。其余三个命令通过 PATH 中可信的 `mach compute` 前台进程复用 MachinePilot，不在平台解释器导入计算依赖。需要 Linux，使用同一 `PRAXISMESH_RESOURCE_STATE_DIR` 或系统默认共享池。

```bash
praxismesh compute status
praxismesh compute bench --threads 2 --memory-mb 1024 --wait 5
praxismesh compute run --threads 2 --workers 2 --apply -- python3 -c 'import os; print(os.environ["OMP_NUM_THREADS"])'
praxismesh compute profile --tool memray --output-dir new-profile -- script.py
```

`run`、`profile` 默认仅预览，不申请租约；实际执行要在 `--` 前加 `--apply`。`bench` 直接测量。默认申请 1 CPU 和 1024 MiB，命令行按固定线程宽度申请，`--wait` 是等待资源的秒数，不是执行时限。可信子进程继承租约 FD 与亲和性；不得脱离前台继续运行。直接调用 `mach`、独立的 Orchestra 服务和旧 `run` 不会因此自动进入共享池。Orchestra 的原有服务策略、额度和配置仍独立。

```python
from praxismesh.compute import ComputeRequest, host_status, run

status = host_status()                 # 只读，不创建资源状态目录
result = run(
    lambda: build_features(),         # 可信宿主 callable；不从插件或模型文本导入
    ComputeRequest(cpu=2, memory_mb=2048, timeout=30, label="features"),
)
```

需要持久 Task 时用 `platform.compute(task.id, "sum", lambda: {"sum": sum(range(7))}, ComputeRequest(1, 256))`。它复用 `program`，把分配和结构化输出分别写入 Run 的 `result.compute` 与 `result.output`，不自动验收。角色任务仍需原有 Execution 与 token。普通 `run` 和前台计算 CLI 不创建业务 Task。

**同一宿主并发派工**：每个工作线程单独打开 `Platform` 连接。没有继承父租约时，多个 `run_orchestra` 可以同时占用各自的 CPU 和内存份额。启动线程设置亲和性，退出预算作用域时恢复；[subprocess.Popen](https://docs.python.org/3/library/subprocess.html#subprocess.Popen) 显式传递单次环境，不改宿主 `os.environ`。普通本机子进程与 owner 监护进程都不接收租约 FD；只有可信的 `mach compute` 执行路径显式转交。Run 的 `result.compute` 只记录分配和线程限制，不写入完整环境或 FD。

**资源计量**：启动前全额保留内存承诺，启动后按子进程或监护进程的 PID 和启动时间识别对应进程树，不用整棵宿主树的 RSS 重复抵扣。内存是准入承诺，不是硬隔离或连续 RSS 限制。已继承父租约时先验证再借用，不重复扣减或提高父承诺。SDK 可在 `minimum_cpu` 以上缩核；线程上限只收紧不抬高，无法重设已初始化的线程池。

**进程内回调**：`compute.run` 和 `Platform.compute` 临时改变宿主线程变量，返回或异常时恢复。并发使用进程内环境或重复借用同一父租约会收到 `AdmissionBusy`，不要把它当成任务已执行。需要并行时使用独立进程任务，不另建调度器。

## 验证

```bash
python3 -m pytest tests/test_compute.py tests/test_orchestration_execution.py tests/test_adaptive_cli.py -q
# 可选跨包验证：给出已装 Orchestra 的隔离解释器；只生成派工计划，不启动模型。
ORCHESTRA_TEST_PYTHON=/path/to/venv/bin/python python3 -m pytest tests/test_plugin_targets.py::test_installed_orchestra_plan_only -q
```

建议层测试使用合成目录和事件；执行层测试使用真实 Platform、临时文件和合成原生子进程。覆盖普通程序／Sub／Super 到真实 Run、同源 Task 事件、native bypass、目录单次读取与顺序、未知元数据、预算不足、能力与窗口匹配、已启动／部分成果／权限拒绝不重放、能力升级批准、环境故障不升级、失败保留成果且不 fallback。没有真实模型生成、生产配置改写、模型池更新或账号操作。

## 参考与取舍

- [LiteLLM model groups](https://docs.litellm.ai/docs/router/learn/deployments_and_model_groups)：借鉴“调用方请求模型组，router 选择具体 deployment”的职责分离，不把 deployment 逻辑搬进平台。
- [LiteLLM reliability](https://docs.litellm.ai/docs/router/learn/reliability)：故障类型应当区分，重试只能由既有 router 所有；不新增另一层重试器。
- [LiteLLM selection](https://docs.litellm.ai/docs/router/learn/selection)：参考能力／窗口／预算元数据检查；当前实现只生成可解释建议，不复制其负载均衡、账号选择或 fallback 机制。

没有复制上述项目的源码。生产网关的具体消费连接由平台集成负责；本模块单测通过不等于真实选路或成本收益验收。
