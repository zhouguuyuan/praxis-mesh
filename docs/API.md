# Local workbench API

`praxismesh.server.create_app()` is a thin FastAPI adapter. Workspaces, Tasks, Runs, scanning and events all consume `praxismesh.sdk.Platform`, without another Runtime inference loop or takeover of native tool approvals.

## Start and connect

After installing the API extra from a wheel containing the built workbench, run `praxismesh serve`, open the displayed local address and enter the Bearer token from that terminal in Settings. Node/Vite is not required at runtime. Missing assets return 503 with preparation commands, not a blank success page. Only the fixed homepage/assets are public static resources, still checked for Host/Origin. API and terminal authentication remain unchanged.

With the API extra installed, construct the service directly:

```python
import uvicorn
from praxismesh.server import create_app

app = create_app()
print("Local workbench Bearer token:", app.state.access_token, flush=True)
uvicorn.run(app, host="127.0.0.1", port=8765)
```

Default state follows `PRAXISMESH_DATA_HOME`, without reading older deployment databases. `create_app(home=...)` selects independent state. Use one service process: cancellation targets only Runtimes actually started and held by that process, never historical database PIDs.

Every `/api/` HTTP request requires `Authorization: Bearer <token>`; browser WebSockets authenticate in their first frame below. Tokens never enter URLs, API responses or persistent browser storage. Settings retains them only in current-page memory. Random tokens change after restart unless explicitly supplied by the host. Never commit tokens or send them to external services.

The service rejects nonlocal Host, cross-site Origin and request bodies over 256 KiB. CORS is disabled by default. Vite preserves browser Origin; development must configure it explicitly, for example:

```python
app = create_app(allowed_origins=("http://127.0.0.1:5173",))
```

The development proxy defaults to local port 8765. `PRAXISMESH_API_TARGET` may select another local service, never an external host. There is no default public listener, tunnel or remote deployment.

## Endpoints

| Method and path | Input/result |
| --- | --- |
| GET `/api/workspaces` | `{workspaces: [...]}` |
| POST `/api/workspaces` | `{path, kind}`; temporary/persistent/external; register without moving source |
| GET `/api/tasks?workspace_id=...` | `{tasks: [...]}` |
| POST `/api/tasks` | `{workspace_id, goal, acceptance, context?, constraints?}`; acceptance must not be empty |
| GET `/api/tasks/{id}/runs` | `{runs: [...]}` |
| POST `/api/tasks/{id}/runs` | `{runtime, model?, timeout?, session_id?, access?, terminal?: false}`; execute once explicitly, without retries or arbitrary shell/executable-path arguments |
| POST `/api/runs/{id}/cancel` | Cancel only an active Runtime actually held by this process; missing handles fail rather than fabricate cancellation |
| POST `/api/tasks/{id}/complete` | `{evidence: {criterion: evidence_description}}`; exactly cover all criteria while Task awaits acceptance |
| GET `/api/runtimes` | Actual Runtime discovery/capabilities; file presence proves neither authentication nor model availability |
| GET `/api/workspaces/{id}/map` | Original project map; actionable 404 before scanning |
| GET `/api/workspaces/{id}/changes` | Read-only tracked-file state, up to 500 entries, explicit `truncated` and `untracked=not_enumerated`; unavailable/non-Git never reports clean |
| GET `/api/workspaces/{id}/changes/diff?path=...` | Bounded raw working-file difference against HEAD, `basis=raw_worktree_vs_head`, not merely unstaged diff; binary/truncated states explicit; no arbitrary repository, command or ref |
| POST `/api/workspaces/{id}/scan` | Deterministic read-only scan, persisted without model calls |
| GET `/api/events?workspace_id=...&task_id=...&after=0` | Scope-filtered `{events: [...]}` ordered by seq |
| GET `/api/events/stream?...` | Same-scope SSE with after cursor and idle heartbeat; once=true for bounded consumption tests |
| GET `/api/memory/search?workspace_id=...&q=...` | `{records: [...], retrieval: {vector: {status: ...}}}`; not_configured/available/degraded; public Global/Workspace memories only, all data_only |
| POST `/api/workspaces/{id}/memory/index` | `{record_ids: [...]}`; explicitly index 1–100 distinct valid current-Workspace records; unconfigured 409, model/index failure 503, SQLite text unchanged |
| POST `/api/workspaces/{id}/memory` | `{content, source, kind?}`; current Workspace only; knowledge/decision/experience/procedure |
| PATCH `/api/workspaces/{id}/memory/{memory_id}` | Explicit `content` or `source`; update supplied fields only, not kind/ownership/priority |
| POST `/api/workspaces/{id}/memory/{memory_id}/invalidate` | Explicitly invalidate a valid current-Workspace record; retain original database row, no permanent deletion |
| GET `/api/capabilities` | Platform declarations and actual API integration; unconnected management capabilities explicitly disabled |

Run POST is synchronous. Other threads can still consume actual SSE, query Runs and request cancellation. Browser disconnect does not cancel Runtime. HTTP completion, process exit or model turn end is not task-goal completion.

Task completion records explicit `caller_attestation`, not independent server verification of tests/business outcomes. Callers must provide actual verifiable artifacts/evidence; without evidence, keep awaiting acceptance.

## Workspace memory management

Memory lets users explicitly write sourced records, search then edit content/source, or invalidate after confirmation. Invalidation retains original rows and does not automatically restore them. All writes call ContextEngine; FTS and metadata-only events share the transaction. External updates refresh current searches through SSE. Content is limited to 64000 characters and source to 2000, also within HTTP's 256 KiB body cap. Records remain `data_only`; inputs accept no scope/owner/Task/Session/instruction-priority fields. Global records are searchable but read-only here. Mutations of other Workspace/Task/Session or invalidated records return generic 404 without leaking text.

References: [FastAPI PATCH/exclude_unset](https://fastapi.tiangolo.com/tutorial/body-updates/), [TanStack mutation invalidation](https://tanstack.com/query/latest/docs/framework/react/guides/mutations) and its [GitHub example](https://github.com/TanStack/query/blob/main/docs/framework/react/guides/optimistic-updates.md). Existing dependencies/platform state suffice; no SQLModel, second memory database or optimistic fabricated success records.

Reproduce with `python -m pytest tests/test_memory_api.py tests/test_context_event_api.py -q` and `npx playwright test tests/memory.spec.ts` in `apps/web`. Both use temporary local state without models.

## Isolation and boundaries

Each synchronous request creates, consumes and closes Platform in one thread. SSE opens short-lived connections per poll, without sharing SQLite connections across threads/yields. Workspace events broadcast no private Task events; a selected Task must belong to the same Workspace.

This is a local user's management API. Bearer holders can explicitly select tasks; it is not multitenant identity. Giving one management token to untrusted task slices does not establish strong isolation. Executor context derives from actual Runs, not client-claimed slice permissions. Third-party process OS isolation and remote business authorization remain separate boundaries.

Bottom activity output is read-only, showing `terminal.output` as raw base64 bytes. Task pages can explicitly opt into PTY when Runtime declares `terminal_opt_in`, then open that Run's native interactive terminal. Batch Runs cannot become shells. Production model configuration/public catalogs are not yet integrated into management UI. Requirement advice selects no service and grants no execution authority.

## Explicit headless semantic analysis

POST `/api/workspaces/{id}/map/understand` reuses CLI `map understand`'s `semantic_service`, not another model executor. Explicit `sub_runtime` and `super_runtime` are required; `sub_model`/`super_model` are optional. Default `execute=false` returns 403 without explicit execution: **no scan, Task/Run creation or Runtime data transfer**.

Explicit `execute=true` sends a bounded structural summary and platform-scoped reference context to selected Runtimes, potentially using external Providers and subscription/paid quota. The page neither reads nor packages extra source snippets. Inputs reject `source_snippets`, arbitrary `runtime_options`, executable paths, Sessions and callback imports.

- Default maximum is 2 Sub calls plus 1 Super. `max_sub_calls` must be an explicit integer 1–8; per-call `timeout` defaults to 60 seconds, maximum 300. Request summaries are capped at 8000 bytes, structured replies at 16000. Insufficient budgets remain partial/blocked/unknown, never fabricated complete understanding.
- Default `access=read-only` does not downgrade when native read-only is unsupported. Explicit `read-write` retains native permissions/approvals; prompt restrictions are not an OS sandbox.
- `refresh=false` reuses valid cache and original Task/Run references, without repeat calls or usage double-counting. Explicit refresh alone bypasses cache.
- Every actual model call enters unified Task/Run/Events. Valid structured output is not business acceptance; Task can remain awaiting_acceptance. UI shows requested models, actually reported models and each reference; missing reports stay unknown.
- Native denial/unknown/runtime errors persist and stop the analysis chain, without automatic retry or account/model switching. Closing the page does not cancel; request cancellation for the actual Run on its Task page.
- Concurrent map updates return 409 `semantic_conflict`, retaining this analysis document and Task/Run references without overwriting newer maps. UI rereads existing maps only, never reruns the model request.

The Project intelligence headless-analysis configuration is collapsed by default with no Runtime selected. Each execution needs a fresh data-transfer/quota confirmation. `tests/test_semantic_api.py` exercises the actual HTTP service; `apps/web/tests/semantic.spec.ts` uses actual subprocesses producing clearly synthetic structured output, not model-quality or production-Provider acceptance.

## Native terminal transport

GET `/api/tasks/{task_id}/runs/{run_id}/terminal` returns actual `terminal/active/read/send/resize` capabilities. The same-path WebSocket connects only to a registered PTY belonging to that Task, without implicitly creating processes. Host and Origin are checked and all URL queries reject. Send `{"type":"auth","token":"<current-local-token>","offset":0}` within five seconds; offset is a nonnegative byte position.

- `ready` returns current Run capabilities; ended logs are read-only, without input/resize.
- `output` includes base64 `data`, `offset/next_offset/eof`, passed to xterm's byte interface to preserve split UTF-8/non-UTF-8, without guessing reasoning or success receipts.
- Input frames use `{"type":"input","data":"...","encoding":"utf-8"}`, also supporting base64. `input_ack` reports requested/written/complete. Partial writes never automatically resend; UI stops input and reports them.
- Resize uses `{"type":"resize","rows":24,"cols":80}`, dimensions 1–1000, JSON text frames at most 64 KiB. CLI Uvicorn sets `ws_max_size=65536`; independent ASGI hosts must retain equivalent transport limits.
- UI sends at most 16 KiB per input, waiting for explicit ACK before new input; pending queue at most 64 KiB. Oversized input rejects entirely with a message, never silent truncation.
- Disconnect cleans transport only, without cancel/resume/replay of native Runs. Reopening replays the same Run's read-only log plus current active input capabilities, never reexecutes the task. `eof`, exit 0 and terminal closure are not Task acceptance.

`apps/web/tests/terminal.spec.ts` exercised an actual browser → Vite WS proxy → Uvicorn → SDK → temporary PTY echo program: bidirectional UTF-8, same-process replay after disconnect, mobile layout and no automatic task success on exit. This is not real Claude/Codex/OpenCode TUI or model-service acceptance.

## Workspace and map maintenance

- POST `/api/workspaces/{id}/status` accepts `{status: "active"|"idle"|"archived"}`. Undelivered Tasks block idle/archive; source remains unchanged.
- POST `/api/workspaces/{id}/recycle` accepts `{dry_run?: true}`, previewing by default. Explicit apply is limited to idle/archived temporary workspaces, removing derived maps/baselines only and preserving source, Git changes, tasks, logs, memories and artifacts.
- GET `/api/workspaces/{id}/cleanup` reads Smart Cleanup's persisted plan. POST `/api/workspaces/{id}/cleanup/schedule` defaults to `enabled=false,dry_run=true`, checking daily, with idle/archive/temporary-derived-map recycling at 1/7/30 days. Explicit positive intervals and monotonic nonnegative thresholds are accepted; internal maintenance Run identities and UI exemptions for arbitrary undelivered Tasks are not.
- GET `/api/workspaces/{id}/map/maintenance` returns actual latest generation time and persisted schedule. Freshness may remain unknown; execution_gate is always false.
- POST `/api/workspaces/{id}/map/schedule` accepts `{interval_seconds?: 3600, enabled?: false}`, reusing `project_scan` callback/queue, disabled by default. Duplicate creation fails without silent overwrite. Existing automation state endpoints enable/disable; explicit tick or CLI worker consumes. Periodic scanning calls no model and adds no separate background scanner/live watcher.

## Connected optional management

Plugin management reuses `PluginManager`, not direct registry access:

- GET `/api/plugins` returns install records/current Profile.
- POST `/api/plugins/install-directory` accepts `{path}`. POST `/api/plugins/install-github` accepts `{repository, revision, subdirectory?}` with full 40-character commit ID and optional safe relative subdirectory, rejecting parents/links. Installs remain disabled, without install scripts. GitHub installation is explicit network activity; this round did not verify actual downloads.
- POST `/api/plugins/{id}/enable` requires explicit `{granted_permissions: [...]}`; `/disable` needs no body. UI permissions are individually selected, never automatically granted from Manifest.
- GET `/api/plugins/{id}/versions` and POST `/api/plugins/{id}/version` with `{version}` support explicit switching. DELETE `/api/plugins/{id}` delegates only to the plugin's uninstall boundary.
- POST `/api/profile` accepts `{name, custom?}`. Minimal disables noncore plugins; blocked enabling returns actual requirements, not fabricated success.

Missing plugin dependencies return actionable 503. Third-party process plugins without an actual OS sandbox remain Unsupported, not run unconfined through UI.

Automation reuses `Platform.automation()`'s single `agent_task` callback:

- GET `/api/automation/jobs?workspace_id=...`; POST `/api/automation/jobs` accepts `{id, task, run, trigger, interval_seconds?, risk?}`. task uses Task input above; run uses Run input without Session, because every trigger creates a new Task.
- Jobs default to disabled. POST `/api/automation/jobs/{id}/state` uses explicit boolean `{enabled}`.
- POST `/api/automation/jobs/{id}/manual` with `{request_id}` queues idempotently, **without automatic execution**. GET `/api/automation/jobs/{id}/triggers` returns actual trigger states.
- POST `/api/automation/tick?limit=1` explicitly consumes at most one due/queued job globally, potentially calling actual Runtime. No background thread, resident scheduler or public Webhook listener exists. High risk stays blocked without actual domain authorization; no automatic business permissions.

`dispatched` means actual Task/Run exists, not goal completion. UI must not automatically replay in-flight unknown states after service crashes. Private trigger payloads must not enter public workspace events.

POST `/api/models/suggest` accepts complexity/risk/deterministic, required_capabilities, context_tokens/budget_usd and transport, calling existing `propose()`. It reads no production authentication, selects no accounts, changes no pools and sends no model requests. Its public catalog is currently empty: actual service model, cost and candidate matches stay unknown, without guessed pricing.

## Verification

- `tests/test_server.py`: actual ASGI/temporary SQLite, Bearer/Host/Origin/body limits, Workspace/Task/scan/map, public/private events, SSE and memory retrieval.
- `apps/web/tests/platform.spec.ts`: actual browser through Vite proxy to isolated local API, temporary project registration, task creation with acceptance criteria, scan and actual file display.
- `apps/web/tests/workbench.spec.ts`: explicitly synthetic HTTP fixtures, disconnection, chart switching, semantic inference versus static structure, mobile layout.

These tests call no real models or production gateway and establish no authorization/acceptance for paid models, remote environments or continuous scheduling. Dependency warnings/failures remain in test output.

References: official FastAPI [Security](https://fastapi.tiangolo.com/reference/security/) and [Advanced Dependencies](https://fastapi.tiangolo.com/advanced/advanced-dependencies/). Reuse routing, validation and StreamingResponse without another SSE executor. SQLite lifetime stays explicitly within its consumer thread, avoiding teardown-version assumptions.
