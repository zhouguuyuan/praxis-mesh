# Read-only code changes

The workbench Changes page reads registered Workspace Git state/per-file diffs, without attributing every worktree change to a Task, Run or model.

## Usage and scope

1. Select a Workspace and open Changes. Default lists tracked files only, separating staged/unstaged status columns.
2. Select a file for **raw current working content versus HEAD**, including current staged changes, not `git diff`'s unstaged-only semantics. Differing index content never masquerades as current file content.
3. Refresh to read changed state. This is read-only: no staging, commit, push, repository initialization or index/HEAD/workfile changes.

Untracked files/directories are **not enumerated**. Empty lists mean no observed tracked changes, not whole-Workspace clean. Non-Git, missing Git and read errors report explicitly rather than blank success.

## Security and missing data

API retains local Bearer, fixed Workspace roots and Origin checks. It accepts no commands, executables, arbitrary repositories or refs. Restricted relative reads use the same service to reject `.git`, outside-root paths, link escape and suspected private keys. Read-only commands disable external diff/textconv/clean filters and implicit fetch; see [Git service](GIT.md). This is no OS sandbox against malicious same-user processes.

Lists display up to 500 files, explicitly marking truncation. Per-file budgets are 1 MiB, 4000 combined lines and 64 KiB patch. Binary bodies stay hidden; line limits may omit patch. Neither means unchanged. Truncation cannot be complete-file/goal-acceptance evidence. UI treats source as text, loads no remote editor and uploads no project content.

## Verification

API: `python -m pytest tests/test_changes_api.py -q`, requiring `api,dev`/host Git. Browser: `npx playwright test tests/changes.spec.ts --reporter=line` in `apps/web`, using the repository's isolated API fixture. Only temporary repositories receive synthetic commits; tests check actual HTTP/browser consumption and unchanged index/HEAD, without user repositories/models.

The page ships with Web builds. Stop using it by navigating elsewhere; no deletion of memories, tasks or history.

## References and implementation

- [OpenHands diff view](https://github.com/OpenHands/OpenHands/blob/4a8cabc5/src/components/features/diff-viewer/file-diff-viewer.tsx): file-state/on-demand-preview interaction reference, without copied components/editors/code.
- [OpenHands Files/Changes](https://github.com/OpenHands/OpenHands/blob/main/.agents/skills/verify-openhands/references/feature-map/F08-workspace-files-and-changes.md): separate explanations for binary, unavailable and failed loading.

Reuse existing React, authenticated requests and light/dark themes. Bounded read-only previews need no Monaco, editing, history browser or new dependency.
