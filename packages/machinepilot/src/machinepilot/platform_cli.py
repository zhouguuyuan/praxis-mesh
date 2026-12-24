"""增量平台入口；旧 Clean/Git 命令不依赖 Web/模型 SDK。"""
import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

from .config import ConfigError
from .layout import Layout

COMMANDS = {'serve', 'daemon', 'console', 'plugin', 'automation', 'market', 'task'}


def route(argv):
    args = list(argv)
    home = None
    if args[:1] == ['--home']:
        if len(args) < 3:
            return None
        home, args = args[1], args[2:]
    elif args and args[0].startswith('--home='):
        home, args = args[0].split('=', 1)[1], args[1:]
    if not args:
        return None
    layout = Layout.resolve(home)
    selected = args[0] in COMMANDS or args[0] in {'plugins', 'history'}
    if args[0] == 'resource':
        selected = len(args) > 1 and (args[1] in {'list', 'create', 'save', 'show', 'discover'} or (len(args) > 2 and (args[2].startswith(('clean:', 'git:')) or (layout.paths.config / 'resources' / (args[2] + '.yaml')).is_file())))
    if args[0] in {'plan', 'run'} and len(args) > 1:
        selected = args[1].startswith(('clean:', 'git:')) or (layout.paths.config / 'resources' / (args[1] + '.yaml')).is_file()
    if not selected:
        return None
    missing = [name for name in ('fastapi', 'uvicorn', 'pydantic', 'apscheduler', 'psutil',
                                 'watchdog', 'yaml', 'jsonschema', 'httpx')
               if importlib.util.find_spec(name) is None]
    if missing:
        project = Path(__file__).resolve().parents[2]
        python = Path(os.environ.get('MACH_PLATFORM_PYTHON', project / '.venv/bin/python'))
        if not python.is_file() or Path(sys.prefix) == python.parent.parent:
            raise ConfigError('平台依赖未安装或不完整（缺少：' + ', '.join(missing) +
                              '）；请按原源码或 wheel 来源补齐 [platform]；源码目录执行 python -m pip install \'.[platform]\'')
        entry = project / 'mach.py'
        if not entry.is_file():
            entry = Path(__file__).with_name('bootstrap.py')
        os.execv(str(python), [str(python), '-I', str(entry), *argv])
    return args, layout


def live_read(layout, endpoint):
    """已安装控制台的状态从实际 daemon 读取，不把临时 CLI 对象当作后台状态。"""
    from urllib.request import ProxyHandler, build_opener

    from .config import read_json
    configuration=layout.paths.config/'console.json'
    if not configuration.is_file():return None
    settings=read_json(configuration)
    port=settings.get('port')
    if settings.get('enabled') is not True or type(port) is not int or not 1024<=port<=65535:
        raise ConfigError('控制台部署配置无效，不能判断 daemon 状态')
    opener=build_opener(ProxyHandler({}))
    def get(path):
        with opener.open('http://127.0.0.1:'+str(port)+path,timeout=5) as reply:
            data=reply.read(4*1024*1024+1)
        if len(data)>4*1024*1024:raise ConfigError('控制台状态响应超预算')
        return json.loads(data)
    try:
        observed=get('/api/settings')
        if observed.get('paths',{}).get('config')!=str(layout.paths.config):
            raise ConfigError('该端口不是当前配置对应的控制台；拒绝混用状态')
        return observed if endpoint=='/api/settings' else get(endpoint)
    except ConfigError:
        raise
    except (OSError,ValueError) as error:
        raise ConfigError('已部署控制台不可达或协议无效；后台状态未知，不冒充已停止') from error


def parser():
    p = argparse.ArgumentParser(description='MachinePilot 统一平台 CLI')
    sub = p.add_subparsers(dest='command', required=True)
    for command in ('serve', 'daemon'):
        run = sub.add_parser(command)
        run.add_argument('--host', default='127.0.0.1', choices=('127.0.0.1', '::1', 'localhost'))
        run.add_argument('--port', type=int, default=8787)
        run.add_argument('--no-scheduler', action='store_true')
    sub.add_parser('plugins')
    plugin = sub.add_parser('plugin').add_subparsers(dest='action', required=True)
    plugin.add_parser('list')
    for action in ('enable', 'disable', 'uninstall', 'rollback', 'restore', 'schema'):
        plugin.add_parser(action).add_argument('id')
    install = plugin.add_parser('install'); install.add_argument('source'); install.add_argument('--ref'); install.add_argument('--grant', action='append', default=[])
    resource = sub.add_parser('resource').add_subparsers(dest='action', required=True)
    resource.add_parser('list')
    for action in ('create', 'save'):
        item = resource.add_parser(action); item.add_argument('--file', type=Path, required=True); item.add_argument('--revision', type=int)
    for action in ('show', 'discover', 'enable', 'disable'):
        item = resource.add_parser(action); item.add_argument('id'); item.add_argument('--revision', type=int)
    for action in ('plan', 'run'):
        item = sub.add_parser(action); item.add_argument('id'); item.add_argument('--action', default='operate'); item.add_argument('--apply', action='store_true')
    history = sub.add_parser('history'); history.add_argument('--limit', type=int, default=20)
    task = sub.add_parser('task').add_subparsers(dest='action', required=True)
    for action in ('show', 'cancel'):
        task.add_parser(action).add_argument('id')
    undo = task.add_parser('undo'); undo.add_argument('id'); undo.add_argument('--resource', required=True)
    sub.add_parser('automation')
    sub.add_parser('market')
    console = sub.add_parser('console').add_subparsers(dest='action', required=True)
    for action in ('status', 'resources', 'runtimes', 'settings'):
        console.add_parser(action)
    deployment=console.add_parser('install');deployment.add_argument('--port',type=int);deployment.add_argument('--python',type=Path)
    console.add_parser('rollback')
    console.add_parser('doctor').add_argument('--port', type=int)
    console.add_parser('probe-provider').add_argument('name')
    for action in ('set-runtimes', 'set-settings'):
        console.add_parser(action).add_argument('--file', type=Path, required=True)
    return p


def dispatch(arguments, layout):
    args = parser().parse_args(arguments)
    if args.command == 'history' and not 1 <= args.limit <= 1000:
        raise ConfigError('history limit 必须在1到1000之间')
    from .config import read_json
    from .core.application import Application
    from .core.registry import read_yaml
    if args.command in {'serve', 'daemon'}:
        if not 1 <= args.port <= 65535:
            raise ConfigError('端口必须在 1–65535')
        import uvicorn

        from .api.server import create_app
        app = create_app(layout, start_scheduler=not args.no_scheduler)
        uvicorn.run(app, host=args.host, port=args.port, log_level='info', access_log=False, proxy_headers=False)
        return 0
    endpoint='/api/automations' if args.command=='automation' else {'status':'/api/overview','settings':'/api/settings'}.get(args.action) if args.command=='console' else None
    if endpoint:
        observed=live_read(layout,endpoint)
        if observed is not None:
            print(json.dumps(observed,ensure_ascii=False,indent=2,allow_nan=False))
            return 0
    if args.command == 'console' and args.action == 'doctor':
        from .deployment import snapshot
        result = snapshot(layout, port=args.port)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['health']['status'] == 'ready' and result['isolation']['bwrap_found'] else 2
    service = Application(layout)
    try:
        if args.command == 'plugins' or (args.command == 'plugin' and args.action == 'list'):
            result = {'plugins': service.catalog.list()}
        elif args.command == 'plugin':
            if args.action == 'install':
                result = service.catalog.install(args.source, ref=args.ref, grant=args.grant)
            elif args.action == 'schema':
                result = read_json(service.catalog.directory(args.id, require_enabled=False) / 'policy.schema.json')
            else:
                result = service.plugin_action(args.id, args.action)
        elif args.command == 'resource':
            if args.action == 'list':
                from .config import load_registry
                result = {'resources': service.resources() + load_registry(layout.paths)['resources']}
            elif args.action in {'create', 'save'}:
                value = read_json(args.file) if args.file.suffix == '.json' else read_yaml(args.file)
                result = service.save(value, create=args.action == 'create', revision=args.revision)
            elif args.action == 'show':
                result = service.get(args.id)
            elif args.action == 'discover':
                result = service.discover(args.id)
            else:
                revision = args.revision if args.revision is not None else service.get(args.id).get('revision')
                result = service.enabled(args.id, args.action == 'enable', revision)
        elif args.command in {'plan', 'run'}:
            result = service.plan(args.id, args.action)
            if args.command == 'run' and args.apply:
                queued = service.submit(args.id, action=args.action, plan=result)
                while True:
                    result = service.run(queued['run_id'])
                    if result['status'] not in {'pending', 'running'}:
                        break
                    time.sleep(.1)
        elif args.command == 'history':
            activity = service.history(args.limit)
            result = {'activity': activity, 'runs': activity}
        elif args.command == 'task':
            if args.action == 'show':result = service.run(args.id)
            elif args.action == 'cancel':result = service.executor.cancel(args.id)
            else:
                queued = service.submit(args.resource, source_run=args.id)
                while True:
                    result = service.run(queued['run_id'])
                    if result['status'] not in {'pending', 'running'}:break
                    time.sleep(.1)
        elif args.command == 'automation':
            result = {'automations': service.automations()}
        elif args.command == 'market':
            index = Path(__file__).with_name('marketplace') / 'index.json'
            result = read_json(index) if index.exists() else {'entries': [], 'public_registry': False}
        elif args.action in {'install','rollback'}:
            from . import deployment
            result=deployment.install(layout,python=args.python,port=args.port) if args.action=='install' else deployment.rollback(layout)
        elif args.action=='probe-provider':
            result=service.probe_provider(args.name)
        elif args.action.startswith('set-'):
            value = read_json(args.file) if args.file.suffix == '.json' else read_yaml(args.file)
            if args.action == 'set-runtimes':
                service.registry.save_runtimes(value); result = service.runtimes()
            else:result = service.save_settings(value)
        else:
            result = getattr(service, {'status': 'overview'}.get(args.action, args.action))()
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 1 if isinstance(result, dict) and result.get('status') in {'failed', 'blocked', 'partial', 'incomplete', 'unknown', 'unavailable'} else 0
    finally:
        service.close()
