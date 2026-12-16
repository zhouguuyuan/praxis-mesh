# One-command Agent deployment

An Agent can install independently, build the workbench and start locally with one noninteractive command. `ready` JSON appears only after actual authentication/database checks. No model account, paid call, sudo, global Python installation or Claude Code-specific configuration is required.

## Quick start

Prerequisites: Linux, Python ≥3.11 with `venv`/`ensurepip`, stable Rust and Cargo for source builds (including API only), plus Node ≥22.12/npm for full source deployment. First install needs Python/npm dependency sources; proxies follow the operator's environment.

Run from the source root:

```bash
python3 scripts/bootstrap.py
```

Default prefix is `$XDG_DATA_HOME/praxismesh/instances/local`, or `~/.local/share/praxismesh/instances/local` without XDG. It is separate from platform-default databases, other installs and user projects. The service listens only on `127.0.0.1`, choosing an available port.

**This is a foreground service, not an implicitly installed system service.** Agents should retain it through their long-task/background-terminal facility. Stopping that foreground task cleans up its own service, not other instances. It changes no systemd, PATH, shell profile, native client permissions or model routes.

Example successful output; paths, PID, port and version come from actual execution:

```json
{"status":"ready","url":"http://127.0.0.1:49152","prefix":"/path/to/instance","data_home":"/path/to/instance/data","token_file":"/path/to/instance/api-token","pid":12345,"version":"2.0.0a1","workbench_bundled":true}
```

stdout carries JSON status lines only; install/build/service logs go to stderr. `ready` means authenticated HTTP, actual database and workbench homepage checks passed at that moment, not a lifetime availability guarantee. Retain the foreground process and observe its final exit code.

## Select an instance or package

```bash
# Parallel instance: do not take over existing directories or occupied ports.
python3 scripts/bootstrap.py --prefix /path/to/new-instance --port 8877

# Explicit trusted local release wheel: no Node, automatic Release lookup or download.
python3 scripts/bootstrap.py --wheel /path/to/praxismesh-2.0.0a1-py3-none-any.whl

# Explicit Core/API-only mode, without building/requiring the workbench.
python3 scripts/bootstrap.py --api-only

# Install and check imports/resources only; do not report ready or pretend a service runs.
python3 scripts/bootstrap.py --no-serve
```

Full source deployment copies only Python packaging inputs, Rust sources and frontend sources into a temporary build directory. Existing `tools/prepare_web.py` produces the licensed workbench without changing checkout `node_modules`/`dist`/`_web` or copying `.git`, project configuration, environment files or deployment state. Wheels lacking UI do not count as full installs by default; explicitly select `--api-only`.

After stopping its foreground process, an owned instance can be reinstalled from selected source/wheel while retaining `data/` and private token. This is no database downgrade/business migration tool. Python dependencies resolve from project declarations; not all transitive dependencies are claimed fully locked.

## Personal deployment with client integration

A complete personal Claude Code integration command:

```bash
python3 scripts/bootstrap.py --client claude-code --client-home "$HOME"
```

`--client-home` is an **existing user HOME or project root**, not `~/.claude`/`~/.agents`; the producer adds client-standard directories. Supply both `--client` and `--client-home`, avoiding guessed configuration targets. Default scope is `--client-scope user`. For project integration use `--client-scope project` and the project root.

Claude Code receives instance-bound skills and a restricted SessionStart hook. `--client codex` installs only its supported standard skills, not fabricated hooks. Bootstrap calls the installed platform's sole `integration` producer without another settings merger. Client-integration failure prevents ready and stops this invocation's API subprocess.

Returned `client` preserves producer `installed`/`unchanged` and `activation=next_session`. Registration does not mean current-session reload or event delivery. Reopen the client session. Hooks register actual workspaces only; they read no transcripts, create no business authorization and declare no Task Done.

See [client integration](CLIENT_INTEGRATION.md) for configuration protection, idempotent upgrades, conflicts and uninstall. Unrelated hooks, permissions, models and environment remain. Drifted same-name resources or bindings to other instances reject without erasing existing integration.

## Orchestra: independent project and optional marketplace integration

The platform bundles no Orchestra source, dependency or built-in Runtime; bootstrap no longer accepts `--with-gateway`. Select Orchestra in the workbench Extensions marketplace, review permissions and deploy/enable for isolated installation, resident service and Runtime connection. See [plugin commands and boundaries](PLUGINS.md#orchestra-optional-plugin) and the [pinned marketplace index](../praxismesh/plugins/index.json).

Independent source/MIT license: [Orchestra](https://github.com/zhouguuyuan/orchestra). Service commands are `praxismesh orchestra on / off / status`; Provider authentication and model-task acceptance remain separate, without taking over production configuration/existing services.

## Recognize actual success

1. Parse stdout: only `status=ready` establishes service runtime checks. `installed` means install checks only; `error` is failure.
2. Read `token_file` inside a local script and build the authenticated header; never use tools that echo Bearer contents into Agent conversations. Keep tokens out of URLs, command arguments, chats, ordinary logs and repositories. New files use `0600`; existing public permissions, symlinks, nonregular files or invalid contents reject without automatically repairing user files.
3. When needed, request `url + /api/health` with `Authorization: Bearer …`: HTTP 200, `status=ready`, `database=ok`, and for full workbench `workbench_bundled=true`. Missing authentication/query-string tokens should return 401. Loopback authenticated requests should bypass HTTP proxies.
4. Business work still needs independent verification. HTTP readiness proves neither model availability, native login, business Task Done nor production deployment completion.

Other commands use the instance's own entry point with the same explicit `data_home`:

```bash
/path/to/instance/venv/bin/praxismesh --data-home /path/to/instance/data --help
```

## Open without copying credentials

For initial local desktop deployment add `python3 scripts/bootstrap.py --open-browser`. After readiness, installed `praxismesh open` opens without requiring Bearer copying. This flag cannot combine with `--no-serve`/`--api-only`; omit it on headless Agent deployments.

For an existing instance, run in a desktop terminal:

```bash
/path/to/instance/venv/bin/praxismesh --data-home /path/to/instance/data open
```

`serve` saves a private connection descriptor; `open` reads that instance's credentials, rejecting nonloopback addresses/redirects. One-time fragment links expire after 60 seconds and clear from the address bar before exchange; long-term Bearer never reaches frontend. Browser authentication requires both HttpOnly/SameSite=Strict cookie and independent short-session tab nonce, because local cookies are not port-isolated. Nonce lives only in sessionStorage, survives refresh and expires within eight hours. Long-term Bearer/tickets never enter Web Storage. Settings can sign out the current page; manual Bearer is an advanced fallback. With sessionStorage disabled, memory-only state lasts for that page and refresh requires reopening.

`opened=true` means only that the system accepted the browser-launch request, not actual page loading/business acceptance. Headless launcher failure neither disables authentication nor logs tickets. Entering the base URL in a new tab never automatically reveals local credentials.

For manual restart without reinstall, reuse the existing token file:

```bash
/path/to/instance/venv/bin/praxismesh --data-home /path/to/instance/data serve \
  --port 8877 --token-file /path/to/instance/api-token
```

## Persistent, remote and multi-instance deployments

The default foreground mode works without systemd (including containers and WSL). Use `python3 scripts/bootstrap.py --service --open-browser` for a persistent desktop workbench. For a headless host omit `--open-browser`. Full workbench only: `--service` installs a `praxismesh-<prefix-name>.service` user unit and returns. `--enable-linger` is explicit and never invokes sudo automatically. Existing unmanaged units are not overwritten; after checking ownership, `service install --adopt` backs up before adoption. Isolate instances with distinct prefix paths, basenames and ports, each with its own environment, credentials and data.

```sh
PM=/path/to/instance/venv/bin/praxismesh
DATA=/path/to/instance/data
"$PM" --data-home "$DATA" doctor
"$PM" --data-home "$DATA" service status
"$PM" --data-home "$DATA" service logs
"$PM" --data-home "$DATA" open --print-url --local-port 18877
```

Run the returned SSH tunnel command locally and open the single-use link within 60 seconds. Its origin is the browser-side loopback port, not necessarily the remote port. Do not expose the management interface publicly. Settings → Deployment and system shows versions, installation, data directory, unit, linger and maintenance commands. Unavailable readings remain unknown.

Before upgrading, finish active tasks, back up data and artifacts and retain the previous package. For bootstrap services, use `service uninstall` from that instance first; it removes the owned unit but retains data, tokens and adoption backups. Re-run bootstrap with the same prefix and port. For source, uv tool or wheel installs, use the original channel and restart only that unit. A matching version alone does not prove reloaded code. Roll back with the retained version, restoring database backups separately if needed. Remove client integration before deleting environments. Without a user bus, use foreground mode, not a root service.

References: [systemd.service](https://www.freedesktop.org/software/systemd/man/latest/systemd.service.html) and [user services and linger](https://wiki.archlinux.org/title/Systemd/User). No additional deployment framework is required.

## Failure and recovery

| Outcome | Next step |
| --- | --- |
| Unknown prefix, symlink or unsafe directory permissions | Select a new instance path; no overwrite/automatic permission changes. Never trial-install into production directories. |
| Instance installing/running | Stop your own foreground process before retrying. Process-held locks release on exit, without killing historical PIDs. |
| Missing `venv`/`ensurepip` | Install the system Python venv component, then retry a new prefix; no automatic sudo. |
| Missing Node/npm or failed build | Install required versions or use a trusted UI-bearing wheel; explicitly choose `--api-only` for API-only needs. |
| pip/network failure | Inspect stderr and repair dependency sources/proxy; no model/account switching or hidden paid fallback. |
| Port occupied | Choose another or `--port 0`; existing services stay untouched. Automatic-port races report actual startup failure. |
| Service exit, readiness timeout or database-open failure | Report failure, not ready; stop this invocation's subprocess and retain instance/error evidence. |

Install/readiness failures exit `2`; foreground interruption exits `130`. Ordinary service exits retain their code; signals map to `128 + signal`. Failures retain existing data and clean temporary builds. Uninstall has no implicit global action: stop your foreground process, then **use that instance's `integration uninstall --apply` to remove owned skills/hooks before deleting its venv**, checking [client integration](CLIENT_INTEGRATION.md#verify-upgrade-and-uninstall) so hooks do not retain deleted interpreters. Back up `data/`; the operator decides whether to delete the explicit instance directory. Stopping alone neither uninstalls clients nor deletes business data.

## Development verification and references

Related regression tests:

```bash
python -m pytest tests/test_bootstrap.py tests/test_serve_credentials.py tests/test_health_api.py -q
```

Source and release builds share the packaging-resource contract; see [release builds](PUBLISHING.md#github-actions-release-builds-downloadable-artifacts-only). This remains Alpha, without automatic PyPI/GitHub Release publication or production migration.

Reuse instead of another deployment platform: [uv project guidance](https://github.com/astral-sh/uv/blob/main/docs/guides/projects.md) informs isolated environments implemented with stdlib `venv`, avoiding a mandatory bootstrap tool. [Universal AGENTS.md](https://github.com/universal-mcp/universal-mcp/blob/master/AGENTS.md) informs discoverable concrete commands. [Fraisier deployment](https://github.com/fraiseql/fraisier/blob/main/docs/deployment-guide.md) informs install → start → health checks, without its sudo/systemd takeover.
