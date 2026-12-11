"""Git 官方能力的薄 CLI；默认不创建提交。"""
from __future__ import annotations


def configure(commands):
    git = commands.add_parser("git", help="官方 Git 状态／事件／隔离成果快照；无 push 或当前分支提交")
    actions = git.add_subparsers(dest="action", required=True)
    status = actions.add_parser("status")
    status.add_argument("workspace_id")
    diff = actions.add_parser("diff", help="HEAD 对原始工作文件的只读差异；不执行外部 diff/filter")
    diff.add_argument("workspace_id")
    diff.add_argument("--path", required=True)
    trigger = actions.add_parser("trigger", help="将实际 HEAD 送入已启用的统一 Git job，按原生 commit ID 去重")
    trigger.add_argument("workspace_id")
    trigger.add_argument("job_id")
    snapshot = actions.add_parser("snapshot", help="只对显式文件预览；--apply 才为已验收 Task 创建隔离快照")
    snapshot.add_argument("task_id")
    snapshot.add_argument("--path", action="append", required=True, help="工作空间相对文件；可重复，不接收目录")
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
