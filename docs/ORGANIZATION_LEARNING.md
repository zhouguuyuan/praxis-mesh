# Execution experience as role knowledge

Execution-bound organization MCP exposes `role_knowledge_remember` for explicitly saving shareable role experience. Successor Agents retrieve it through existing `memory_search` without host-managed copies.

## Tool contract

The tool exists only when a trusted host prebinds valid Workspace, Role, Execution and token identities and explicitly enables `enable_execution=True`:

```text
role_knowledge_remember(content: str, supersedes: str | None = None)
```

It returns `memory`, `data_only=True` and `native_permissions_changed=False`. Memory is the existing object, not another notebook/queue.

- Actual Appointment/Task ownership determines Role. Kind is fixed to `knowledge`, source to `execution:<actual-Execution-ID>`. Callers cannot select organization, role, kind, source or token.
- Content is 1–64000 characters. Save explicit reusable experience with provenance, not automatic extraction of private context, internal reasoning or entire transcripts. Role storage makes content readable to future legitimate retrievers of that responsibility.
- Updates require a currently valid `supersedes` ID and may replace only ordinary Execution-generated knowledge in the same Role. Actual `role.knowledge_learned` events verify provenance; manually supplied `execution:` prefixes are not proof. Human/file-sourced knowledge and formal instructions/constraints cannot be replaced. Humans retain existing correction/invalidation interfaces.
- Valid Execution/token checks, versioning, Memory/FTS writes and provenance events share one SQLite write transaction. Expired/revoked/completed/moved ownership rejects writes; old content cannot bypass generation checks through retry.
- Exact repeated content/supersedes from one Execution reuses the original Memory ID while that version remains active. Once updated further, stale updates cannot fork history.
- Events associate actual Task, Execution, Agent, Role and Memory. Provenance establishes origin, not model correctness, task completion or verified costs.

Default read-only services omit the tool. `OrganizationService.learn()` reuses `remember()` transaction logic without new version tables, background distillation Agents, permission systems or RAG services.

## Five-layer retrieval

`memory_search(query, limit=10)` retains its arguments, accepting no self-reported scope, owner, Task or Agent. Without an Execution binding, it searches public Organization/current Workspace/current Role records. A valid host-bound Execution adds private memory from its unique Task and actual Agent, even when write tools remain disabled.

Generation/ownership checks and private retrieval share one transaction. Revocation, completed execution or moved Task ownership rejects retrieval rather than silently returning no records. Other Tasks, Agents and Roles do not become visible through matching search terms. Legacy Platform Context adds public Workspace material only, without trusting caller-supplied Slice identities to expand private scope. Results remain `data_only`.

## Offline inheritance example

No models/services are started. IDs derive from actual results; after appointment release, a successor claims the original task and retrieves prior experience.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from praxismesh.sdk import Platform

with TemporaryDirectory() as temporary:
    root = Path(temporary)
    project = root / 'project'
    project.mkdir()
    home = root / 'state'
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create('Knowledge inheritance example', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Research')
        task = service.create_task(role.id, workspace.id, 'Check experimental results', ['Checked'])
        first = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(first.id, role.id)
        execution = service.claim(lease.id, lease.token, task.id)
        memory = service.learn(execution.id, lease.token, 'Experimental samples need out-of-period controls.')
        assert memory.kind == 'knowledge'
        assert service.learn(execution.id, lease.token, memory.content).id == memory.id
        service.release(lease.id, lease.token)
    with Platform(home) as reopened:
        service = reopened.organization
        successor = service.register(org.id, workspace.id, 'manual')
        next_lease = service.acquire(successor.id, role.id)
        next_execution = service.claim(next_lease.id, next_lease.token, task.id)
        inherited = service.memories(org.id, 'role', role.id, query='Experimental samples')
        assert [item.id for item in inherited] == [memory.id]
        context = service.build_context(next_execution.id, next_lease.token)
        assert context['instructions'] == []  # Experience is not a new directive.
```

Similarity or imperative text cannot promote knowledge into deterministic instructions. Knowledge records never replace acceptance. This does not claim proven model injection resistance or native OS sandboxing.

## Verification and references

Run at most three files per batch:

```bash
python3 -m pytest -v tests/test_organization_learning.py tests/test_organization_memory_updates.py
# Requires an existing environment with the official optional MCP dependency.
python3 -m pytest -v tests/test_organization_learning_mcp.py tests/test_organization_learning_stdio.py
python3 -m pytest -v tests/test_organization_memory_scope.py
```

Coverage includes reopened databases/successor retrieval, provenance protection, cross-owner rejection, fork rejection, independent-connection revocation races and event-failure rollback. Official MCP memory sessions and actual CLI stdio subprocesses verify tools without real models; they do not prove automatic configuration in every Runtime.

References: [magpie provenance/scopes](https://github.com/yetone/magpie/blob/main/docs/subsystems/memory.md), [memspec explicit scopes](https://github.com/siimvene/memspec), [mnemonic updates](https://github.com/danielmarbach/mnemonic). Adopted contracts are provenance protection, explicit scopes and explicit updates, not file sources of truth, automatic Git sync, extra indexes or review workflows. Existing SQLite Memory/FTS remains authoritative; no external code/dependency was added.
