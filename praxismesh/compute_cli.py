"""仅负责计算 CLI 参数和 MachinePilot 前台进程，不引入平台数据库。"""
from __future__ import annotations

import argparse
import subprocess
from pathlib import Path


def configure(commands):
    compute = commands.add_parser('compute', help='共享计算池；基准、运行和剖析使用独立 MachinePilot')
    actions = compute.add_subparsers(dest='action', required=True)
    actions.add_parser('status', help='只读 CPU、内存、压力及租约，不需要 MachinePilot')
    observe = actions.add_parser('observe', help='共享限时资源摘要；不代替计算准入',
                                 epilog='Examples: praxismesh compute observe --watch')
    observe.add_argument('--watch', action='store_true', help='前台每 30 秒更新；每行一条 JSON，Ctrl+C 停止')
    for name in ('run', 'profile', 'bench'):
        job = actions.add_parser(name)
        job.add_argument('--threads', type=int, default=1, help='总 CPU 单元，固定宽度')
        job.add_argument('--memory-mb', type=int, default=1024, help='申请内存 MiB，不是内核硬限制')
        job.add_argument('--wait', type=float, default=0, help='准入等待秒数，默认忙时立即返回')
        if name == 'bench':
            continue
        if name == 'profile':
            job.add_argument('--tool', choices=['memray', 'scalene'], required=True)
            job.add_argument('--output-dir', type=Path, required=True)
        else:
            job.add_argument('--workers', type=int, default=1)
        job.add_argument('--apply', action='store_true', help='执行可信本机命令或脚本；默认仅预览')
        job.add_argument('command_line', nargs=argparse.REMAINDER)


def machinepilot(args) -> int:
    """独立前台 CLI 保留 MachinePilot 的命令解析、退出码和可选依赖环境。"""
    from .compute import ComputeRequest, process_budget

    request = ComputeRequest(args.threads, args.memory_mb, args.wait, label='machinepilot-' + args.action,
                             minimum_cpu=args.threads)
    command = ['mach', 'compute', args.action, '--threads', str(request.cpu)]
    if args.action != 'bench':
        if args.command_line[:1] != ['--'] or len(args.command_line) < 2:
            raise ValueError('请用 -- 分隔本机命令或脚本')
        if args.action == 'profile':
            command.extend(['--tool', args.tool, '--output-dir', str(args.output_dir)])
        else:
            command.extend(['--workers', str(args.workers)])
        if not args.apply:
            return subprocess.call(command + args.command_line)
        command.extend(['--apply', *args.command_line])
    from .runtime.process import ProcessRuntime

    with process_budget(request, pass_lease=True) as budget, subprocess.Popen(
        command, env=budget.env, pass_fds=budget.allocation.pass_fds, start_new_session=True,
    ) as child:
        try:
            budget.bind_child(child.pid)
            return child.wait()
        except BaseException:
            ProcessRuntime._terminate_group(child)
            raise
