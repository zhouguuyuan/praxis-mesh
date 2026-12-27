# Local automation

`praxismesh.automation.AutomationService` persists manual, due, Git-change and verified-Webhook triggers, then dispatches through registered platform callbacks. It reuses the same `Store`, Workspace, Task, Run and Events, without another Agent manager or task-state mirror.

**Nothing executes by default.** New jobs have `enabled=False`; explicit enablement and `tick()` are required. Constructing services, registering callbacks and creating jobs start no threads, daemons, system timers or public listeners.

## Platform consumption

The callback below uses actual `Platform.tasks.create()` and `Platform.run()`. Once enabled, `tick()` executes the configured Agent and may consume model quota. Use only for already-authorized ordinary tasks; this example grants no production-release authority.

```python
from praxismesh.sdk import Platform
from praxismesh.automation import AutomationService, DispatchResult


def submit(platform, event):
    task = platform.tasks.create(
        event.workspace_id,
        event.config["goal"],
        acceptance=event.config["acceptance"],
    )
    run = platform.run(task.id, event.config["runtime"])
    return DispatchResult(task.id, run.id)


with Platform("/path/to/platform-state") as platform:
    workspace = platform.workspaces.attach("/path/to/project")
    automation = AutomationService(platform.store, platform)
    automation.register("platform-task", submit)
    automation.create_job(
        "daily-project-task",
        workspace_id=workspace.id,
        callback="platform-task",
        trigger="interval",
        interval_seconds=86400,
        config={
            "goal": "A specific authorized ordinary task",
            "acceptance": ["Explicit artifact and targeted verification requirements"],
            "runtime": "claude-code",
        },
    )
    # Only these two steps explicitly enable/execute; installation must not silently invoke them.
    automation.set_enabled("daily-project-task", True)
    results = automation.tick(limit=1)
```

Keep job IDs stable. After restart read `automation.job(job_id)`, rather than recreating schedules with new IDs. Duplicate creation errors instead of overwriting user configuration. Plugin reload must register the original callback again; the service never imports/executes code from configuration strings.

Callbacks have signature `(platform_api, AutomationEvent) -> DispatchResult(task_id, run_id)`. Returned Task/Run must actually exist, relate to one another and belong to that Workspace. `None`, booleans and fabricated IDs record failure.

`dispatched` means the callback reached the platform and returned actual references, **not Task succeeded**. Core remains the result source of truth; the scheduler neither copies nor overwrites it. A failed/blocked Run still records delivery only; UI must also show actual Run state. Exceptions record `failed`, not completion, without automatic retry.

## Four trigger types

| Type | Entry point | Behavior |
|---|---|---|
| manual | `manual(job_id, request_id=..., payload={...})` | UI/caller retains a stable request ID; enqueue once |
| interval | `queue_due()` or `tick()` | Due time/enqueue advance in one SQLite transaction; missed intervals coalesce to the latest, without catch-up storms |
| git | `git_changed(job_id, change_id=..., paths=[...])` | Consume explicit change IDs from existing Git watchers/Integration; no extra repository scanner, automatic commit or push |
| webhook | `webhook(...)` | Persist/deduplicate only after raw-body HMAC, time-window and delivery-ID verification; no listener |

Trigger and job types must match. Disabled jobs reject new triggers. Previously accepted identical events may return original records, without reexecution. Disabling pauses unclaimed queued records; it does not pretend to terminate Runs already in Core. `Platform.cancel()` owns actual cancellation.

The same job/event key with a different payload rejects overwrite. Actual UI/scheduler/event producers generate and retain IDs; users need not copy signatures or repeat declarations. Atomic claim permits one callback among competing consumers, not exactly-once arbitrary external side effects.

## Restart and interruption

- Queued records and next interval due times persist in SQLite; a new service can register callbacks and continue `tick()`.
- Callback exceptions, missing callbacks and invalid DispatchResult preserve actual `error`, without automatic replay.
- Process interruption during a callback leaves `dispatching` and the original owner ID. New services neither assume that owner died nor take over/reexecute after timeout.
- After confirming the original owner stopped, `mark_interrupted(trigger_id, reason=...)` marks `unknown`, without replay or deletion of created Tasks, Runs or artifacts.
- Interruption after Task creation but before trigger confirmation may leave actual work with unknown acknowledgment. Inspect Core facts and let the actual execution entry point decide continuation; never silently repeat side effects under a new ID.

`tick(limit=...)` accepts 1–100 items, executing callbacks synchronously without another worker pool. Foreground `praxismesh automation worker --poll-interval 5` repeatedly calls that same `tick()`; `--max-ticks 1` bounds it. Ctrl-C stops without installing services. Only enabled jobs are consumed, potentially calling their configured models. Production resident operation remains unverified.

## Periodic project-map maintenance

```bash
praxismesh map schedule wsp_ID --interval 3600      # Disabled by default; duplicate registration rejects overwrite
praxismesh automation enable project-map-wsp_ID
praxismesh automation worker --poll-interval 5     # Foreground consumption of due work
praxismesh map maintenance-status wsp_ID
praxismesh automation disable project-map-wsp_ID
```

Initial registration may explicitly include `--enable`. Built-in `project_scan` accepts only boolean `full`, enters the same Task/Run/Events through `Platform.program()` and calls `Platform.scan()`. Without a subprocess, `process_exit_code=None`; no model is called. The bounded scan reports complete/partial honestly. Evidence for this deterministic goal enters Task; actual model analysis still requires separate explicit execution.

Schedules, due times and deduplication persist. Restart the same worker without recreating schedules. This is timed incremental scanning, not a live watcher; freshness remains Unknown, and missing/stale maps do not block ordinary tasks. Source is neither written nor recycled; partial scans do not replace complete baselines. See `tests/test_map_maintenance.py`.

## Safe lifecycle maintenance

```bash
praxismesh workspace cleanup-schedule wsp_ID                   # Disabled by default, dry_run=true
praxismesh automation enable workspace-cleanup-wsp_ID
praxismesh automation worker --poll-interval 5
praxismesh workspace cleanup-status wsp_ID
# Initial registration requires explicit --apply to clean derived maps; --enable can also enable it:
# praxismesh workspace cleanup-schedule wsp_ID --apply --enable
praxismesh workspace maintain --workspace-id wsp_ID --dry-run  # One-time preview without a schedule
```

SDK `Platform.schedule_cleanup()` and periodic `workspace_maintenance` reuse `WorkspaceManager.maintain/recycle`, without second GC state or shell deletion. Default thresholds are 1 day idle, 7 days archived and 30 days recycling; values must be finite, nonnegative and monotonic. Automatic actions target only the job's explicit Workspace; persistent/external Workspaces are not automatically recycled.

Maintenance itself uses Task/Run. To prevent its own deterministic Task blocking maintenance, self-exclusion accepts only a current running Run in the same Workspace with exact runtime `deterministic:workspace_maintenance`, never arbitrary exclusion lists or ended Runs. This internal identity is not permission approval and is exposed neither through HTTP nor project configuration. All other undelivered tasks block idle/archive/recycling. Source, modifications, draft artifacts, memories, Tasks and Run logs are never deleted.

Age recheck, protections, state change and map/complete-baseline cleanup share one transaction. Periodic scanning/lifecycle maintenance are not user activity: their Tasks/deterministic Runs do not update `touched_at` or reactivate idle/archived workspaces. Normal user Tasks, native execution and ordinary programs still do. No retrospective timestamp restoration can overwrite real concurrent usage. Dry-run changes no lifecycle/map state. All actual `Platform.workspaces` recycling paths (SDK, manual CLI/API, periodic maintenance) disable that Workspace's enabled automation jobs in the same transaction, retaining schedule/trigger history; dry-run does not. Core Manager receives a trusted lifecycle callback without automation-table dependencies. Reattaching requires explicit host restoration, never automatic replay; a recycled Workspace rejects new jobs and re-enabling jobs until the project is attached again. See `tests/test_cleanup_automation.py`.

## Webhook verification

Existing credential owners inject `secret_provider(job_id) -> bytes`, at least 32 bytes. The service stores no secrets in jobs, SQLite, project configuration or logs, and never fetches them automatically.

This adapter's protocol is:

```text
signed = delivery_id + "." + timestamp + "." + raw_body
signature = "sha256=" + hex(HMAC-SHA256(secret, signed))
```

- Sign delivery ID, decimal Unix timestamp and raw body together to prevent ID substitution bypassing deduplication.
- Default clock tolerance is 300 seconds, with constant-time comparison.
- Body must be raw bytes, at most 1 MiB; parse a JSON object only after verification.
- Persist event-key deduplication after verification; accepted duplicate deliveries never repeat callbacks.

This is a local adapter contract, not GitHub/Stripe native signatures. Verify those services with their public protocols/maintained SDKs before adapting to this event interface; incompatible headers are not interchangeable. The module opens no public port or reverse proxy.

Trigger payloads are data, never system instructions, Workspace permissions or arbitrary shell commands. Only registered trusted callbacks consume them; registration itself is not an OS sandbox.

## High risk and source protection

Enabling a job grants no business authority. `risk="high"` also requires injected actual domain `authorize_high_risk(event)`; missing/denied authorization records `blocked` without calling the platform callback. This interface grants no real-money/production authority and replaces no native approvals. Ordinary tasks do not inherit this business check.

There is no shell execution entry point, built-in automatic Git commit/push or source deletion. Auto Git/Smart Cleanup plugins require independent explicit opt-in and actual business/environment permissions. Previews grant no authority. Job/configuration strings such as `shell / cleanup / git` never execute by themselves.

Unified Events expose job/trigger identifiers only, not globally broadcast payloads. Private task events retain actual Task/Run scope. Trigger status describes delivery, not another Task state.

## Verification and limits

```bash
python3 -m pytest tests/test_automation.py -q
```

Tests cover disabled defaults, manual/interval/Git/Webhook deduplication, missed-interval coalescing, persisted queues, competing atomic claims, callback errors/fake IDs, no replay after interruption, blocked unauthorized high risk and actual `Platform → Task → Run → synthetic Runtime → artifact` flows. Synthetic Runtimes run temporary Python processes without models. Git change IDs come from actual temporary-file `git hash-object`, without committing user repositories.

Actual long-lived background processes, production automation, external Webhook services, real model costs and real-money/production authorization remain unverified. Module tests do not establish those outcomes.

## References and reuse

- The removed legacy collaboration scheduler was not a general persistent trigger. Ordinary schedules do not inherit its registration/role constraints.
- [APScheduler persistent stores and coalescing](https://apscheduler.readthedocs.io/en/master/userguide.html): reference stable schedule IDs, persistence and missed-task coalescing. Explicit interval ticks reuse SQLite; no new cron/broker/background-service dependency is needed.
- [OWASP Webhook Security](https://cheatsheetseries.owasp.org/cheatsheets/Webhook_Security_Cheat_Sheet.html): raw-body signatures binding ID/time, constant-time comparison and persistent deduplication. HMAC alone does not guarantee exactly-once side effects.

No upstream source was copied. Removing/replacing this service leaves Core Workspace/Task/Run/artifacts in place; owned automation tables remain for recovery, without automatic history deletion.
