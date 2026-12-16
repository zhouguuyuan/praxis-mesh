# PraxisMesh development

This checkout is the canonical PraxisMesh source repository. The platform distribution, Python package and CLI are named `praxismesh`; the former `agentos` platform command and Python import are removed, not aliases. Versioned persisted schema identifiers are not package names and remain stable. GitHub is the upstream; user installations, including `~/.claude/AgentOS`, are deployment instances, never source authorities.

## Scope and boundaries

- `praxismesh/`: flat-layout, provider-neutral PraxisMesh Python package. Core uses Python, SQLite and the bundled Rust kernel. Source builds require Rust and Cargo; installed wheels do not. Use `python -m praxismesh` or the installed `praxismesh` command.
- `scripts/praxismesh`: optional source-checkout convenience launcher, separate from the package.
- The retired framework, its deployment script and repository-local governance skills are removed. Do not reintroduce a parallel organization core; historical schema identifiers remain stable data contracts.
- Orchestra is an independent Harness execution/resource-control project in its own `orchestra` repository. It provides an optional PraxisMesh integration, never bundled source, a core dependency or a builtin Runtime. `praxismesh/plugins/index.json` pins its marketplace snapshot; explicit deployment installs a private environment without importing plugin code into the platform. Its configuration producer and model pools remain separate.
- SeatMux is an external integration, not vendored into this repository.
- `apps/web/`: workbench source. API, CLI and MCP consume the same platform services.
- New platform state belongs under `PRAXISMESH_DATA_HOME` (default `$XDG_DATA_HOME/praxismesh` or `~/.local/share/praxismesh`); project configuration is `.praxismesh.toml`. Legacy `AGENTOS_HOME`, old platform state and deployment state stay separate and in place. Do not move or import them automatically; an existing platform database can be selected explicitly with `--data-home`.

## Non-negotiable rules

- Never import live provider configurations, credentials, ledgers, session transcripts, business data, downloaded vendor trees or old Git history from an installation.
- Do not change production routing, subscriptions, tool permissions, user settings, running services or business execution authorization as a side effect of source development.
- A process exit, model turn ending or test mock is not proof that the user's task succeeded. Persist actual errors and keep unsupported/unknown outcomes explicit.
- Native runtime permissions remain authoritative. Plugin declarations are not an OS sandbox. No silent paid fallback or permission bypass.
- Preserve user source, uncommitted changes and undelivered artifacts during garbage collection.
- Test in batches of at most three files; measure resources before heavy work. Use targeted tests, not repository-wide sweeps.

## Development

Install with `python -m pip install -e '.[api,dev]'`. See `README.md` and `docs/PLATFORM.md` for implemented entry points and measured status. Runtime execution and model calls require explicitly selected installed runtimes and retain their approval systems.

Do not claim planned integrations, untested production transitions or empirical benchmark gains are complete.
