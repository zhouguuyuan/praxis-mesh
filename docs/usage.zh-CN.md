# PraxisMesh usage guide

[Project overview](../README.md) · [Contributing](../CONTRIBUTING.md)

Use the CLI, SDK or workbench to connect projects and keep tasks, responsibilities and knowledge across sessions. This guide covers detailed operations, compatibility and verification. Run commands from the source root or an environment with the CLI installed.

## Source layout

```text
PraxisMesh/
├── praxismesh/        # Platform Python package in a flat layout
│   └── plugins/       # Pinned marketplace index and lifecycle, not plugin implementations
├── apps/              # Workbench and other applications
├── tests/
├── docs/
├── scripts/           # Source launchers and explicit deployment tools
└── pyproject.toml
```

Use `python -m praxismesh` or the installed `praxismesh` command. [Orchestra](https://github.com/zhouguuyuan/orchestra) is an optional marketplace integration maintained in a separate MIT repository, with its own interfaces and deployment boundaries. Removing retired source does not uninstall old services or delete old data. See [client integration](CLIENT_INTEGRATION.md) for skill and optional Hook installation, upgrades, conflict handling and removal.

## One-command source deployment

Complete source deployment requires Linux, Python 3.11+ with `venv`, Rust and Cargo, Node.js 22.12+ and npm:

```bash
git clone https://github.com/zhouguuyuan/praxis-mesh.git
cd praxis-mesh
# Platform and workbench; local desktop sign-in without changing client settings
python3 scripts/bootstrap.py --open-browser
# Optional Claude Code skill and supported hooks; no gateway installation
python3 scripts/bootstrap.py --client claude-code --client-home "$HOME"
```

Bootstrap installs an isolated instance, builds the workbench and holds its foreground service on an available loopback port. It emits `ready` JSON only after authentication, database, homepage and any selected client integration succeed. Tokens go to private files, never logs. Client settings remain unchanged unless `--client` explicitly selects a safe merge into the chosen directory; existing permissions and unrelated hooks are preserved. The flow neither takes over existing services nor calls real models. Install Orchestra separately from the [marketplace](PLUGINS.md#orchestra-optional-plugin).

A trusted local UI-inclusive wheel can be selected with `--wheel` without requiring Node. Choose `--api-only` explicitly for Core/API only. [AGENTS.md](../AGENTS.md) is the agent discovery entry; the [deployment guide](AGENT_DEPLOYMENT.md) owns parameters, foreground process management, JSON contracts and recovery.

## Quick start

Core requires Linux, Python 3.11+ and SQLite with FTS5, with the Rust extension bundled in the wheel. Building from source requires stable Rust and Cargo.

```bash
# Global tool installation into an isolated environment
uv tool install .
# Or install into your own virtual environment
python -m pip install -e '.[dev,api,plugins]'

# After installation, use the Python interpreter in the same environment
python3 -m praxismesh --help
# From another directory, specify the actual source checkout path
python3 /path/to/PraxisMesh/scripts/praxismesh --help
```

From another project, use the globally installed `praxismesh`. State defaults to `$XDG_DATA_HOME/praxismesh` or `~/.local/share/praxismesh`, overridable with `PRAXISMESH_DATA_HOME` or `--data-home`. This is separate from legacy `AGENTOS_HOME`; old production instances are neither migrated nor modified automatically.

```bash
praxismesh workspace attach /path/to/project --kind persistent
praxismesh workspace list
# IDs come from the preceding JSON; the SDK can pass them directly
praxismesh map scan wsp_ID
praxismesh task create wsp_ID 'Fix the specified issue' --accept 'Relevant regressions pass'
praxismesh runtimes
# Explicit execution calls the configured native service and may consume its quota
praxismesh run task_ID --runtime claude-code
praxismesh task runs task_ID
praxismesh events wsp_ID --task-id task_ID
```

`Run succeeded` means a native success receipt was recognized; the Task enters `awaiting_acceptance`. Supply actual evidence for every criterion before `task complete --evidence evidence.json`. The platform records this as the caller’s acceptance claim, not independent verification or live business authorization. Exit code 0, nonempty text and `end_turn` alone do not establish task completion.

## Persistent project onboarding

```bash
# Register a persistent workspace and write discoverable usage notes without model calls
praxismesh workspace attach /path/to/project --kind persistent --onboard
# With execution and resource authorization, explicitly call one Agent for project-specific notes
praxismesh workspace attach /path/to/project --kind persistent --onboard --runtime codex
```

Basic onboarding creates a missing `docs/PRAXISMESH.md` and appends its link to `AGENTS.md`, preserving existing documents and configuration. The optional Agent task adds only `docs/PRAXISMESH_PROJECT.md`, with actual results tracked through Task/Run. Repeating onboarding never replays automatically; a file existing or a model ending is not goal acceptance. For registered projects, `workspace onboard wsp_ID` previews first and `--apply` writes. See [project onboarding](PROJECT_ONBOARDING.md) for parameters, boundaries, recovery and SDK usage.

## SDK: pass IDs directly

```python
from praxismesh.sdk import Platform

with Platform() as platform:
    workspace = platform.workspaces.attach('/path/to/project', kind='persistent')
    project_map = platform.scan(workspace.id)
    task = platform.create_task(
        workspace.id, 'Fix the specified issue',
        context='Change only the target module; leave production configuration unchanged',
        constraints=('Preserve existing uncommitted changes',),
        acceptance=('Targeted regressions pass',),
    )
    # Call only after task execution and resource use are authorized:
    # run = platform.run(task.id, 'claude-code')
```

CLI, API and MCP share `Platform` rather than creating separate task state. `platform.create_task()` gives new user work persistent role ownership; select an explicit role with `platform.organization.create_task()`. The lower-level `platform.tasks.create()` serves historical compatibility and operational tracking, not the default entry for new organizational work. Core imports no Provider, specific client, frontend or plugin implementation.

The organization layer separates executing Agent, enduring Role and dynamic Appointment. `platform.organization` manages assignments, task claims, checkpoints, inboxes and memory; `platform.organization_router()` supplies general human intake. Without a semantic parser, unresolved original input is retained without model calls by default. See the [complete local example and boundaries](ORGANIZATION.md).

## Configuration, Hooks and external resources

Configuration precedence is defaults → data-home `config.toml` → optional project `.praxismesh.toml` → explicit arguments. Only `runtime`, `model` and `timeout` are allowed. Project configuration cannot declare permissions, credentials, commands or deployment authorization. Basic capabilities work without configuration.

```toml
runtime = "claude-code"
timeout = 600
```

`praxismesh hook` accepts an explicit `cwd` in stdin JSON and registers a workspace. `--client claude-code` generates optional SessionStart context. It never reads transcripts or installs/modifies user Hook/settings automatically. Existing Hooks remain intact; ordinary projects require no governance setup.

```bash
# Use the native service directly, independently of a gateway
praxismesh run task_ID --runtime codex --access read-only
# Select an installed external executor explicitly; its system owns accounts, pool order, auth and retries
# Use the plugin-owned host entry only after marketplace installation and enablement
praxismesh run task_ID --runtime orchestra --gateway-config /path/to/providers.yaml
praxismesh run task_ID --runtime seatmux --seatmux-agent agy --model CONFIRMED_NATIVE_MODEL
# Optional isolation: no copying uncommitted changes or automatic disposal of dirty deliverables
praxismesh run task_ID --runtime claude-code --environment worktree --worktree-parent /path/to/isolated-worktrees
```

After marketplace deployment, `praxismesh orchestra on / off / status` and matching workbench buttons control the plugin without depending on its source directory. An explicit gateway path uses host-owned configuration without copying production contents into platform state. External adapters never add `--allow-tool` automatically or redispatch through another channel after failure. Unsupported capabilities are rejected explicitly.

## MCP

Install optional `.[mcp]` and run `praxismesh mcp --workspace-id wsp_ID` for an official-SDK stdio service. It is read-only and workspace-bound by default. `--task-id task_ID` allows that task’s runs without cross-slice memory reads. Execution/cancellation tools require both an explicitly selected Task and `--enable-execution`. Protocol cancellation does not itself cancel a native Run; persisted Run events establish actual cleanup. See [MCP usage](MCP.md).

## Workbench

A release wheel containing the built workbench needs only Python at runtime, without Node or asset downloads:

```bash
python -m pip install './praxismesh-2.0.0a1-py3-none-any.whl[api]'
praxismesh serve --port 8766 --open-browser
# For an existing service, use another local desktop terminal; no manual Bearer entry
praxismesh open
# Custom instances use the same --data-home as serve; open also accepts explicit --url / --token-file
```

The local launcher reads private credentials and establishes an eight-hour browser session through a one-use link valid for 60 seconds. The fragment is cleared before redemption; long-lived Bearer tokens never enter URLs, logs or browser storage. Reload retains the current tab session; after closing the tab or expiration, run `praxismesh open` again. Manual Bearer entry in Settings is an advanced fallback. On a headless host, omit `--open-browser`; authentication remains enabled and an unauthenticated homepage never reveals local credentials.

Source development can use a separate Vite server. Cross-port development uses the fallback Bearer in Settings; automatic sign-in is for the same-origin workbench.

```bash
python -m pip install -e '.[api]'
praxismesh serve --port 8766 --allow-origin http://127.0.0.1:5173
npm --prefix apps/web ci
PRAXISMESH_API_TARGET=http://127.0.0.1:8766 npm --prefix apps/web run dev -- --host 127.0.0.1
```

To package the workbench, run `npm --prefix apps/web ci` and `npm --prefix apps/web run build` in the selected isolated source candidate, then `python3 -I tools/prepare_web.py --dist apps/web/dist --package-root praxismesh`, followed by the normal wheel/sdist build. The preparation tool reads only the explicit dist and its parent project’s lockfile/installed runtime dependency LICENSE texts, never running Node or scripts from the input directory. Generated `praxismesh/_web/` stays out of Git. Unmarked same-name destinations are preserved; validation failures are reported before replacement. Release assets retain third-party licenses rather than relicensing dependencies under the project MIT license. Without a prepared bundle, the root responds `workbench_not_bundled` while API remains usable; arbitrary project files are never guessed from the current directory or exposed.

### Connect a project and create tasks

Choose **Connect directory**. Successful registration closes the dialog, selects project intelligence and performs one local read-only scan. The default module list excludes installations, standalone repositories and documentation audit snapshots. It writes no project instructions and calls no model. See [project onboarding](PROJECT_ONBOARDING.md).

The **Gateway** page edits Super/Sub candidate membership and order; the established publication process still applies running configuration. See [models and gateways](GATEWAY_WORKBENCH.md).

Choose **New task** to enter a goal, optional background, per-line constraints and acceptance criteria. Creation selects the task without executing a model. Failures retain input for manual correction/retry; task and run-record read errors have separate retry controls rather than appearing as empty lists.

A saved **Task definition** can be used as a **new task draft**. Only editable text is prefilled; confirmation creates an independent task without resuming an old Session or executing automatically. Drafts are isolated per workspace in page memory. Replacing a draft requires confirmation; reload or sign-out clears it. See [task draft fields and reuse boundaries](TASK_DRAFTS.md).

Search tasks by goal, ID or criteria, filter actual status and sort by creation time. Clearing empty filters preserves the selected task. Execution, cancellation and acceptance requests retain task-specific status/errors; switching tasks never writes an old response into a new task.

### Read logs and recover deliberately

**View raw logs** reads saved stdout/stderr in byte-offset chunks without opening PTY or rerunning work. Missing, empty and failed reads are distinct. Each request is bounded to 32 KiB; continue or restart manually. Switching tasks isolates output. Log content and EOF do not establish acceptance. See [SDK, authenticated API and troubleshooting](RUN_LOGS.md).

Failed or cancelled tasks may **Resume this Session** on supporting Runtimes, creating a new Run after confirmation. For records left running by a crashed host, confirm the original host stopped before **marking unknown** to release task state. This neither stops native processes nor replays work. See [recovery conditions and CLI/API equivalents](RUN_RECOVERY.md).

Page, workspace and task selection live in URL `page`/`workspace`/`task` parameters, preserving position across reload/history. Links contain no directory paths, task text or credentials and confer no authentication. Invalid workspace or mismatched task links report the problem rather than silently selecting another task. Light/dark theme preference stays in the local browser; switching still works when browser storage is disabled.

The workbench reads actual backend data, showing Unknown instead of fabricated sample costs or success rates. API binds loopback and validates Bearer/short session, Host and Origin. Web access never opens a public listener or changes native client authentication. Native PTY requires explicit selection; batch Runs never masquerade as interactive Shells, and terminal text is not a structured success receipt.

### Gateway view

**Gateway** shows a connected Orchestra service’s running pools, quota sources, current/recent calls and reported usage. It leaves routing, accounts and quota writes with the original console. Explicitly pass `--gateway-url http://127.0.0.1:8000` when starting the selected platform service to connect; by default no gateway requests, starts or restarts occur. Unknown, stale and unmetered quota never appears sufficient; failed sources never appear idle. See [gateway workbench](GATEWAY_WORKBENCH.md) for connection, redaction and verification scope.

## Safe cleanup

```bash
praxismesh workspace state wsp_ID idle
praxismesh workspace recycle wsp_ID             # dry-run
praxismesh workspace recycle wsp_ID --apply     # Rebuildable maps only
praxismesh workspace promote wsp_ID             # Convert to persistent workspace
praxismesh workspace maintain --dry-run         # Preview lifecycle maintenance
praxismesh workspace maintain                   # Explicit lifecycle maintenance
praxismesh workspace cleanup-schedule wsp_ID     # Disabled, preview-only schedule by default
praxismesh workspace cleanup-status wsp_ID
```

Cleanup preserves source files, Git changes, Run logs, Task records, memory and deliverables, and never cleans user directories. Undelivered tasks block reclamation. Persistent/external workspaces are not reclaimed automatically. Missing or stale maps do not block ordinary tasks.

## Collaboration, automation and plugins

`task message` stays within one slice. `task depend TARGET SOURCE SUMMARY` lets a Coordinator explicitly hand over necessary dependency summaries without reading or broadcasting private source-slice context. Only declared dependencies constrain startup. A legally accepted source deliverable releases dependent work without a fixed review chain.

```bash
praxismesh automation create job_ID wsp_ID --config job.json --trigger manual
praxismesh automation enable job_ID
praxismesh automation manual job_ID --request-id REQUEST_ID
praxismesh automation tick                    # Explicitly execute enabled tasks; may call models
praxismesh plugin install examples/plugin
praxismesh plugin list
praxismesh plugin profile Minimal            # Disable non-core plugins while keeping Core usable
```

Automation is disabled by default. Deduplication, dispatching, dispatch and user Task terminal states are separate. Crashed executions with unknown side effects are never replayed blindly. Configuration references only trusted registered capabilities; high-risk tasks still require actual domain authorization. Builtin ordinary `agent_task` grants no live-trading permission.

Plugin installation defaults to disabled; enablement requires explicit permissions and versions are not overwritten automatically. `plugin registry --index index.json` reads an index; `plugin install-index ID --index index.json` installs its pinned version; `plugin invoke ID EXTENSION --arguments args.json` calls an enabled extension. Executable plugins require a trusted host to explicitly inject Linux Bubblewrap/seccomp: CLI uses `plugin --process-sandbox …`, while API executes no third-party processes by default. Single-process JSON protocol, read-only snapshots and explicit Workspace authorization are supported; network, threads and multiprocessing remain Unsupported. [Plugin SDK](PLUGINS.md) owns the full Manifest, examples and limitations.

## Runtime and capability boundaries

- Claude Code, Codex and OpenCode reuse native CLIs without rewriting Harness behavior or injecting bypass flags.
- ACP uses optional `.[acp]` and the official SDK; explicitly supply an Agent. Permission requests remain denied and absent capabilities return Unsupported.
- Local, optional Worktree, SSH and Container execution are supported only within actually tested scope. Local SSH exit does not establish remote process cleanup.
- Recognized Claude/SeatMux receipts are separate from ordinary unknown results; unrecognized protocols stay Unknown.
- `praxismesh run TASK_ID --runtime codex --terminal` provides explicit POSIX PTY, requires a real TTY and cancels with `Ctrl-]`. SDK supports send/resize for an active Run in the same service and offset-based log replay. Batch/ACP lack terminal send; PTY exit 0 may still be Unknown.
- Workspace policy, task-slice filtering and plugin declarations are not OS-level sandboxes or permission boundaries between Unix users. Processes able to read the data directory under the same account are trusted hosts.
- Production model pools stay unchanged and paid fallback is never enabled implicitly. Native permissions, provider terms and actual financial/deployment authorization remain authoritative.

## Documentation

- [Organizational philosophy: Agents act. Roles persist. Humans decide.](../PHILOSOPHY.md)
- [Organization core: usage, migration and capability boundaries](ORGANIZATION.md)
- [Platform architecture and current scope](PLATFORM.md)
- [API](API.md) · [Runtime](../praxismesh/runtime/README.md)
- [Context](CONTEXT.md) · [Model requirements and routing](ORCHESTRATION.md)
- [Plugin SDK](PLUGINS.md) · [Automation](AUTOMATION.md)
- [Legacy source and deployment migration](MIGRATION.md)

## Verification

Run at most three test files per batch, rather than an unbounded sweep across a checkout containing old production framework code.

```bash
python3 -m pytest tests/test_core.py tests/test_receipts.py tests/test_platform.py -q
python3 -m pytest tests/test_server.py tests/test_context.py -q
python3 -m pytest tests/test_runtime.py tests/test_runtime_extensions.py -q
python3 -m pytest tests/test_intelligence.py tests/test_intelligence_models.py tests/test_plugins.py -q
```

Tests use temporary SQLite, real local subprocesses, synthetic native events and temporary Git repositories. Synthetic Agents establish platform integration, not real-model, subscription, SSH, Docker or production-task success. Dedicated benchmark documentation covers reproducible native comparisons and untested scope; unmeasured benefits remain unclaimed.

## Reuse and licensing research

- [Aider Repo Map](https://github.com/Aider-AI/aider/blob/main/aider/repomap.py): reference for symbols, dependencies and budgets, without importing a complete Agent.
- [Repomix](https://github.com/yamadashy/repomix): reference for compact projections and ignore boundaries, without packing entire projects into long-term memory.
- [Serena](https://github.com/oraios/serena): application GPL-3.0-or-later, SolidLSP MIT; design reference only, with no application code copied.
- [Tree-sitter](https://github.com/tree-sitter/py-tree-sitter): optional JS/TS AST via `.[intelligence]`, pinned to tested versions. Python AST is available offline by default. See [project intelligence](PROJECT_INTELLIGENCE.md).
- [ACP Python SDK](https://github.com/agentclientprotocol/python-sdk): reuse of the public protocol implementation instead of a custom JSON-RPC transport.

Owned source is [MIT licensed](../LICENSE); [third-party notices](../THIRD_PARTY_NOTICES.md) record dependency and reference boundaries. [Naming assessment](NAMING.md) found multiple AgentOS upstream projects, so neither uniqueness nor package reservation is claimed. Trademark clearance, complete dependency licensing/privacy review, official indexes and release publication require their own acceptance. GitHub source, commits, CI, GitHub Releases and package-index publication are separate measured outcomes; a local build proves none of the others.
