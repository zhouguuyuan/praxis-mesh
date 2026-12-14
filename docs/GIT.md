# Git Integration and Auto Git

Official capabilities use installed Git/stdlib, without GitPython, model calls, background Agents or another state machine. Entry points are `Platform.git(workspace_id)` and `praxismesh git`. Paths resolve within registered Workspaces; non-Git projects are not initialized and parent repositories are not implicitly borrowed.

## Usage

```bash
praxismesh git status WORKSPACE_ID
praxismesh git snapshot TASK_ID --path src/result.py --path tests/test_result.py
# Explicit artifact snapshot only after the caller actually accepts the Task:
praxismesh git snapshot TASK_ID --path src/result.py --path tests/test_result.py --apply
```

Ordinary `task complete` uses no Git. Explicitly selecting this acceptance's files enables Auto Git:

```bash
praxismesh task complete TASK_ID --evidence /path/to/evidence.json \
  --git-path src/result.py --git-path tests/test_result.py
```

Equivalent SDK entry point:

```python
# evidence maps every acceptance criterion to actual evidence; the platform does not replace domain acceptance.
result = platform.complete_with_git(task_id, evidence, paths=["src/result.py"])
commit = result["git"]["commit"]
```

`complete_with_git` prechecks repository/paths, accepts through existing `complete_task`, then snapshots. Native success/`awaiting_acceptance` alone cannot trigger writes. Git failure after acceptance never rewrites accepted Task state. Inspect private Task Events/ref and explicitly continue `git snapshot`, without rerunning the native task.

## Snapshot contract

- Start from HEAD's complete tree and include only explicitly selected regular files/deletions. Untracked artifacts are supported without enumerating/staging unrelated untracked files. No changes returns `no_changes`, never an empty commit.
- Create actual Git commit and `refs/praxismesh/tasks/TASK_ID`, **without changing HEAD, branch, user index or working files**. This is isolated artifact archiving, not branch `git commit`; no push, PR, automatic merge or release.
- Repeating identical Task/tree/base returns `existing`; differing artifacts do not overwrite old snapshots. Git compare-and-swap creates refs; conflicts do not automatically retry.
- Temporary index archives raw bytes without project clean/smudge filters/commit hooks. Snapshots therefore do not establish project commit/signing/review/merge gates. Entering a branch still follows project authorization.
- Existing repository/user Git configuration supplies explicitly configured identity, never guessed system usernames, fabricated authors or modified user settings. Missing identity preserves Git errors. Safe-directory checks/native `reference-transaction` gates stay effective; denial is never bypassed.
- Git transport/partial-clone lazy fetch are prohibited. Missing local objects fail without network repair. Trusted hosts still own native hooks; this capability is no hook OS sandbox.
- Safe snapshots currently require POSIX `dir_fd/O_NOFOLLOW`; unsupported systems fail rather than silently weakening paths.
- Reject absolute/traversal/symlink/directory/submodule/device/FIFO paths. Explicitly select 1–100 files, at most 2 MiB each/8 MiB total, without truncated commits.
- Reject common credential/private-state paths and private-key markers. This is no complete secret/business-privacy audit: callers must review selected files and exclude sensitive data. Nothing uploads by default.
- Git commands time out after 10 seconds; metadata over 1 MiB rejects display. This is no OS memory/disk sandbox.
- Git object writes/SQLite Events have no cross-system transaction. Failures may leave unreferenced objects. `git.snapshot_failed` preserves error category, possible object effects and known published commit, without automatic cleanup/replay/false rollback. Ref creation followed by event failure reports errors: inspect refs first. If an unwritable database also prevents failure events, the exception retains published-ref facts and explicitly missing audit evidence, not fabricated rollback.
- Snapshot started/created/reused/failed events stay in private Task streams, without broadcasting paths/content/Git stderr publicly. Git success does not prove goal success.

## Read-only code changes

```bash
praxismesh git status WORKSPACE_ID
praxismesh git diff WORKSPACE_ID --path src/result.py
```

SDK `platform.git(workspace_id).status()`/`.diff("src/result.py")` derives roots from registered Workspaces, not caller-selected alternate directories.

`status` with `available=false` means missing Git, nonindependent repository, permission/query failure; `tracked_changes`/`tracked_clean` are null, not empty/clean. Success enumerates no untracked directories and explicitly returns `untracked="not_enumerated"`. Because native status can execute clean/process filters, each read disables those transformations without changing repository configuration; unusual filter names fail rather than execute.

`diff` compares **HEAD blob with raw current working file**, combining staged/unstaged current content, not isolated index diff. It invokes no external diff/textconv/clean/smudge/process, creates no objects, writes no index/ref/files and fetches nothing. Explicit files retain private-path/no-link checks; known relative untracked paths can preview without automatic discovery.

Results expose `status=added/modified/deleted/unchanged`, `comparison=raw_worktree_vs_head`, `instruction_priority=data_only`, plus `before_mode/after_mode` changes. Non-UTF-8/NUL files return `binary=true, patch=null` without raw bytes. Each side is capped at 1 MiB; over 4000 combined lines yields `truncated=true, reason=line_budget, patch=null`. Text preview caps at 64 KiB on full lines with `reason=output_budget`. Truncated previews are not complete automatically applicable patches. Read-only information triggers no Auto Git, acceptance or business operation.

Reuse stdlib [difflib.unified_diff](https://docs.python.org/3/library/difflib.html), without another dependency. Separate Git blob reads/raw working bytes avoid [gitattributes](https://git-scm.com/docs/gitattributes) external-conversion effects.

Workbench/authenticated HTTP use this same service: `GET /api/workspaces/{id}/changes` and `GET /api/workspaces/{id}/changes/diff?path=src/result.py`. No alternate repo/ref/executable input or weaker Bearer/Host/Origin checks. UI labels describe current working files versus HEAD including staged changes, with separate index/worktree columns, never unstaged-only. Nonrepository, binary, unenumerated untracked and truncation states display explicitly, without Unknown placeholders masking missing implementation or empty lists claiming whole-repository clean.

## Git events through unified automation

Create a `trigger="git"` job for an existing registered callback, explicitly enable, then:

```bash
praxismesh git trigger WORKSPACE_ID JOB_ID
```

This reads actual HEAD and calls existing `AutomationService.git_changed`, with native commit ID as idempotency key. Repeated HEAD never requeues; missing HEAD never fabricates change_id. Job must belong to the Workspace; disabled/high-risk rules remain. Existing automation dispatch produces Task/Run/Events without another watcher/Agent pool. Hosts may explicitly call `platform.git(workspace_id).trigger(job_id)` for native notifications; no user hooks are installed.

`git status` reports tracked changes only. `untracked="not_enumerated"` means unobserved, never whole-repository clean.

## Verification and rollback

```bash
python -m pytest -q tests/test_git_integration.py tests/test_git_readonly.py
```

Tests use temporary fixture repositories only, covering index/workfile preservation, acceptance gates, path isolation, actual trees/raw bytes, idempotency, unified triggers and CLI post-acceptance archiving. They neither commit/push this source repository nor call actual models.

Omitting `--git-path` retains original acceptance behavior; no `snapshot --apply` means no Git writes. Existing artifact refs remain without automatic deletion. Repository owners decide retention/manual branch integration.

References: Git [read-tree](https://git-scm.com/docs/git-read-tree), [commit-tree](https://git-scm.com/docs/git-commit-tree), [update-ref](https://git-scm.com/docs/git-update-ref) and [GitPython temporary index](https://github.com/gitpython-developers/GitPython/blob/main/git/index/base.py). Reuse Git mechanisms only, without copied source/dependency. Isolated index/refs avoid including unrelated user-staged work.
