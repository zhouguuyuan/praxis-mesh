# Contributing

Help PraxisMesh make human-led Agent work continuous, observable and easy to control. The platform is a modular monolith: Agents act, Roles persist and humans decide. Reuse native Agent Runtimes and mature libraries rather than rebuilding inference loops or turning platform management into a prerequisite for ordinary work.

## Source ownership

- `praxismesh/`: platform core, services and CLI for the 2.0 architecture.
- `apps/web/`: React workbench consuming the same platform API, with no independent business state.
- `praxismesh/plugins/index.json`: pinned marketplace index. [Orchestra](https://github.com/zhouguuyuan/orchestra) is a separately maintained MIT project providing an optional platform integration.

Develop in this repository, verify changes, then deploy to an instance through its release process. Installed copies in user directories are deployment instances, not source authorities. Business-project or SeatMux rules do not confer global platform permissions.

## Development and verification

The root README owns installation and actual CLI entry points. For package naming, layout and focused Core checks:

```bash
python3 -m pytest tests/test_praxismesh_naming.py tests/test_core.py -q
```

The retired framework and its dedicated deployment, skills and tests have been removed from source. Source cleanup does not uninstall existing instances or delete user data.

For the frontend:

```bash
npm --prefix apps/web ci --ignore-scripts
npm --prefix apps/web test
npm --prefix apps/web run build
npm --prefix apps/web run dev
```

Browser tests use Playwright. Set `PRAXISMESH_BROWSER_EXECUTABLE` to an already installed Chromium or use the Playwright browser installation process. Never reuse personal browser sessions or credentials. Frontend fixtures establish frontend consumption, not real-model or platform-backend acceptance.

Choose tests for the actual changes, with at most three files per batch. Before heavy work, inspect CPU, available RAM, swap, load and disk. Run one heavy build/test job at a time instead of stacking builds or sweeping the whole repository.

## Contribution expectations

- Keep one source of truth per property. CLI, API, MCP and Web share domain services.
- Distinguish program operations, local model understanding and global model understanding. Role preferences are not tool permissions.
- Preserve actual failures, permission denials and unknown states. Exit code zero, a completed model turn or a vanished process does not establish task success.
- Keep accounts, tokens, live/candidate provider configuration, vaults, ledgers, sessions, business data, downloaded source trees and runtime logs out of Git.
- Record dependency provenance and licenses. Research alone is not integration; do not copy license-incompatible implementations.
- Describe actual changes, test commands and untested scope. Mark unverified models, remote environments and production loading explicitly.
- Before publication, run `python3 -I tools/check_public_source.py --history`. It checks candidate working-tree content and all locally reachable Git history, reporting locations without uploading content. See [public-source preparation](docs/PUBLISHING.md).

## Plugins and Runtimes

Start new integrations with public extension contracts and capability negotiation. Reject unsupported operations explicitly rather than silently simulating them. Plugin permission declarations are application-level controls; third-party execution requires explicit trust and actual process/tool boundaries.

Default operation enables no telemetry, project uploads or paid fallback, and leaves native client authentication and approvals under client control. Sensitive business actions, production switches, publication and user-data deletion retain their own authorization requirements.
