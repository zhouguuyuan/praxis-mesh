# 模型协同：需求归平台，服务选路归网关

`agentos.orchestration` 是纯标准库模块，只提出 `deterministic / sub / super` 能力需求、检查公开候选元数据并给出恢复建议。它不发模型请求，不管理账号，不新增重试／熔断／模型池，不改变生产 canonical 顺序，也不是任务完成判定器。

## 最短使用路径

```python
import json
from agentos.orchestration import ModelProfile, TaskFeatures, propose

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
from agentos.orchestration import profiles_from_gateway_targets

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

## 故障恢复不自动重放

```python
from agentos.orchestration import Failure, advise_recovery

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

## 验证

```bash
python3 -m pytest tests/test_orchestration.py -q
```

测试使用合成目录和事件，覆盖普通程序／Sub／Super、native bypass、目录顺序、未知元数据、预算不足、能力与窗口匹配、已启动／部分成果／权限拒绝不重放、环境故障不升级。没有真实模型生成、生产配置改写、模型池更新或账号操作。

## 参考与取舍

- [LiteLLM model groups](https://docs.litellm.ai/docs/router/learn/deployments_and_model_groups)：借鉴“调用方请求模型组，router 选择具体 deployment”的职责分离，不把 deployment 逻辑搬进平台。
- [LiteLLM reliability](https://docs.litellm.ai/docs/router/learn/reliability)：故障类型应当区分，重试只能由既有 router 所有；不新增另一层重试器。
- [LiteLLM selection](https://docs.litellm.ai/docs/router/learn/selection)：参考能力／窗口／预算元数据检查；当前实现只生成可解释建议，不复制其负载均衡、账号选择或 fallback 机制。

没有复制上述项目的源码。生产网关的具体消费连接由平台集成负责；本模块单测通过不等于真实选路或成本收益验收。
