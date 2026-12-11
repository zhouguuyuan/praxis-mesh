# PraxisMesh development

This checkout is the canonical PraxisMesh source repository. The `agentos` Python package, distribution name, legacy CLI and data paths remain compatibility interfaces. GitHub is the upstream; user installations, including `~/.claude/AgentOS`, are deployment instances, never source authorities.

## Scope and boundaries

- `src/agentos/`: provider-neutral AgentOS 2 platform. Core requires only Python and SQLite.
- `AgentOS/`: imported framework and opt-in legacy integrations. Do not make its governance a prerequisite for the platform.
- `llm_gateway/`: independently installable gateway, with its own configuration producer and model pools.
- SeatMux is an external integration, not vendored into this repository.
- `apps/web/`: workbench source. API, CLI and MCP consume the same platform services.
- New platform state belongs under `AGENTOS_DATA_HOME` (default `$XDG_DATA_HOME/agentos` or `~/.local/share/agentos`). Legacy `AGENTOS_HOME` and deployment state stay separate and in place.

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
