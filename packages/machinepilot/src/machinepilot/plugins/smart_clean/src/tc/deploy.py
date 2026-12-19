"""T-C 仅拥有自己的 units；旧领域 service 的沙箱原样迁入。"""
import json
import math
import os
import re
import shlex
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import config
from .runner import LEGACY, command, state

UNIT_DIR = config.HOME / '.config/systemd/user'
MARKER = '# Managed by MachinePilot Clean\n'
SERVICE_NAMES = {'crypto-maintenance': 'mach-clean-crypto-maintenance.service',
                 'crypto-coop': 'mach-clean-crypto-coop.service'}
PREVIEW_NAMES = {key: name.removesuffix('.service') + '-preview.service'
                 for key, name in SERVICE_NAMES.items()}


def sq(value):
    return json.dumps(str(value).replace('%', '%%'), ensure_ascii=False)


def cli(action):
    from machinepilot.layout import launch_argv
    return ' '.join(sq(arg) for arg in launch_argv('clean', action))


def cleanup_unit(data):
    paths = {str(config.STATE), str(config.CONFIG.parent), str(config.HOME / '.npm/_logs')}
    shared_tmp = False
    for p in data['policies']:
        if not p['enabled']:
            continue
        if p['kind'] in {'directory', 'claude_sessions', 'claude_outputs', 'system_tmp'}:
            paths.add(p['root'])
        shared_tmp = shared_tmp or p['kind'] == 'system_tmp'
        if p['kind'] == 'package_cache':
            paths.add(str(config.HOME / ('.npm/_cacache' if p['action'] == 'npm' else '.cache/' + p['action'])))
    return MARKER + '[Unit]\nDescription=T-C registered cleanup dispatcher\n\n[Service]\nType=oneshot\n' + \
        'ExecStart=' + cli('dispatch') + '\nEnvironment=TC_ACTIVITY_SOURCE=systemd\nEnvironment="PATH=' + str(config.HOME / '.local/bin') + ':/usr/local/bin:/usr/bin:/bin"\nNice=15\nIOSchedulingClass=idle\nMemoryHigh=512M\nMemoryMax=768M\n' + \
        'CPUQuota=100%\nTimeoutStartSec=30min\nNoNewPrivileges=true\n' + \
        ('' if shared_tmp else 'PrivateTmp=true\n') + 'ProtectSystem=strict\n' + \
        'UMask=0077\nReadWritePaths=' + ' '.join('-' + sq(p) for p in sorted(paths)) + '\n'


def unified_web():
    if not (config.CONFIG.parent.parent/'console.json').is_file():return None
    from machinepilot.deployment import console_unit
    return console_unit()


def units(data):
    generated = {
        'mach-clean-activity.service': MARKER + '[Unit]\nDescription=T-C read-only host activity probe\n\n[Service]\nType=oneshot\n' +
            'ExecStart=' + cli('activity') + '\nNoNewPrivileges=true\nUMask=0077\nMemoryMax=128M\nCPUQuota=50%\nTimeoutStartSec=15s\n',
        'mach-clean-cleanup.service': cleanup_unit(data),
        'mach-clean-cleanup.timer': MARKER + '[Unit]\nDescription=T-C centralized cleanup schedule\n\n[Timer]\n' +
            'OnCalendar=*-*-* *:*:00\nAccuracySec=10s\nPersistent=false\nUnit=mach-clean-cleanup.service\n\n[Install]\nWantedBy=timers.target\n',
        'mach-clean-web.service': MARKER + '[Unit]\nDescription=T-C local cleanup manager\n\n[Service]\nType=simple\n' +
            'ExecStart=' + cli('serve') + '\nEnvironment=TC_ACTIVITY_SOURCE=systemd\nRestart=on-failure\nRestartSec=5\nNoNewPrivileges=true\nPrivateTmp=true\n' +
            'ProtectSystem=strict\nReadWritePaths=-' + sq(config.STATE) + ' -' + sq(config.CONFIG.parent) + '\n' +
            'MemoryMax=256M\nCPUQuota=50%\nUMask=0077\n\n[Install]\nWantedBy=default.target\n',
        'mach-clean-deploy.service': MARKER + '[Unit]\nDescription=Refresh only the T-C cleanup sandbox\n\n[Service]\nType=oneshot\n' +
            'ExecStart=' + cli('refresh') + '\nNoNewPrivileges=true\nPrivateTmp=true\nProtectSystem=strict\n' +
            'ReadWritePaths=-' + sq(config.STATE) + ' ' + sq(UNIT_DIR / 'mach-clean-cleanup.service') + '\nUMask=0077\n'
    }
    console=unified_web()
    if console:generated['mach-clean-web.service']=console
    return generated


def verify(contents):
    stage = config.STATE / 'unit-stage'
    stage.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, text in contents.items():
        p = stage / name
        p.write_text(text)
        paths.append(str(p))
    for i in range(0, len(paths), 3):
        result = command(['/usr/bin/systemd-analyze', '--user', 'verify', *paths[i:i+3]])
        if result['returncode']:
            raise RuntimeError('systemd unit 校验失败：' + result['output'])


def refresh():
    data = config.load(config.CONFIG)
    target = UNIT_DIR / 'mach-clean-cleanup.service'
    if not target.is_file() or target.is_symlink() or not target.read_text().startswith(MARKER):
        raise RuntimeError('未发现本项目拥有的 cleanup service；先运行 install')
    text = cleanup_unit(data)
    verify({'mach-clean-cleanup.service': text})
    old = target.read_text()
    try:
        # helper 的可写范围仅此一个既有文件，不能替换其它用户服务。
        with target.open('w') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        result = command(['/usr/bin/systemctl', '--user', 'daemon-reload'])
        if result['returncode']:
            raise RuntimeError(result['output'])
    except BaseException:
        target.write_text(old)
        command(['/usr/bin/systemctl', '--user', 'daemon-reload'])
        raise
    return {'status': 'success', 'updated': str(target)}


def preview_unit(text):
    """只移除正式命令的执行开关，保留全部领域子域、参数与沙箱。"""
    lines = re.findall(r'(?m)^[ \t]*ExecStart=(.*)$', text)
    if len(lines) != 1 or not lines[0] or any(c in lines[0] for c in '\\$%'):
        raise RuntimeError('领域 ExecStart 不是可安全派生的单行固定命令；保持原调度')
    if re.search(r'(?m)^[ \t]*Exec(?:StartPre|StartPost|Stop|StopPost|Condition)=.+$', text):
        raise RuntimeError('领域服务有额外执行钩子，不能猜造只读预览')
    argv = shlex.split(lines[0])
    if not argv or not Path(argv[0]).is_absolute() or not any(x in {'--apply', '--exec'} for x in argv):
        raise RuntimeError('领域服务缺少可识别的固定程序/执行开关')
    preview = [x for x in argv if x not in {'--apply', '--exec'}]
    return re.sub(r'(?m)^[ \t]*ExecStart=.*$', lambda _: 'ExecStart=' + ' '.join(sq(x) for x in preview), text)


def legacy_helpers(policy):
    """准备与接管共享合法生产者；不接受一次性名单、在途动作或宽泛沙箱。"""
    service, timer = LEGACY[policy['action']]
    existing = command(['/usr/bin/systemctl', '--user', 'cat', service])
    if existing['returncode']:
        raise RuntimeError('原领域服务不存在，不能猜造：' + service)
    text = existing['output']
    if existing['output_truncated'] or '--maintenance-paths-file' in text:
        raise RuntimeError('领域服务仍为一次性名单/内容截断，不能迁成周期任务：' + service)
    running = command(['/usr/bin/systemctl', '--user', 'is-active', service])['output'].strip()
    if running != 'inactive':
        raise RuntimeError('领域服务并非已确认静止，稍后准备/迁移：' + service)
    writable = re.findall(r'(?m)^ReadWritePaths=(.+)$', text)
    if not re.search(r'(?m)^ProtectSystem=strict\s*$', text) or len(writable) != 1:
        raise RuntimeError('原服务缺少预期沙箱，请先人工核对：' + service)
    roots = [Path('/'), config.HOME, Path(policy['root'])]
    writable_paths = shlex.split(writable[0])
    if not writable_paths:
        raise RuntimeError('领域服务没有明确的可写目录：' + service)
    for value in writable_paths:
        path = Path(value.removeprefix('-'))
        if not path.is_absolute() or '%' in value or any(root == path or root.is_relative_to(path) for root in roots):
            raise RuntimeError('领域服务可写范围过宽或不明确，拒绝准备/接管：' + service)
    return {SERVICE_NAMES[policy['action']]: MARKER + text,
            PREVIEW_NAMES[policy['action']]: MARKER + preview_unit(text)}


def prepare(policy_id):
    """只准备 disabled 领域 helper，打通首次预览；不变更业务授权或调度。"""
    from .runner import exclusive
    with exclusive():
        data = config.load(config.CONFIG)
        policy = next((p for p in data['policies'] if p['id'] == policy_id), None)
        if not policy or policy['kind'] != 'legacy_gc' or policy['enabled']:
            raise RuntimeError('prepare 仅用于已登记但尚未启用的 legacy_gc 策略')
        generated = legacy_helpers(policy)
        previous = {}
        for name in generated:
            target = UNIT_DIR / name
            if target.is_symlink() or (target.exists() and not target.read_text().startswith(MARKER)):
                raise RuntimeError('拒绝覆盖非 MachinePilot helper：' + name)
            previous[name] = target.read_text() if target.exists() else None
        verify(generated)
        UNIT_DIR.mkdir(parents=True, exist_ok=True)
        try:
            for name, text in generated.items():
                target = UNIT_DIR / name
                temporary = target.with_name(name + '.mach-prepare-new')
                with temporary.open('x') as stream:
                    stream.write(text)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, target)
            result = command(['/usr/bin/systemctl', '--user', 'daemon-reload'])
            if result['returncode']:
                raise RuntimeError('helper 准备 reload 失败：' + result['output'])
        except BaseException:
            for name, content in previous.items():
                target = UNIT_DIR / name
                if content is None:
                    if target.is_file() and target.read_text().startswith(MARKER):
                        target.unlink()
                else:
                    target.write_text(content)
            command(['/usr/bin/systemctl', '--user', 'daemon-reload'])
            raise
        return {'status': 'success', 'id': policy_id, 'prepared': list(generated),
                'enabled': False, 'ownership_transferred': False, 'helpers_executed': False,
                'next': 'mach clean enable ' + policy_id + '；真实预览成功后 mach clean install'}


def install():
    data = config.load(config.CONFIG)
    generated = units(data)
    legacy_states = {}
    legacy_contents = {}
    for p in data['policies']:
        if p['kind'] != 'legacy_gc' or not p['enabled']:
            continue
        service, timer = LEGACY[p['action']]
        generated.update(legacy_helpers(p))
        legacy_states[timer] = command(['/usr/bin/systemctl', '--user', 'is-enabled', timer])['output'].strip()
        timer_text = command(['/usr/bin/systemctl', '--user', 'cat', timer])
        if timer_text['returncode'] == 0:
            legacy_contents[timer] = timer_text['output']
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    previous = {}
    for name in generated:
        target = UNIT_DIR / name
        markers=(MARKER,'# Managed by MachinePilot Console\n') if name=='mach-clean-web.service' and unified_web() else (MARKER,)
        if target.is_symlink() or (target.exists() and not target.read_text().startswith(markers)):
            raise RuntimeError('拒绝覆盖非T-C文件：' + str(target))
        previous[name] = target.read_text() if target.exists() else None
    verify(generated)
    rollback = config.STATE / 'deployment-rollback.json'
    baseline = config.parse(rollback.read_text()) if rollback.exists() else {'previous': {}, 'legacy_timers': {}}
    for name, text in previous.items():
        baseline['previous'].setdefault(name, text)
    for timer, enabled in legacy_states.items():
        baseline['legacy_timers'].setdefault(timer, enabled)
    for timer, text in legacy_contents.items():
        baseline.setdefault('legacy_timer_contents', {}).setdefault(timer, text)
    config.atomic_json(rollback, baseline)
    try:
        for name, text in generated.items():
            target = UNIT_DIR / name
            temporary = target.with_suffix(target.suffix + '.mach-clean-new')
            temporary.write_text(text)
            os.replace(temporary, target)
        check = command(['/usr/bin/systemctl', '--user', 'daemon-reload'])
        if check['returncode']:
            raise RuntimeError(check['output'])
        for action, preview in PREVIEW_NAMES.items():
            if preview in generated:
                result = command(['/usr/bin/systemctl', '--user', 'start', '--wait', preview], timeout=970)
                if result['returncode']:
                    raise RuntimeError('领域预览未通过，不切换旧timer：' + preview + ': ' + result['output'])
        # 首次启用不冒充已运行；用 enabled_since 避免刚装完补跑巨大历史周期。
        current = state()
        for p in data['policies']:
            current['enabled_since'].setdefault(p['id'], time.time())
        config.atomic_json(config.STATE / 'results.json', current)
        for timer in legacy_states:
            result = command(['/usr/bin/systemctl', '--user', 'disable', '--now', timer])
            if result['returncode']:
                raise RuntimeError(result['output'])
        result = command(['/usr/bin/systemctl', '--user', 'enable', '--now', 'mach-clean-web.service', 'mach-clean-cleanup.timer'])
        if result['returncode']:
            raise RuntimeError(result['output'])
        config.atomic_json(config.STATE / 'migration.json', {'at': time.time(), 'legacy_timers': legacy_states,
                                                           'services': {k: v for k, v in SERVICE_NAMES.items() if v in generated}, 'owner': 'MachinePilot Clean'})
    except BaseException:
        restore(keep_console=True)
        raise
    return {'status': 'success', 'url': 'http://127.0.0.1:' + str(data.get('port', 8787)),
            'old_timers_disabled': list(legacy_states), 'rollback': str(rollback)}


def restore(*,keep_console=False):
    console=unified_web()
    if console and not keep_console:raise RuntimeError('统一控制台仍在接管 Web；先运行 mach console rollback，再回退 Clean 部署，避免破坏平台 owner')
    data = config.parse((config.STATE / 'deployment-rollback.json').read_text())
    errors = []
    for unit in ('mach-clean-cleanup.timer', 'mach-clean-web.service'):
        if console and unit=='mach-clean-web.service':continue
        response = command(['/usr/bin/systemctl', '--user', 'disable', '--now', unit])
        if response['returncode']:
            errors.append(response)
    for name, old in data['previous'].items():
        if console and name=='mach-clean-web.service':continue
        p = UNIT_DIR / name
        if p.is_symlink() or (p.exists() and not p.read_text().startswith(MARKER)):
            raise RuntimeError('回退目标归属已改变，停止：' + str(p))
        if old is None:
            p.unlink(missing_ok=True)
        else:
            p.write_text(old)
    for timer, text in data.get('legacy_timer_contents', {}).items():
        target = UNIT_DIR / timer
        # 老安装器可能仅把 unit 放在 wants/；disable 会把其唯一文件一起移除。
        if not target.exists():
            target.write_text(text)
    command(['/usr/bin/systemctl', '--user', 'daemon-reload'])
    for timer, enabled in data['legacy_timers'].items():
        if enabled in {'enabled', 'enabled-runtime'}:
            response = command(['/usr/bin/systemctl', '--user', 'enable', '--now', timer])
            if response['returncode']:
                errors.append(response)
    marker = config.STATE / 'migration.json'
    if not errors:
        marker.unlink(missing_ok=True)
    return {'status': 'degraded' if errors else 'success', 'errors': errors}


def timing(policy, data, now):
    latest = data['latest'].get(policy['id'], {})
    last_apply = data.get('last_apply', {}).get(policy['id'], latest.get('at', 0) if latest.get('mode', 'apply') == 'apply' else 0)
    last = max(last_apply, data.get('enabled_since', {}).get(policy['id'], now))
    calendar = policy.get('calendar')
    if not calendar:
        return last, last + policy.get('interval_hours', 24) * 3600, None
    dt = datetime.fromtimestamp(now)
    if calendar == 'daily-0330':
        # 原30分钟延时窗口内稳定分散；当前主机为无夏令时的 Asia/Shanghai。
        minute = 30 + sum(policy['id'].encode()) % 30
        slot = dt.replace(hour=3, minute=minute, second=0, microsecond=0).timestamp()
        return last, slot, 86400
    slot = dt.replace(hour=(dt.hour // 6) * 6, minute=17, second=0, microsecond=0).timestamp()
    return last, slot, 21600


def due(policy, data, now=None):
    now = time.time() if now is None else now
    last, slot, _ = timing(policy, data, now)
    return now >= slot > last


def next_attempt(policy, data, now=None):
    if not policy['enabled'] or policy['kind'] == 'system':
        return None
    now = time.time() if now is None else now
    last, slot, step = timing(policy, data, now)
    if step and slot <= last:
        slot += (int((last - slot) // step) + 1) * step
    # 页面只承诺下一次到期尝试，不把锁竞争/缺权限说成必然完成。
    when = max(now, slot)
    return math.ceil(when / 60) * 60
