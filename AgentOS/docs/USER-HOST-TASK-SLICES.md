# Task-slice communication

## Operating rule

This document describes the explicit slice sandbox only. Ordinary host sessions may directly use native `ListAgents` and targeted `SendMessage`; they do not need task-slice registration or a global coordinator. `task_slice_id` tracks ownership and protects private state, not ordinary communication permission. `crossSessionInbound` is not force-refused here: when the user has not set it, native mode parity applies; an explicit user setting remains effective. Messages never share private transcripts, mailboxes or registries, and never authorize live trading, publishing, ordering or scheduling.

One execution Agent belongs to one fixed task slice. Children inherit that identity. Within the sandbox, prefer independent work; use native Agent/Team messages only for a real same-slice dependency, an interface conflict, independent acceptance, or explicitly assigned joint work. Persist normal progress instead of polling peers.

A slice is not a role or a business permission. This change does not authorize live trading, relax START gates, or make an implementation result an acceptance verdict.

## Enforcement layers

- `coop/task_slices.py` owns immutable slice identity bindings only. It does not mirror task progress, provide a second scheduler, or authorize ordinary native messages. `allow` returns a boolean: callers must check it.
- `communication_hook.py` checks native tool destinations and private-context paths. Unknown or ambiguous identities fail closed. A successful check does not emit a native permission override.
- `workspace_mgr.py`, `cooplib.py`, and `communication.py` enforce the same slice boundary at their existing mailbox APIs. Missing historical bindings remain unverified; preserve those records rather than deleting them or assuming access.
- `session_brief.py` returns only Missions owned by the requester's registered slice. It no longer discovers global live peers to assemble startup context.
- The Linux slice sandbox supplies the process/filesystem/network boundary. A Hook by itself cannot contain arbitrary same-UID Python, Shell, Unix socket, or direct file access. Do not describe the Hook-only mode as strong isolation.

Use one native Team per explicit slice. Current Claude Code creates the session's unique Team automatically: in an interactive session with agent teams enabled, call the native `Agent` tool with a `name` (without `fork` or call-level `isolation`). `TeamCreate` and `TeamDelete` were intentionally removed; do not fabricate replacement tools, downgrade the client, or treat their absence as a Team availability test. Non-interactive `-p`/SDK runs create ordinary subagents, not teammates. Do not modify Claude Code's Team configuration files by hand. Native metadata is read only for unambiguous identity resolution, never injected as other slices' work context. This strict Team rule does not replace the ordinary-host `ListAgents` → targeted `SendMessage` path.

## Launch and recovery

The host coordinator, not an Agent's tool input, assigns `SLICE`, `SESSION` (a stable UUID), and a dedicated `PRIVATE_STATE` outside the shared project. One state root must never contain multiple slices. With the installed package parent on `PYTHONPATH`, run:

```bash
PYTHONPATH="$HOME/.claude/AgentOS/crypto-quant" python3 -m AgentOS.integrations.claude_code.slice_sandbox \
  --project "$PROJECT" --slice "$SLICE" --session-id "$SESSION" \
  --state-root "$PRIVATE_STATE" --claude-binary "$CLAUDE_BINARY" --gateway-http --native-team
```

Use `--dry-run` to inspect mounts without starting a command. Omit `--gateway-http` for offline commands. The fixed gateway is the existing host `127.0.0.1:8000`; it is not an arbitrary proxy. The host relay supplies existing model credentials; private profiles use an inert placeholder, preserve existing model aliases, and point `ANTHROPIC_BASE_URL` to namespace `http://127.0.0.1:18080`. Do not copy real credentials into the profile. The launcher alone does not install hooks: the host must provision `PRIVATE_STATE/home/.claude/settings.json` using the canonical `PRE_TOOL_USE_MATCHER` and the `SessionStart`, `SubagentStart`, and `PreToolUse` runtime commands. See the reproducible migration preparation and deployment receipts in the task evidence, not a hand-edited native Team configuration.

`PRIVATE_STATE/home` retains the native profile and transcripts; restart the same launch with native `--resume "$SESSION"`. The registrar and manifest are regenerated, while immutable membership and slice-private state remain. Missing tools, a mixed-slice registry, a writable manifest, or a refused identity are errors, not successful migration. Preserve the original Mission/checkpoint/transcript and introduce only the slice's own recovery material; the original Mission ledger remains authoritative. Recovery copies are evidence, not runnable business authorization or a second task ledger. Restore original host settings through the recorded installer rollback if deployment fails; do not merge private slice homes back together.

Source checks can be reproduced from the repository root with the existing batch runner, one command at a time and no more than three test files per command:

```bash
venv/bin/python scripts/batch_runner.py run --batch-size 1 --inner-threads 1 \
  'venv/bin/python -m pytest AgentOS/tests/test_slice_sandbox.py AgentOS/tests/test_slice_registrar_hook.py AgentOS/tests/test_slice_host_credentials.py -q'
```

`--native-team` enables agent teams before starting the process, chooses the native in-process display mode, and starts the stable session or resumes its existing private transcript. It rejects `-p`/`--print` and conflicting session IDs rather than calling a headless subagent run a Team. Ask the lead for a named teammate; Team membership is produced by Claude Code, not by this launcher. On resume, spawn new teammates because Claude Code does not restore in-process teammates from the previous run.

Native runtime evidence must separately prove actual ready/ack delivery, cross-slice rejection, restart ownership, and the runtime-generated session Team metadata with its lead and named teammate. A headless Agent pair does not satisfy Team acceptance. An ACK file without a preceding native message is not evidence of message delivery. Shut down teammates using native `shutdown_request`/`shutdown_response`; a killed child is not a normal completed child.

## Cross-slice dependencies

Use `coop/slice_dependencies.py` only from the trusted host adapter when an explicit slice sandbox needs a cross-slice public dependency. It extends the existing Mission dependency row; it does not create peer sessions, broadcasts, subscriptions, or another task-state ledger. Ordinary host collaboration does not wait for this adapter or for a global coordinator.

A request records the registry-derived requester slice, dependency Mission, exact required contract SHA-256, published contract location, blocker, and owner. The adapter returns only `pending`, or the exact version-matched public contract after the existing dependency completion conditions hold. A missing dependency, contract, version, or identity never means satisfied. Publication-root ownership must be supplied by the trusted host, not an Agent's message body.

## Compatibility and evidence

Retain unfinished tasks, checkpoints, valid artifacts, native Team files, and old mail. Do not erase records to make migration tests pass. An unbound historical message is quarantined, not a new PASS. Restore identity using the supported launcher/registrar; ordinary Agents must not edit the registry or select another slice.

Evidence has separate levels: source tests, deployment receipt, client configuration loading, native lifecycle consumption, process isolation, and measured collaboration. A local Python four-process benchmark is not a native Team or LLM benchmark. Its Token consumption is unknown, not zero. Record unfavorable timing samples as well as favorable ones, and bind results to the tested source hashes.

The current implementation and acceptance status are recorded in the task's persisted deployment evidence. Do not infer full completion from the presence of this document or a passing component test.

## Reuse and design references

- [Claude Code Agent Teams](https://code.claude.com/docs/en/agent-teams): native slice-local collaboration; no extra Agent loop.
- [Claude Code Hooks](https://code.claude.com/docs/en/hooks): supported tool interception and lifecycle fields; not an OS sandbox.
- [Cross-session messaging](https://code.claude.com/docs/en/cross-session-messaging): a broad peer channel, not a task-slice allowlist. Do not globally disable `SendMessage` to simulate selective isolation.
- [Bubblewrap](https://github.com/containers/bubblewrap): reuse kernel namespaces and bind mounts rather than implementing a sandbox. Its safety depends on the exact mount/network policy and actual negative controls.

The owner is the trusted host coordinator. Remove these adapters only after an equivalent native task-slice boundary has passed the same positive, negative, restart, migration, and throughput acceptance tests.
