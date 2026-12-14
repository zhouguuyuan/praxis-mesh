# Persistent project onboarding

Make PraxisMesh usage discoverable to later people/Agents inside a project, beyond directory registration. This is separate from client skill/Hook/Provider installation and production authority. Ordinary registration still writes no project files and calls no models.

## Workbench project discovery

Open the authenticated workbench with `praxismesh open` and enter a local absolute path under Workspaces. Successful attachment opens Project intelligence and runs one read-only local scan automatically, without another scan-button search. It writes no project guidance, executes no project commands and creates no model Tasks. One-click discovery can later refresh it.

The default module list shows language, actual file counts/paths, declared entry points and test commands. Open modules for files or filter keywords; graph, tables, limits and analysis basis are expandable. Mobile/desktop share data, activity is collapsed by default, and events show summaries with expandable raw data.

Scanning respects Git ignores while retaining tracked files and follows no links. Dependencies, builds, venvs, independent repositories, legacy installs identified by combined markers, execution records and audit source snapshots are excluded from current-source maps. A directory named `AgentOS` alone does not exclude legitimate source or trigger deletion/moves. Exclusions explain reasons; independent repositories can attach as separate scopes with automatic discovery.

Directory discovery and parsing report separately. Oversized files, syntax errors or exhausted read budgets retain discovered paths without invalidating the whole incremental cache. Incomplete discovery never claims unseen paths deleted; existing files newly excluded by ignores are not physical deletions. Bounded defaults are safety limits, not maximum supported project size; hitting them preserves concrete diagnostics rather than fabricated completeness.

Local structure is not proof of responsibility, risk or runtime behavior. For interpretation, explicitly choose AI analysis with installed native-read-only Runtime/default model and data-transfer/quota confirmation. Advanced settings remain editable but collapsed, without silent account/model/permission switches or paid fallback. This is not a promise of automatic gateway-pool dispatch.

First attachment generates no project docs. Use explicit `--onboard` below to make guidance discoverable; client Skills/Hooks discovery/installation remains another explicit operation.

## Attach and write guidance

With a version supporting this feature, run in the explicitly selected project:

```bash
praxismesh workspace attach . --kind persistent --onboard
```

This registers/reuses a persistent Workspace and within that project:

- Creates missing `docs/PRAXISMESH.md` describing state location, entry points, Task/Run distinction, acceptance and SDK usage without manual ID copying.
- Appends a short discoverability link to `AGENTS.md`, preserving existing content and leaving `CLAUDE.md`, client settings, Hooks and business code unchanged.
- Preserves existing differing content rather than overwriting custom guidance. Repeated runs append no duplicate entry.

By default no Agent task or model runs. Generated docs contain no local credentials, absolute state paths or machine-bound Workspace IDs; project owners decide version control.

Select custom state with global `praxismesh --data-home /explicit/data ...` and use the same instance afterward. No discovery/migration of old installs occurs.

## Preview an existing project's write plan

```bash
praxismesh workspace list
praxismesh workspace onboard wsp_ID
# Explicitly apply guidance for the same project
praxismesh workspace onboard wsp_ID --apply
```

Preview reads project files/existing Workspace only, without writing guidance, creating tasks or calling Runtime. JSON `files` lists actual targets/actions. Onboarding requires persistent Workspaces; explicitly `workspace promote wsp_ID` for temporary projects, rather than silently upgrading policy.

Symlink traversal, nonregular/unreadable targets or invalid content fail explicitly, not repair by overwrite. Multi-file writes are not cross-file transactions: retain actual partial artifacts on failure, repair and rerun. Error exit does not imply full rollback.

## Optional one-time Agent documentation task

Prepare a pending task without model quota:

```bash
praxismesh workspace onboard wsp_ID --apply --agent-task
```

With actual project-review/document-write/Runtime-resource authorization, explicitly execute once:

```bash
praxismesh workspace onboard wsp_ID --apply --runtime codex
# Or execute during initial persistent attachment
praxismesh workspace attach . --kind persistent --onboard --runtime claude-code
# Optional: --model CONFIRMED_MODEL --timeout 300
```

Only `--runtime` calls an Agent; `--agent-task` alone prepares a persisted Task. Runtime must be installed/authenticated, retaining native approvals/cost rules. Onboarding installs no client, configures no Provider and switches no account/paid fallback. Use existing `praxismesh run --help`/SDK for explicit external-executor options, never guessed production configuration.

The Agent task adds only `docs/PRAXISMESH_PROJECT.md`, documenting existing project evidence:

- Actual entry points/development/test commands; undiscovered/unverified facts stay unknown.
- Appropriate persistent Tasks, Role takeover and sourced-memory usage for this project.
- Native permissions, resources, acceptance and production boundaries; attachment grants no business authority.

The task respects existing `AGENTS.md`/`CLAUDE.md`, reads no credentials/`.env`/production state and changes no business code/original docs. These are task contracts, not OS sandboxes.

Onboarding reuses the Workspace's existing task. Once any Run exists, repeating onboarding never automatically replays it or overwrites project-specific docs. Inspect returned Task/Run before explicit revision, recovery or execution through existing task entry points.

## Results and acceptance

JSON `status=ready` means basic guidance is attached, not Agent-task success. `task`, `run` and `agent_document_present` separately report persisted Task, actual Run and document state.

- Failed/unknown Runtime, or native success without the target document, does not complete the documentation task; explicit Runtime commands return nonzero for these states.
- Failure retains Task/Run evidence without automatic model switching/reexecution.
- File presence is not correctness; native success receipts are not user-goal completion. Onboarding neither calls `task complete` nor manufactures evidence.

Read the document, verify commands/boundaries and submit actual evidence against original acceptance criteria. Rollback touches only confirmed files/links added by this operation, preserving human edits and other project guidance.

## SDK

```python
from pathlib import Path
from praxismesh.sdk import Platform

with Platform() as platform:
    workspace = platform.workspaces.attach(Path.cwd(), kind='persistent')
    plan = platform.onboard_workspace(workspace.id)
    result = platform.onboard_workspace(workspace.id, apply=True, agent_task=True)
    # Only with actual Runtime and documentation-task authorization:
    # result = platform.onboard_workspace(workspace.id, apply=True, runtime='codex')
```

## References and choices

Explicit onboarding/link discovery reuses Task/Run, without a copied client-configuration system or separate onboarding state store:

- [Upstream Codex init prompt](https://github.com/openai/codex/blob/main/codex-rs/tui/assets/prompt_for_init_command.md): never silently overwrite existing project guidance.
- [VS Code project initialization](https://github.com/microsoft/vscode/blob/main/extensions/copilot/assets/prompts/skills/init/SKILL.md): discover conventions, link existing docs and keep new guidance actionable.

Source discovery references [CodeIndex](https://github.com/maxgfr/codeindex/blob/main/README.md), [CodeGraph scopes](https://github.com/lzehrung/codegraph/blob/main/docs/cli.md) and [Codegrapher ignores](https://github.com/specscore/codegrapher/blob/v0.17.1/indexer/scan.go): ignore rules, repository boundaries and module-first reading. No upstream implementation was copied; deterministic discovery uses stdlib/Git/existing optional parsers without another index service.

Deterministic onboarding needs no model; only project-specific content permits an explicitly selected Agent call. [Client integration](CLIENT_INTEGRATION.md) remains authoritative for skill/Hook installation, conflicts and removal.
