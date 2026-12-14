---
name: praxismesh-skills
description: Discover, install, or troubleshoot agent skills and hooks by inspecting local capabilities and following upstream integration procedures. No organizational governance required.
---

# Skills and hooks

Reuse installed capabilities before writing scripts with the same purpose. Inspect skills, hook events, and recommended sources for the user and current project without changing them:

```bash
{{command}} skills --project .
```

Results describe configuration found on disk. `client_loaded=unverified` does not establish that this session loaded a skill or executed a hook. Discovery does not run hooks or read transcripts, credentials, or model configuration.

## Find more skills

Start with official sources listed at https://skills.sh/, then search for the task:

```bash
npx skills find "testing"
npx skills add vercel-labs/skills --skill find-skills -a claude-code
```

Skills CLI is an upstream tool, not bundled with this skill. The first `npx` invocation may download and execute software; obtain authorization through the current client's approval process before network access. Do not use `--all` or `--bypass-audit`, or automatically grant tool permissions on the user's behalf. Before installing, read the skill's SKILL.md, scripts, and license, and verify its source and specific revision. Popularity is not a safety guarantee. Prefer project scope; add `-g` only when the user explicitly requests global installation. For Codex, use `-a codex`. Do not overwrite an existing skill with the same name. Reopen the client after installation and actually invoke the selected skill to verify it.

## Troubleshoot hooks

Inspect actual configuration in Claude Code's native `/hooks`. Settings-level hooks and plugin-owned hooks are managed by their respective producers. Maintain plugins such as OMC through their official entry points; do not copy entire caches or settings. A declaration alone does not establish that a hook is active. Do not execute arbitrary commands found in scan results.

Before changing automation, identify the event, matcher, scope, and actual command. Read and merge existing settings, preserve permissions and unrelated hooks, and verify actual behavior with temporary directories and synthetic stdin. Do not add default Stop gates or expand native permissions through hooks.
