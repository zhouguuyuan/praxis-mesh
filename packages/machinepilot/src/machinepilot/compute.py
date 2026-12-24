"""本地计算入口：只收紧当前任务的线程池，不修改宿主设置或创建调度服务。"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

from .memory import parse_meminfo, read

POOLS = ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS',
         'NUMEXPR_NUM_THREADS', 'NUMBA_NUM_THREADS', 'POLARS_MAX_THREADS',
         'RAYON_NUM_THREADS', 'BLIS_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS')


def cgroup_limits(group, root=Path('/sys/fs/cgroup')):
    """cgroup v2 的上级限制也生效；无可见上限不等于宿主资源独占。"""
    cpu, memory = [], []
    if not group or '..' in Path(group).parts:
        return None, None
    current = root / group.lstrip('/')
    while True:
        quota = read(current / 'cpu.max')
        if quota and not quota.startswith('max '):
            amount, period = map(int, quota.split())
            cpu.append(amount / period)
        limit = read(current / 'memory.max')
        used = read(current / 'memory.current')
        if limit and limit != 'max' and used:
            memory.append(max(0, int(limit) - int(used)))
        if current == root:
            return min(cpu, default=None), min(memory, default=None)
        current = current.parent


def host() -> dict:
    mem = parse_meminfo(Path('/proc/meminfo').read_text())
    groups = Path('/proc/self/cgroup').read_text().splitlines()
    quota, headroom = cgroup_limits(next((g[3:] for g in groups if g.startswith('0::')), None))
    cpus = sorted(os.sched_getaffinity(0))
    siblings = {read(f'/sys/devices/system/cpu/cpu{n}/topology/thread_siblings_list') for n in cpus}
    physical = len(siblings) if None not in siblings else None
    capacity = len(cpus)
    if quota is not None:
        capacity = min(capacity, max(1, int(quota)))
    for key in ('CQ_INNER_THREADS', 'MACH_COMPUTE_THREADS'):
        if key in os.environ:
            capacity = min(capacity, int(os.environ[key]))
    pressure = {}
    for kind in ('cpu', 'memory', 'io'):
        text = read(f'/proc/pressure/{kind}') or ''
        match = re.search(r'^(?:some|full) avg10=([\d.]+)' if kind == 'cpu' else
                          r'^full avg10=([\d.]+)', text, re.MULTILINE)
        pressure[kind] = float(match[1]) if match else None
    swap = mem['SwapTotal']
    return {'affinity': cpus, 'physical_cores': physical, 'cpu_quota': quota, 'cpu_budget': capacity,
                'available_bytes': mem['MemAvailable'], 'cgroup_headroom_bytes': headroom,
                'swap_used_pct': 100 * (swap - mem['SwapFree']) / swap if swap else 0,
                'psi_avg10_pct': pressure}


def thread_env(total, workers, inherited):
    if workers < 1 or total < workers:
        raise ValueError('需满足 1 ≤ 外层并发数 ≤ 可用 CPU 预算')
    per_worker = total // workers
    env = {'MACH_COMPUTE_THREADS': str(per_worker)}
    for key in POOLS:
        # 不抬高调用方的上限，包括 OpenMP 的分层线程配置。
        previous = [int(x) for x in inherited.get(key, str(per_worker)).split(',')]
        width = min(per_worker, *previous)
        if width < 1:
            raise ValueError(f'{key} 不是正线程数')
        env[key] = str(width)
    return env


def hq_task(job, command, *, cpus=1, **options):
    """供已有 HyperQueue 作业使用；此处不创建集群、不提交任务。"""
    from hyperqueue.ffi.protocol import ResourceRequest
    if cpus > host()['cpu_budget']:
        raise ValueError('HyperQueue 任务超过本地 CPU 预算')
    return job.program(command, resources=ResourceRequest(cpus=cpus),
                       env=thread_env(cpus, 1, os.environ), **options)


def compute_python():
    root = Path(__file__).resolve().parents[2]
    local = root / '.work/hpc/venv/bin/python'
    if (root / 'mach.py').is_file() and local.is_file() and os.geteuid() != 0:
        return str(local)
    return sys.executable


def main(argv):
    parser = argparse.ArgumentParser(prog='mach compute', description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('status', help='只读：亲和性、cgroup、PSI 与内存')
    bench = sub.add_parser('bench', help='有界本地列式计算基准，输出 JSON')
    run = sub.add_parser('run', help='按外层并发数分配线程池；默认预览')
    profile = sub.add_parser('profile', help='仅分析可信 Python 脚本，默认预览')
    for item in (run, profile, bench):
        item.add_argument('--threads', type=int, help='总线程预算，缺省最多 2，不能突破父预算')
    for item in (bench, profile):
        item.add_argument('--python', default=compute_python(), help='已安装计算依赖的可信解释器')
    for item in (run, profile):
        item.add_argument('--apply', action='store_true', help='执行 -- 后的本地命令或脚本')
        item.add_argument('command', nargs=argparse.REMAINDER)
    run.add_argument('--workers', type=int, default=1, help='业务程序已有的并发数，不另起进程')
    profile.add_argument('--tool', choices=['scalene', 'memray'], required=True)
    profile.add_argument('--output-dir', type=Path, required=True, help='仅接受新目录')
    args = parser.parse_args(argv)
    info = host()
    if args.action == 'status':
        print(json.dumps(dict(info, python=compute_python()), ensure_ascii=False))
        return 0
    default = min(2, info['physical_cores'] or 1, info['cpu_budget'])
    total = default if args.threads is None else args.threads
    if total > info['cpu_budget']:
        parser.error('超过亲和性、cgroup 或父任务 CPU 预算')
    env = thread_env(total, getattr(args, 'workers', 1), os.environ)
    if args.action == 'bench':
        command = [args.python, '-I', str(Path(__file__).with_name('compute_bench.py'))]
    else:
        if args.command[:1] != ['--'] or len(args.command) < 2:
            parser.error('请用 -- 分隔命令与参数')
        command = args.command[1:]
        if args.action == 'profile':
            script = Path(command[0]).resolve(strict=True)
            if not script.is_file():
                parser.error('需要可信 Python 脚本')
            suffix = 'json' if args.tool == 'scalene' else 'bin'
            output = args.output_dir.absolute() / f'{args.tool}.{suffix}'
            extra = ['---'] if args.tool == 'scalene' and command[1:] else []
            command = [args.python, '-I', '-m', args.tool, 'run', '-o', str(output),
                       str(script), *extra, *command[1:]]
        if not args.apply:
            print(json.dumps({'preview': True, 'threads': env, 'host': info}, ensure_ascii=False))
            return 0
    pressure = info['psi_avg10_pct']['memory']
    if (info['available_bytes'] < 2 << 30 or info['swap_used_pct'] > 90 or
            (pressure is not None and pressure >= 10)):
        parser.error('内存或换页压力过高，稍后用 mach compute status 复查')
    if args.action == 'bench' and (info['cgroup_headroom_bytes'] is not None and
                                   info['cgroup_headroom_bytes'] < 512 << 20):
        parser.error('基准测试需要至少 512 MiB cgroup 余量')
    if args.action == 'profile':
        args.output_dir.mkdir(mode=0o700)
    # 不分离进程组，不经过 shell，父调度器继续拥有该 PID、租约和退出码。
    os.execvpe(command[0], command, {**os.environ, **env})
