# Plugin guide

Plugins extend PraxisMesh through manifests, pinned snapshots, explicit permissions and versioned lifecycle operations. Declarative context, host-capability calls and sequential workflows have implemented consumption paths.

The host does not import Python modules from installed packages. Ordinary snapshot installation runs no `setup.py`, Hook or script. Process execution requires a trusted host to inject `BubblewrapSandbox`, pass a real isolation probe and grant permissions; the default CLI/API does not enable it.

**Deploy and enable** is a separate, explicit operation. After the user selects a pinned marketplace source and grants execution permissions, the host installs independent software into a plugin-owned Python environment and connects its external Runtime and user service. This environment **is not an OS sandbox**: the selected project and dependencies must be trusted. Manifest permissions never replace native approvals or business authorization. The bundled marketplace index is `praxismesh/plugins/index.json`; no separate index repository is required.

## Offline example

Install optional dependencies from the repository root:

```bash
python -m pip install -e '.[plugins]'
```

This example runs the bundled declarative template without network or model calls. Temporary state is removed on exit; user data is untouched.

```python
import asyncio
import tempfile
from pathlib import Path
from praxismesh.plugins import PluginManager

with tempfile.TemporaryDirectory(prefix="praxismesh-plugin-example-") as home:
    manager = PluginManager(home)
    manager.install_directory(Path("examples/plugin"))
    manager.enable("example.context")
    result = asyncio.run(manager.invoke(
        "example.context", "summary",
        {"workspace_name": "Example project", "task_goal": "Explain this module’s responsibilities"},
    ))
    print(result["result"]["content"])
    manager.disable("example.context")
    manager.uninstall("example.context")
    assert manager.list() == []
```

`invoke()` returns `plugin_id/version/extension_id`. Both the outer result and context result carry `instruction_priority="data_only"`; callers must not promote them to system instructions.

## Manifest

The package-root manifest is `praxismesh-plugin.toml`. See the [minimal example](../examples/plugin/praxismesh-plugin.toml). `Manifest.parse()` validates:

| Field | Requirement |
| --- | --- |
| `schema_version` | Integer `1` |
| `id` | Stable lowercase alphanumeric identifier with dot or hyphen segments |
| `name`, `description` | Bounded nonempty text |
| `version` | PEP 440 version, not a Git branch |
| `requires_praxismesh` | PEP 440 range, including native `packaging` prerelease semantics |
| `permissions` | Explicit known permissions; no wildcards |
| `profiles` | Labels from `developer/team/researcher/automation`, not authorization |
| `extensions` | 1–64 distinct entries with `id/point/kind` |

Extension points are `runtime`, `model_provider`, `context_provider`, `analyzer`, `workflow`, `trigger`, `tool`, `ui_extension` and `integration`. A declared point does not establish executor support. Query declarative support through `PluginSDK.support()` and actual host sandbox support through the `extensions` field of `PluginManager.get()/list()`.

Declarative extensions use `kind="declarative"`, a `handler` and JSON-compatible `config`, never `command`:

| Point | Handler | Behavior |
| --- | --- | --- |
| `context_provider` | `context.template` | Format explicit scalar arguments with `string.Template`; return attributed context data |
| `tool/integration/analyzer/trigger` | `capability.call` | Call an explicitly registered `HostServices` capability; missing capabilities return Unsupported, never shell fallback |
| `workflow` | `workflow.sequence` | Call 1–32 host-capability steps in order; propagate denial/error without retrying successors |

Process extensions use `kind="process"`, `command=["binary", "argument", ...]` and `process.execute`. Installation metadata alone grants no execution permission and proves no runtime acceptance.

## Permissions and host capabilities

Known permissions are `workspace.read`, `workspace.write`, `context.read`, `context.write`, `network`, `process.execute` and `ui.extend`.

Installation is disabled by default. `enable(id, granted_permissions=[...])` accepts only declared permissions; ungranted requests return `permission_required`. Capability calls require the manifest declaration, granted set and host capability requirements to agree. Host execution services still enforce native approvals, sensitive operations, spending and deployment authorization.

Trusted host code may register capabilities; never import callbacks automatically from installed packages:

```python
from praxismesh.plugins import HostServices

host = HostServices()

async def project_summary(arguments, invocation):
    # Call an existing service that validates workspace/task identity and real approvals.
    return {"requested_scope": arguments["scope"], "runtime_verified": False}

host.register("project.summary", project_summary,
              required_permissions=["workspace.read"])
```

Declare `handler="capability.call"` with `config={capability="project.summary", arguments={scope="src"}}`, and explicitly pass `host` when invoking. Missing host services never create a second task/Agent system.

`PluginSDK.register_handler(point, name, callback, required_permissions=...)` connects Core or trusted official modules to other points; it is not a third-party process-import interface. All arguments and results have JSON and size validation.

### Bind read-only platform capabilities

`praxismesh.plugins.platform_host.platform_host(platform, workspace_id=... | run_id=...)` reuses one Platform’s public services. Supply exactly one identity. A Run must exist; the platform derives its Task, Workspace, task slice and Session. Plugin arguments cannot override these identities. The binder reads no internal SQL, creates no Task/Run, scans nothing, executes no model and writes no memory. The host chooses the permitted scope and uses the binder on SQLite’s owning thread; never cache it as a shared authorization context across requests.

| Capability | Arguments | Permission | Result and boundary |
| --- | --- | --- | --- |
| `project.map` | Optional nonnegative `offset`, `limit` 1–10 (default 10) | `workspace.read` | Saved map status/time, model-understanding state and region summaries; missing maps return `status=missing` without scanning. Regions include stable IDs, paths, responsibilities and understanding state; paginate with `next_offset` |
| `context.search` | Required `query` of 1–400 characters; optional `limit` 1–10 (default 10) | `context.read` | Existing ContextEngine retrieval and optional index, preserving source/scope/validity/rank/vector degradation; no owner identities or complete history |
| `task.get` | No arguments; Run binding only | `context.read` | Current Run’s Task goal summary and real state; no arbitrary Task ID, acceptance change, private progress or full Context export |

Results are always `data_only`. UTF-8 limits: memory body/source 3072/1024 bytes, region responsibility/path 2048/1024 bytes, task goal 4096 bytes. Each truncation has its own `*_truncated` flag and never changes original content. Static observation, model inference and runtime verification remain distinct; absent map runtime-verification fields return `null`, not inferred success. Reads neither refresh maps nor alter Tasks. Discard the binder to stop access; disable/uninstall through the same Manager.

Run this source example from the repository root. It uses a new temporary project and state, no network and no Runtime; the flat package needs no `PYTHONPATH=src`:

```python
import asyncio
import tempfile
from pathlib import Path
from praxismesh.sdk import Platform
from praxismesh.plugins import PluginManager
from praxismesh.plugins.platform_host import platform_host

with tempfile.TemporaryDirectory(prefix="praxismesh-platform-plugin-") as temporary:
    home = Path(temporary)
    project = home / "project"
    project.mkdir()
    (project / "main.py").write_text("def hello():\n    return 1\n")
    with Platform(home / "state") as platform:
        workspace = platform.workspaces.attach(project)
        platform.scan(workspace.id)
        engine = platform.context(workspace_id=workspace.id)
        engine.write(engine.workspace_scope(workspace.id),
                     "Example knowledge: maps are static observations", source="example")
        manager = PluginManager(home / "state")
        manager.install_directory(Path("examples/platform-plugin"))
        manager.enable("example.platform",
                       granted_permissions=["workspace.read", "context.read"])
        result = asyncio.run(manager.invoke(
            "example.platform", "overview",
            host=platform_host(platform, workspace_id=workspace.id),
        ))
        assert result["result"]["steps"][0]["status"] == "complete"
        assert result["result"]["steps"][1]["records"][0]["source"] == "example"
        print("Map and memory read through the same platform services; no Runtime started")
```

Reproduce with `python -m pytest tests/test_plugin_platform_host.py -o addopts= -q`. This connects capability declarations to actual platform producers; it does not expose HostServices RPC, the database, shell, network, spending or task execution to third-party processes. Other extensions still require trusted explicit wiring.

The design adapts [Pluggy’s explicit registration API](https://pluggy.readthedocs.io/en/latest/api_reference.html) and [minimal example](https://github.com/pytest-dev/pluggy/blob/master/docs/examples/toy-example.py), reusing HostServices without adding Pluggy or automatic imports.

Workflows promise no transactional rollback. A later failure cannot erase effects already produced by a native service. The host owns Task/Run/Events and cancellation; plugins consume declarations without inventing task success or replaying failed operations.

## Isolated process extensions

A trusted host may explicitly provide the Linux single-process sandbox, reusing system `bubblewrap`, `prlimit` and `libseccomp.so.2`. The implementation installs no system packages/services and changes no system permissions. Missing tools, namespaces, seccomp or resource controls return `UnsupportedPlugin`, never an unisolated process.

```toml
[[extensions]]
id = "main"
point = "tool"
kind = "process"
command = ["/usr/bin/python3", "-I", "/plugin/worker.py"]
```

The manifest must also declare `permissions = ["process.execute"]`. `worker.py` executes inside isolation, never as a host import, and receives one JSON document on stdin:

```python
import json
import sys

request = json.load(sys.stdin)
print(json.dumps({"received": request["arguments"]}))
```

Trusted host wiring:

```python
import asyncio
from pathlib import Path
from praxismesh.plugins import PluginManager
from praxismesh.plugins.sandbox import BubblewrapSandbox, SandboxLimits

sandbox = BubblewrapSandbox(limits=SandboxLimits())
print(sandbox.support())  # Launches system true, not a plugin or model.
manager = PluginManager(sandbox=sandbox)
manager.install_directory(Path("path/to/plugin"))
manager.enable("example.process", granted_permissions=["process.execute"])
result = asyncio.run(manager.invoke("example.process", "main", {"goal": "Offline processing"}))
print(result["result"]["data"])
```

Default boundaries:

- Separate user/PID/network/IPC/UTS/mount namespaces; drop all capabilities, forbid further user namespaces, create a new session, terminate on parent exit and close unrelated descriptors.
- Read-only `/usr`, runtime libraries and `/plugin` snapshot; private `/proc`, minimal devices and bounded temporary storage. No host HOME, runtime state, credential environment, network proxy or host Python site configuration. The example interpreter uses `-I`.
- seccomp denies fork/clone/threads, new namespaces, sockets, ptrace, mounts and io_uring. At most one plugin process; thread-dependent environments such as Node are not claimed supported. No HostServices RPC by default.
- Defaults: 10 seconds wall time, 2 seconds CPU, 256 MiB address space, 64 KiB combined stdout/stderr, 1 MiB per file, 16 MiB temporary filesystem and 64 open descriptors; core dumps disabled. Address space is not RSS accounting, and Workspace writes are not an aggregate disk quota.
- stdout must be exactly one strict JSON object. Duplicate keys, NaN, multiple documents, nonzero exits or output overflow fail; stderr shares the output budget. No automatic retry. Cancellation, timeout and failure reclaim the actual process group and execution snapshot.

Process input includes `schema="agentos.plugin-process/1"`, `plugin_id/version/extension_id`, `arguments`, `workspace` and `workspace_access`. Default `workspace=null`. An explicit mount requires:

```python
# Both Manifest and enable require workspace.read; writes also require workspace.write.
result = await manager.invoke(
    "example.process", "main", {"goal": "Analyze"},
    workspace=Path("/explicit/project"), workspace_access="read-only",
)
```

Only existing non-symlink directories are accepted. Components are opened with `O_NOFOLLOW`, pinned by directory handles and mounted through bubblewrap `--ro-bind-fd/--bind-fd`, preventing replacement after validation. Mount handles are not passed to plugins. Reject system directories, the whole HOME, its ancestors and any ancestor/descendant overlap with platform data. A distinct project inside HOME may be explicitly authorized. Mounted contents are within the authorized read scope; the sandbox does not discover and hide every project secret. Never authorize sensitive projects for untrusted plugins. `read-write` grants real file writes, not spending, deployment or business authorization. This version provides no network; process plugins requesting `network` are unsupported rather than sharing host networking.

Disable, change Profile or remove the host’s `sandbox=` injection to prevent future execution. Cancel active calls explicitly through their asyncio Tasks. Removing sandbox wiring does not delete original plugin source or Workspace deliverables.

## Installation, versions and rollback

The public lifecycle entry point is `praxismesh.plugins.PluginManager`; CLI/API call these methods rather than reading internal tables:

- `install_directory(path, expected_id=None, expected_version=None)`: copy a budgeted local snapshot, leaving source unchanged.
- `install_github(repository, revision, subdirectory=None, ...)`: require `owner/repository` and a full 40-character commit; reject branches and movable tags. Root is the default; an explicit `subdirectory="examples/plugin"` selects a monorepo package and remains in provenance.
- `versions(id)`, `select_version(id, version)`: list/select installed versions.
- `enable(id, granted_permissions=...)`, `disable(id)`, `get(id)`, `list()`.
- `uninstall(id)`: remove registration and ownership-checked platform snapshots, retaining original local directories.

Same-version overwrite is rejected. Installing a new version does not select it. Explicit selection keeps the plugin disabled when new permissions are ungranted or execution unsupported; it never expands permissions. Roll back with the same `select_version()` without rebuilding the source. `disable()` blocks future calls, not operations already inside host services; those follow the host’s Task/Run lifecycle.

State lives under `<platform-data-root>/plugins/`, using `PRAXISMESH_DATA_HOME`, `XDG_DATA_HOME/praxismesh` or `~/.local/share/praxismesh`. The service owns snapshots, registration and download staging; source projects, credentials and old production installs are not imported.

### GitHub download boundaries

Archives come only from `codeload.github.com` with a generic User-Agent and no user identity/authentication. Extract each download into a new empty directory; never launch an interpreter from it. Local proxy default: `http://127.0.0.1:7890`. Remote execution hosts explicitly pass `network_proxy=None` for direct access.

`PackageLimits` bounds downloads, gzip expansion, entry count, individual and aggregate sizes. Reject absolute/traversal paths, links, devices, FIFOs, sparse members, duplicates, topology conflicts and multiple roots; never use `extractall()`. A pinned commit establishes provenance, not a security audit or execution grant.

`subdirectory` is a strict relative POSIX directory, not a URL fragment. Reject absolute paths, empty components, `.`, `..`, backslashes, control characters and URL-encoded/separator characters. Traverse with `O_NOFOLLOW`. Registry-bound paths cannot be overridden by `install_from_registry()` callers.

Root installation inspects at most 512 archive members. Subdirectory installation may inspect `max_archive_entries=4096` headers, writes only the selected package and retains its 512-member limit. Both retain defaults of 8 MiB download, 20 MiB expanded tar, 2 MiB per selected file, 16 MiB package total and depth 24. Unselected entries are not executed/written, but their paths, types, links, duplicates and topology are still checked; dangerous external entries reject installation. No automatic download retries; installation only parses metadata and copies snapshots, never archive setup scripts.

## Orchestra optional plugin

[Orchestra](https://github.com/zhouguuyuan/orchestra) is an independent MIT project for native Harness execution policy, dispatch and resource scheduling, including Gateway capabilities. It carries `praxismesh-plugin.toml`, bounded `praxismesh-deployment.toml` and optional SDK adaptation. PraxisMesh maintains a pinned source index and generic deployment protocol.

In the workbench Extensions page, select Orchestra, inspect its source/permissions and choose **Deploy and enable**. This creates a plugin-owned venv, installs pinned source and dependencies, generates independent blank configuration, registers a Runtime on the same Task/Run/Events and starts its local user service. Existing production configuration, accounts, services and client settings are not adopted. Ready software without authentication reports `installed_unconfigured`; HTTP health is not model-task success.

Equivalent CLI, from the repository root:

```bash
praxismesh plugin deploy-index orchestra --index praxismesh/plugins/index.json \
  --grant network --grant process.execute --grant workspace.read --grant workspace.write
praxismesh orchestra status
praxismesh orchestra on
praxismesh orchestra off
# Deployment supplies private configuration and endpoint; no manual Runtime registration.
praxismesh run task_ID --runtime orchestra
```

The workbench also offers service enable/disable, status refresh and console access. Only the registered systemd unit is controlled. Disabling blocks new execution; uninstall stops the owned service while preserving its private environment, configuration and logs. Running tasks require native Run cancellation; disabling registration does not prove process termination.

Ordinary `plugin install-index` and local/GitHub snapshot installation remain data-only and disabled, even when a deployment descriptor exists. Deployment failures retain private logs without retry or directory takeover. Only source is commit-pinned; package-index dependency resolution is not a locked dependency closure.

### Per-run execution targets and parameters

After choosing a Runtime, the task page accepts an optional model/alias and timeout (positive, at most 86400 seconds) for this Run only. Blank values retain project/Runtime defaults. Changing task, Runtime or connection clears these overrides. Native approvals, costs and task acceptance remain with their respective entry points.

For Orchestra 0.1.3+, the model field becomes an **execution target ID** selector. The workbench requires explicit selection of `task_supported=true` and `available=true`; availability establishes local executor/wiring prerequisites, not authentication, quota, native permissions, upstream health or generation success. Native-session-only targets without Sub support stay unavailable. If no target is available, open the console from Extensions and publish through Orchestra’s established process. Candidates are not runtime configuration. Read failures never auto-select targets, retry tasks or switch gateways.

`GET /api/plugins/orchestra/execution-targets` contacts only the enabled deployment’s `service_state.url` in this data-home. It ignores independent `--gateway-url`, scans no accounts/configuration/authentication and imports no plugin code. The bounded local read of `GET /v1/execution-targets` uses no proxy, credential forwarding or redirects. Return only running-catalog public fields, never account references, paths or raw upstream errors. Older plugins receive an explicit upgrade message. Execution uses the same deployment record, not existing production services.

A blank initial setup may return an empty catalog without making the configuration executable. Without explicit configuration, `orchestra targets` discovers local native entry points as `source=unconfigured`, scanning no accounts or old gateways. Explicit `--config` still requires valid complete configuration; blank YAML is rejected without invented canonical targets.

CLI/SDK behavior is unchanged:

```bash
praxismesh run task_ID --runtime orchestra --model TARGET_ID --timeout 120
```

`TARGET_ID` comes from the configured catalog, not a model name. Omitting `--model` retains project defaults and Orchestra’s existing pool semantics, without claiming they were verified by the workbench. Regression tests cover API-to-synthetic-process ID/timeout delivery and defaults; synthetic receipts are not real-model acceptance.

Reference: [OpenCode’s separation of catalogs and per-session model selection](https://opencode.ai/docs/build/api), including its [server contract](https://github.com/anomalyco/opencode/blob/dev/services/site/src/docs/v1/content/server.mdx). No OpenCode runtime dependency or provider/account configuration is copied.

### Gateway-free native tasks and executor-only installation

With `[runtime.native]` in the deployment descriptor, each plugin Run may select `managed` configured-target dispatch or `native` execution. The platform index declares only `claude-native` and `claude-official`; independent upstream channels do not automatically expand support. Older descriptors receive an upgrade prompt, not invented capability.

Select executor-only installation to avoid starting a service. API: `POST /api/plugins/orchestra/deploy` with `start_service:false`.

```bash
praxismesh plugin deploy-index orchestra --index praxismesh/plugins/index.json \
  --no-service --grant network --grant process.execute --grant workspace.read --grant workspace.write
praxismesh run task_ID --runtime orchestra --execution-mode native --channel claude-native --timeout 120
# MODEL_NAME overrides this native call; it is not a managed target ID.
praxismesh run task_ID --runtime orchestra --execution-mode native --channel claude-official \
  --model MODEL_NAME --timeout 120
```

Native mode needs no Gateway YAML, pool or HTTP service, even if private plugin configuration was removed. It directly invokes declared `python -I -m ... task` in the deployment environment, passes the task over stdin and reuses Task/Run/Events, cancellation, timeout, receipt classification and human deliverable acceptance. It adds no inference loop or permission flags and never replays across channels/accounts. Explicit `--gateway-config/--gateway-url` is rejected, not silently ignored. Executor-only installation does not stop an existing plugin service; upgrades/rollback retain its previous start state and never take over production gateways.

The workbench requires an explicit native channel. A blank model preserves the native client default, never an old managed target ID from a project/Agent. Mode/channel changes clear the per-run model. Native timeouts are 1–3600 seconds and may be tightened by Orchestra policy. Out-of-range project defaults require an explicit legal override rather than automatic clipping. `claude-native` retains client connectivity/authentication; Orchestra owns this call’s official routing/default model for `claude-official`, without platform edits to host settings.

`GET /api/plugins/orchestra/native-channels` uses bounded read-only CLI discovery in the deployed environment: no configuration, Gateway HTTP, login, account scans or models. Budget: 5 seconds and 1 MiB combined stdout/stderr. Private diagnostics go to deployment `native-catalog.log`. Only declared channels are projected; `available` establishes local CLI prerequisites, not authorization or model acceptance. SDK execution is not gated by this catalog; native input/policy checks still apply. Unverified authentication/generation stay `false`; served model/account stay `null`.

Every plugin Run stores requested `mode/channel/requested_model` in `result.execution`, including in-flight, failed, denied, timed-out and cancelled runs. These are requests, not claims of actual served models. Receipts remain in `result.receipt`; native turn success does not complete the Task. Synthetic/browser tests verify wiring only. Return to managed mode explicitly without deleting environments or changing default routing.

### Explicit upgrade and rollback

The marketplace shows deployed and indexed versions. Upgrade reconfirms all four permissions and checks the confirmed version/full commit; a changed index requires refresh, never source substitution. Install and validate a new private venv before stopping the old service. Only then stop, select and health-check the new version. Previously stopped services remain stopped and disabled plugins remain disabled; no unrelated service takeover or business-task replay.

Reuse the current plugin configuration path, never production config/authentication. Each version has independent runtime state and ledger; no old-ledger migration. Retain old environments, ledgers and logs. Switching interrupts the owned service and needs an appropriate maintenance window; confirm in-flight native outcomes separately. On failure, confirm the new version stopped before restoring old selection and the previously permitted service state. Uncertain stop/restore reports `rollback_failed`, never false recovery, concurrent versions or automatic retry.

Executor-only switching may tolerate missing Gateway config only when both versions declare native tasks and the old service is actually stopped. Keep its existing path and missing state; create no replacement YAML, start no service and import no other instance configuration. If the old managed service runs, or either version lacks native support, restore config first—or explicitly stop the old service when both support native execution. Do not stop an unrecoverable service merely to switch. Links (including broken links), directories, out-of-bounds paths and deployment ownership/descriptor drift remain rejected. File presence does not establish executable configuration or authentication.

The CLI obtains targets from the pinned index without manual SHA copying:

```python
import json, subprocess
from pathlib import Path
index = Path('praxismesh/plugins/index.json')
entry = next(row for row in json.loads(index.read_text())['plugins'] if row['id'] == 'orchestra')
subprocess.run(['praxismesh', 'plugin', 'upgrade-index', entry['id'], '--index', str(index),
                '--version', entry['version'], '--revision', entry['revision'],
                '--grant', 'network', '--grant', 'process.execute',
                '--grant', 'workspace.read', '--grant', 'workspace.write'], check=True)
```

Select an already deployed old version without downloads/reinstallation, retaining current config and that version’s ledger:

```bash
praxismesh plugin activate-version orchestra 0.1.1 \
  --grant network --grant process.execute --grant workspace.read --grant workspace.write
```

After switching, the workbench offers rollback. APIs: `POST /api/plugins/{id}/upgrade` (`version/revision/granted_permissions`) and `/activate` (`version/granted_permissions`). Deployed plugins cannot bypass service lifecycle through raw `select_version`; ordinary undeployed selection is unchanged. Deploy/upgrade/rollback/service controls share the existing deployment lock and reject busy operations without another queue/database.

References: [uv isolated tools/upgrades](https://docs.astral.sh/uv/concepts/tools/), [uv usage](https://github.com/astral-sh/uv/blob/main/docs/guides/tools.md) and [pipx pinning](https://pipx.pypa.io/stable/how-to/pin-packages.html). Reuse snapshots, venvs and the registry, without another package manager or in-place upgrades of an active environment.

## Registry and profiles

`Registry` reads `agentos.plugin-index/1` JSON with `id/repository/revision/version/description`. Optional `subdirectory` binds a package path; omission still means root, without fabricated response fields. `install_from_registry()` uses the same installer and validates manifest ID/version against the index; callers cannot override its path. Index entries are not trust endorsements, permissions or spending approvals.

```bash
python -m praxismesh plugin registry --index /explicit/index.json
python -m praxismesh plugin install-index example.context --index /explicit/index.json
python -m praxismesh plugin enable example.context
python -m praxismesh plugin invoke example.context summary --arguments /explicit/arguments.json
```

`arguments.json` is explicit input; the example template requires `workspace_name` and `task_goal`. Revisions must be real selected full commits, never future hashes or movable branches. Installation does not enable automatically. SDK subdirectory selection:

```python
# Use an explicitly selected real repository/revision, not a fabricated official release.
manager.install_github(repository, revision, subdirectory="examples/plugin")
```

CLI platform capabilities require `plugin invoke ... --platform-context` and exactly one of `--workspace-id` or `--run-id`. Workspace binding exposes public Global/Workspace context; a real Run derives Task/slice/Session. Without the flag there are no HostServices; `--run-id` alone is rejected and JSON arguments cannot override identity. `--access read-write` does not make these three read-only capabilities writable.

From the repository root, this real CLI example obtains its Workspace ID from output and uses only temporary state:

```python
import json
from pathlib import Path
import subprocess
import tempfile

with tempfile.TemporaryDirectory(prefix="praxismesh-plugin-cli-") as temporary:
    home = Path(temporary)
    project = home / "project"
    project.mkdir()
    (project / "main.py").write_text("def hello():\n    return 1\n")
    def cli(*arguments):
        result = subprocess.run(["python3", "-m", "praxismesh", "--data-home", str(home / "state"), *arguments],
                                check=True, capture_output=True, text=True)
        return json.loads(result.stdout)
    workspace = cli("workspace", "attach", str(project))
    cli("map", "scan", workspace["id"])
    cli("memory", "write", workspace["id"], "Example knowledge: maps are static observations", "--source", "example")
    cli("plugin", "install", "examples/platform-plugin")
    cli("plugin", "enable", "example.platform", "--grant", "workspace.read", "--grant", "context.read")
    arguments = home / "arguments.json"
    arguments.write_text("{}")
    result = cli("plugin", "invoke", "example.platform", "overview", "--arguments", str(arguments),
                 "--platform-context", "--workspace-id", workspace["id"])
    assert result["result"]["steps"][0]["status"] == "complete"
    assert result["result"]["steps"][1]["records"][0]["source"] == "example"
    print("Root CLI consumed map and memory through platform services; no Runtime started")
```

Run binding changes only host read scope: it mounts no Workspace and creates/starts no Run. For a selected existing Run use `--platform-context --run-id "$RUN_ID"`; `task.get` is available without arbitrary Task IDs.

Process plugins additionally require explicit host sandbox wiring. CLI: `python -m praxismesh plugin --process-sandbox enable PLUGIN_ID --grant process.execute`, then execute with `--process-sandbox invoke ...`. Mount a registered `--workspace-id`; permissions and read/write policy still apply. No network request or manifest can enable this flag automatically. Processes lack HostServices RPC; CLI rejects combining `--platform-context` and `--process-sandbox` rather than ignoring capabilities or confusing public context with a filesystem mount.

This module supplies index reading and pinned installation. It has not created an official GitHub index repository or completed community PR publication.

`apply_profile()` supports:

- **Minimal:** disable non-Core plugins; Core needs neither plugin database nor `packaging`.
- **Developer / Team / Researcher / Automation:** select manifest labels; enable only compatible, supported, already authorized plugins.
- **Custom:** explicit installed plugin IDs.

Profiles install nothing, call no models, use no network and grant no permissions. Results distinguish `enabled/disabled/blocked`; one blocked plugin does not block eligible peers. `profile()` returns the saved selection.

## Errors and recovery

Catch `PluginError` and inspect `code`/message rather than swallowing failures. Common codes: `incompatible`, `permission_required`, `disabled`, `unsupported`, `unpinned_source`, `unsafe_archive`, `download_limit`, `already_installed`, `ownership_unknown`.

Uninstall checks ownership, stages the snapshot in owned storage and commits registration changes, restoring on failure. Blocked restoration returns `uninstall_recovery_required` and the retained directory without automatic deletion. Cleanup failure returns `uninstall_cleanup_failed` and the actual residue. Inspect registration and filesystem state; never infer success.

## Verification and research tradeoffs

```bash
python -m pytest tests/test_plugins.py tests/test_plugin_process.py -o addopts= -q
```

Lifecycle tests use local directories, synthetic archives and trusted callbacks. Process tests run locally generated model-free programs inside the real sandbox to check permissions, filesystem/network/fork/thread denial, CPU/memory/file/output limits, timeout and cancellation cleanup. They make no network or real-model calls. Missing sandbox prerequisites produce explicit skips, not runtime acceptance. These tests prove neither arbitrary third-party safety nor an official live index.

References and decisions:

- [Python plugin discovery](https://packaging.python.org/en/latest/guides/creating-and-discovering-plugins/) and [entry points](https://packaging.python.org/en/latest/specifications/entry-points/): reuse registration/compatibility concepts without automatically loading unknown executables.
- [`packaging` specifiers](https://packaging.pypa.io/en/stable/specifiers.html): reuse PEP 440 rather than custom string comparisons.
- [bubblewrap security model](https://github.com/containers/bubblewrap/blob/main/README.md): reuse namespace/mount tooling with explicit host policy; binary presence is not isolation proof.
- [libseccomp BPF export](https://man7.org/linux/man-pages/man3/seccomp_export_bpf.3.html): resolve native ABI through the system library rather than maintaining syscall numbers.
- [Spec Kit extensions](https://github.com/github/spec-kit/blob/main/design/extension.md): reference declarative extensions, pinning and installation boundaries without copying implementation or equating manifest validation with sandboxing.

These capabilities do not imply external publication, production-service changes or user approval of third-party execution.
