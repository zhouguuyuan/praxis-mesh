# One-shot organization work

Select a project, match responsibilities/capabilities, claim atomically and execute one existing task without manually copying Agent, Appointment or Execution IDs.

```bash
# Invokes an installed native Runtime and may consume quota; requires authorized work.
praxismesh org lifecycle work /path/to/project claude-code --execute

# Match/claim only, without starting a Runtime.
praxismesh org lifecycle start /path/to/project claude-code
```

The entry reuses `OrganizationLifecycle.start → work_once → Platform.run_execution`, without another queue, daemon, retry loop or model router. Omitting `--execute` rejects before Agent registration/claiming. No suitable work returns idle without creating tasks or constructing a Runtime.

## Selection and results

- Optional `--organization-id`, `--role-id` and `--task-id` select existing scope; omission uses existing automatic matching. Agents without suitable work remain idle.
- Repeated `--capability` uses the same matching as `start`; model selection never invents capabilities.
- `--model`, `--timeout` and `--access` reach existing execution. Timeout must be finite/positive. `--session-id` is for host-verified native Sessions only, never automatic latest-session selection.
- Execute at most one task, leaving other work in the original queue. Native failure, permission denial, unknown results and process exits trigger no automatic redispatch.
- stdout JSON contains final `agent`, `appointment`, `execution`, selection `reason`, actual `run` and `task_status`. Idle returns null run/execution/task_status; explicitly selecting a vacant responsibility may still hold an appointment.
- When a Run exists, only `succeeded` returns exit 0. Failed, blocked or Unknown returns 2 while preserving the actual Run on stdout. Input/authorization/launch exceptions return 2 with structured stderr. If selection occurred but identity could not be returned, close this Agent and revoke its appointment while retaining tasks, execution history, deliverables and actual cleanup state. Failure must not leave a permanent seat. Idle returns 0 but is not task success.

## Acceptance and lifetime

Native success is an execution fact, **not Task acceptance**. Successful execution-bound tasks remain `running`, with persistent results/checkpoints rather than automatic Done status. After inspecting deliverables, submit per-criterion evidence through existing `execution finish` or SDK `organization.finish()`.

The command maintains no heartbeat after returning. Appointments/generations are not permanent authority: lease expiration, revocation or responsibility migration rejects old generations. Takeover uses `start/recover`, reading existing checkpoints/deliverables first rather than blindly replaying unknown external operations. Stop through existing lifecycle/human-control entries; terminal closure does not prove all external side effects stopped.

Native approvals, business authorization and model pools remain unchanged. `--execute` grants no deployment, spending or expanded tool permissions.

## Verification

```bash
python -m pytest tests/test_organization_worker_cli.py tests/test_organization_cli.py tests/test_organization_lifecycle.py -q
```

Temporary SQLite, synthetic receipts, actual local synthetic subprocesses and independent CLI processes cover selection, file deliverables, deterministic directives, persistent checkpoints, idle-without-Runtime behavior, authorization preconditions and non-success exits. They call no external models/production services and prove neither universal runtime compatibility, real-model quality nor deployment success.
