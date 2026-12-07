# MachinePilot

A local-first maintenance console for Linux developers and self-hosters. Manage cleanup, repositories, backups, host health, services, files, dependencies and workspaces through one `mach` CLI and a Web UI.

[中文文档](README.md) · [Platform guide & SDK](docs/platform.md) · [Contributing](CONTRIBUTING.md)

## Start without AI credentials

Requires Linux, Python 3.12+, and working bubblewrap (`bwrap`) isolation to execute new resources. Node.js is only needed for frontend development; production assets are included.

```bash
git clone https://github.com/zhouguuyuan/MachinePilot.git
cd MachinePilot
python3 -m venv .venv
.venv/bin/python -m pip install '.[platform]'
.venv/bin/mach --home "$PWD/.work/demo" serve --port 18787 --no-scheduler
```

Open http://127.0.0.1:18787/. The Chinese UI guides you through enabling the health plugin, registering a disabled read-only resource, inspecting it, explicitly enabling it, previewing and executing a plan. No model call, managed-file write or business timer is enabled by this example.

The [Chinese quick start](README.md#快速开始) includes an equivalent CLI walkthrough. Use the same `--home` for every command. Press Ctrl+C to stop the demo server; history stays local. Source and release wheels are supported installation paths; this project is not currently published to PyPI.

## Boundaries

New resources are disabled by default. Content access, filesystem writes, network access, AI calls, service recovery and permanent deletion require separate authorization. Preview does not mean execution; cancellation is not rollback.

This is an early 0.3.0 release. New YAML Git `maintain` delegation is not implemented and is blocked; existing mature Git policies use their original owner. Real OpenCode, rootless Docker, cloud backup and paid-model integrations have not received complete live acceptance. Do not treat protocol fixtures as production guarantees. Some network adapters still assume a local proxy; see [network limitations](docs/platform.md#网络与代理).

## License

MachinePilot-owned code is [MIT licensed](LICENSE). Vendored Baton remains Apache-2.0; frontend dependencies retain their own licenses. See [third-party notices](THIRD_PARTY.md). Report vulnerabilities privately using [SECURITY.md](SECURITY.md).
