# Scoped local MCP over stdio

`praxismesh.mcp_server` uses FastMCP from the official `modelcontextprotocol/python-sdk`, sharing Platform Workspace, Task, Run, Events and Memory rather than custom JSON-RPC or parallel state. The tested SDK version is `mcp==1.30.0`; optional dependency range is `mcp>=1.30,<2`. Core does not require MCP.

## Start

After explicitly installing the project’s `mcp` extra:

```bash
python -m praxismesh.mcp_server \
  --data-home /path/to/platform-state \
  --workspace-id wsp_SELECTED \
  --task-id task_SELECTED
```

stdio only: no HTTP/public listener or automatic Agent configuration changes. stdout is exclusively MCP protocol; errors/SDK diagnostics go to stderr, never tokens or ordinary stdout logs.

SDK callers can consume returned IDs:

```python
from praxismesh.sdk import Platform
from praxismesh.mcp_server import create_server

with Platform() as platform:
    workspace = platform.workspaces.attach("/path/to/project")
    home = platform.store.home

server = create_server(home, workspace_id=workspace.id)
server.run(transport="stdio")
```

Pass an existing Task ID to bind it; construction validates Workspace ownership. Scope is host startup configuration, not model-selectable tool input.

## Read-only by default

Always available:

- `workspace_get`: selected Workspace only, no project enumeration.
- `events_read`: selected Task’s events, or public Workspace events without a Task.
- `project_map_get`: persisted map; missing returns `missing`, without scans/models.
- `memory_search`: selected Workspace/global shared knowledge, marked `data_only`.
- `capabilities_get`: actual scope and execution flags.

Selecting a Task adds `task_get / runs_list / run_get / route_propose`; Runs must belong to it. `route_propose(features)` reuses pure recommendations and host public metadata, without Runtime startup, gateway queries or event writes, even if Runs already exist. Tools offer no arbitrary `task_id/workspace_id/scope/owner_id` query. Private Task/Session memory is excluded even where other native Context Engine uses support same-slice sharing.

Retrieved text remains data, not system instructions or permissions. Filtering serves configured trusted local MCP clients, **not OS isolation**: same-UID processes with filesystem access can read state outside these tools.

## Optional local vectors: trusted host CLI/SDK

`create_server(..., context_index=index)` shares the `Platform(context_index=...)` contract. Default is SQLite FTS5. The host explicitly writes/indexes authorized Memory IDs and closes the shared index only after stdio and actual execution threads stop; short-lived tool Platforms do not close it. Implementations must support reading/execution threads without sharing SQLite connections across threads. `QdrantMemoryIndex` supplies scoped queries; see [Context configuration](CONTEXT.md).

Trusted host CLI:

```bash
praxismesh --data-home /path/to/platform-state mcp \
  --workspace-id wsp_SELECTED \
  --context-model /path/to/trusted-bge-m3-onnx \
  --context-index /path/to/local-qdrant-index
```

The module entry accepts the same flags. Explicitly install `mcp,vectors,embeddings-onnx` extras; see model layout in [CONTEXT.md](CONTEXT.md). Supply both flags or neither. Invalid/missing model paths or dependencies fail before service creation, without downloading/fallback. Omission loads no optional model dependency. The CLI owns/closes the index on stdio shutdown and startup/runtime errors; stdout stays protocol-only.

Existing SDK `.index` or explicit API indexing is the data producer; MCP adds no memory-write tool. Local Qdrant is single-process-exclusive: do not share a directory between live API/MCP processes. Stop the prior owner normally before switching. Lock conflict stays failure—no copying data, new network service or bypass. This configures four-level Context, not organization five-level retrieval.

`memory_search` accepts only `query/limit`, never paths, index objects, models or credentials. It downloads no weights and performs no automatic embedding/generation. Startup and capabilities reporting perform no vector query; `context_index_configured` means an object was supplied, not that retrieval works.

Retrieval uses the same fixed-Workspace `Platform.context()`. Vector candidates undergo actual Context Engine scope/validity checks, never opening Task/Session-private memory because an index or Task exists. Preserve `records/data_only/scope`; `retrieval.vector` distinguishes unconfigured, available and FTS5 degradation honestly. Explicitly enabled Runs may use the index under their own legal context/native permissions without expanding read-only tool scope.

## Explicit execution

Only host startup `enable_execution=True` / `--enable-execution` plus an explicit Task registers `task_run / run_cancel`; default catalogs omit them.

`task_run` calls the same `Platform.run()`, native approvals, current configuration and Run state. No bypass flags, retries, cross-model replay, automatic acceptance or production/real-money authority. Calls may spend configured quota; task/resource authorization must already exist.

Execution threads create independent Platform/SQLite connections, leaving MCP responsive to reads/explicit cancellation. Cancel only the Runtime actually held by Platform, never a historical PID.

**JSON-RPC cancellation is not native Run cancellation.** A cancelled request/client wait may leave work running. Inspect Core state and explicitly `run_cancel(run_id)`. `capabilities_get.request_cancellation_stops_runtime=False` preserves this distinction. Request return/stdio disconnect is not proof of native termination; interruption must not redispatch.

There are no arbitrary plugin-install, long-term-memory-write, task-creation, Shell, permission-change or approval-grant tools.

## Adaptive execution through the same P3 service

A selected Task, explicit execution flag and nonempty host `routing_bindings` register `task_run_adaptive(features)`. It calls `Platform.run_adaptive()` once in a thread, with no new pool, scheduler or retry loop. `capabilities_get.adaptive_execution_enabled` reports actual registration.

```python
from praxismesh.orchestration import RuntimeBinding

server = create_server(
    home, workspace_id=workspace.id, task_id=task.id,
    enable_execution=True,
    routing_bindings={
        "sub": RuntimeBinding("codex", options={"timeout": 120}),
        # Configure super only with resource authorization; missing tiers never silently downgrade.
    },
)
```

A trusted host may instead supply JSON:

```json
{"sub":{"runtime":"codex","options":{"timeout":120}}}
```

```bash
praxismesh mcp --data-home /path/to/platform-state \
  --workspace-id wsp_SELECTED --task-id task_SELECTED \
  --routing-bindings /path/to/bindings.json --enable-execution
# Optionally add --routing-profiles /path/to/profiles.json for an existing public snapshot.
# python -m praxismesh.mcp_server accepts the same arguments.
```

Profiles are an ordered array of [public ModelProfile objects](ORCHESTRATION.md). Missing catalogs/prices stay unknown, never zero. Each host file is limited to 1 MiB and read into a fixed startup snapshot; supplying files does not enable execution. Bindings accept only `sub/super`; options allow `timeout/access/config/gateway_url/agent/account`. Integration options are existing explicit host choices, not configuration/credential imports or new pools. Reject executables, agent commands, callables and upgrade approvals.

Tool input describes requirements only:

```json
{"features":{"complexity":"low","risk":"low","required_capabilities":["code"]}}
```

- Models cannot override bindings, profiles, execution flags, Runtime options or upgrade approval. `allow_upgrade=False` is fixed; no callback imports from JSON.
- `features.history` is rejected even when empty. Model descriptions prove neither non-start nor replay authority.
- Adaptive dispatch requires the selected Task to have no Run. Existing blocked/unknown/started/denied/awaiting-acceptance Runs reject redispatch. Inspect `runs_list/run_get`, then use explicit authorized host recovery; do not delete history or change tier/complexity to replay.
- Same-service and same-data-home/Task MCP instances/processes share nonqueuing execution ownership. Concurrent calls fail immediately, not after the first completes. Re-read Core Runs inside the adaptive lock and retain it until dispatch returns. Reads/proposals/cancellation do not take this lock.
- Locks use `DATA_HOME/mcp-execution-locks/TASK_ID.lock` with URL-encoded filenames and separate POSIX flock, not `initialize.lock` or another Task database. The kernel releases locks on exit; empty files remain and must not be removed/replaced while services run. This coordinates MCP only, not a new global CLI/API authorization/idempotency protocol; hosts retain explicit ownership elsewhere.
- Bindings configure the adaptive tool, not a Runtime allowlist for existing `task_run` or an OS sandbox. Models must not use the ordinary entry to bypass denials/unknown outcomes.
- Return actual Runs, not acceptance. Preserve failure, unknown cost and awaiting-acceptance state. Budgets check public prices/token estimates, not provider billing hard limits.

Remove `--routing-bindings` to omit adaptive tools; remove `--enable-execution` for read-only mode. Keep existing Runs/artifacts.

## Verification

```bash
python -m pytest tests/test_mcp_server.py -q
```

Tests require the official SDK and explicitly skip if absent, without automatic installation. Official memory transport and real stdio `ClientSession` cover:

- Fixed Workspace/Task, cross-task rejection and private-memory exclusion.
- Default omission of execution tools and invalid startup configuration rejection.
- Actual shared Platform state, not a mocked second copy.
- Real Platform with synthetic Runtime/file output; Run completion remains separate from Task acceptance.
- Reads/cancellation during both execution entry points.
- Adaptive registration conditions, Sub/Super artifacts and same-service exclusive dispatch.
- Persisted blocked/unknown/awaiting-acceptance facts cannot be bypassed by model history/tier changes; proposals stay readable.
- Real stdio host JSON bindings, Runs/files, prelaunch invalid/oversized JSON rejection and stderr-only startup errors.

No real-model requests are made. These tests are not acceptance of every MCP client, model, production task or public deployment.

## Official references

- [Python SDK](https://github.com/modelcontextprotocol/python-sdk): use official `mcp`, not the similarly named third-party `fastmcp` package.
- [stdio ClientSession example](https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/examples/snippets/clients/stdio_client.py): protocol round trips, not function calls/HTTP 200 as integration proof.
- [Testing guide](https://py.sdk.modelcontextprotocol.io/v1/testing/): memory-transport catalogs, structured results and scope checks.

No SDK source was copied.
