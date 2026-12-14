# Editable role files

Create role directories with `org role template`, then explicitly import responsibilities, formal directives and knowledge with `org role import`. Files trigger no project scans, models, code execution or native permission grants. SQLite remains the sole owner of tasks, appointments, inboxes and executions.

## Directory contract

```text
research/
├── role.toml
├── instructions.md
└── knowledge/
    └── experiment.md
```

```toml
schema = "agentos.role/1"

[role]
name = "Research"
purpose = "Continuing research and experimental validation"
requirements = []
capacity = 1
responsibilities = ["Research design", "Experimental validation"]
authority = ["Propose research recommendations"]
scope = ["research"]
interfaces = ["Provide research findings with provenance"]
```

Only `name` is required; other fields use template defaults. `authority` describes organizational responsibilities, not runtime permissions or business execution approval. Models, commands, permissions and other unknown fields are rejected.

- `instructions.md` becomes `instruction` Role Memory, deterministically loaded into execution context without similarity ranking.
- `knowledge/*.md` becomes ordinary `knowledge` Role Memory, searchable through FTS5/optional retrieval, never automatically promoted to instructions. Only immediate `.md` children are read, not recursive projects/session histories.
- Sources use `role-file:<absolute-file-path>`. UTF-8 content is preserved; empty files create no Memory.

## CLI

`STATE` is an explicitly chosen data directory; `ORG` an existing organization ID. Source development should use isolated state, never import deployment state into source.

```bash
praxismesh --data-home STATE org role template ./research --name Research
# Edit the three locations above, then import explicitly.
praxismesh --data-home STATE org role import ORG ./research
# ROLE is the actual role.id returned by the previous import.
praxismesh --data-home STATE org role import ORG ./research --role-id ROLE
```

Templates require a nonexistent directory, including refusing existing empty directories. First import creates a Role; same-name conflicts are rejected, not overwritten by name. Updates require an explicit active Role ID in the same organization. They neither migrate, copy nor reclaim its tasks.

## Offline example with derived IDs

Run from the repository root or an environment with the package installed. This example uses temporary SQLite only, with no model, service or production changes.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from praxismesh.organization_role_files import RoleFiles
from praxismesh.sdk import Platform

with TemporaryDirectory(prefix='role-files-doc-') as temporary:
    root = Path(temporary)
    project = root / 'project'
    project.mkdir()
    with Platform(root / 'data') as platform:
        workspace = platform.workspaces.attach(project, kind='persistent')
        organization = platform.organization.create('Local role example', workspace_id=workspace.id)
        files = RoleFiles(platform.organization)
        directory = root / 'research'
        files.template(directory, name='Research')
        (directory / 'instructions.md').write_text('Preserve existing deliverables.\n', encoding='utf-8')
        imported = files.apply(organization.id, directory)
        role_id = imported['role']['id']
        assert len(imported['memory_ids']) == 1
        unchanged = files.apply(organization.id, directory, role_id=role_id)
        assert unchanged['changed'] is False
        agent = platform.organization.register(organization.id, workspace.id, 'manual')
        lease = platform.organization.acquire(agent.id, role_id)
        task = platform.organization.create_task(role_id, workspace.id, 'Inspect context', ['Directive loaded'])
        execution = platform.organization.claim(lease.id, lease.token, task.id)
        context = platform.organization.build_context(execution.id, lease.token)
        assert context['instructions'][0]['content'] == 'Preserve existing deliverables.\n'
        assert platform.tasks.runs(task.id) == []
```

## Updates, failures and rollback

Validate every file before transactionally updating Role, Memory, FTS and provenance events. Validation/database errors reject the update. Unchanged repeated imports retain Memory IDs without duplicate content. `role.files_applied` records the explicit action even when content is unchanged.

Updates replace/invalidate Memory only from the **same directory source**. Changed files create versions with `supersedes`; removed/emptied files invalidate old records from that source. Other human directives, manual Memory, tasks and directory sources remain untouched. Moving a directory changes its source and does not revoke old directives automatically; invalidate old records explicitly.

Rollback restores version-controlled files and explicitly reimports into the same Role ID. Historical Memory remains. Active appointees must satisfy updated capabilities, and capacity cannot shrink below active appointments. Resolve conflicts through existing appointment/capability interfaces first; imports never revoke appointees or switch models on their own.

Inputs require actual directories and regular UTF-8 files, rejecting symlinks/FIFOs. Limits: 256000 bytes per file, 100 knowledge files and 1000000 aggregate directive/knowledge bytes. This reading boundary is not an OS sandbox and changes no same-user filesystem permissions.

## Verification and references

```bash
python3 -m pytest tests/test_organization_role_files.py tests/test_organization_role_files_cli.py -q
```

Actual temporary SQLite, reopened CLI connections and filesystems cover context consumption, persistent roles, update invalidation, repeated imports, rejected inputs and appointment constraints. They do not establish model research quality or production migration acceptance.

References: [Codex TOML role template](https://github.com/Friz-zy/ai-capability-registry/blob/main/templates/agents/codex/agent-role.toml), [Theta Manifest](https://github.com/tamarillo-ai/theta-spec/blob/main/docs/manifest/index.md), [ttal roles.toml](https://github.com/tta-lab/ttal-cli/blob/main/templates/ttal/roles.toml). The design adopts readable TOML/separate instruction files without copying code, adding dependencies or importing model/tool/permission/hook configuration. Live state stays in the existing database.
