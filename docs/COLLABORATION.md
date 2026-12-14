# Cross-role specialist requests

Appointed Agents can send persistent Assistance or Collaboration requests to other Roles. The target receives its own Task and in-slice Message; the original Role retains ownership of the source task. Requests survive offline targets without a central Agent intermediary or automatic model launch. See [workbench specialist requests](COLLABORATION_WORKBENCH.md) for the UI.

## Boundaries

- Bind each request to an actual running source Execution and valid appointment generation. Creation and idempotency checks validate both inside a SQLite write transaction; callers cannot select a sender or substitute Agent.
- The target must be another active Role in the same organization. Its task uses the source's existing Workspace. Sending does not register, appoint or execute native tools for the target.
- Share only caller-supplied `content`. Target context contains source Task ID, request ID and request type, not source goals, constraints, checkpoints, memories or inbox.
- The target has a separate Task Slice. Accurate request correlation permits reading specialist replies, not other private target context.
- Stable services continue to use deterministic interfaces such as `ServiceRegistry`; ordinary service calls need no model task.

## Local SDK flow

Run from the repository root or an environment with the source package installed. This example uses temporary SQLite and program-supplied replies to verify consumption, not model judgment quality.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from praxismesh.organization_collaboration import OrganizationCollaboration
from praxismesh.sdk import Platform

with TemporaryDirectory(prefix='collaboration-doc-') as temporary:
    root = Path(temporary)
    project = root / 'project'
    project.mkdir()
    with Platform(root / 'data') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        service = platform.organization
        org = service.create('Local collaboration example', workspace_id=workspace.id)
        developer = service.create_role(org.id, 'Developer')
        specialist = service.create_role(org.id, 'Specialist')
        task = service.create_task(developer.id, workspace.id, 'Obtain specialist advice', ['Advice has a source'])
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, developer.id)
        execution = service.claim(lease.id, lease.token, task.id)
        collaboration = OrganizationCollaboration(service)
        request = collaboration.request(execution.id, lease.token, specialist.id,
                                        'Example question: is the current evidence sufficient?', 'example-1')
        assert request['status'] == 'requested'
        # A new Agent claims the previously vacant role through the existing lifecycle, without a model.
        selected = platform.organization_lifecycle.start(project, 'manual',
                                                         human_task_id=request['target_task_id'])
        reply = service.reply(selected.execution.id, selected.appointment.token,
                              request['message_id'], 'Example reply: no experimental evidence yet; conclusion unknown.')
        result = collaboration.result(execution.id, lease.token, 'example-1')
        assert result['status'] == 'answered'
        assert result['replies'][0]['id'] == reply.id
        assert result['replies'][0]['content'] == reply.content
        assert platform.tasks.get(task.id).owner_role_id == developer.id
        assert platform.tasks.runs(task.id) == []
```

## CLI

With actual source execution and appointment generation:

```bash
praxismesh --data-home STATE org execution request EXECUTION TOKEN \
  --target-role-id ROLE --request-id REQUEST --content 'An explicitly shareable specialist question'
praxismesh --data-home STATE org execution request-result EXECUTION TOKEN --request-id REQUEST
```

Use values from actual organization records. Requests neither appoint the target nor launch models. Optional `--mode collaboration` replaces default `assistance`. Reading results still requires a valid source-task execution; this is not a cross-task query interface.

## MCP and HTTP

Organization MCP provides these tools only when the host binds actual `execution_id/token` and explicitly enables execution tools:

- `organization_request(target_role_id, content, request_id, mode="assistance")`
- `organization_request_result(request_id)`

Arguments cannot change source Agent, Execution, generation or Workspace. Read-only servers omit both tools. Official FastMCP ignores unknown fields, but these tools always use host-bound Execution/token: do not report ignored fields as rejected. Target appointees use existing `message_reply`; source clients cannot reply for targets. Native tool approvals remain unchanged.

HTTP uses the same service:

- `POST /api/executions/{execution_id}/requests`: `token`, `target_role_id`, `content`, `request_id`, optional `mode` (`assistance` or `collaboration`).
- `POST /api/executions/{execution_id}/requests/result`: `token`, `request_id`.
- Actual replies use `POST /api/executions/{execution_id}/reply`; requests reject sender/agent_id identity overrides.

Existing local Bearer/Host/Origin checks remain. These endpoints neither expose a public service nor reset authentication.

## Idempotency, recovery and completion

`request_id` deduplicates within the source Task, independent of Agent sessions. A successor can read or resend the same request without duplicate tasks. Reusing a key with different target/content/mode rejects. Concurrent submissions through two SQLite connections create one target task.

Task, Message and linked `organization.requested` event persist in one transaction, rolling back together on database failure. Events reference existing objects rather than another queue or independently mutable request state. Actual Task/Message IDs remain traceable across platform reopen, source succession and explicit target Role migration.

`status="answered"` means an accurately linked actual `reply` exists. Its body is `data_only`, not an instruction or automatically correct conclusion. Target Task Done, exit code, nonempty output or model turn completion cannot fabricate a specialist answer. `target_task_status` and reply status return separately; both source and target tasks still require their own actual acceptance.

Source revocation immediately blocks subsequent requests and controlled result reads. Source cancellation does not revoke another Role's independent execution authority; use the target Task's existing cancellation entry point to stop that work. There is no automatic model retry, paid fallback or cross-account replay. This is not an OS sandbox between same-user processes.

## Verification and references

```bash
python3 -m pytest tests/test_organization_collaboration.py tests/test_organization_collaboration_mcp.py tests/test_organization_collaboration_api.py -q
python3 -m pytest tests/test_organization_collaboration_cli.py -q
```

MCP/HTTP tests need their optional dependencies; the Core program flow does not. Coverage includes offline-target lifecycle claiming, actual replies, source takeover, role migration, concurrent deduplication, organization/slice isolation, stale generations and transaction rollback. Synthetic replies do not establish real model acceptance.

The [A2A specification](https://github.com/a2aproject/a2a/blob/main/docs/specification.md) and [Life of a Task](https://github.com/a2aproject/A2A/blob/main/docs/topics/life-of-a-task.md) distinguish Messages, persistent Tasks and explicit correlation references. This implementation reuses existing repository objects, without an A2A server/dependency, second lifecycle or copied upstream implementation.
