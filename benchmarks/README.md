# Reproducible controlled experiments

Bounded `runner.py`, offline `core_overhead.py` and JSONL `summarize.py` support explicit experiments. Both execution tools default to plans without models. Source contains no private real-model receipts; synthetic tests establish no cost, success-rate or latency benefit.

## Plan before explicit execution

Inputs are explicit small fixtures, not scanned/copied business repositories or downloaded datasets. Save local `manifest.json`, for example:

```json
{
  "cases": [{
    "id": "write-answer",
    "goal": "Read input.txt, uppercase its lowercase text and write answer.txt",
    "files": {"input.txt": "hello"},
    "expected": {"answer.txt": "HELLO"},
    "memories": ["Text conversion outputs only the converted result, without explanation."]
  }]
}
```

```bash
# Plan only by default: no output directory, Runtime or acceptance callback.
python benchmarks/runner.py manifest.json --output /private/new-experiment --runtime codex

# Execute only with actual task, selected-service quota and fixture-data authorization.
python benchmarks/runner.py manifest.json --output /private/new-experiment --runtime codex --execute

# Optional ablations are explicit; five single-case variants fit the default five-run cap.
python benchmarks/runner.py manifest.json --output /private/another-experiment --runtime codex \
  --variant native --variant platform --variant map --variant memory --execute
```

`--execute` prevents accidental launch; **it grants no spending, production, permission or data-transfer authority**. Native approvals/accounts remain, without fallback. Output paths must be new, even refusing existing empty directories. Logs default to 0700 directories/0600 files and remain private.

Defaults: 30 seconds/Runtime, at most 5 planned runs. Explicit `--timeout` permits up to 600 seconds and `--max-runs` up to 25. Accept 1–3 samples, execute serially and measure a bounded pilot before expansion. Each case allows 128 files, 256 KiB/file, 2 MiB total. Reject absolute/parent paths, native permission configuration, credentials and Git/platform state. Prepare dependencies beforehand; no implicit installs/downloads.

## Offline Core overhead

`core_overhead.py` compares direct deterministic file work with a complete cold Core lifecycle: new database, Workspace, Role Task, Agent, appointment, Execution, `program(execution_id, token)`, actual artifact readback and public `complete_task()` to `done`. It bypasses no Role gates through legacy TaskManager completion and starts no native Runtime/model/network.

```bash
# Default plan creates no directory/platform state.
python benchmarks/core_overhead.py --output /private/new-core-overhead
# Measure host resources first; sample one batch/pair before permitted expansion.
python benchmarks/core_overhead.py --output /private/new-core-sample --batches 1 --pairs 1 --execute
# Default three batches × three pairs = 18 serial trials; no parallel/automatic expansion.
python benchmarks/core_overhead.py --output /private/new-core-measurement --execute
```

Output paths must be new and outside existing project roots, such as independent `/tmp` directories. Actual Workspace discovery may associate project subdirectories with parents; platform/project overlap rejects under existing policy, without fake Git markers or weaker discovery. Preserve `plan.json`, per-trial `result.json`, summary, project, SQLite and actual `answer.txt`. Failure writes `failure.json` with completed rows/current trial/actual error/unstarted count, without continuation, replay or fabricated summaries. Output directories/JSON use 0700/0600 and stay private.

Stdlib `perf_counter_ns()` measures alternating matched-pair order, reporting individual values, min/max/median and median paired overhead. Timing includes platform open/close/migration/full Role lifecycle, excluding Python startup/import/fixture preparation; it is not resident-request latency. GC remains normal; no system configuration changes. Follow [timeit noise/repetitions](https://docs.python.org/3/library/timeit.html) and [perf_counter_ns](https://docs.python.org/3/library/time.html#time.perf_counter_ns). Explain shared-host interference; medians/minima are not general guarantees.

Historical **2026-12-10** local fresh-package trial: Python 3.14.4, Ryzen 7 7435H/16 logical CPUs, nonidle host, 3 batches/9 matched pairs. Median direct 0.156 ms, cold Core 169.629 ms, paired overhead 169.533 ms; 18 artifacts independently read back and 9 Role Tasks `done`. An earlier local script produced these figures; the reusable tool is not falsely claimed as a new measurement. Raw trials remain private, not source distribution. No model/map/RAG/routing/Git/multi-Agent benefit was measured; these do not replace the full controlled acceptance below.

Regression: `python -m pytest tests/test_core_overhead.py -o addopts= -q`.

## Five basic and explicit collaborative variants

| Variant | Actual path | Excluded inference |
| --- | --- | --- |
| native | Same native Runtime Adapter start/wait, goal as initial prompt | Not a bare CLI without all adapter overhead |
| platform | Fresh Platform/Task/Run through Platform.run | Process exit is not Task acceptance |
| map | Scan that variant's copy, actual Context Engine injects map | Not semantic LLM understanding/general project benefit |
| memory | Explicit seeded shared knowledge reaches Runtime through actual retrieval | Candidates/seeded fixtures are not actual cross-session experience reuse |
| routing | execute_proposal → explicit binding → same Platform.run | No pools, canonical reorder or failure-driven upgrades |
| collaboration (explicit) | Two same-slice Tasks/separate Runs: delegate subgoal → host artifact acceptance → Task.complete/depend → coordinator consumes actual dependency | No native-success equivalence, forced Worker=Sub or parallel-throughput claim |
| full (explicit) | Map + seeded memory + two-stage adaptive routing + verified collaboration above | Not all-plugin/frontend/real-model production benefit |

API: `run_benchmark(cases, output, *, runtime, ..., execute=False, verifier=None)`. `BenchmarkCase` holds explicit files/knowledge. Trusted independent `verifier(case, workspace)` must return `Verification(true/false/null, evidence)` from actual goal artifacts, not Agent success/exit alone. Callbacks bound tests/external processes and never import acceptance code from untrusted projects/JSON. CLI supports byte-for-byte explicit `expected` files only, not arbitrary scorer imports.

Routing requires explicit `bindings` (CLI manifest uses run-adaptive RuntimeBinding JSON), optional public `profiles`. Plans preserve initial Runtime/model; changes are predeclared experimental treatments, not failure-driven. Binding timeouts cannot exceed experiment limits or carry PTY/different access. CLI imports no callable/executable and exposes no upgrade authorization. Deterministic host callbacks require trusted SDK bindings.

Each variant gets new independent workspace/state, without reading previous artifacts/shared legacy knowledge. **Directories are not OS sandboxes**: malicious same-user native programs may cross-read. Explicitly select appropriate OS isolation/fixed native configuration for hostile-code resistance, hidden-test privacy or strict reproducibility. This is not SWE-bench Verified or its images/data.

## Explicit local-vector ablation through SDK

Default `memory/full` measures seeded knowledge + SQLite FTS5, not BGE/Qdrant. Trusted `context_index_factory(path)` receives new per-memory/full `state/vector-index` paths. Seed first, pass actual IDs to `index(store, scope, record_ids)`, then build Run context through the same `Platform(context_index=...)`. Other variants neither construct nor consume indexes; samples never share knowledge stores.

```python
# Use SDK from the source root; prepare optional dependencies/trusted official ONNX locally, per docs/CONTEXT.md.
from benchmarks.runner import BenchmarkCase, run_benchmark
from praxismesh.vectors import BGEM3ONNXEmbedder, QdrantMemoryIndex

case = BenchmarkCase("region", "Find the region code and write answer.txt", {"input.txt": "region query"},
                     memories=("Explicit benchmark knowledge: the target region code is violet.",))

def local_index(path):
    return QdrantMemoryIndex(path, BGEM3ONNXEmbedder("/explicit/local/bge-m3-onnx", threads=2))

plan = run_benchmark([case], "/private/new-vector-experiment", runtime="codex",
                     variants=["memory"], context_index_factory=local_index)
# Default plan calls no local_index, loads no model, creates no directories and starts no Runtime.
# Add execute=True/independent verifier only with authorization; full also needs bindings/handoff_verifier.
```

Factories are trusted host code, never manifest imports/arbitrary CLI callables. Objects use existing `QdrantMemoryIndex` (`for_scope/index/close`). Factories clean unreturned resources after construction failure; after successful return, the runner closes on success/index/Runtime failure. Indexing must confirm every explicit ID. Index permission denial stops remaining variants without model launch. No weights/downloads, remote vector service or business knowledge reads.

`plan.memory_retrieval` records configuration; `result.vector_index` records requested indexing/actual receipts, **not successful query or benefit**. Context Engine reports actual prompt `retrieval.vector` available/degraded/FTS5 fallback. Indexed-but-degraded queries are not vector success. Retain/verify actual context and independent outcomes before matched comparisons. Two-dimensional deterministic embedding/synthetic Runtime tests establish connectivity only, not BGE quality/model benefit. Earlier FTS pilots do not become vector experiments retroactively.

## Two-stage collaboration and full combination

Original five variants/default `native/platform` stay unchanged. Select new variants explicitly with `--variant collaboration`/`--variant full`. Each plans **two** Runtime/program stages: `planned_attempts` counts variant samples; `planned_runs` counts all stages. All seven single-case variants require explicit `--max-runs 9`, never silent expansion from five. `native_invocations` counts verified launches, null when any launch is unknown. Program stages consume planned slots without pretending native launches; actual cost needs independent evidence.

Collaborative fixtures require a distinct `handoff_goal` and independent artifact acceptance:

```json
{
  "cases": [{
    "id": "two-stage",
    "goal": "Read input.txt and completed handoff.txt; write original text, one space and uppercase text to answer.txt without newline",
    "handoff_goal": "Only uppercase input.txt into handoff.txt; do not perform the overall task",
    "files": {"input.txt": "hello"},
    "handoff_expected": {"handoff.txt": "HELLO"},
    "expected": {"answer.txt": "hello HELLO"},
    "memories": ["Text conversion retains original characters only, without explanation."]
  }],
  "bindings": {"sub": {"runtime": "codex", "options": {"timeout": 120}}}
}
```

```bash
# Default plan accurately reports four stage runs, without native calls/file writes.
python benchmarks/runner.py collaboration.json --output /private/new-two-stage --runtime codex \
  --variant collaboration --variant full --max-runs 4 --timeout 120
# Add --execute only with actual data, quota and native authorization.
```

SDK adds `BenchmarkCase(..., handoff_goal=..., handoff_features=TaskFeatures(...))` and `run_benchmark(..., handoff_verifier=callback)`. Missing handoff features reuse case features, **not** role-hardcoded model tiers. Both full stages consume their own features/host bindings, with seeded memories required. Handoff callbacks independently read actual artifacts and return `Verification`, never native success alone. Plans call no callbacks; missing execution callbacks reject. CLI requires nonempty `handoff_expected` even at plan time and uses the same byte verifier, without code imports.

Only a verifiable successful first Run **and** true host artifact verification permit existing `Task.complete`, followed by `Task.depend` exporting at most 4000 characters of acceptance summary. Actual second-stage context consumes it. `delegate/progress` uses existing in-slice messages. Summaries stay data_only without permission escalation. CLI passes verified artifact paths, not hidden expected answers. Model-planned next stages/renamed retries are outside this entry point.

Failed/unknown/exceptional/invalid handoff verification prevents coordinator launch, leaves overall acceptance null and never fabricates source completion. Stage two still needs independent overall verifier; its completed Run only awaits acceptance. Preserve actual Runs/receipts/usage/durations/verification/unrun stages in `stages / handoff_verification / unrun_stages`. Sum reported costs only when every stage reports; actual cash cost stays null.

This compares fixed serial handoff plus implemented map/memory/routing, not another planner, parallel scheduler or proven experience benefit. It does not replay previously denied Git Integration work.

## Raw results and stopping

- `plan.json`: complete predeclared cases/variants, Runtime and limits, without invented scores.
- `CASE/VARIANT/workspace`: independent inputs/actual artifacts; `state`: native stdout/stderr/events and optional platform state.
- `CASE/VARIANT/result.json` and `attempts.jsonl`: measured duration, exits, errors, native facts, independent acceptance/provenance.
- `not-run.jsonl`: all remaining samples/variants not executed after denial, unknown launch or unverifiable logs; not zero-duration measurements and excluded from attempt aggregates.

Denial, unknown launch or unverifiable logs stop every remaining sample/variant: host-wide permission cannot be assumed for a different case. Retain artifacts/logs; do not rerun through another model/channel or rename denied business tasks, including Git Integration. Preserve nonzero exit and acceptance separately: verified goals may precede later process failure. Scorer errors leave goal_verified=null. Unrun/killed/interrupted cases never become predicted successes.

`cost_usd / human_interventions / knowledge_reuse` default null without independent observations, never invented zeros/token/candidate conversions. Native `total_cost_usd` stays separately in `observations.reported_cost_usd`, **not actual charges**. Preserve raw usage/receipts; mark oversized observations truncated while private logs retain originals. Success-cost comparisons need complete actual billing evidence, not fabricated subscription cash equivalents.

All durations use actual local monotonic time including fixture/platform setup and acceptance, with separate setup/execution_seconds. No automatic cross-process/source-state reconnect, old-output continuation or hidden retries. Small pilots prove no platform improvement; require matched multi-task/multiperiod controls and uncertainty.

## Reuse research and verification

- [Inspect Tasks](https://inspect.aisi.org.uk/tasks.html)/[Limits](https://inspect.aisi.org.uk/setting-limits.html): separate sample/solver/independent scorer, explicit time bounds and retained exceptional samples, without importing a full model framework to replace Runtime.
- [SWE-bench harness](https://github.com/SWE-bench/SWE-bench/blob/main/docs/reference/harness.md): independent initial environments, artifact acceptance/raw logs. Docker/full datasets exceed bounded local fixtures and are never downloaded automatically.
- pytest verifies actual synthetic-subprocess consumption, not model benchmark performance. No upstream source was copied.

```bash
python -m pytest tests/test_benchmark_runner.py tests/test_benchmark_metrics.py -q
```

## Summarize existing results

```bash
python benchmarks/summarize.py /path/to/reviewed-attempts.jsonl
python -m pytest -q tests/test_benchmark_metrics.py
```

The summarizer executes no Runtime/model and verifies no evidence authenticity. Actual experiments retain native permissions/costs/tool approvals; benchmark labels never bypass denials.

Each line is an actual attempt. This schema table is format guidance, not measurement records.

| Field | Contract |
| --- | --- |
| `variant` | Group, e.g. baseline/praxismesh; explain differing configurations |
| `task_id` | Same goal uses same ID across groups; no sensitive source/personal details |
| `attempt` | Positive integer from 1, unique within group/task |
| `goal_verified` | Explicit true/false/null; null means unverified, neither failure nor success |
| `acceptance_evidence` | Independent goal-evidence location/description for success; exits alone insufficient |
| `elapsed_seconds` | Finite nonnegative measured duration |
| `cost_usd` | Actual cost; null when unknown/unconvertible official usage, not 0 |
| `human_interventions` | Nonnegative integer, null when unrecorded |
| `process_exit_code` | Original integer/null, separate from acceptance |

Blank lines are ignored. Invalid JSON, duplicate attempts and evidence-free success exit 2. Review provenance; untrusted generated claims are not acceptance facts.

## Metric definitions

- Task Success Rate: tasks with independent success evidence in any attempt / input tasks. Unknown final acceptance makes aggregate rate null, reporting unknown_tasks.
- Cost per Successful Task: cost of all input attempts, failures included / successful tasks. Any unknown cost or no successes yields null.
- Time per Successful Task: sum of measured attempt durations / successful tasks, not parallel wall time/throughput.
- Human Interventions: sum across attempts, null if missing.
- Repeated Failure: a second consecutive explicitly failed attempt for one task counts; divide by all attempts for per-attempt rate. Unknown acceptance breaks failure streaks.
- Nonzero Process Exits: retain nonzero exits. Zero proves no goal completion; nonzero does not overwrite independent evidence.

`cost_complete` means supplied cost fields are known, not that receipts cover all history. The summarizer cannot detect omitted tasks, missing attempt numbers or discarded samples.

## Before real comparisons

1. Fix source version, task list, initial repository, independent acceptance, model/Runtime and permissions. Unfixed served model/account/usage/cost stays unknown, never alias-inferred.
2. Match tasks, permissions and budgets in separate clean copies. Never expose one group's artifacts to another, hide retries or retain successes only.
3. Measure bounded samples for resources/time/actual costs before expansion. Real model calls, paid fallback and production operations require corresponding authority.
4. Preserve actual errors, original exits, evidence, durations and official usage for every attempt, including failed/unknown. Killed means unfinished measurement, not predicted success.
5. Report coverage, repetitions, task difficulty and uncertainty. One sample proves no general benefit; no causal claim without matched controls.

Raw records remain in local state/private experiment directories. Never publish production sessions, accounts, keys or business data. This directory contains tools, contracts and synthetic tests only.
