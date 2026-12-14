# Model orchestration

`praxismesh.orchestration` proposes `deterministic / sub / super` capability requirements, checks public candidate metadata and advises recovery using the standard library. `propose` has no execution side effects. Explicit `execute_proposal` dispatches once through the same Platform, without a second task store or inference loop. Accounts, retries, circuit breakers, model pools, production canonical order and task acceptance remain with their existing owners.

## Start with a proposal

```python
import json
from praxismesh.orchestration import ModelProfile, TaskFeatures, propose

# Synthetic values, not actual production models, prices, capabilities or availability.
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

`ModelProfile` provides `id / tier / capabilities / context_limit / pricing / availability`. Missing capability, window, price and availability remain `None` or `unknown`, not unsupported, exhausted or free. Caller-supplied `context_tokens` is the complete window requirement; the module neither guesses a tokenizer nor substitutes pricing token estimates for complete context.

Pass `proposal.requirement` to an existing model-service adapter. `proposal.matches` reports public-candidate compatibility only: it selects no actual provider/account/model and grants no execution authority. Authorized new tasks can explicitly construct `ModelRequirement` without invented complexity or rewritten previous launch facts to request Super.

## From Task to actual execution

Hosts call `execute_proposal` only with task/resource authorization. It reads the actual Task, calls the same `propose`, selects the explicit binding for the required tier and calls `Platform.run` or `Platform.program` once. It never iterates candidates, creates a pool or switches targets after failure.

```python
from praxismesh.orchestration import RuntimeBinding, TaskFeatures, execute_proposal

# Existing platform/task from the normal SDK flow, not a second task state.
# This launches a native Agent and may consume quota; it is NOT a dry-run.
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

These are **configuration examples**, not claims that Codex is Sub or Claude Code is Super. Bindings can be reversed or use explicit models within one Runtime. Host configuration produces tiers; Runtime, role and alias do not establish them. Existing gateway/SeatMux are explicit RuntimeBinding targets only; their systems still own accounts, services and canonical order.

- `RuntimeBinding(runtime, model=None, profile_id=None, options={})`: model may retain native defaults. Explicit `profile_id` associates selected catalog metadata without name-collision inference. Options cannot override Task/runtime/model or implicitly resume sessions. Private connection options stay out of route events.
- `ProgramBinding(operation, callback)`: deterministic operations reuse `Platform.program`. Callbacks come from trusted hosts, never dynamic imports from project configuration, model text or plugin declarations.
- Missing required-tier bindings reject without downgrade or substitution of another Runtime/account. Known capability/window/budget incompatibility or explicit unavailability blocks execution. Missing metadata/availability stays `unknown`, not fabricated exhaustion.
- Explicit budgets require a linked profile, input/output prices and token estimates. Unknown or over-budget estimates block execution. Estimates are not provider billing caps; actual costs still require native evidence.
- Permission denial, prior launch, unknown launch or partial artifacts in Task history prevent replay through another model. Evidence-backed capability failure before launch may suggest upgrade, but executing it also requires `allow_upgrade=True` to carry the host's **actual existing approval**. The parameter itself authorizes no new spending, permissions or production operations.
- Native transport completely bypasses GatewayDiscovery; deterministic work discovers no models. Gateway catalogs are read once in their existing order, without a second pool.

Task-scoped `route.proposed / route.selected / route.dispatched / route.rejected / route.failed` events share `route_id` and link the actual returned Run ID. `route.dispatched` means only that a real Run returned: `run_status` may be failed, blocked or unknown, not user-goal completion. Exceptions persist and propagate without automatic redispatch.

`execute_proposal` returns Core's actual persisted Run. It neither rewrites native receipts, mirrors task state nor automatically accepts tasks. Explicitly resume existing sessions through the existing recovery interface after checking original execution facts.

### Thin CLI and SDK entry points

```bash
praxismesh run-adaptive TASK_ID \
  --features features.json \
  --bindings bindings.json \
  --transport native
# Add --profiles profiles.json for an existing public snapshot; select gateway explicitly when needed.
```

`features.json` uses TaskFeatures fields, such as `{"complexity":"medium","risk":"low"}`. Example `bindings.json`:

```json
{"sub":{"runtime":"codex","model":null,"options":{"timeout":300}}}
```

These host-provided task requirements/bindings do not replace gateway canonical pools. Missing Super binding rejects rather than substituting Sub. CLI exposes no `allow_upgrade`, imports no callable/executable and starts no interactive PTY through this entry point. Trusted hosts use SDK for deterministic callbacks or actual existing upgrade approvals. Configuration files are not permission/payment approval.

`Platform.run_adaptive(task_id, features, *, bindings=..., profiles=..., discovery=..., transport=..., allow_upgrade=...)` thinly forwards to public `execute_proposal`. Results/events remain the same Core records. Ordinary native `run` needs none of this advanced configuration.

## Requirement rules

| Explicit input | Recommendation |
|---|---|
| Known operation executable by a normal program: `deterministic=True` | deterministic; no model discovery |
| Bounded local reasoning, ordinary risk | Sub |
| High complexity or risk | Super |
| Only Super in the current public catalog explicitly meets capability/window needs | Suggest Super with the source reason |
| Missing Sub metadata | Unknown, not insufficient capability |
| Latest evidence-backed capacity failure clearly occurred before launch with no partial artifacts | Suggest Super, without executing upgrade/replay |
| Budget cannot cover required Super estimate | `over_budget`, without silent downgrade |

Role, Runtime and Provider are not rule inputs. Workers may require Super; coordinators may need only Sub. Roles are not permission boundaries.

These are explainable initial heuristics, not empirically optimal routing. Without model benchmarks, they establish no reduction in cost per successful task or improvement in completion rate.

## GatewayDiscovery and native bypass

External adapters implement `GatewayDiscovery.model_profiles()` to return public `ModelProfile` snapshots consumed by `propose(features, discovery=adapter)`. Supply explicit `profiles` or discovery, not two catalog sources.

Adapt an existing gateway's public `ExecutionTarget.to_dict()` snapshots:

```python
from praxismesh.orchestration import profiles_from_gateway_targets

profiles = profiles_from_gateway_targets(
    public_targets_in_canonical_order,
    tiers=explicit_tier_by_target,
    metadata=public_capacity_pricing_availability_by_target,
)
```

Current public targets expose `id / agent / gateway / model / account / provider / capabilities / alias`, **not** reasoning tier, context window, prices or fresh availability. Existing configuration producers must explicitly provide tiers; names/model aliases do not establish them. Declared service capabilities prove neither intelligence nor actual execution success. This adapter reads no live configurations/credentials, executes no tasks and preserves catalog order.

For native Agent services:

```python
proposal = propose(TaskFeatures(complexity="high"), transport="native")
```

Native transport completely bypasses GatewayDiscovery. An offline gateway or unknown catalog must not gate native Agent use. Native Runtime/existing gateway still owns actual model/provider/account/retry/availability.

## Budgets and actual usage

Estimate only with explicit input/output token estimates and both `input_per_million / output_per_million` prices; otherwise return `None`. Estimates exclude cache, subscription amortization, tools, runtime, taxes and retries, and are neither actual bills nor enforced spending caps.

`RouteProposal.served_model / usage / cost_usd` remain `None`: proposing a route performs no inference. Actual gateway/Runtime owns real evidence; never infer it from candidate ID, requested model, role or alias. Explicit free prices can yield zero estimates, not fabricated zero actual cost.

## Recovery without automatic replay

```python
from praxismesh.orchestration import Failure, advise_recovery

advice = advise_recovery(
    "sub",
    Failure("environment", native_started=False, evidence="Saved missing-dependency error"),
)
assert advice.action == "repair_environment"
assert advice.suggested_tier is None
assert advice.can_replay is False
```

- `permission`: stop; do not bypass through another model/account/channel.
- Started, launch unknown or partial artifacts: inspect current execution/artifacts before continuing; do not replay across models or rewrite `native_started=False`.
- Evidence-backed `capacity` before launch: upgrade may be suggested, still subject to execution budget/authorization.
- `environment`: repair environment, not upgrade.
- `timeout / rate_limit / unknown`: preserve classification and return to its owner, without inferring capability failure.
- `task_unclear`: obtain necessary goal information.

All advice has `can_replay=False`. Routine technical checks/safe environment repairs do not require repeated approval. `requires_approval` is reserved for actual permissions, potentially new upgrade spending or missing user-owned information, not another execution-eligibility gate.

The module neither parses task receipts, reruns denied receipt-adjudication tasks nor marks Tasks successful.

## Verification

```bash
python3 -m pytest tests/test_orchestration.py tests/test_orchestration_execution.py -q
```

Proposal tests use synthetic catalogs/events; execution tests use actual Platform, temporary files and synthetic native subprocesses. Coverage includes program/Sub/Super dispatch to real Runs, same-source Task events, native bypass, one catalog read in order, unknown metadata, budgets, capability/window matching, no replay after launch/partial artifacts/denial, approved capability upgrades, environment repair without upgrade, and failures preserving artifacts without fallback. No real model generation, production configuration/pool updates or account operations occur.

## References and choices

- [LiteLLM model groups](https://docs.litellm.ai/docs/router/learn/deployments_and_model_groups): separate caller requirements from router deployment selection, without moving deployment logic into the platform.
- [LiteLLM reliability](https://docs.litellm.ai/docs/router/learn/reliability): distinguish failures and retain retry ownership in the existing router, without another retry layer.
- [LiteLLM selection](https://docs.litellm.ai/docs/router/learn/selection): reference capability/window/budget checks. This implementation generates explainable advice, not copied load balancing, account selection or fallback.

No upstream source was copied. Platform integration owns actual production-gateway consumption; module tests alone establish neither real routing acceptance nor cost benefit.
