# MachinePilot

**Give everyday Linux maintenance a plan, a permission boundary, and a history.**

A local-first maintenance workspace for developers and self-hosters, with one `mach` CLI and a shared Web console.

[![MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](pyproject.toml)

[Quick start](#quick-start) · [Capabilities](#eight-maintenance-tools-one-workspace) · [Platform guide](docs/platform.md) · [Contributing](CONTRIBUTING.md) · [简体中文](README.zh-CN.md)

MachinePilot brings cleanup, Git repositories, backups, host health, services, file organization, dependencies, and workspaces into one resource-based workflow. Deterministic policies handle execution; AI can help with onboarding, diagnosis, or review when you choose to enable it.

![MachinePilot onboarding: register a read-only resource, inspect it, and review a plan](docs/assets/console-onboarding.png)

*The Chinese-language console is shown in an isolated demo environment, with no private production resources. See the [mobile layout](docs/assets/console-mobile.png).*

## Why MachinePilot?

- **Preview before action.** Plans become invalid when relevant configuration, permissions, or file identities change.
- **Authorize each resource.** Newly registered resources start disabled. Content reads, writes, network access, AI calls, service restarts, and permanent deletion have separate permissions.
- **Start with no model credentials.** The read-only health walkthrough uses deterministic checks. Add model-backed assistance only where you need it.
- **Keep a shared local history.** CLI and Web use the same configuration, queue, execution history, and available undo records.

<a id="快速开始"></a>

## Quick start

Requires **Linux and Python 3.12+**. Executing new resources also requires working **bubblewrap (`bwrap`) and unprivileged namespaces**. Node.js is needed only for frontend development; production UI assets are included.

```bash
git clone --branch perf/local-cost-20261215 https://github.com/zhouguuyuan/praxis-mesh.git
cd praxis-mesh/packages/machinepilot
python3 -m venv .venv
.venv/bin/python -m pip install '.[platform]'
.venv/bin/mach --home "$PWD/.work/demo" serve --port 18787 --no-scheduler
```

Open **http://127.0.0.1:18787/**. In the overview:

1. Enable the health plugin and add a read-only health resource.
2. Open its details, discover the resource, and explicitly enable it.
3. Preview a plan, execute that plan, and inspect the result under activity.

This walkthrough makes no model call, writes no managed file, and enables no business timer. Press `Ctrl+C` to stop the demo; its configuration and history remain in `.work/demo`.

Prefer a terminal? Use the [equivalent CLI walkthrough](README.zh-CN.md#喜欢命令行) with the same `--home` directory. Choose either CLI registration or the Web wizard to avoid registering the same resource twice.

Install from source or a release wheel; the package is not currently published to PyPI. Persistent deployment and recovery are covered in the [deployment guide](docs/deployment.md).

## Eight maintenance tools, one workspace

| Tool | What it helps you do | Key boundary |
| --- | --- | --- |
| SmartClean | Preview cleanup, quarantine, archive, and undo supported actions | Quarantine retains disk usage; permanent cleanup is a separate operation |
| SmartGit | Review changes and apply established repository policies | New YAML `maintain` delegation is not implemented |
| SmartBackup | Back up with restic, inspect snapshots, and restore to a new directory | Requires restic and an authorized destination |
| SmartHealth | Monitor host metrics and thresholds; request optional diagnosis | Routine checks make no AI calls |
| SmartService | Inspect registered systemd user and rootless Compose services | Recovery requires explicit permissions and budgets |
| SmartOrganizer | Classify files and move them within authorized roots | Content access and AI egress are authorized separately |
| SmartDependency | Inspect dependencies and validate updates in candidate copies | Production environments are not replaced directly |
| SmartWorkspace | Discover projects, environments, worktrees, and ports | Suggested resources start disabled |

Each tool has its own schema and dependency checks. See the [platform guide and SDK](docs/platform.md) for resource examples, automation triggers, runtime configuration, and recovery boundaries.

## Scope and safety

MachinePilot is an **early 0.3.0 release**. Begin with recoverable test resources rather than production cleanup or updates. Cancellation is not rollback; available recovery depends on the operation.

Full live acceptance is still pending for OpenCode, rootless Docker, cloud restic, and paid-model combinations. Some network adapters retain local proxy assumptions; see [network limitations](docs/platform.md#网络与代理). Sandbox failures block execution rather than silently disabling isolation. Existing deployments should follow the [legacy and migration guide](docs/legacy.md).

## Contribute

Bring a reproducible maintenance problem, improve a resource example, or help make the first-run experience clearer. [Contributing](CONTRIBUTING.md) covers setup and targeted tests; the [community guide](docs/community.md) suggests small, verifiable starting points.

[Report a bug or suggest a feature](https://github.com/zhouguuyuan/praxis-mesh/issues/new/choose) with sanitized reproduction details. Report vulnerabilities privately using [SECURITY.md](SECURITY.md).

## License

MachinePilot-owned code is [MIT licensed](LICENSE). Baton retains Apache-2.0; other dependencies retain their respective licenses. See [third-party notices](THIRD_PARTY.md).
