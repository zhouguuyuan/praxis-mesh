"""Thin CLI over official Git capabilities; no commits by default."""
from __future__ import annotations


def configure(commands):
    git = commands.add_parser("git", help="Official Git status/events/isolated artifact snapshots, without pushes or current-branch commits")
    actions = git.add_subparsers(dest="action", required=True)
    status = actions.add_parser("status")
    status.add_argument("workspace_id")
    diff = actions.add_parser("diff", help="Read-only HEAD diff of original work files without external diff/filter execution")
    diff.add_argument("workspace_id")
    diff.add_argument("--path", required=True)
    trigger = actions.add_parser("trigger", help="Send actual HEAD to an enabled shared Git job, deduplicated by native commit ID")
    trigger.add_argument("workspace_id")
    trigger.add_argument("job_id")
    snapshot = actions.add_parser("snapshot", help="Preview explicit files only; --apply creates an isolated snapshot for an accepted Task")
    snapshot.add_argument("task_id")
    snapshot.add_argument("--path", action="append", required=True, help="Workspace-relative file, repeatable; directories rejected")
    snapshot.add_argument("--apply", action="store_true")


def dispatch(args, platform):
    if args.action == "snapshot":
        task = platform.tasks.get(args.task_id)
        return platform.git(task.workspace_id).snapshot(task.id, args.path, apply=args.apply)
    service = platform.git(args.workspace_id)
    if args.action == "trigger":
        return service.trigger(args.job_id)
    if args.action == "diff":
        return service.diff(args.path)
    return service.status()
