# Organization directory definitions

`organization.toml` explicitly imports multiple persistent responsibilities, directives and knowledge in one SQLite transaction, without another task queue or appointment state store.

## Quick start

```bash
praxismesh org definition template ./organization-definition --name "Research organization"
# Edit organization.toml and roles/* before explicitly importing.
praxismesh org definition import ./organization-definition
# Repeat in the same data home to reuse recorded organization/Role identities.
praxismesh org definition import ./organization-definition
```

Templates create new directories only, registering no Agents or model calls. For an uninstalled checkout, substitute `PYTHONPATH=. python3 -m praxismesh`; `--data-home DIRECTORY` selects isolated state.

## File contract

```toml
schema = "agentos.organization/1"

[organization]
name = "Research organization"
kind = "persistent"

[[roles]]
directory = "roles/generalist"

[[roles]]
directory = "roles/research"
```

Each declared directory contains [role files](ROLE_FILES.md): `role.toml`, optional `instructions.md` and `knowledge/*.md`. Create another role with `praxismesh org role template ./organization-definition/roles/research --name Research`, then explicitly add its `[[roles]]` entry.

- `organization` accepts `name/kind` only. Kind is `temporary/persistent`, defaulting to persistent.
- Explicitly list 1–100 roles using strict `roles/name` paths. Reject symlinks, duplicate paths/names and escapes; do not scan code directories.
- Retain RoleFiles UTF-8, regular-file, size and count limits. Validate the complete declaration and all roles before database writes.
- Reject models, runtime commands, native permissions, credentials and project paths. Role `authority` is not OS authorization.
- No execution/background watching occurs. Directive edits become effective only after successful reimport. Removing a source file invalidates its prior memories when that role is reimported.

## Identity and updates

First import creates an organization by default. Reimport derives actual organization/Role IDs from `organization.files_applied` provenance events rather than guessing by name or maintaining a second identity table. Sources use resolved absolute directories; moving a directory does not infer its former association.

`--organization-id ORG_ID` selects an existing organization; `--workspace-id WORKSPACE_ID` associates an existing Workspace without copying project code. Derive IDs from actual returned objects. A directory used by multiple organizations requires explicit organization selection.

To bind a role directory to an existing responsibility initially, add `role_id = "actual-role-ID"` under its `[[roles]]` and explicitly select the organization. The target must be active and in that organization. Two directories cannot overwrite one Role. Previously bound directories cannot switch responsibility by editing role_id; use explicit organization evolution.

Omitting a Role **does not** delete/archive/revoke it, invalidate directives, move tasks or discard deliverables. `retained_role_ids` lists preserved roles; readding reuses identity. Deletion/migration requires its own explicit operation.

Roles, Memory, FTS, organization metadata, Workspace association and provenance events commit together. A later-role failure rolls back earlier changes, including capacity/capability conflicts with current appointees.

## Complete offline example

This temporary-directory example imports responsibilities, explicitly selects a Role to claim work, then reads actual execution context. `manual` is registration provenance, not evidence of a same-named Runtime Adapter. It makes no model/external call and claims no task completion.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from praxismesh.organization_files import OrganizationFiles
from praxismesh.sdk import Platform

with TemporaryDirectory() as temporary:
    root = Path(temporary)
    project = root / 'project'
    project.mkdir()
    definition = root / 'definition'
    OrganizationFiles.template(definition, name='Example organization')
    (definition / 'roles/generalist/instructions.md').write_text(
        'Preserve existing deliverables and identify missing evidence.', encoding='utf-8')
    with Platform(root / 'state') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        result = OrganizationFiles(platform.organization).apply(
            definition, workspace_id=workspace.id)
        org_id = result['organization']['id']
        role_id = result['roles'][0]['role']['id']
        task = platform.organization.create_task(
            role_id, workspace.id, 'Inspect inherited role directives', ['Effective context checked'])
        selected = platform.organization_lifecycle.start(
            project, 'manual', org_id=org_id, human_role_id=role_id)
        assert selected.execution.task_id == task.id
        context = platform.organization.build_context(
            selected.execution.id, selected.appointment.token)
        assert context['instructions'][0]['content'] == 'Preserve existing deliverables and identify missing evidence.'
        repeated = OrganizationFiles(platform.organization).apply(definition)
        assert repeated['organization']['id'] == org_id
        assert repeated['changed'] is False
```

Errors return without partial import. Fix definitions or explicitly resolve appointments, then retry the same entry without rebuilding the organization. Restoring/reimporting source versions rolls back declarations/file-sourced memories, **not** tasks, appointments, executions or external actions.

## Verification and references

Targeted coverage includes database reopening, concurrent first import from independent connections, late-write rollback, current-appointee capability conflicts, provenance ambiguity, identity binding, rejected paths and CLI-to-execution-context consumption. The Python example is an offline flow; it does not establish real-model, production-migration or native OS isolation acceptance.

References: [Agent Companies specification](https://agentcompanies.io/specification), [ztare bootstrap manifest](https://github.com/sparckix/ztare/blob/main/org/bootstrap_manifest.yaml) and [sx manifest](https://github.com/sleuth-io/sx/blob/main/docs/manifest-spec.md). Only explicit entry/declaration organization was adopted, not file task queues, automatic Git publication, separate audit databases or permission semantics. No third-party implementation/dependency was added.
