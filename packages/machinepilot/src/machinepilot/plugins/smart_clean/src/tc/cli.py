"""统一 CLI；默认预览，apply 明确启用登记策略。"""
import argparse
import json
import sys
import time
from pathlib import Path

from . import config
from .engine import Blocked
from .runner import exclusive, perform, record, run, state


def report(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def select(data, ids):
    found = [p for p in data['policies'] if not ids or p['id'] in ids]
    if ids and set(ids) != {p['id'] for p in found}:
        raise ValueError('选择了不存在的策略')
    return found


def _io_full_avg60():
    """只在确认整机 I/O 停顿时延期；没有 PSI 的系统仍按原计划运行。"""
    try:
        for line in Path('/proc/pressure/io').read_text(encoding='ascii').splitlines():
            if line.startswith('full '):
                for field in line.split():
                    if field.startswith('avg60='):
                        value = float(field.removeprefix('avg60='))
                        return value if 0 <= value <= 100 else None
    except (OSError, ValueError):
        return None
    return None


def _parse_args(argv):
    # 每分钟的固定调用不必构建全部子命令；带任何额外参数仍由 argparse 校验。
    if argv == ['dispatch']:
        return argparse.Namespace(action='dispatch')
    ap = argparse.ArgumentParser(description='T-C 本机集中清理：规则登记、预览、原生执行与调度')
    sub = ap.add_subparsers(dest='action', required=True)
    sub.add_parser('schema')
    init = sub.add_parser('init')
    init.add_argument('--example', type=Path, required=True)
    sub.add_parser('list')
    for name in ('preview', 'run', 'request'):
        p = sub.add_parser(name)
        p.add_argument('ids', nargs='*')
        if name in {'run', 'request'}:
            p.add_argument('--apply', action='store_true')
    p = sub.add_parser('enroll')
    p.add_argument('root', type=Path)
    p.add_argument('--advisor', type=Path, help='明确选择的本地advisor绝对可执行路径，最小化JSON事实stdin')
    p.add_argument('--import-proposal', type=Path)
    p.add_argument('--register', action='store_true', help='只登记disabled提案，不自动授权删除')
    p = sub.add_parser('prepare')
    p.add_argument('id')
    p = sub.add_parser('enable')
    p.add_argument('id')
    p.add_argument('--off', action='store_true')
    for name in ('dispatch', 'activity', 'install', 'refresh', 'restore', 'serve', 'status', 'web-state', 'web-request', 'system-install', 'system-finish'):
        sub.add_parser(name)
    return ap.parse_args(argv)


def main(argv=None):
    args = _parse_args(argv)
    try:
        if args.action == 'schema':
            report(config.schema())
        elif args.action == 'init':
            if config.CONFIG.exists():
                raise ValueError('登记表已存在，不覆盖')
            config.save(config.parse(args.example.read_text()), config.CONFIG)
            report({'created': str(config.CONFIG)})
        elif args.action == 'list':
            report(config.load(config.CONFIG))
        elif args.action == 'request':
            from .management import enqueue
            result = enqueue(args.ids, apply=args.apply)
            report(result)
            return 0 if result['status'] == 'success' else 1
        elif args.action in ('preview', 'run'):
            data = config.load(config.CONFIG)
            policies = select(data, args.ids)
            apply = args.action == 'run' and args.apply
            if apply and any(not p['enabled'] for p in policies):
                raise ValueError('策略尚未启用；先预览并运行 enable')
            results = run(policies, apply)
            report(results)
            if any(r['status'] in {'blocked', 'failed', 'degraded', 'needs_admin', 'unverified'} for r in results):
                return 1
        elif args.action == 'enroll':
            from .enroll import inspect, advisor, accept_proposal
            result = inspect(args.root)
            if args.advisor or args.import_proposal:
                if 'proposal' not in result:
                    raise ValueError('根目录不符合接入条件')
                proposal = advisor(result, [str(args.advisor.resolve())]) if args.advisor else accept_proposal(
                    config.parse(args.import_proposal.read_text()), result['proposal']['root'])
                result.update(proposal=proposal, decision='review_required')
            if args.register:
                if 'proposal' not in result:
                    raise ValueError('目录被阻断，不能登记')
                data = config.load(config.CONFIG)
                with exclusive():
                    data['policies'].append(result['proposal'])
                    config.save(data, config.CONFIG)
                result['registered_disabled'] = True
            report(result)
        elif args.action == 'prepare':
            from .deploy import prepare
            report(prepare(args.id))
        elif args.action == 'enable':
            from .management import change
            report(change(args.id, enabled=not args.off))
        elif args.action == 'activity':
            from .activity import produce
            report(produce())
        elif args.action == 'dispatch':
            import os
            from contextlib import ExitStack
            from .deploy import due
            timer = os.environ.get('TRIGGER_UNIT') == 'mach-clean-cleanup.timer'
            with ExitStack() as stack:
                try:
                    stack.enter_context(exclusive())
                except Blocked as exc:
                    # 仅推迟空闲定时检查；手动请求、来源不明或锁以外的异常仍然报错。
                    if not timer or not isinstance(exc.__cause__, BlockingIOError):
                        raise
                    try:
                        (config.STATE / 'request.json').lstat()
                    except FileNotFoundError:
                        report({'status': 'deferred', 'reason': 'maintenance_lock'})
                        return 0
                    raise
                from .management import consume_request
                requested = consume_request()
                if requested is not None:
                    report(requested)
                    return 0 if requested['status'] == 'success' else 1
                data = config.load(config.CONFIG)
                s = state()
                results = []
                for p in data['policies']:
                    if p['enabled'] and due(p, s):
                        # 上一项可能已运行数分钟。只延后未启动的策略，不写入执行记录。
                        pressure = _io_full_avg60() if timer else None
                        if pressure is not None and pressure > 10:
                            report([*results, {'id': p['id'], 'status': 'deferred', 'reason': 'io_pressure',
                                               'io_full_avg60': pressure}])
                            break
                        r = perform(p, True)
                        record(r)
                        results.append(r)
                        if p.get('one_shot') and r['status'] == 'success':
                            p['enabled'] = False
                            config.save(data, config.CONFIG)
                else:
                    report(results)
                if any(r['status'] not in {'success', 'managed_native'} for r in results):
                    return 1
        elif args.action in ('install', 'refresh', 'restore'):
            from . import deploy
            report(getattr(deploy, args.action)())
        elif args.action == 'status':
            from .runner import command
            report({'results': state(), 'timers': command(['/usr/bin/systemctl', '--user', 'list-timers',
                    'mach-clean-*', '--all', '--no-pager']), 'registry': str(config.CONFIG)})
        elif args.action == 'web-state':
            from .web import snapshot
            report(snapshot())
        elif args.action == 'web-request':
            from .web import operation
            raw=sys.stdin.buffer.read(131073)
            if not 0<len(raw)<=131072:raise ValueError('兼容请求体必须为1至128KiB')
            body=config.parse(raw.decode())
            if not isinstance(body,dict) or set(body)!={'path','body'}:raise ValueError('兼容请求格式不合法')
            result=operation(body['path'],body['body'])
            report(result)
            return 1 if isinstance(result,dict) and result.get('status') in {'failed','blocked'} else 0
        elif args.action == 'serve':
            from .web import serve
            serve()
        elif args.action in {'system-install', 'system-finish'}:
            from . import system
            result = system.install() if args.action == 'system-install' else system.finish()
            report(result)
            return 0 if result['status'] == 'success' else 1
        return 0
    except (KeyError, OSError, ValueError, RuntimeError, Blocked) as exc:
        report({'status': 'failed', 'error': str(exc)})
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
