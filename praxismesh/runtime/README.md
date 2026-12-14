# Agent Runtime

This module manages installed official Agent CLI processes and raw events. Native clients retain their inference loops and tool approvals; user-goal acceptance remains separate from process execution.

## Implemented adapters

- `ClaudeCodeRuntime`: `claude --print --verbose --output-format stream-json`, with explicit session-ID resume.
- `CodexRuntime`: `codex --sandbox ... exec --json`, with explicit thread-ID resume and native `read-only` / `workspace-write` sandboxing.
- `OpenCodeRuntime`: `opencode run --format json`, prompt over stdin and explicit session resume, without `--auto`. Completion-only tool reports do not fabricate earlier `tool.started` events.
- `ACPRuntime`: optional official `agent-client-protocol==1.1.0` SDK, protocol/loadSession negotiation and session updates. Explicit models use native `configOptions` / `session/set_config_option` with confirmation. Cancellation sends `session/cancel`, then terminates the private group after grace. No file/terminal client capabilities; permission requests are explicitly denied, never auto-approved.
- Start, event consumption, wait, cancel and process-group cleanup, with private logs and replayable normalized events.
- Default stdout/stderr budgets: 64/16 MiB. Overflow stops this process while retaining actual exit/limit reasons. Events above 1 MiB remain in raw logs with a warning, never falsely reported parsed.

Batch-CLI live `send` and ACP SSH/Container are unsupported and reject explicitly. Opt-in PTY supplies native interactive input/resizing, not fabricated batch send. Real OpenCode, models, remote SSH and containers remain separately unverified; argument construction/synthetic round trips are not those acceptance checks.

## Usage

This starts a real Agent and may consume configured-service quota. Run only for an authorized task. Model/authentication follow official client configuration: no fallback, credential copying or bypass flags.

```python
from praxismesh.runtime import RuntimeRequest, runtime_for

with runtime_for("claude-code", "/path/to/platform-state") as runtime:
    request = RuntimeRequest(
        run_id="run_unique_id",
        prompt="An explicitly authorized task",
        cwd="/path/to/project",
        timeout=600,
    )
    runtime.start(request)
    for event in runtime.events(request.run_id):
        print(event.kind, event.payload)
    result = runtime.wait(request.run_id)
    print(result.to_dict())
```

Resume with a new `run_id`, explicit `RuntimeRequest.session_id` and `runtime.resume(request)`, never an implicit latest session. `cancel(run_id)` affects only a process this instance started; `close()` cleans its in-flight work, never kills from old database PIDs. Batch `send` raises `NotImplementedError`.

Claude Code cannot guarantee read-only execution and rejects `access="read-only"` before launch. Choose an adapter with a native read-only sandbox when required. The native CLI implements sandboxing; this adapter layer itself is not an OS boundary.

## SeatMux native integration

`runtime_for("seatmux", state_home, agent="antigravity")` directly uses external `seatmux run` without llm_gateway. Prompts use stdin; explicit host inputs and SeatMux own model/account selection. No credential copying, account probing, replay or added `--allow-tool`.

On 2026-12-10, local `seatmux --help`, `seatmux run --help` and `seatmux schema` confirmed schema version 1 and `antigravity/agy`, `claude/cc/claude-code`, `codex`. Automatic agy selection requires explicit `RuntimeRequest.model`; CC/Codex run requires an explicit adapter `account` ID. Missing input rejects before authentication/model calls.

`python3 -m pytest tests/test_integrations.py -q` uses synthetic native processes to verify argv/stdin, real Task/Run/Execution, effective Role constraints, raw receipts and prelaunch rejection. CLI-contract checks/tests are not SeatMux source review or real-model/production acceptance. See [organization boundaries](../../docs/ORGANIZATION.md) for the later authorized source review. This adapter does not promise read-only execution or Session resume.

## Public registration and capability negotiation

```python
from praxismesh.runtime import ClaudeCodeRuntime, RuntimeRegistry
from praxismesh.sdk import Platform

# Reuse an adapter here; a new Agent needs a trusted host implementation of its public protocol.
class RegisteredRuntime(ClaudeCodeRuntime):
    name = "custom-name"

def factory(home, **options):
    return RegisteredRuntime(home, **options)

registry = RuntimeRegistry()
registry.register("custom-name", factory)

with Platform("/path/to/state", runtime_registry=registry) as platform:
    # Registration starts no process/model; ordinary work uses the same SDK.
    pass

adapter = registry.create("custom-name", "/path/to/state", required_capabilities=["events", "cancel"])
try:
    capabilities = adapter.capabilities()
finally:
    adapter.close()
```

The protocol is `capabilities / start / send / events / wait / resume / cancel / close`. Unsupported methods still exist and reject explicitly, never secretly reexecute. `capabilities.runtime` must equal the registered name; `start/send/events/resume/cancel` are explicit bools. ACP `resume=True` describes implemented method support; the target Agent must separately advertise loadSession, retained in `resume_requires_agent_capability`.

`create(required_capabilities=...)` validates before launch and closes an incompatible instance. It grants no native approval and proves no task outcome. `terminal_opt_in` separately declares PTY availability; it does not make the current batch `send=True`, and UI must not guess by name.

Register trusted host callables only, never project import paths/execution strings. Existing names cannot be overwritten and built-ins cannot be unregistered. `discover` does not instantiate resource-dependent entries, inspect gateway accounts or run models. Missing resources remain unconfigured/unknown, without automatic production setup. Extensions share Platform, Task/Run and Events rather than requiring Core edits.

## ACP v1 model selection

Explicit `RuntimeRequest.model` uses SDK `session/set_config_option`, not startup flags/global configuration. Accept only a unique native `category="model", type="select"` selector, with flat/grouped published choices. Resume uses load_session options, not another session’s cache.

The response must confirm the same option’s `currentValue` equals the request before prompting. Missing/ambiguous selectors, unpublished models, denial or unconfirmed response stop this Run with an error, without model substitution/redispatch. No requested model preserves native defaults. Change only the model selector, not permission/mode/reasoning. Permission handling stays deny-only. `runtime.configured.requested_model` proves configuration confirmation, not served model, usage or cost. Uncategorized options are not guessed to be models.

Reference: [ACP v1 Session Config Options](https://agentclientprotocol.com/protocol/v1/session-config-options). v2 concurrent-prompt semantics are not claimed as v1 live-input support.

## Opt-in native interactive terminal

`TerminalRuntime` is a PTY adapter over ProcessRuntime, not another executor. Batch remains default:

```python
from praxismesh.runtime.terminal import TerminalRuntime
from praxismesh.runtime import RuntimeRequest

with TerminalRuntime("/path/to/state", native_runtime="codex") as runtime:
    request = RuntimeRequest("unique_terminal_run", "An authorized goal", "/path/to/project")
    runtime.start(request)
    # Actual user input drives interaction; never auto-answer approval prompts.
    count = runtime.send(request.run_id, "User input\n")
    runtime.resize(request.run_id, cols=120, rows=36)
    page = runtime.read(request.run_id, offset=0, limit=65536)
    runtime.cancel(request.run_id)
    result = runtime.wait(request.run_id)
```

POSIX Local/Worktree only, without automatic SSH/container/Shell wrappers. The child receives a real controlling terminal and TTY stdin/stdout/stderr, preserving native interaction/approvals. Claude Code uses non-print mode; Codex uses its interactive entry and explicit sandbox; OpenCode uses native `mini` with private `--standalone`, leaving shared services untouched.

- `send(run_id, str|bytes)`: at most 64 KiB per call, returning actual written bytes. After partial writes, continue only the unwritten suffix. Backpressure raises `BlockingIOError`; never blindly resend. Encode UTF-8 before byte-offset handling.
- `resize`: integer cols/rows 1–1000. Ended/cancelling Runs reject input/resizing and never reopen implicitly.
- `terminal.output`: `{data: base64, encoding: "base64"}`, retaining ANSI, split UTF-8 and arbitrary bytes. Decode incrementally; terminal prompts are not authorization.
- `read`: bounded disk replay through base64 plus `offset/next_offset/eof`. `stdout.terminal` is binary; stderr shares PTY, stdout budget and private log permissions.
- Cancel/timeout/private-group cleanup reuse batch lifecycle, never old PID/process-name adoption.
- PTY output is not parsed into JSON receipts, even if it resembles successful JSON. Without trusted structured events, session/usage/task outcome stay unknown; zero exit is not task success.

Trusted hosts may explicitly use `native_runtime="custom", executable=..., arguments=[...]`. Arguments must be argv; initial goal follows `--` as the last argument. This is neither a model-facing arbitrary-command tool nor an OS sandbox. Custom mode guesses no model/resume flags.

Model-free checks: `python -m pytest tests/test_terminal_runtime.py`. Real native TUIs, authentication, models and production hosts need separate acceptance.

## On-demand environments

Default `environment=None` retains the local working directory. Select isolation only when needed:

```python
from praxismesh.runtime import WorktreeEnvironment, runtime_for

runtime = runtime_for(
    "claude-code", "/path/to/platform-state",
    environment=WorktreeEnvironment("/path/outside/source/isolated-worktrees"),
)
```

- `LocalEnvironment()`: unchanged argv/cwd, no Shell.
- `WorktreeEnvironment(parent, remove_clean=False)`: detached current committed HEAD with relative cwd preserved, no uncommitted-copying. Retain by default. Even explicit cleanup preserves modified/untracked/ignored work; no `--force`, commits or pushes. Worktrees separate writes, not security domains.
- `SSHEnvironment(target, remote_cwd, config_file=None)`: explicit host/absolute remote path, BatchMode, strict known-host checks and no port/agent/X11 forwarding. Quote every remote argument; forward no local HTTP proxy or copied credentials. Optional trusted local regular `config_file` uses OpenSSH `-F` for ports/IdentityFile/UserKnownHostsFile without editing global files; omit it for native discovery. Never accept untrusted project/HTTP paths: SSH config can execute local ProxyCommand/Match exec and is not sandboxed. Fixed command-line BatchMode/StrictHostKeyChecking/no forwarding/LocalCommand restrictions cannot be weakened by the file. OpenSSH owns authentication; no passwords, auto-trust or bypass. Cancellation proves local transport cleanup only, with `remote_unknown` for remote descendants. No remote read-only guarantee; read-only requests reject.
- `ContainerEnvironment(image, daemon_socket="/var/run/docker.sock")`: explicit local Unix daemon, never inherited production Docker context. Existing image only (`--pull=never`), no network by default, nonroot UID, read-only root, dropped capabilities, no privilege escalation and CPU/RAM/process limits. Bind cwd only, not credentials/Docker socket. Clean only this unique named container with matching ownership labels. Required programs must already exist; no install/network fallback.

`ProcessResult.environment` records actual environment/cleanup. Cleanup failure remains an error. ACP supports Local/Worktree using prepared cwd rather than restoring original host paths; remote/container helper forwarding is rejected.

### Independent SSH host configuration

Prepare trusted keys, known_hosts and remote programs beforehand; the platform neither copies/downloads nor trusts them automatically:

```sshconfig
Host analysis-host
  HostName host.example.invalid
  Port 2222
  User worker
  IdentityFile /private/ssh/worker-key
  IdentitiesOnly yes
  UserKnownHostsFile /private/ssh/known_hosts
```

```bash
python -m praxismesh run TASK_ID --runtime claude-code --environment ssh \
  --ssh-target analysis-host --remote-cwd /srv/project \
  --ssh-config /private/ssh/analysis.conf
```

The selected CLI must already be remote; platform data-home stays local. Bad config rejects before transport; OpenSSH rejects unknown/mismatched host keys without retries. Remove `--ssh-config` to restore native configuration selection, with no global rollback.

Reuse [OpenSSH `-F/-G/-a/-x`](https://man.openbsd.org/ssh.1) and reference its [regression setup](https://github.com/openssh/openssh-portable/blob/268bdcb0/regress/README.regress), without copied scripts or another SSH client.

```bash
# Configuration/CLI checks only; no remote connection.
python -m pytest tests/test_ssh_transport.py tests/test_runtime_extensions.py -k ssh -q
# Explicit Linux loopback integration: test keys and owned sshd only, no existing service changes.
PRAXISMESH_TEST_SSHD=1 python -m pytest tests/test_ssh_transport.py -q \
  --basetemp "$(mktemp -d "$HOME/.cache/praxismesh-ssh-test.XXXXXXXX")"
```

Loopback checks real transport, quoted remote paths, Platform context/synthetic artifacts and host-key rejection, not production/model/remote-descendant cleanup. Two loopback cases skip unless explicitly enabled. Once enabled, missing dependencies/authentication/service failures fail rather than masquerade as acceptance.

## State and privacy

`ProcessResult` holds exit, reported/explicitly resumed session ID, log paths, cancel/timeout and collection errors—not task-success state. Preserve `agent.turn_ended` as a native fact, never sufficient for `Task succeeded`. Forward native usage only; invent no cost/served model.

Stream `events.jsonl` from disk without an unbounded reader queue. Native JSON/tool I/O may be private: all three log files use `0600`, Run directories `0700`, and logs are not uploaded. stderr remains raw error output, not fabricated events.

## Model-free tests

```bash
python3 -m pytest tests/test_runtime.py tests/test_runtime_extensions.py tests/test_terminal_runtime.py -q
python3 -m pytest tests/test_acp_models.py -q
# Optional ACP cases explicitly skip when the SDK is absent.
# ACP_TEST_PYTHON=/path/to/python-with-official-acp-sdk enables official SDK round trips.
```

Temporary CLIs/synthetic events check cwd/input/files/log privacy/errors/cancel/timeout/descendants/budgets/replay. They do not establish real-model, subscription, approval or user-task receipt acceptance.

## References and decisions

- [Claude Code CLI](https://code.claude.com/docs/en/cli-reference): native headless/streaming behavior, with local help-checked parameters rather than a rewritten Harness.
- [Codex exec](https://developers.openai.com/codex/noninteractive/): structured events/native sandbox; local exec/resume help checked.
- [ACP Python SDK](https://github.com/agentclientprotocol/python-sdk), [quickstart](https://agentclientprotocol.github.io/python-sdk/quickstart/): reuse spawn_agent_process, Client/session/permission protocol; no custom JSON-RPC or inference loop. One Run drives one prompt, not live send.
- [OpenCode run](https://opencode.ai/docs/cli/commands), [source](https://github.com/anomalyco/opencode/blob/b6478dce/packages/opencode/src/cli/cmd/run.ts): stdin/JSONL contracts.
- [Git worktree](https://git-scm.com/docs/git-worktree), [Docker run](https://docs.docker.com/reference/cli/docker/container/run/), [OpenSSH](https://github.com/openssh/openssh-portable/blob/master/ssh.1): reuse official environment tools, not another deployment system.

No upstream source was copied into this module.
