# Session recovery and orphaned Runs

Execution records in the task workbench offer two explicit recovery operations. Both use the same `Platform` implementation as the CLI, without another state/retry mechanism.

## Resume a Session

Failed/cancelled tasks cannot simply start again. They must explicitly continue from a historical Run carrying a native Session. The action appears only when:

- The Run records `session_id`.
- Its Runtime is available and declares `resume`; unsupported runtimes show a reason.
- The task has no active Run and has not been accepted successfully.

Confirmation creates one new Run using the same Runtime/Session. It may consume native quota; it neither retries automatically, switches models nor accepts the task. Platform validates that the Session belongs to this Task and the Runtime matches, preventing cross-task session attachment.

```bash
praxismesh run TASK_ID --runtime RUNTIME --resume-from RUN_ID
```

## Mark unknown after the original owner stopped

After a service/CLI host crash, a Run may remain running while cancellation returns 409 because this service owns no active handle. Use orphan recovery only after **confirming the original owner process stopped**.

Recovery marks the Run Unknown and releases task occupancy, recording `authority=caller_attestation`, `native_cleanup=unknown` and `automatic_replay=false`. It does not terminate native processes, undo side effects or reexecute work. If the process still runs elsewhere, stop it there first. Recovery is rejected while this service still owns the Run.

```bash
praxismesh recover RUN_ID --owner-stopped
```

```text
POST /api/tasks/{task_id}/runs/{run_id}/recover   {"owner_stopped": true}
```

The API retains workbench authentication, requires explicit `owner_stopped=true` and verifies Run/Task ownership from the URL. Terminal Runs are never overwritten.

## Verification

```bash
python -m pytest tests/test_run_recover_api.py tests/test_platform.py -o addopts= -q
npm --prefix apps/web run test:browser -- tests/run-recovery.spec.ts tests/task-actions.spec.ts
```

API coverage uses actual orphan records in temporary databases. Browser coverage uses synthetic HTTP to verify confirmation boundaries/request content. Neither calls real models.
