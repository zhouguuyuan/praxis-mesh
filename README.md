# ![PraxisMesh](docs/images/wordmark.svg)

**Agents act. Roles persist. Humans decide.**

PraxisMesh is a local-first workbench for people and coding agents. Connect existing repositories, define tasks, choose how they run, and review the evidence before accepting the work.

[![CI](https://github.com/zhouguuyuan/praxis-mesh/actions/workflows/ci.yml/badge.svg)](https://github.com/zhouguuyuan/praxis-mesh/actions/workflows/ci.yml)
[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[Quick start](#quick-start) · [Python example](#a-task-that-outlives-a-session) · [Architecture](#how-it-fits-together) · [Usage guide](docs/usage.zh-CN.md) · [简体中文](README.zh-CN.md) · [Contributing](CONTRIBUTING.md)

An agent can finish a turn while a project still needs an owner. PraxisMesh separates the executing **Agent** from the enduring **Role**, so tasks, checkpoints, and shared knowledge can stay with the work rather than a single conversation. Humans retain decisions and authorization.

## From a task to a decision

Suppose a release checklist needs a second pass tomorrow. Attach the repository in place, write down what must pass, and leave the task with a [role](docs/ORGANIZATION.md). Another agent can pick up the checkpoint without reconstructing the project from a chat transcript.

| When you need to… | Use PraxisMesh to… |
| --- | --- |
| Find the relevant code | Explore the project map, search local memory and inspect changes in the selected workspace. |
| Choose how to run | Select a runtime explicitly. With a [connected model service](docs/GATEWAY_WORKBENCH.md), inspect active pools and reported quotas. Saving a candidate order does not publish it. |
| Share a machine | Managed jobs use a shared CPU and memory budget. A capacity reading is not a reservation. |
| Decide what passed | Compare run logs, events and reported costs with the task’s acceptance criteria. A finished process is not an accepted task. |

The CLI, Python SDK, [local API](docs/API.md) and MCP use the same platform services. You can create a task in code and review it in the browser.

## Why PraxisMesh?

- **Local by default.** Project data, sessions and memory stay on your machine by default. External runtimes and integrations have their own data boundaries.
- **Human approval.** Native tools retain their permission checks. Connecting a runtime does not grant new permissions.

This is a **development release**. Runtime adapters and synthetic tests do not establish production compatibility, model quality, or multi-agent productivity gains. See [platform status](docs/PLATFORM.md) and the [benchmark guide](benchmarks/README.md) for scope and reproducibility.

## Workbench preview

**[Integrated workbench preview](https://github.com/zhouguuyuan/praxis-mesh/tree/perf/local-cost-20261215)** · The development branch adds a unified overview, a desktop and mobile model routing view and a local capacity panel. These screens are not part of the default `main` build.

The overview puts recent tasks and runs next to available CPU and memory and the configured model pools. Open a run to inspect its log. Use **Ctrl / ⌘ + K** to switch pages, tasks or directories.

![PraxisMesh overview with recent tasks, run history, available capacity and model pools](docs/images/workbench-overview.png)

*Illustrative workspace with synthetic data, Chinese UI. [Open the mobile layout in light mode](docs/images/workbench-mobile.png).*

### Task explorer on `main`

Select a status in the chart to filter the task list. Each dot marks the number of tasks created that day in the selected workspace. Days without new tasks are blank. The timeline covers the last 14 local calendar days.

![Workspace task statuses, daily task creation and searchable task list](docs/images/console.png)

*Preview with synthetic data. [View the light theme](docs/images/console-alternate.png) · [Mobile layout](docs/images/console-mobile.png)*

<details>
<summary>Terminal lettering</summary>

Run `python3 -m praxismesh --help` in a wide UTF-8 terminal to see the wordmark. Redirected help stays plain.

```text
  ◇───◇───◇    PraxisMesh
  │ ╲ │ ╱ │    ──────────
  ◇───◇───◇    agent workbench
```

</details>

## Quick start

**Rust is required for rank fusion and embedding validation.** A compatible wheel includes the [native extension](native/README.md). To build from source, put stable [Rust and Cargo](https://rustup.rs/) and a C linker on `PATH` before installing. There is no separate kernel install or Python fallback.

### Explore Core without a model

Requires **Linux, Python 3.11+**, and SQLite with FTS5 support. Core has no third-party runtime dependencies.

```bash
git clone https://github.com/zhouguuyuan/praxis-mesh.git
cd praxis-mesh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install -e .
python3 -m praxismesh --help
python3 -m praxismesh workspace list
```

After installation, `--help` shows the CLI and `workspace list` lists workspaces in your selected local data directory. No model account is required for these commands. To attach a project, use `workspace attach /path/to/project --kind persistent`. See the [CLI walkthrough](docs/usage.zh-CN.md#quick-start).

### Open the workbench

For a complete source deployment, also install **Node.js 22.12+ and npm**, and ensure Python's `venv` module is available:

```bash
python3 scripts/bootstrap.py --open-browser
```

The bootstrap installs an isolated instance, builds the workbench, and holds the service in the foreground on a local port. Wait for the `ready` JSON, then use the opened browser or reported local address. Authentication material stays in private instance files. Default bootstrap does not change coding-client settings or call a model.

For an already running local instance, use `praxismesh open` instead of starting a second server. Use `Ctrl+C` to stop the foreground service. The [deployment guide](docs/AGENT_DEPLOYMENT.md) covers prerequisites, API-only installation, trusted UI wheels, instance paths, and failure recovery. Client skills and hooks are an [explicit optional installation](docs/CLIENT_INTEGRATION.md).

## A task that outlives a session

From the repository root, the SDK can create a persistent task without starting an agent:

```python
from praxismesh.sdk import Platform

with Platform() as platform:
    workspace = platform.workspaces.attach("/path/to/project", kind="persistent")
    task = platform.create_task(
        workspace.id,
        "Improve the getting-started guide",
        context="Keep the example aligned with the current CLI.",
        constraints=("Preserve existing uncommitted changes",),
        acceptance=("The documented example runs successfully",),
    )
    print(task.id)
```

Replace the project path with one you own. This records the task; execution is a separate, explicit step requiring an installed runtime, applicable permissions, and any spending approval. The [organization guide](docs/ORGANIZATION.md) explains roles, appointments, claims, checkpoints, inboxes, and memory.

## How it fits together

```text
Human direction → Role → Task → Explicit runtime execution
                    │              │
                    └── Knowledge, checkpoints, and events
                                   │
                    CLI · Python SDK · Local API · MCP
```

Core owns the shared state and contracts. Runtimes execute work; optional plugins extend capabilities. The [model scheduling adapter](https://github.com/zhouguuyuan/orchestra) and [SeatMux](https://github.com/zhouguuyuan/SeatMux) are separately maintained integrations with their own configuration, authentication, and deployment boundaries.

| Explore | Start here |
| --- | --- |
| The organizational model | [Philosophy](PHILOSOPHY.md) · [Organization](docs/ORGANIZATION.md) |
| Core services and workbench | [Platform](docs/PLATFORM.md) · [API](docs/API.md) |
| Context and project understanding | [Context](docs/CONTEXT.md) · [Project intelligence](docs/PROJECT_INTELLIGENCE.md) |
| Runtime contracts | [Runtime guide](praxismesh/runtime/README.md) |
| Plugins and recurring work | [Plugins](docs/PLUGINS.md) · [Automation](docs/AUTOMATION.md) |
| Migrate an existing installation | [Migration](docs/MIGRATION.md) |

## Trust and execution boundaries

Native runtime approvals remain authoritative. Workspace policies and plugin declarations are application-level controls, not OS-level sandboxes. Processes able to read the data directory are part of the trusted local host.

Attaching a workspace does not authorize business execution, paid fallback, production changes, or automatic data migration. Unknown runtime results remain unknown; a process exit alone is not proof of task success. Optional external services may send data off-machine when explicitly configured and used.

The package, import, and CLI are named `praxismesh`. Existing legacy data is left in place; use the migration guide rather than assuming an automatic import.

## Contribute

Improve an onboarding example, add a focused runtime fixture, or share a reproducible continuity problem. Start with [Contributing](CONTRIBUTING.md) and the [community guide](docs/community.md). [Open an issue](https://github.com/zhouguuyuan/praxis-mesh/issues/new/choose) with a minimal, sanitized reproduction rather than private project data or session logs.

## License

PraxisMesh-owned code is [MIT licensed](LICENSE). Dependencies and references retain their own licenses; see [third-party notices](THIRD_PARTY_NOTICES.md).
