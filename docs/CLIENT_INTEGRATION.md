# Client integration

Client integration is an explicit, previewable and reversible local configuration action. It connects the bundled `praxismesh` skill and a limited Claude Code SessionStart Hook to a selected client without changing native approvals, permissions, models or environment, or uploading project content.

Project notes are separate from client configuration. Persistent projects may explicitly use `workspace attach ... --kind persistent --onboard` to write a guide and `AGENTS.md` reference, optionally creating one Agent explanation task. This installs no skill/Hook. See [project onboarding](PROJECT_ONBOARDING.md) for previews, file protection and acceptance boundaries.

## Scope

Only an explicitly selected client and instance may have files changed. Default platform installation, ordinary use and commands outside `integration` install no integration and require no organization governance.

Integration may prepare configuration before a client is ready, but installs/logs into neither Claude Code nor Codex, downloads no models and grants no accounts or tools. Before actual work, inspect `praxismesh runtimes` for the same instance and the native client’s installation/login state. Registration, executable presence and capability declarations do not establish account/quota/task acceptance.

```text
praxismesh --data-home /instance/data integration plan|install|status|uninstall \
  --client claude-code|codex --client-home /explicit/root \
  [--scope user|project] [--bundle platform|skills] [--apply]
```

Default scope is `user`. `plan/status` are read-only. `install/uninstall` without `--apply` return plans without database/config writes. Only explicit `--apply` performs changes.

Replace example paths with caller-selected absolute paths. `--data-home` selects the bound instance; `--client-home` is the user directory or project root, **not** `.claude`/`.agents`. For user scope, `--client-home "$HOME"` lets the installer add the client subdirectory without creating `.claude/.claude`. It neither discovers other installs nor takes over active instances.

## Install

Preview target, scope, file actions and conflicts:

```bash
praxismesh --data-home /instance/data integration plan \
  --client claude-code --client-home /explicit/root --scope user
```

Apply only after reviewing a conflict-free plan:

```bash
praxismesh --data-home /instance/data integration install \
  --client claude-code --client-home /explicit/root --scope user --apply
```

`installed/unchanged` with `activation=next_session` describes configuration/resources, not actual skill loading or a SessionStart event. Reopen the corresponding client session and verify native behavior.

## Skills and Hooks: discover before installing

The workbench Extensions page lists user/current-Workspace skills, filterable by name, purpose, client and scope. Hooks expose event/matcher/type/source, including standard installation records for declared-enabled plugins. Never return or execute Hook commands, prompts, URLs or headers. Native clients/upstream producers still own plugins; caches and OMC configuration are not copied or taken over.

The same read-only CLI needs no database or governance:

```bash
praxismesh skills --project .
# Inspect another explicit root, not the entire machine.
praxismesh skills --user-home /explicit/home --project /explicit/project
```

Discovery reads `.claude/skills`, `.agents/skills`, explicit settings and enabled-plugin records pointing to `skills/` or `hooks/hooks.json`. Standard skill-directory symlinks are allowed; vendor trees, transcripts, credentials and provider configuration are not scanned. Bound each file to 256 KiB and each directory/configuration list to 256 entries. Invalid, unreadable and truncated inputs retain `warnings`. Return frontmatter names/descriptions, not skill bodies. `client_loaded=unverified` stays explicit: static declarations do not resolve managed/temporary-CLI layers or prove runtime loading. Invoke skills and inspect `/hooks` in the native client.

### Standalone skill-discovery guide

Default `--bundle platform` installs the platform integration. `--bundle skills` installs only `/praxismesh-skills`: no settings, Hook, network or third-party package installation. It teaches local reuse before upstream Skills CLI discovery, without governance for ordinary work.

```bash
praxismesh --data-home /instance/data integration plan \
  --client claude-code --client-home /explicit/project --scope project --bundle skills
praxismesh --data-home /instance/data integration install \
  --client claude-code --client-home /explicit/project --scope project --bundle skills --apply
# Remove only this owned guide, not platform Hooks or upstream skills.
praxismesh --data-home /instance/data integration uninstall \
  --client claude-code --client-home /explicit/project --scope project --bundle skills --apply
```

The standard skill path ends in `praxismesh-skills/SKILL.md`; ownership is `.praxismesh-skills.json`. Bundles coexist with independent preview/upgrade/uninstall and existing drift/Git-ignore protection. Select the same bundle for status/removal. Workbench actions also require preview then confirmation: project targets are selected registered Workspaces, user targets are current HOME, never arbitrary write paths. Successful writes still require a fresh native session check.

### Upstream discovery entries

Discover more links to official `find-skills`, `frontend-design` and OMC sources, documentation and copyable commands. Existing same-name declarations favor reuse, not redeployment. Recommendations are neither license/security endorsements nor invented popularity metrics. Upstream `/find-skills` and platform `/praxismesh-skills` are distinct skills.

Manual upstream example from a selected project root:

```bash
npx skills add vercel-labs/skills --skill find-skills -a claude-code
# For Codex use -a codex; add -g only for an explicitly intended user-level install.
npx skills find testing
```

First `npx` downloads/executes software. Inspect upstream code, SKILL.md, scripts, license and revision first; obtain native network/execution approvals. Do not auto-install whole bundles or use `--all`/`--bypass-audit`. Hook edits require explicit event/matcher/command/scope, preservation of existing settings and temporary-input verification, not a new default Stop gate.

Reuse [Vercel Skills CLI](https://github.com/vercel-labs/skills)/[skills.sh](https://skills.sh/) rather than another remote market/downloader. [Official frontend-design](https://github.com/anthropics/claude-plugins-official/tree/main/plugins/frontend-design) retains native distribution/licensing; [OMC](https://github.com/Yeachan-Heo/oh-my-claudecode/blob/main/docs/REFERENCE.md) owns its skills/hooks. Local installations are neither canonical source nor license provenance.

## Write boundaries

### Claude Code

- User scope: `<client-home>/.claude/settings.json` and `.claude/skills/praxismesh/SKILL.md`.
- Project scope: only `.claude/settings.local.json`, never shared project `settings.json`; the project’s standard skill directory holds the guide.
- Merge one existing-capability SessionStart Hook invoking `praxismesh hook --client claude-code`; native stdin supplies `cwd` for Workspace registration.
- No PreToolUse/Stop, automatic approvals/spending/replay or fabricated hooks.

Project integration narrowly protects generated machine files from ordinary Git staging. Git projects append exact local `info/exclude` rules; non-Git projects append equally narrow client-directory `.gitignore` rules that survive later `git init`. Never hide other skills/shared settings or overwrite existing ignores. Tracked machine files cause rejection because ignore rules cannot protect the index; preserve their contents and explicitly resolve tracking first. Backups/locks/binding files remain ignored after uninstall so removal does not expose them; this is not evidence that a Hook still runs.

### Codex

The standard path is `<client-home>/.agents/skills/praxismesh/SKILL.md`. Install only the standard skill; do not invent Claude Code Hooks for Codex.

Preserve other settings, permissions, model, environment and Hooks. Read-only plans create no database. Check ownership/drift before writes and coordinate this installer through a dedicated client-directory lock. Before settings replacement, retain original-byte backups (`0600`) listed in `settings_backups`. On failure, conditionally compensate only files still equal to this operation’s writes; external edits are not overwritten by old backups. This is not a cross-file transaction or isolation from arbitrary same-UID writers. Reject duplicate JSON keys, invalid structures and symlinks without silent normalization/overwrite.

SessionStart Workspace registration proves no appointment, task completion, native loading or observed event. Hooks read no transcripts/copy no credentials. Sessions started in HOME, filesystem root or overlapping platform data safely skip automatic registration without blocking ordinary sessions; normal projects still register. Explicit `workspace attach` rejects those directories, and other real registration/input errors are not hidden by skip handling.

## Verify, upgrade and uninstall

Read status, then check native skill discovery, `/hooks` and a new session:

```bash
praxismesh --data-home /instance/data integration status \
  --client claude-code --client-home /explicit/root --scope user
```

Registration is not native loading/event evidence. Conflicts cannot be promised detectable across every managed/global/plugin layer; native views and fresh-session behavior remain authoritative.

Reinstalling with the same instance is idempotent: unchanged owned resources return `unchanged`; upgrade only resources still owned and unmodified. To rebind, explicitly uninstall the old instance first, then plan/install the new one—never overwrite another binding.

```bash
praxismesh --data-home /instance/data integration uninstall \
  --client claude-code --client-home /explicit/root --scope user
praxismesh --data-home /instance/data integration uninstall \
  --client claude-code --client-home /explicit/root --scope user --apply
```

Remove only unchanged owned skill/Hook/ownership records; never restore an entire old settings backup. Modified owned files cause conflict and preserve the scene. Keep user additions, sibling Hooks, other settings/permissions and platform business data. Original backups, empty settings and installer locks may remain for diagnosis; they are not another running framework. Integration removal never deletes Workspaces, Tasks, Runs, Roles or memory.

## Resolve conflicts

Reject rather than overwrite when:

- Configuration binds another instance.
- A same-name `praxismesh` skill has unknown ownership.
- An owned skill/configuration fragment/Hook changed.
- A same-name native plugin, duplicate platform Hook or unretired `agentos ... hook` exists.
- Client policy disables Hooks or restricts customization to managed/plugin sources.

The original owner must explicitly retire/verify old Hooks and environment paths. New integration does not globally replace strings or delete unknown commands. Preserve files/settings, inspect read-only status and native ownership, repair without permission bypass, then plan again before `--apply`.

## Research decisions

Use standard Agent Skills `SKILL.md` plus one conservative existing SessionStart capability. Skills route on demand; the Hook deterministically registers Workspaces; native clients retain approvals. Lightweight integration does not require a marketplace/plugin lifecycle. Codex uses its own standard skill directory.

Official references:

- [Claude Code skills](https://code.claude.com/docs/en/skills): YAML-frontmatter discovery/loading.
- [Claude Code hooks](https://code.claude.com/docs/en/hooks): native lifecycle; prompt text is not enforced permission isolation.
- [Plugin components](https://code.claude.com/docs/en/plugins/components): skills/Hooks may live in plugins without making this integration a marketplace installer.
- [OpenAI CLI reference](https://developers.openai.com/api/reference/cli/index.md): native CLI reference, not a reason to copy client-specific hooks.

These sources prove neither exhaustive managed/global/plugin scanning nor actual loading/events. Installation promises write outcomes and `activation=next_session`; verify native behavior separately.
