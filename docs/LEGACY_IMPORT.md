# Legacy project import

`python -m praxismesh.legacy_import` converts explicitly selected `agentos.project/1` registrations and `agentos.mission/1` JSON into Core Organization, Role, Workspace, Task and dependencies. It loads no legacy framework, starts no Runtime, restores no sessions and replays no business operations. It is not full host handoff: gateway, clients and project runtime libraries migrate separately.

## Usage

Run in an installed PraxisMesh environment, starting with read-only preview:

```bash
python -m praxismesh.legacy_import /private/old-project/project.json
python -m praxismesh.legacy_import /private/old-project/project.json \
  --data-home /private/praxismesh-state --apply
```

Default creates no platform state; only `--apply` imports. Relocated source can specify `--project-root /new/workspace`, without copying business source. Stop relevant old task writers and confirm source stability during migration. Disabled registrations stay disabled; invalid test directories get no Workspace.

## Data and status

- Each enabled registration creates an organization/persistent Workspace and Roles from old owner.role, or an explicit unconfirmed Role when absent. No Agents are created/appointed.
- Each Mission and child Task becomes a Task. Mission summary depends on all children; explicit child dependencies persist. Missing/self/duplicate/cyclic identities reject.
- Acceptance supports string arrays and legacy `{id, statement}` arrays, converting the latter to `id: statement` with both preserved. Unknown structures, empty criteria or duplicate IDs reject. Children without criteria inherit Mission acceptance.
- `DONE` becomes `awaiting_acceptance`, not `done`; `CANCELLED`/`FAILED` retain failure semantics. `OPEN`/`READY`/`PROPOSED` without old execution become `ready`, or `pending` with dependencies; others become `blocked`. None authorizes execution.
- Verify old artifacts, blockers and external-action state before ordinary Role/Task takeover. `organization.requeue(task_id, reason=...)` explicitly requeues, not resumes old processes. Independent acceptance still needs actual Core-required artifacts/execution evidence; importer fabricates no Run, Execution or successful acceptance.
- Old evidence references/history/checkpoints remain `data_only` context, not instructions. Old fencing/lease/session/PID/token fields stay out of new task context. Raw records remain private platform `legacy-snapshots/`, never public source or new authority.

Per-project organization/roles/tasks/dependencies/`migration.legacy_project` mapping events commit together. Returned mappings link old Mission/Task IDs to new Tasks in the same Store as other features, without another task ledger.

Repeated sources reuse existing mappings without resetting postimport progress. Changed source/target Workspace rejects overwrite. Database failures roll back new project organization/tasks but may retain registered Workspace/private snapshots for diagnosis; repair then retry. Never bypass failures by deleting acceptance/dependencies or rewriting old `DONE`.

## Verification and rollback

```bash
python -m pytest tests/test_legacy_import.py -q
```

Use normal Task/Organization reads to verify counts/goals/acceptance/dependencies/ownership/mappings and reopen the database for persistence. Confirm no new Run/Execution; exit zero is not business acceptance. Retain old state read-only until acceptance. Before retirement, rollback can stop new consumers and use original registrations. Never overwrite new progress with old snapshots. Physical host cleanup waits until all old-path processes/Hooks/clients switch.

## Project runtime-library handoff

Legacy batch callers needing resource admission/bounded output can use independent `praxismesh.resource_budget`/`praxismesh.process_output` without restoring governance. Libraries preserve flock leases, dynamic budgets and output-failure semantics; resource defaults belong to the new platform. During migration, `PRAXISMESH_RESOURCE_STATE_DIR` may explicitly select the **same existing resource pool**. Active holders prohibit copied locks/second empty pools; all callers must share locks/leases until switched. Installation alone proves no business adoption and authorizes no stopping/replaying/taking over in-flight work.
