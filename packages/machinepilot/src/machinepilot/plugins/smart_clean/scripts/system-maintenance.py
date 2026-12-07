#!/usr/bin/python3 -I
"""管理员安装的固定维护程序；不读取用户登记表、不执行用户命令。"""
import argparse
import json
import os
import pwd
import shutil
import stat
import subprocess
import time
from pathlib import Path

MARKER = '# Managed by T-C system maintenance\n'
BASE = Path('/var/lib/t-c')
FILES = {
    '/etc/systemd/journald.conf.d/60-t-c-limits.conf': MARKER + '[Journal]\nSystemMaxUse=512M\nRuntimeMaxUse=128M\nSystemKeepFree=5G\nMaxRetentionSec=7day\n',
    '/etc/systemd/system/logrotate.timer.d/t-c-hourly.conf': MARKER + '[Timer]\nOnCalendar=\nOnCalendar=hourly\nAccuracySec=1min\n',
    '/etc/apt/apt.conf.d/80-t-c-autoclean': MARKER + 'APT::Periodic::Enable "1";\nAPT::Periodic::AutocleanInterval "7";\n',
    '/etc/systemd/system/t-c-system.service': MARKER + '[Unit]\nDescription=T-C disabled Snap revision maintenance\nAfter=snapd.service\n\n[Service]\nType=oneshot\nExecStart=/usr/local/libexec/t-c-system --maintain\nNice=15\nIOSchedulingClass=idle\nTimeoutStartSec=30min\nUMask=0077\n',
    '/etc/systemd/system/t-c-system.timer': MARKER + '[Unit]\nDescription=Weekly disabled Snap revision cleanup\n\n[Timer]\nOnCalendar=Sun *-*-* 05:40:00\nRandomizedDelaySec=20min\nPersistent=false\n\n[Install]\nWantedBy=timers.target\n',
}


def call(argv, timeout=120):
    r = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       timeout=timeout, env={**os.environ, 'LC_ALL': 'C.UTF-8'})
    if r.returncode:
        raise RuntimeError(str(argv) + ': rc=' + str(r.returncode) + '\n' + r.stdout[-12000:])
    return r.stdout[-16000:]


def checked(path):
    p = Path(path)
    if p.is_symlink() or p.resolve() != p:
        raise RuntimeError('拒绝符号链接：' + str(p))
    if p.exists():
        s = p.stat()
        if s.st_uid != 0 or not stat.S_ISREG(s.st_mode) or s.st_mode & 0o022:
            raise RuntimeError('需要 root-owned 非组/全局可写普通文件：' + str(p))
    return p


def write(path, text):
    p = checked(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    temp = p.with_name(p.name + '.t-c-new')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    os.fchmod(fd, 0o644)  # 原生配置与公开状态不得被调用方的077 umask意外变成私有文件。
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, p)
    finally:
        temp.unlink(missing_ok=True)


def rotate_config(text):
    if text.count('{') != 1 or text.count('}') != 1 or '/usr/lib/rsyslog/rsyslog-rotate' not in text:
        raise RuntimeError('rsyslog 轮转结构与已审查版本不同，未改写')
    lines = [line for line in text.splitlines() if not line.strip().startswith(('rotate ', 'weekly', 'daily', 'maxsize ', 'delaycompress'))]
    i = lines.index('{') + 1
    lines[i:i] = ['\trotate 7', '\tdaily', '\tmaxsize 100M']
    return '\n'.join(lines) + '\n'


def status_directory():
    directory = Path('/etc/t-c')
    if directory.is_symlink() or directory.resolve() != directory:
        raise RuntimeError('状态目录含链接，未改变权限')
    directory.mkdir(mode=0o755, exist_ok=True)
    s = directory.stat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o022:
        raise RuntimeError('状态目录owner/类型/写权限异常，未改变权限')
    if {p.name for p in directory.iterdir()} - {'installed.json'}:
        raise RuntimeError('状态目录有未识别文件，拒绝公开其目录权限')
    if (directory / 'installed.json').exists():
        checked(directory / 'installed.json')
    os.chmod(directory, 0o755)
    return directory


def inventory():
    # 固定只读范围；业务卷、容器与未知个人文件不因“可回收”字样被删除。
    probes = {
        'system_capacity': ['/usr/bin/du', '-x', '-B1', '--max-depth=1', '--exclude=/var/lib/docker',
                            '/var/lib', '/var/cache', '/root', '/opt'],
        'journal_usage': ['/usr/bin/journalctl', '--disk-usage'],
        'snap_revisions': ['/usr/bin/snap', 'list', '--all'],
        'native_timers': ['/usr/bin/systemctl', 'list-timers', 'logrotate.timer', 't-c-system.timer', '--all', '--no-pager'],
    }
    if Path('/usr/bin/docker').is_file():
        probes['docker_capacity'] = ['/usr/bin/docker', 'system', 'df']
    results = {}
    if 'docker_capacity' not in probes:
        results['docker_capacity'] = {'status': 'unavailable', 'error': '固定Docker CLI /usr/bin/docker 不存在，未盘点容器占用'}
    for name, argv in probes.items():
        try:
            results[name] = {'status': 'success', 'output': call(argv, timeout=150)}
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            results[name] = {'status': 'failed', 'error': str(exc)}
    logs = []
    for p in sorted(Path('/var/log').glob('syslog*')):
        s = p.lstat()
        if stat.S_ISREG(s.st_mode):
            logs.append({'path': str(p), 'logical_bytes': s.st_size, 'allocated_bytes': s.st_blocks * 512})
    results['syslog_files'] = logs
    return {'status': 'success' if all(v['status'] == 'success' for k, v in results.items() if k != 'syslog_files') else 'degraded',
            'at': time.time(), 'results': results, 'deletions_performed': False}


def install():
    originals = BASE / 'system-originals.json'
    if originals.exists():
        raise RuntimeError('已安装或保留了恢复记录；先 status/restore，不覆盖原备份')
    contents = dict(FILES)
    rsyslog = checked('/etc/logrotate.d/rsyslog')
    if rsyslog.exists():
        contents[str(rsyslog)] = rotate_config(rsyslog.read_text())
    previous = {}
    for name in contents:
        p = checked(name)
        if p.exists() and name != str(rsyslog) and not p.read_text().startswith(MARKER):
            raise RuntimeError('不覆盖其它 owner 的配置：' + name)
        previous[name] = p.read_text() if p.exists() else None
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    write(originals, json.dumps(previous, ensure_ascii=False, indent=2))
    os.chmod(originals, 0o600)
    try:
        for name, text in contents.items():
            write(name, text)
        call(['/usr/sbin/logrotate', '--debug', '/etc/logrotate.conf'])
        call(['/usr/bin/systemd-analyze', 'verify', '/etc/systemd/system/t-c-system.service', '/etc/systemd/system/t-c-system.timer'])
        call(['/usr/bin/systemctl', 'daemon-reload'])
        call(['/usr/bin/systemctl', 'restart', 'systemd-journald.service'])
        call(['/usr/bin/systemctl', 'restart', 'logrotate.timer'])
        call(['/usr/bin/systemctl', 'enable', '--now', 't-c-system.timer'])
        status_directory()
        write('/etc/t-c/installed.json', json.dumps({'at': time.time(), 'actions': ['journal', 'syslog', 'snap', 'apt']}))
    except BaseException:
        restore()
        raise
    return {'status': 'success', 'installed': list(contents), 'reclaim_not_yet_run': True}


def restore():
    previous = json.loads((BASE / 'system-originals.json').read_text())
    if Path('/etc/systemd/system/t-c-system.timer').exists():
        call(['/usr/bin/systemctl', 'disable', '--now', 't-c-system.timer'])
    for name, text in previous.items():
        if text is None:
            checked(name).unlink(missing_ok=True)
        else:
            write(name, text)
    checked('/etc/t-c/installed.json').unlink(missing_ok=True)
    call(['/usr/bin/systemctl', 'daemon-reload'])
    call(['/usr/bin/systemctl', 'restart', 'systemd-journald.service'])
    call(['/usr/bin/systemctl', 'restart', 'logrotate.timer'])
    return {'status': 'success', 'restored': list(previous), 'deleted_logs_not_restored': True}


def snap_cleanup():
    text = call(['/usr/bin/snap', 'list', '--all'], timeout=120)
    removed = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 6 or 'disabled' not in fields[-1].split(','):
            continue
        name, revision = fields[0], fields[2]
        if not name.replace('-', '').isalnum() or not revision.isdigit():
            raise RuntimeError('未识别的 Snap 名称或修订')
        # snap remove --revision 不卸载当前修订；每次用新鲜官方列表筛 disabled。
        call(['/usr/bin/snap', 'remove', name, '--revision=' + revision], timeout=180)
        removed.append({'name': name, 'revision': revision})
    return removed


def reclaim():
    if not Path('/etc/t-c/installed.json').is_file():
        raise RuntimeError('先安装固定配置')
    p = Path('/var/log/syslog')
    if p.is_symlink() or p.resolve() != p:
        raise RuntimeError('syslog 路径含链接，未回收')
    allowed_uids = {0, pwd.getpwnam('syslog').pw_uid}
    old_bytes = 0
    if p.exists():
        fd = os.open(p, os.O_RDWR | os.O_NOFOLLOW)
        try:
            s = os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or s.st_uid not in allowed_uids:
                raise RuntimeError('syslog 身份不符合预期')
            old_bytes = s.st_size
            os.lseek(fd, max(0, old_bytes - 131072), os.SEEK_SET)
            sample = os.read(fd, 131072)
            target = BASE / 'syslog-before-reclaim.sample'
            out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(out, 'wb') as f:
                f.write(sample)
            os.ftruncate(fd, 0)
        finally:
            os.close(fd)
    journal = call(['/usr/bin/journalctl', '--rotate', '--vacuum-size=512M', '--vacuum-time=7d'])
    apt = call(['/usr/bin/apt-get', 'clean'], timeout=120)
    return {'status': 'success', 'syslog_previous_logical_bytes': old_bytes, 'journal': journal,
            'apt': apt, 'snap_removed': snap_cleanup()}


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    for arg in ('install', 'restore', 'maintain', 'reclaim', 'status', 'repair-status', 'inventory'):
        g.add_argument('--' + arg, action='store_true')
    args = ap.parse_args()
    if os.geteuid() != 0:
        raise RuntimeError('需要管理员执行；不要把用户可写程序交给 root 定时运行')
    checked(Path(__file__).resolve())
    if args.repair_status:
        directory = status_directory()
        # 仅将固定公开配置恢复为0644；原始备份与故障样本仍在私有BASE下。
        for name in [*FILES, '/etc/t-c/installed.json']:
            p = checked(name)
            if p.exists():
                os.chmod(p, 0o644)
        result = {'status': 'success', 'status_directory': str(directory), 'mode': '0755', 'reclaim_repeated': False}
    elif args.inventory:
        result = inventory()
    elif args.install:
        result = install()
    elif args.restore:
        result = restore()
    elif args.reclaim:
        result = reclaim()
    elif args.maintain:
        result = {'status': 'success', 'snap_removed': snap_cleanup()}
    else:
        result = {'installed': Path('/etc/t-c/installed.json').is_file(),
                  'timer': call(['/usr/bin/systemctl', 'list-timers', 't-c-system.timer', '--all', '--no-pager'])}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result.get('status') == 'degraded':
        raise SystemExit(1)


if __name__ == '__main__':
    main()
