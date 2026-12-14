# Organization core

PraxisMesh separates durable responsibilities from the Agents currently carrying them. This guide covers Entity–Role Decoupled Organization (ERDO), its public interfaces, recovery boundaries and verification. See [design principles](../PHILOSOPHY.md).

The distribution, Python import, CLI and `python -m` entry point are `praxismesh`, with no new-platform `agentos` compatibility layer. Environment variables use `PRAXISMESH_*`; state defaults to `$XDG_DATA_HOME/praxismesh` or `~/.local/share/praxismesh`; project configuration is `.praxismesh.toml`. Old data/configuration are not moved automatically. The flat `praxismesh/` package replaces the retired framework and its deployment/governance source; the old production installation `~/.claude/AgentOS` stays untouched.

**Organization implementation is not acceptance of the entire target architecture or a production migration.** SDK, CLI, API, frontend, native Runtimes, model resources and OS isolation each require their own evidence.

## Ownership of objects and state

| Object | Durable responsibility | Distinct from |
| --- | --- | --- |
| Organization | Roles, appointments, work and collaboration | One Workspace or live process |
| Agent | Execution identity, environment and work responsibility | Model, Role or Session |
| Role | Persistent purpose, scope, tasks and knowledge | Prompt, directory or temporary label |
| Appointment | Effective Agent assignment and generation | An `agent.role` field |
| Task | Role-owned goal, acceptance and progress | One model call |
| Execution | Actual work under an effective appointment | Accepted delivery |
| Message | Persistent responsibility-directed communication | An interrupt or authorization credential |
| Memory | Attributed, scoped knowledge with validity | Indiscriminate transcript retention |

Workspace retains environment/source-location semantics. Task, Run and Events share existing platform state; there is no independently editable second task list. Import version-controlled responsibilities/instructions/knowledge through [editable role files](ROLE_FILES.md) or import multiple roles atomically through [organization directory declarations](ORGANIZATION_FILES.md). Neither creates appointments nor runs models automatically.

Task status, native Run receipts and user acceptance are separate facts. Native success is not task completion. The target `Done` concept means accepted delivery, never merely an exit code, completed turn or nonempty text. Existing status spellings and organization mappings follow implementation; this document does not claim a wholesale rename.

## Minimal runnable path

Run from an installed package or the repository root with `PYTHONPATH=. python3`. This example uses temporary project/state directories and deterministic files: no model, service or model spending. `manual` is an execution-source label registered for this example, not a claimed native Runtime Adapter. IDs come directly from returned objects.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from praxismesh.sdk import Platform

with TemporaryDirectory(prefix='organization-doc-') as directory:
    root = Path(directory)
    project = root / 'project'
    project.mkdir()
    with Platform(root / 'data') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        service = platform.organization
        org = service.create('Local organization walkthrough', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Generalist', purpose='Deliver local work')
        agent = service.register(org.id, workspace.id, 'manual')
        appointment = service.acquire(agent.id, role.id)
        criterion = 'Result file contains 42'
        task = service.create_task(role.id, workspace.id, 'Write the result file', [criterion])
        execution = service.claim(appointment.id, appointment.token, task_id=task.id)
        assert execution is not None

        result = project / 'result.txt'
        result.write_text('42\n')
        assert result.read_text() == '42\n'
        service.checkpoint(execution.id, appointment.token, {
            'artifacts': [str(result)], 'pending_actions': [],
        })
        service.finish(execution.id, appointment.token, 'done', evidence={
            criterion: 'Read result.txt and verified its contents are 42',
        })
        service.release(appointment.id, appointment.token)
        assert platform.tasks.get(task.id).status == 'done'

    # Reopen after closing every connection: state does not depend on the original Agent session.
    with Platform(root / 'data') as platform:
        assert platform.tasks.get(task.id).status == 'done'
        checkpoint = platform.organization.get_execution(execution.id).checkpoint
        assert checkpoint['pending_actions'] == []
```

`finish(..., 'done', evidence=...)` records the caller’s acceptance claim. The example really reads/checks the file, but evidence text does not automatically prove an external outcome. The caller writes directly, so this does not establish Shell fencing or OS isolation.

A human-cancelled Task can be explicitly resumed without copying it or clearing deliverables:

```bash
praxismesh org task cancel TASK --reason 'Pause and inspect existing deliverables'
praxismesh org task requeue TASK --reason 'Prior execution confirmed stopped; continue the original task'
```

`TASK` is an existing ID. Requeue starts no Run/model. Unknown cleanup blocks it; unknown irreversible effects permit state-preserving investigation only, never blind replay. Dependencies still apply. Archived Roles/Organizations are not revived, and accepted tasks cannot be reopened here.

The local path above was previously exercised through organization creation, appointment, claim, file check, checkpoint, Done, release and state reopening. From another directory, install the package or use `scripts/praxismesh`.

Use `praxismesh organization` (alias `org`), with `--help` for `role`, `agent`, `appointment`, `task`, `execution`, `message`, `memory`, `intake` and `effect`. Controlled lease/execution operations require explicit generations; a current-role label cannot confer authority. Real models require a separately selected, installed and authorized Runtime.

### Select a Role at startup

`platform.organization_lifecycle.start(project, runtime, org_id=org.id, human_role_id=role.id, capabilities=...)` can select a responsibility without precreating a task. CLI: `org lifecycle start CWD RUNTIME --organization-id ORG --role-id ROLE`. HTTP `POST /api/organization-lifecycle/start` accepts `human_role_id`. Startup itself calls no model; execution still needs explicit authorization.

- Empty queues may yield valid Appointments with `execution=None`, `reason='no_ready_work'`; no synthetic busywork.
- A selected Role claims ready work only within that responsibility by existing priority. An explicit Task must match its Role/environment. Full capacity returns `roles_unavailable`, not a silent role change.
- Missing, cross-organization, archived or capability-incompatible Roles are rejected before Agent registration. Role selection neither upgrades capability nor grants tools.
- Reclaim expired leases before candidate selection. Old `running` work becomes eligible for `interrupted` takeover only after actual lease expiry. Reading output is not a heartbeat; no automatic native replay.
- Without an explicit Task, skip only claim-confirmed contention, unmet dependencies and pending old-resource cleanup, then select independent work by human flags/priority; a selected Role stays scoped to it. Preserve old checkpoints and cleanup unknowns without killing unknown executors. If nothing is transferable, stay idle. Explicit unavailable Tasks remain rejected and the newly acquired appointment is released; unrelated errors are not swallowed as contention.

Reproduce with `python3 -m pytest tests/test_organization_start_availability.py tests/test_organization_lifecycle.py tests/test_organization_role_start.py -q`, including real concurrent claims through two SQLite connections without models. Earlier integration of Role startup, lifecycle and collaboration CLI passed 16 cases across `test_organization_role_start.py`, `test_organization_lifecycle.py` and `test_organization_collaboration_cli.py`; these are local deterministic/process fixtures, not model-work acceptance.

For one authorized unit of work use `praxismesh org lifecycle work /path/to/project RUNTIME --execute`. It reuses selection/claim without manual Agent/Appointment/Execution ID copying. Idle work calls no Runtime; native non-success returns nonzero, with acceptance still separate. See [one-shot organization worker](ORGANIZATION_WORKER.md) for authorization, timeout, cleanup and result contracts.

### Identity recovery and organizational evolution

`platform.organization_lifecycle.recover(agent.id)` / `praxismesh org lifecycle recover AGENT` restores the same logical identity with a new appointment generation and selects work without calling models. Historical interrupted work gets preference only if its current Role is valid and capabilities still match. Moving work to a more demanding Role does not upgrade the original Agent or turn history into explicit human task selection.

`organization.recover_agent()` restores identity only, without acquiring a Role. Both validate active Organization and unreclaimed Workspace inside the identity write transaction. Rejection neither increments incarnation nor marks the Agent alive. Existing files, Task IDs, checkpoints and unknown external effects remain; role migration never authorizes replay.

Reproduce: `python3 -m pytest tests/test_organization_recovery_evolution.py tests/test_organization_recovery_evolution_api.py tests/test_organization_lifecycle.py -q`. Temporary SQLite, controlled files and HTTP verify recovery, not acceptance of the original task.

### Bind synchronous programs to the current Execution

`Platform.create_task()` creates Role-owned Tasks by default. A trusted host using `program()` must first claim work under an effective Appointment and pass `execution_id/token`; there is no fallback to an unappointed raw Run or automatic stand-in Agent registration.

```python
def run_checked_program(platform, workspace_id, appointment):
    criterion = 'Calculated result equals 42'
    task = platform.create_task(
        workspace_id, 'Run and verify a deterministic calculation',
        role_id=appointment.role_id, acceptance=[criterion],
    )
    execution = platform.organization.claim(
        appointment.id, appointment.token, task_id=task.id,
    )
    assert execution is not None
    run = platform.program(
        task.id, 'calculate', lambda: {'value': 6 * 7},
        execution_id=execution.id, token=appointment.token,
    )
    assert run.result['output']['value'] == 42
    assert platform.tasks.get(task.id).status == 'awaiting_acceptance'
    return platform.complete_task(task.id, {
        criterion: 'Read this Run’s structured output and confirmed value=42',
    })
```

The callback must be a trusted host-provided synchronous callable returning a persistable dictionary: no code imports from project configuration or unregistered asynchronous work. Success records program facts while the Task awaits acceptance. `process_exit_code=None` means in-process work, not a native exit code. Cleanup confirmation covers `synchronous_callback` only. Python callbacks cannot be forcibly cancelled; revoked appointments immediately fence later controlled commits. A callback that returns after losing its appointment cannot overwrite the outcome as success; external effects remain unknown and must not be replayed. Arbitrary callbacks are not OS sandboxes; use controlled writes and preserve native approvals.

The checked-program path was previously exercised in temporary SQLite through result verification, explicit evidence acceptance and reopening, using one explicitly registered Agent without models or external business actions.

## Unified organization intake

`platform.organization_router(resolver=None, services=None)` exposes the common entry point. `receive()` first persists original input, then applies explicit structured routing or a host-injected semantic resolver:

```python
router = platform.organization_router()
result = router.receive(
    org.id, 'Future research must address data leakage', request_id='research-rule-1',
    received_by=agent.id, intent='directive', role_id=role.id,
)
assert result['input']['content'] == 'Future research must address data leakage'
```

Pass `workspace_id=workspace.id` to `receive()`, `intake()` or `resolve_intake()` for project scope. Single-Role/organization Directives persist scope in canonical `directives.workspace_id`; `build_context()` deterministically matches Organization, Workspace, Role and optional Task, independent of semantic retrieval. Unscoped formal instructions may span work environments in the same Organization. A receiving Agent’s appointment is neither an implicit target Role nor an implicit long-term Workspace scope. Tasks/Questions without a target Role remain unresolved.

Explicit Workspace on pending input survives resolution and cannot be redirected. Resolving an active directive again cannot change its scope. Save a new directive and explicitly `override_directive()` instead. Replacements must be currently valid formal Directives—not discussions, questions, tasks or revoked records. A predecessor already superseded cannot be replaced by another directive; repeating the same revocation/replacement does not duplicate history. CLI `org intake --workspace-id` and HTTP intake/resolve share this behavior and reject cross-organization/reclaimed environments. Inbox notices remain message data, never directive authority or native authorization.

Scope/override regressions: `python3 -m pytest tests/test_organization_directive_scope.py tests/test_organization_directive_scope_api.py tests/test_organization_directive_override.py -q`. HTTP cases require `.[api,dev]` and temporary state only.

The workbench defaults formal instructions to the current project. Only explicit human selection permits all environments in the Organization; responsibility scope is separate. Receipts/history show persisted scope and identify inapplicable environments. Project/organization changes and successful saves restore the current-project default. Missing legacy `workspace_id` displays unknown, not global. Browser entry: `apps/web/node_modules/.bin/playwright test --config=apps/web/organization-directive-scope.playwright.config.ts`, with `PRAXISMESH_TEST_PYTHON` selecting an existing API environment, temporary databases/local services and no models.

A saved Directive can explicitly replace an old one from its receipt/history: select and preview the real valid predecessor, then confirm the existing atomic override API. Multi-Role options identify distinct targets and display each clause/environment, never treating an empty root Role as broadcast. The new Directive retains its own scope. Saving both records and replacing one are separate operations, not one transaction. After success show persisted `supersedes` and predecessor text. Failure/unknown outcome requires refresh, never auto-retry or assumed invalidation. Legacy responses lacking replacement history do not offer the action. Browser entry: `apps/web/node_modules/.bin/playwright test --config=apps/web/organization-directive-replacement.playwright.config.ts` with the same temporary backend.

`received_by` records the actual receiving top-level Agent, not the sole target. Without intent/resolver, preserve original input as `unresolved`. Repeated source/request IDs invoke no model/service and create no duplicate task; changed text or routing hints with the same ID are rejected. Parsing failures, permission denials and uncertain starts are not retried; references/errors stay inspectable.

Responses include `input`, `status`, `response`, `error`, `runtime` and `native_permissions_changed=False`. Semantic classification grants no native permission. Questions may return:

- `knowledge`: attributed public knowledge, ordered Role → explicit Workspace → Organization, at most 100 records total. Preserve `id/content/source` and `data_only`. Without Workspace, neither infer the receiver’s project nor enumerate other environments. Exclude other Roles and Task/Agent-private memory. Only valid `knowledge` records answer; formal instructions use deterministic loading. Known facts do not create Assistance; explicit professional judgment still may. See `tests/test_organization_public_question.py`.
- `state`: real task queue and unexpired appointments with observation time, not a live-process probe.
- `assistance_requested`: atomically save a specialist message and actual Role Task, even for a vacant Role. Reuse matching `ready/running/interrupted` work rather than another queue; returned `task_id/message_id` identify real records.
- `needs_assignment`: preserve input/request when the environment is ambiguous. Select explicit Workspace, receiver’s actual Workspace or the sole linked Workspace in that order; never guess among several.
- `answered`: return actual `reply` records from the original Assistance request, including body, sender, ID, time and request reference. Task Done/model completion is not an answer; replies supply their own citations without platform verification of truth.
- `service`: call a trusted deterministic read-only host service without requiring a live Agent in its Role.

Offline-question Tasks are claimable through `organization_lifecycle.start()` by Role/capability, without startup model calls. `organization.reply(execution_id, token, message_id, content)` atomically validates effective Execution/Appointment and original Role/Task/Slice; sender comes from the actual Agent. Save reply and parent `handled` state together. Requests bind to their actual task slice; use `inbox(role_id, slice_id=task.slice_id)` or execution context without widening isolation.

Every task-bound message, including task/directive notices, uses the persisted Task Slice; a different explicit slice is rejected and omitted slice does not mean public. Legacy task-bound records with null slice derive visibility from Task at read time, without rewriting/copying messages. Public Role notices stay visible across its tasks; explicit non-task collaboration slices remain supported. `GET /api/roles/{role_id}/inbox` accepts optional `slice_id`; omission returns public messages only. Workbench inbox defaults to public responsibility messages; selecting a Task uses its real Slice, new messages use that scope, replies retain original scope, and changing Role clears Task selection. Execution context, CLI and MCP use the same rule.

`router.response(input_id)` reads input and subsequent real replies in the same response shape. Repeated `receive()` also sees new replies rather than permanently caching Assistance. Reads strictly match request message, Organization, Role, Task and Slice. Knowledge/state/Discussion creates no extra assistance work. Replies remain `data_only`, not organizational instructions or permission grants.

HTTP reply: `POST /api/executions/{execution_id}/reply` with `token/message_id/content`; sender/Role are not caller-selectable. An execution-bound, explicitly enabled organization MCP exposes `message_reply(message_id, content)` using host-bound Execution/token. `GET /api/organizations/{org}/intake/{input_id}` validates organization ownership first, returns `404` across organizations and calls no model. Current/historical Questions support manual refresh; only expanded `assistance_requested` entries poll read-only every three seconds, stopping at `answered`. Display actual reply body, sender, ID and `reply_to`, never inferred answers from Task Done.

### One original input, multiple explicit responsibilities

Use `targets` with individual clauses for multi-Role Directives, not `role_id=None` as broadcast. One original input ID is retained; canonical `directive_targets` stores Role, optional Task, optional environment and clause. Only Directives support this form. Root `role_id/task_id`, empty targets, duplicate scopes and cross-organization targets are rejected, never widened to global.

```python
def save_shared_rule(platform, organization_id, developer_id, researcher_id):
    return platform.organization_router().receive(
        organization_id, 'Keep development APIs compatible; prioritize research leakage checks; other roles are unaffected',
        request_id='shared-rule-1', intent='directive',
        targets=[
            {'role_id': developer_id, 'content': 'Preserve interface compatibility'},
            {'role_id': researcher_id, 'content': 'Prioritize data leakage checks'},
        ],
    )
```

Workbench selection uses real Role IDs and explicit clauses. CLI `org intake --targets FILE` reads a JSON array file, not an inline JSON string. HTTP intake/interact/resolve accepts the same array. Context loads only clauses applicable to current Role/Task/Workspace, including `target_id`; human readers can still trace original input. Revoking the original invalidates every clause with an explicit whole-input warning. Task-bound clauses follow reassignment. Merge/split allocates inventory `directive_targets` explicitly without moving sibling Role branches.

Database v5→v6 adds canonical targets without guessing old intent, copying originals or adding a queue. Existing organization-global/single-Role instructions retain meaning; existing initialization locks/transactions protect migration and concurrent startup.

### Explicit native semantic resolution

`RuntimeResolver` reuses Platform Task/Run, native receipts and approval chains, not another Harness. The following may send original human input and responsibility summaries to the selected model and consume quota. Execute only when authorized; no new real-model call is claimed here.

```python
from praxismesh.organization_routing import RuntimeResolver

resolver = RuntimeResolver(
    platform, workspace.id, 'codex', execute=True, timeout=120,
    # model='an explicitly confirmed available model',
)
result = platform.organization_router(resolver=resolver).receive(
    org.id, 'In future research, inspect feature-stability regions before pursuing complex models',
    request_id='semantic-rule-1', received_by=agent.id,
)
```

No default model selection, production-pool edits or provider/account/channel fallback. Resolution enforces `read-only`; incapable adapters reject before launch rather than escalate to `read-write`. The native Claude Code adapter provides no read-only guarantee; choose a capable Runtime or user-approved isolated environment. Output violating `ROUTE_SCHEMA`, extra fields, cross-organization ownership or explicit ambiguity cannot automatically become a Directive.

A trusted host may inject `resolver(payload) -> dict | JSON str`. Payload includes original text/input ID, receiver, Organization, valid Roles, linked Workspaces, pending-task summaries, service descriptions and `ROUTE_SCHEMA`. Output requires `schema='agentos.organization-route/1'`, `intent`, `role_id`, `workspace_id`, `task_id`, `ambiguous`; optional `query`, `question_kind` (`knowledge/status/judgment`) and `service/arguments` support retrieval/services. Injection is trusted capability, not free quota, network authorization or machine isolation.

`task_id/run_id` references identify actual platform records. Missing `served_model/usage` stay unknown, never inferred from requested model. A successful classification Run leaves its tracking Task awaiting acceptance; valid JSON does not prove correct semantics.

### Answer public facts without unnecessary specialist tasks

Save public organization/workspace facts with `organization.remember(org_id, 'organization', org_id, content, source=...)` or `remember(org_id, 'workspace', workspace_id, ...)`, then ask through `organization_router().receive(..., intent='question', role_id=..., workspace_id=...)`. No Agent switching or Role-memory copying is required. Hits preserve Memory ID/source as `data_only`, not human directives, with no extra Assistance Task. Never enumerate other Workspaces or merge private Task/Agent memory. Without relevant facts, retain explicit assignment/Assistance rather than invent conclusions.

### Stable services need no model

```python
from praxismesh.organization_routing import ServiceRegistry

services = ServiceRegistry()
services.register(org.id, role.id, 'dataset-status',
                  lambda arguments: {'status': 'ready'}, read_only=True)
# A known interface can be called directly without model-based interface selection.
output = services.call(org.id, role.id, 'dataset-status', {})
```

Only trusted host callables may register; never import arbitrary code from messages/project configuration. The registry is process-local, not another durable task/service database. Semantic questions cannot call writable services. Direct host writes need separate explicit authorization, never inferred from model output.

## Organizational evolution

`platform.organization_evolution` exposes explicit operations, not periodic automatic redesign:

| Operation | Contract |
| --- | --- |
| `inventory(role.id)` | Read owned Task, Memory, Directive and Message IDs first |
| `resize(role.id, capacity)` | Count only unexpired active appointments/switch reservations; no random eviction, resource cleanup or multi-Role Agent conversion |
| `merge([role_a.id, role_b.id], 'Stream', purpose='Shared value stream')` | Create a combined responsibility, migrate work preserving Task/knowledge IDs, archive old Roles |
| `split(role.id, parts, assignments)` | Define new Roles and explicitly map every inventory ID to `part.name`; no knowledge broadcast or dropped unassigned work |
| `transfer(source.id, target.id)` | Transfer durable responsibility/data; old generations cannot commit |
| `archive(org.id)` | Archive without deleting source, work or deliverables |
| `metrics(org.id)` / `suggest(org.id)` | Derive suggestions from actual queues/execution/messages; no automatic changes or invented costs |

Task-bound messages/instructions follow their tasks after split/merge; new boundaries remain explicit. `cleanup_unknown` means resources are not confirmed reclaimed, not safe external replay. Role/model changes do not alter native approvals or business authorization.

### Propose Roles from project maps

```python
plan = platform.organization_evolution.propose_roles(org.id, workspace.id)
# Present for human confirmation; names/purposes may change, source_refs must remain intact.
# Apply only after actual human confirmation, not automatically after analysis.
# platform.organization_evolution.apply_role_proposals(
#     org.id, workspace.id, plan['proposals'], confirmed=True,
# )
```

`propose_roles()` reads persisted semantic business regions, not one Role per directory, and calls no model during preview. One responsibility may span regions. Missing semantic evidence returns `unknown` with a minimal Generalist candidate, not claimed business understanding. Proposals preserve Organization/Workspace/map time/input revision/region file references. `apply_role_proposals()` requires explicit human confirmation, revalidates persisted sources and writes atomically. Reject cross-scope, stale/tampered provenance and batch name conflicts without partial application. Synthetic-region tests do not establish model-quality acceptance.

APIs: `GET /api/organizations/{id}/role-proposals?workspace_id=...`; `POST /api/organizations/{id}/role-proposals/apply` with `workspace_id`, original `proposals` and `confirmed: true`. The workbench separates Organization, tools, controls and proposals; preview never applies automatically.

The interaction graph reads the same Snapshot: registered Agents, Roles and unregistered message sources are distinct. Solid edges are unexpired effective appointments; dotted edges are switch reservations, not execution authority; dashed edges are persisted message flow. Vacant Roles remain visible; historical sender responsibility is not inferred from current appointments. Hover/select exposes real records and the relationship table retains individual messages. The graph calls no model, changes no appointment and does not equate registration with online presence. Expired appointments leave effective edges; refresh updates other data.

## MCP: fixed responsibility, no organizational recruitment

Organization MCP uses a separate entry point from existing platform MCP without modifying frozen Runtime/MCP paths:

```bash
praxismesh --data-home STATE org mcp --workspace-id W --role-id R
# Enable execution tools only after a real host-bound Execution/generation and explicit authorization:
praxismesh --data-home STATE org mcp --workspace-id W --role-id R \
  --execution-id E --token N --enable-execution
```

`STATE/W/R/E/N` are real host-selected identities, not fabricated authorization. Default is read-only; queues expose public summaries only for the bound Workspace, and context requires a valid bound Execution. Enabled execution tools checkpoint/deliver/record effects/run/cancel that Execution; they expose no `register/acquire/claim` and cannot switch Role or register top-level Agents through tool arguments. Native approvals remain authoritative; MCP bindings are not same-UID OS sandboxes. `org lifecycle start` does not call models; `org execution run` is explicit native execution.

## Migration and rollback

- Source development uses an explicit `PRAXISMESH_DATA_HOME`, importing no credentials, sessions, ledgers or business state from installations such as `~/.claude/AgentOS`.
- `Store` owns all database state. Initialization locks/transactions protect migrations. Existing Tasks/Runs are not copied into a second truth source.
- Development database v6→v7 adds nullable `directives.workspace_id` using [SQLite ADD COLUMN](https://sqlite.org/lang_altertable.html#alter_table_add_column), without copying Tasks, Messages or original instructions. Legacy records retain saved meaning; do not infer scope from receiver/discussion/old hints. Add explicit replacement directives to narrow scope. Old programs must reject v7; rollback restores a complete pre-upgrade backup. Only temporary SQLite migration is documented here, not production migration.
- `TaskManager.create()` retains legacy/operational tracking, not the formal organization-work contract. New work uses `platform.create_task()` or explicit-Role `organization.create_task()`. The former uses a linked Organization’s persistent Generalist and rejects ambiguous multi-organization ownership. CLI/API share this formal entry; historical records are not claimed fully migrated.
- Human `platform.run()` executes formal work with a real top-level Agent/Appointment, then closes the short-lived Agent and revokes its appointment. Native success sets `awaiting_acceptance`; `platform.complete_task()` accepts actual human evidence even after all Agents exit.
- Explicit `platform.run_execution()` retains current Execution/Appointment and leaves Task `running` until fenced `finish()`. Human convenience entry points do not grant Agents token bypass; receipts/exits are not human acceptance.
- Session resume validates current Task, selected Runtime and saved Session ID before adapter/Run creation. Changing Runtime cannot turn one client’s Session into another’s. Explicitly start a new session from role work/checkpoints instead of cross-client `resume`. Same-Runtime resume survives platform reopening; same-name sessions in another Runtime cannot override ownership. Reproduce with `python3 -m pytest tests/test_runtime_session_scope.py tests/test_organization_runtime.py tests/test_platform.py -q` using local synthetic processes only.
- `organization.adopt_task(task.id, role.id)` explicitly adopts historical work while retaining Task/Run IDs and inventing no historical Agents/appointments. Active/unrecovered Runs block adoption. Accepted success maps to `done`; unknown/awaiting-acceptance results become inspectable interrupted state. Checkpoints include `prior_run_ids`; inspect previous deliverables/effects before proceeding, never auto-rerun.
- Internal semantic calls preserve actual operational Task/Run and existing parent Agent/Role/Appointment/Execution links; missing parents remain unknown, not fabricated members. Linked parent generations are validated in the formal-routing write transaction.
- Tables/columns/indexes establish structure, not complete endpoint integration. In-progress migrations are not automatically release-ready or production-compatible.
- Unsupported database versions must be rejected, never silently downgraded. Stop relevant writers and restore the full pre-upgrade backup; do not delete added tables or manually lower schema versions.
- Migration/archive never deletes source, uncommitted work, Tasks, Run logs, memory or deliverables.

No production upgrade, rollback or service restart is claimed by these source changes. Verify actual version/data compatibility on an independent copy before deployment.

## Separate appointment, execution and resource locks

Appointment validity includes Agent identity, Appointment ID/generation, effective state and unexpired lease. One Agent has one effective appointment; a Role defaults to one appointee. Acquire/renew/release/revoke/switch use atomic transactions, not independent Agent/Role bindings. Reclaim expiry again inside acquire/switch write transactions so time spent before the transaction cannot preserve expired seats.

Execution claims separately prevent duplicate task ownership. Vacancies do not fail Role-owned Tasks. Interrupted work retains progress/deliverables and prefers recovery without cross-model replay. Default `claim()` skips nontransferable tasks so unknown old resources do not block independent work. Explicit `task_id` stays strict, never silently substituted.

Formal dependencies must share an Organization during creation, incremental declaration and adoption. `platform.tasks.depend()` / `praxismesh task depend TARGET SOURCE SUMMARY` does not relax this merely because Organizations share Workspace. Adopt unowned sources into the right responsibility first, then targets, preserving Task IDs/public summaries without guessed Roles or historical Agents. Unadopted legacy targets retain old dependency compatibility; public summaries remain `data_only` without private context or permission transfer.

`platform.create_task()` defaults formal work to Ready. Before first claim, the same dependency command can add prerequisites; unmet dependencies and Pending state commit together, then return to Ready after source acceptance. Completed prerequisites do not block. Once any Execution/Run history exists—even after explicit requeue to Ready—the dependency contract cannot be retroactively changed; create a new Task instead.

Execution-bound MCP uses `organization_get()` to discover same-organization Roles and `context_get().dependencies` for declared public contracts. `build_context()` returns the same `TaskManager.dependencies()` fields (`source_task_id/summary/status`) without private source context, constraints, checkpoints, memory or messages. Dependencies are `data_only`, never instructions/directives. SDK prompts include them once, not duplicated in organization state; revoked bindings remain rejected.

Resource conflicts are separate: different Roles/Tasks can write the same file. Controlled `write_file()` checks generation/version and, after syncing its temporary file but before replacement, rechecks symlinks, actual contents and appointment generation. Concurrent creation/edit/deletion/link replacement rejects the commit, preserves user changes, removes only its own temporary file and advances neither database version nor write event. Re-read and explicitly merge; never auto-overwrite/retry. Slow writes crossing lease expiry also reject. Reproduce with `python3 -m pytest tests/test_organization_file_fencing.py -q`. This is not filesystem atomic CAS: an uncontrolled same-UID write can still race the final check and `os.replace()`. Direct Shell writes need worktree separation, runtime termination or real isolation.

### Leases are not process sandboxes

Lease expiry revokes protected commits, not proof that old processes exited. Every controlled writer must reject obsolete generations; a check followed by unconditional writing still races.

Role switching/revocation/takeover must handle active writable tasks and internal executors. Unproved cleanup stays unknown/pending. Cancelling work with active internal executors marks resources `unknown` even before Runtime launch and delegates cleanup to the host; no new responsibility activates before confirmation. Cleanup probes run outside transactions; late failures cannot revoke another host’s committed `confirmed` fact. Local client exit proves no remote/container/service cleanup.

If real processes require cleanup, a switch first fences the old appointment and reserves the target as `switching` transactionally. Reservations prevent competing acquisition but confer no execution authority. Activate only after confirmation. Unknown cleanup retains the reservation until expiry; repeating the same target switch can activate after confirmation without pretending unknown is success.

Lifecycle and work status differ: waiting for tools/user input or temporary model unavailability does not mean Agent death. Updating database liveness is not a real heartbeat/process probe/session recovery.

### Local owner-death cleanup

Before native launch, the Linux owner watchdog becomes a subreaper and creates an independent lifetime pipe. Host death closes its write end; EOF triggers cleanup of the actual owned PPID descendant tree, not just outer PGID/SID. Siblings/native children must not inherit the writer. pidfd plus process starttime checks prevent signaling unrelated reused PIDs. `owner.json` (`0600`) records actual direct-child exit, `scope='process_tree'` and cleanup facts. Confirm only after collecting the direct child and observing no kernel children. Watchdog exit is not native/business success.

Platform enables this for organization-owned local `ProcessRuntime`; operational callers may explicitly select `owner_protection=True`, as RuntimeResolver does, without a second top-level Agent or permission/routing changes. Historical verification covered four real-process helper cases (`tests/test_runtime_owner.py`) and eleven integrations (`tests/test_organization_runtime.py`): host SIGKILL, new SID, double-fork daemon, native/grandchild cleanup, unrelated-process preservation, owner facts after restart, unknown Run state and checkpoint/deliverable-preserving takeover without replay.

This is not OS isolation. Watchdog SIGKILL, PTY, remote and external services are outside the local-tree guarantee. New SID/double-fork owned descendants are tested, but an exited outer PGID alone still proves no inner cleanup. Legacy `group` facts cannot become `process_tree` confirmation. Missing pidfd means protection cannot be claimed enabled; legacy Runtimes default off. Recovery consumes actual owner cleanup facts, never kills based solely on old PIDs, and preserves unknowns.

## Human instructions and semantic routing

Any top-level Agent may receive input; the receiver is not the Organization’s highest decision-maker.

| Kind | Behavior | Invalid inference |
| --- | --- | --- |
| Question | Query real accessible state/knowledge; request specialist help when needed | Every answer is a live verified fact |
| Task | Persist goal, acceptance and ownership | Automatic production authorization |
| Directive | Preserve original text, source, unique ID, scope, validity and history | Similarity ranking may omit mandatory instructions |
| Discussion | Retain discussion status | Automatic formal decision or refactoring task |

Missing target/reliable classification stays pending, not dropped or keyword-confirmed. Reused idempotency keys validate original content/scope. Inboxes persist despite offline Roles. Ordinary notices queue without arbitrary tool interruption; human stops/revocations fence future controlled operations and reclaim manageable resources.

Explicit Workspace limits question-state results to that environment. Explicit Task derives persisted Role/Workspace and preserves Task scope. Unscoped Role queries may span its environments. Filter before limits so other queues neither crowd out matching tasks nor create false truncation. State queries create no work and probe no Runtime; professional judgment retains Assistance. SDK/HTTP share `tests/test_organization_question_scope.py` coverage.

Load effective organization principles, Role instructions and current constraints deterministically. FTS5/optional vectors supplement knowledge, not basic instruction applicability. Public expertise access is not Role execution authority. [Explicit role learning](ORGANIZATION_LEARNING.md) makes native experience retrievable without promoting it to directives.

`remember(..., supersedes=memory.id)` requires a still-valid predecessor with matching Organization/level/owner. Stale pages/clients cannot replace invalidated versions; reread the effective version. Validate and replace in one write transaction so concurrent updates have one winner rather than forked formal instructions. After explicit revocation, independently sourced new evidence may create a record without `supersedes`; preserve revocation/provenance history.

Actual Runtime input separates effective `instructions/directives` from identity/inbox/recovery `data_only`. Current constraints remain from the original Task, not claims in old messages/checkpoints. [Real-process stdin tests](../tests/test_organization_prompt_authority.py) verify segmentation and source preservation, not model injection resistance or OS isolation.

## Collaboration and external capabilities

- **Collaboration:** time-bounded deep work on unsettled questions, with explicit scope/end conditions.
- **Service:** stable program/API/tool capability without a model discussion on every call.
- **Assistance:** local specialist support without automatic transfer of original ownership.

Appointees use [cross-Role specialist requests](COLLABORATION.md) through SDK, fenced HTTP or execution-bound MCP to create durable target work/read linked replies. They neither share source-task private context nor acquire appointments for the target Role.

Subagents/Teammates belong to top-level Agents; new sessions are not automatically organizational members. Recording internal identities/costs does not imply capture of every descendant of every Runtime.

`organization_evolution.metrics(org.id)['usage']` derives observed parent Agent/historical Role/Task attribution from existing receipts/internal results. HTTP `GET /api/organizations/{id}/metrics` and `org evolution metrics ORGANIZATION_ID` share it without a new cost ledger. Scope is `observed_receipts_only`; missing costs stay unknown. `cost_usd` requires a complete sum, `reported_cost_usd` is the attributable portion, `cost_status` is `not_measured/partial/reported`, and `billing_verified` stays `false`. Resumed cumulative cost contributes only a verifiable delta; missing baselines, resets or uncertain parent/child overlap are not blindly summed. Client estimates are not bills; internal costs are not inferred from parent-model prices. ACP context `used/size` is not cumulative tokens. Preserve SeatMux `total_tokens/thought_tokens/cached_read_tokens/cached_write_tokens` without adding totals to components or estimating USD. Historical coverage included 17 targeted cases and HTTP consumers, not complete arbitrary-Runtime reporting or billing acceptance.

llm_gateway owns concrete model configuration/pools; SeatMux is external, not organization Core. Do not change pool order, authentication, native approvals or paid fallback. Requested models are not necessarily served models; missing usage/served model stay unknown.

### Historical sender responsibility

Controlled request/reply Messages expose `sender_agent_id`, `sender_role_id`, `sender_execution_id`, `sender_appointment_id`, projected from matching immutable `organization.requested` / `message.replied` events and historical Execution/Appointment—not current Agent roles. Switching, task transfer, archival and reopening cannot rewrite sender history. HTTP/MCP/inboxes/replies use the same projection; the workbench shows responsibility at send time.

Keep original `sender` labels. Without matching controlled events, all four fields are `null`; a label matching an Agent ID is not verification. Provenance confers no current execution rights, reveals no fencing token and changes no slice visibility. No schema bump, backfill, audit table or second log is needed.

Reuse existing immutable events/appointments rather than an audit framework. References: [GitHub actor identifiers](https://docs.github.com/en/organizations/keeping-your-organization-secure/managing-security-settings-for-your-organization/audit-log-events-for-your-organization), [event-driven audit implementation](https://github.com/glueful/audit), without copied implementation. Reproduce with `python -m pytest tests/test_organization_message_identity.py tests/test_organization_message_identity_api.py tests/test_organization_message_identity_mcp.py -q`: temporary SQLite, HTTP/MCP and local fixtures, no model.

### Optional organization vector retrieval

Default remains FTS5/escaped LIKE; old `context_index` does not enable organization RAG. A trusted host may inject an already configured/authorized `QdrantMemoryIndex` as `organization_index`, then explicitly index selected knowledge Memory IDs:

```python
def add_searchable_role_knowledge(home, index, organization_id, role_id):
    from praxismesh.sdk import Platform
    # index is an explicitly configured host object, never constructed from HTTP arguments.
    with Platform(home, organization_index=index) as platform:
        memory = platform.organization.remember(
            organization_id, 'role', role_id,
            'Retrieval example: preserve interface compatibility', source='Host example input, not an empirical finding',
        )
        platform.organization.memory_retrieval.index(
            organization_id, 'role', role_id, [memory.id],
        )
        return platform.organization.memories(
            organization_id, 'role', role_id, query='interface compatibility',
        )
```

Index 1–100 explicitly selected knowledge IDs per call, deriving metadata without copying bodies. Fuse lexical/vector results, then revalidate Organization/scope/owner/valid against current SQLite and read source truth; never trust backend identity metadata. Knowledge answers use the same retrieval; mandatory instructions/constraints bypass similarity/ranking via direct SQL. Ownership/validity changes prevent old vectors crossing scope; semantic projections require explicit rebuilding while lexical reads immediately use current ownership.

Trusted HTTP/MCP hosts pass `organization_index=index` to `create_app()` / `create_server()`. Callers cannot choose index paths/models/downloads. Defaults load no optional models. Explicit backend failure returns safe errors, not fake retrieval success. Embedders/external Qdrant require separate authorization. Deterministic bridge/HTTP/MCP fixtures establish wiring, not real Qdrant/embedding quality or production effects.

### SeatMux source and adapter boundaries

An earlier authorized read-only review inspected actual external SeatMux source. These references are relative to that repository; no source, deployment credentials, account state or sessions were imported:

| Interface | Preserved contract |
| --- | --- |
| `src/seatmux/models.py:21`, `:40`, `:111`, `:122` | Separate Harness, Account, RunRequest and RunResult; neither account nor Run becomes an organization Agent/Appointment/Task |
| `src/seatmux/adapters/registry.py:10`, `:42`; `src/seatmux/cli.py:146` | Canonical harness/aliases, model-session vs one-shot run, actual stdin JSON; tools need native authorization |
| `src/seatmux/store.py:311`, `:379`; `src/seatmux/operations.py:222`, `:298` | Atomic account leases, PID identity, maintenance locks, finally release; no second pool or failure replay |
| `src/seatmux/adapters/acp.py:55`, `:157`, `:308`; `src/seatmux/runtime.py:180` | OAuth/session/model/prompt, actual usage, permission_required, cancellation; native exit and cleanup are separate from delivery |
| `src/seatmux/messages.py:108`, `:237`; `src/seatmux/web.py:101`, `:249` | Caller/registered relay owns tools; in-memory Jobs do not replace durable Tasks; cancellation/permission futures grant no business authority |

These interfaces support independent native-service integration, not a mandatory fixed-target gateway dependency. The current adapter promises neither interactive approvals nor read-only isolation and never auto-adds `--allow-tool`; calls requiring unsupported guarantees reject before startup. Static review/synthetic tests are not provider/production acceptance. Missing actual model/cost remain unknown; earlier denied review calls remain failed evidence, not retroactive successes.

## Research and tradeoffs

Public research used generic technical queries without private source, user identity or business information. Candidates informed design without copied code, new dependencies or claims of a full license audit.

| Reference | Reusable idea | Decision |
| --- | --- | --- |
| [SQLite transactions](https://www.sqlite.org/lang_transaction.html) | Single-writer transactions, `BEGIN IMMEDIATE`, `SQLITE_BUSY` | Reuse SQLite; no single-node Redis dependency |
| [Distributed locking](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html) | Writers validate monotonically increasing fencing tokens | Bind generation to controlled commits; lease is not filesystem isolation |
| [deskd control plane](https://github.com/hongdp/deskd/blob/main/docs/control-plane.md) | Durable responsibilities, inboxes, state and controlled writes | Reference ownership, not container/credential/Git-broker architecture |
| [durable-agent-kernel](https://github.com/MarkLernReBar/durable-agent-kernel) | Validate old-attempt submissions and durable executions | Reuse Task/Run/Events |
| [sqlite-durable-workflow](https://github.com/eatdrop/sqlite-durable-workflow) | Leases, stale-worker fencing, unknown delivery | Reference failures without copied implementation or another queue |
| [iterion resume](https://github.com/SocialGouv/iterion/blob/main/docs/resume.md), [durare durability](https://github.com/SamuelXing/durare/blob/main/src/durability.rs) | Stable IDs; effects can outlive cancellation | Retain requeue/Execution/effects, no extra dependencies |
| [Semantic Router](https://github.com/aurelio-labs/semantic-router), [architecture](https://docs.aurelio.ai/docs/semantic-router/v1/user-guide/concepts/architecture) | Explicit abstention, injectable scorers | No embedding/calibration dependency in dependency-free Core |
| [sovereign-agent fencing/recovery](https://profrodai.github.io/sovereign-agent/docs/v1-unit8-supervisor-fencing-recovery.html) | Durable identity differs from instances; fencing differs from termination | Clarify boundaries without claiming its capabilities |
| [Team Topologies](https://teamtopologies.com/key-concepts) | Value streams, cognitive load, three interaction modes | Adapt the user-provided theory to Agents rather than copy human job structures |
| [subreaper](https://man7.org/linux/man-pages/man2/PR_SET_CHILD_SUBREAPER.2const.html), [pidfd signaling](https://man7.org/linux/man-pages/man2/pidfd_send_signal.2.html), [death-pipe sibling tests](https://github.com/gadievron/raptor/blob/91c76175/core/sandbox/tests/test_death_pipe_sibling_fds.py) | Stable process references and lifetime-pipe inheritance | Adapt concepts without copied code or claims of a general process sandbox |

Book chapter/page references in the user-provided target design (*The Mythical Man-Month*, *Team Topologies*) were not independently reverified by rereading both books. Package-index/domain/trademark clearance of PraxisMesh is not complete; uniqueness/registrability is not claimed.

## Verification boundaries

Separately verify concurrent appointments, same-Agent dual-role conflicts, expiry, stale commits, exclusive claims, restart persistence, switching, internal executor invalidation, directive idempotency, vacant-role inboxes and irreversible-effect recovery. Platform/process tests establish their specific paths, not real-model or production outcomes. At most three test files per batch and one heavy job at a time. Native models, remote processes, production services and irreversible actions need their own authorization/evidence. Preserve denials; do not replay across accounts/models/channels or count failed calls as delivery.

### Historical measurements: 2026-12-10

These were earlier actual command/log results checked during integration. They are not new English-migration results, delegated successes after denied tools, or additive counts across overlapping batches.

| Scope under `tests/` | Recorded result |
| --- | --- |
| `test_organization_human_recovery.py`, `test_organization_cancellation.py`, `test_organization_cli.py` | 26 passed: internal cancellation, late cleanup race, local process and explicit recovery |
| `test_organization_recovery_safety.py`, `test_organization_concurrency.py` | 14 passed: transaction-time expiry and exclusivity |
| `test_organization_queue_availability.py`, `test_organization.py`, `test_organization_concurrency.py` | 25 passed: skip unknown-resource work by default, strict explicit targets, preserved checkpoints/effects |
| `test_organization_file_fencing.py`, `test_organization.py`, `test_organization_concurrency.py` | 26 passed: slow-write expiry, file preservation and restart takeover |
| `test_organization_resize.py`, `test_organization_evolution.py`, `test_organization_directive_evolution.py` | 26 passed: expired active/switching seats, protected live reservations |
| `test_organization_runtime.py`, `test_organization_lifecycle.py`, `test_organization_program.py` | 27 passed: processes, abnormal exits, old sessions, model failure and cleanup |
| `test_organization_message_scope_api.py`, `test_organization_api.py` | 17 passed: HTTP/CLI slice boundaries; Starlette/httpx deprecation warnings |
| `test_organization_message_scope.py`, routing `test_two_connections_route_one_input_without_duplicate_tasks` | 8 passed: new/legacy slice handling, idempotency and reply isolation |
| `test_organization_mcp.py`, `test_organization_retrieval_api.py` | 12 passed: official MCP memory/stdio, Role/generation/slice boundaries, local execution/cancel and HTTP retrieval |
| `test_organization_memory_updates.py`, `test_organization_memory_updates_api.py`, `test_organization_retrieval.py` | 21 passed; new tests Ruff-clean: five-level stale-update rejection, one writer across connections, nonforking directives, HTTP/lexical/vector compatibility |
| Three `test_mcp_server.py` cases: real stdio, explicit execution, two-stdio exclusivity | 3 passed: one real fixture invocation, Run success separate from acceptance |
| `test_organization_collaboration_stdio.py` | 1 passed: two real CLI stdio servers, idempotent specialist request/reply, revoked-binding rejection; `.migration/org-collaboration-stdio.log` |
| `test_organization_learning_stdio.py` | 1 passed: generation-bound knowledge writes across two stdio servers, retrievable but not directive authority, old/new writes rejected after revocation; `.migration/org-learning-stdio-final.log`; [learning contract](ORGANIZATION_LEARNING.md) |
| `test_organization_dependency_scope.py`, `test_organization.py`, `test_workflows.py` | 30 passed: SDK/CLI/HTTP/adoption scope, cross-Role dependencies, source-before-target adoption, legacy contracts and local fixture chain; `.migration/org-dependency-scope-integrated.log` |
| `test_organization_dependency_ready.py`, `test_organization_dependency_scope.py`, `test_workflows.py` | 26 passed; new tests Ruff-clean, affected race case passed after style fix: Ready dependencies, source delivery, immutable post-execution contracts, independent-connection race; `.migration/org-dependency-ready-u06rjsxe/` |
| `test_organization_dependency_context.py`, `test_organization_prompt_authority.py`, `test_organization.py` | 16 passed; new tests Ruff-clean: public dependencies in Core/official MCP, reopening/revocation/private-data isolation and one stdin data_only copy; `.migration/org-dependency-context-_0zijb_w/`; no model injection-resistance claim |
| `test_organization_all_agents_exit.py` | 1 passed in 0.48 s, Ruff-clean: two real Agents write/checkpoint then close, offline input/reopening/new explicit Role takeover, retained knowledge/constraints/effects and rejected stale commits/replay; `.migration/org-all-agents-exit-pj778ff_/` |

The first system-Python message regression failed collection because `fastapi` was missing; an existing isolated environment then passed API checks without dependency installation. The first two browser files had 3 passes/2 failures caused by assuming Workspace selection survived reload. Corrected navigation plus a new slice-inbox case passed the affected batch (3 cases, 19.3 seconds); the other 3 retained earlier evidence, not a claimed full rerun. TypeScript `--noEmit` passed.

Current reproduction commands (replace with a listed batch; at most three files):

```bash
PYTHONPATH=. python3 -m pytest tests/test_organization_cancellation.py tests/test_organization_recovery_safety.py tests/test_organization_file_fencing.py
node apps/web/node_modules/typescript/bin/tsc --noEmit --project apps/web/tsconfig.json
# PYTHON selects an existing pytest/fastapi/httpx/uvicorn environment.
PRAXISMESH_TEST_PYTHON="$PYTHON" npm --prefix apps/web run test:browser -- --config organization.playwright.config.ts
```

The original environment lacked `ruff` and optional `mcp`. A separate `.migration/org-mcp-venv` installed declared `.[mcp,api,dev]` and official `mcp==1.30.0`, passing the 12 protocol/HTTP cases without skips: `.migration/org-mcp-venv/bin/python -m pytest tests/test_organization_mcp.py tests/test_organization_retrieval_api.py -q`, log `.migration/org-mcp-protocol.log`. Existing environments/services/permissions were unchanged.

After separately installing `ruff==0.17.7`, only new `test_organization_recovery_safety.py`, `test_organization_human_recovery.py` and `test_organization_queue_availability.py` had unused unpacked variables renamed. All three passed Ruff and all 18 batch cases passed (`.migration/org-new-tests-ruff-fixed.log`, `.migration/org-final-incremental-tests.log`). This is not repository-wide lint acceptance: `organization.py` retained five existing diagnostics (two import-order issues, one broad cleanup catch, two type checks retaining public `ValueError`), documented in `.migration/org-core-ruff.log`; error/cleanup contracts were not weakened for lint.

An earlier configured Sub selected `hydrogen4`/SeatMux ACP, but `run_command` returned `permission_required`; it delivered no review and was not replayed through another model/channel. None of these historical measurements establish provider quality, production migration, remote/container cleanup or arbitrary-Shell OS isolation. Production configuration, services and business authorization were not changed.
