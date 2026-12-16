# Agent entry

PraxisMesh provides a platform-neutral CLI, SDK, and local API without requiring a particular agent client. See [CLAUDE.md](CLAUDE.md) for development boundaries. Deployment arguments, JSON contracts, and recovery procedures have one home in the [agent deployment guide](docs/AGENT_DEPLOYMENT.md).

## Install and run

Run this only when the current task authorizes dependency installation, local instance creation, and service startup. From the source root:

```bash
python3 scripts/bootstrap.py
```

This is a **foreground service**. Hold the process with the agent's long-running task or background terminal capability. Parse stdout JSON and wait for `status=ready`; stderr contains logs. `installed` with `--no-serve` does not establish service readiness. Process exit or one model response does not establish task acceptance.

A full source installation requires Linux, Python ≥3.11 with venv, stable Rust and Cargo, Node ≥22.12, and npm. With a trusted UI-inclusive wheel, use `--wheel /path/to/package.whl` without Node. For Core/API only, explicitly select `--api-only`. Orchestra is an independent project and optional marketplace integration described in [plugins](docs/PLUGINS.md); it is not installed with the platform. Personal integration may add `--client claude-code --client-home "$HOME"` to the same command (use `--client codex` for Codex). The producer installs the corresponding skill and supported hooks, preserves unrelated configuration, and loads on the next session. `client-home` is the user HOME or project root, not the `.claude` subdirectory. Refer to the deployment guide for directories, tokens, and health checks rather than maintaining duplicate installation steps.

## Modify source

```bash
python -m pip install -e '.[api,dev]'
python -m praxismesh --help
python -m pytest tests/test_bootstrap.py tests/test_serve_credentials.py tests/test_health_api.py -q
```

Run only relevant tests, in batches of at most three files, and measure resources before heavy work. Do not call real models, enable business execution, modify user settings, or switch existing services by default. Production authorization is separate from source changes.

- Both the product and Python package are named `praxismesh`. Call shared domain behavior through `Platform`; do not create CLI/API-specific state.
- The [README](README.md) introduces the product and entry points; [contributing](CONTRIBUTING.md) describes development; the [organization guide](docs/ORGANIZATION.md) defines Agent/Role/Task contracts.
- Native runtime permissions and approvals remain authoritative. This file does not grant cross-tool permission.
