# Task definitions and reusable drafts

## Define a complete task

The workbench’s new-task form contains:

1. **Goal:** the required outcome.
2. **Background:** optional observations, related files or established findings, preserving original text/newlines. Exclude credentials.
3. **Constraints:** optional, one per line; ignore blank lines and trim surrounding whitespace.
4. **Acceptance:** at least one checkable result per line. Model completion or an exit code cannot replace acceptance.

Goal/background each allow 64000 characters; constraints/acceptance each allow 100 items. These are storage limits, not guarantees that every definition fits runtime context budgets. Native capability/context validation still applies; goals are never silently truncated.

Create saves through the existing service and opens the new task. `TaskInput` → `Platform.create_task()` → organization task creation remains the sole chain, without new API endpoints/schema. Background/constraints reach the native request only after explicit Runtime selection and execution. Definition text grants no permissions and overrides no native approvals.

Failed submission preserves all inputs for manual correction/retry; no automatic task-creation retry or model call occurs. Submission uses the workspace/input snapshot bound when the form opened, never a different project selected during navigation.

## Inspect and reuse

A task’s execution view exposes its saved definition, including background, constraints and acceptance. Missing fields are identified rather than filled with examples. Text is displayed as content, never executed as scripts.

Reuse as a new-task draft fills an editable form but **creates no task yet**. Confirmation/submission creates independent Task/fragment records; the original Task, Runs and logs remain unchanged.

Only definition text is copied, not role ownership, dependencies, Sessions, receipts, memories, checkpoints or acceptance claims. New tasks receive normal workspace-task ownership. Draft reuse is neither session recovery nor automatic retry, and cannot bypass dependencies or authorization. Model actual dependencies explicitly through organization/dependency interfaces.

API-created list items may contain embedded newlines. Untouched reused lists retain their original arrays instead of splitting one multiline condition into several. Once a list is edited, the form explicitly switches that list to one-item-per-line parsing.

## Draft lifetime

- Each workspace retains its own current unsent draft. Closing/reopening the form preserves it; project switching does not transfer another project’s draft.
- Replacing an existing unsent draft requires confirmation; cancellation preserves it.
- Drafts live only in current-page memory, never URLs, browser storage or the server. Refresh/page close loses them; logout clears them. Create an actual Task when durable storage is required.
- Successful submission clears only that workspace’s submitted draft, preserving other workspaces’ unsent content.

## Verification and design

```bash
npm --prefix apps/web run build
npm --prefix apps/web run test:browser -- tests/task-definition.spec.ts tests/task-actions.spec.ts tests/platform.spec.ts
```

Browser coverage includes authenticated HTTP → SQLite Task → actual synthetic native-process consumption, draft isolation, failed-submission retention, safe text rendering and multiline reuse. It performs no real model calls and proves no production deployment.

The design references [GitHub Issue Forms fields/prefill](https://docs.github.com/en/communities/using-templates-to-encourage-useful-issues-and-pull-requests/syntax-for-issue-forms), using existing explicit prefill/edit/submit forms rather than template services, retry states or background execution. Existing fields require no new dependency. Rollback removes the frontend change without migrating/deleting created tasks.
