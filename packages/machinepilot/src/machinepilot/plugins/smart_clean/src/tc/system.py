"""管理员安装入口：先复制为 root-owned 固定程序，再执行；定时器不引用用户源码。"""
import os
import stat
import subprocess
from pathlib import Path

from . import config
from .runner import system_install_state


def admin_command(argv, *, timeout=120):
    # 固定管理员入口必须留在原终端会话，才能消费 sudo 的 TTY 认证缓存。
    # 这里只运行本模块列出的固定命令；根维护程序自身的输出和子命令超时均有界。
    try:
        result = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=timeout, start_new_session=False,
                                env={**os.environ, 'LC_ALL': 'C.UTF-8'})
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('管理员操作超时，结果未知；检查原生状态，不自动重试回收') from exc
    return {'returncode': result.returncode, 'output': result.stdout[-16000:],
            'output_truncated': len(result.stdout) > 16000}

TARGET = Path('/usr/local/libexec/t-c-system')


def auth_status():
    auth = admin_command(['/usr/bin/sudo', '-n', '/usr/bin/true'])
    if auth['returncode']:
        return {'status': 'needs_admin', 'executed': False,
                'next': '需要真实交互终端；在终端运行 sudo -v，再运行 mach clean system-install。无TTY的会话请打开 scripts/system-terminal.sh。',
                'error': auth['output']}
    return None


def copy_program():
    if TARGET.exists() or TARGET.is_symlink():
        s = TARGET.lstat()
        if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
            raise RuntimeError('固定程序目标不是 root-owned 只读普通文件，未覆盖')
        if '管理员安装的固定维护程序' not in TARGET.read_text():
            raise RuntimeError('固定程序目标不属于 T-C，未覆盖')
    source = config.ROOT / 'scripts/system-maintenance.py'
    for argv in (
        ['/usr/bin/sudo', '-n', '/usr/bin/install', '-d', '-o', 'root', '-g', 'root', '-m', '0755', '/usr/local/libexec'],
        ['/usr/bin/sudo', '-n', '/usr/bin/install', '-o', 'root', '-g', 'root', '-m', '0755', str(source), str(TARGET)],
    ):
        r = admin_command(argv)
        if r['returncode']:
            raise RuntimeError(r['output'])


def install():
    auth = auth_status()
    if auth:
        return auth
    existing = system_install_state()
    if existing is not False:
        return {'status': 'unverified', 'executed': False,
                'next': '配置已安装或安装状态不可读；不重复首次回收。请在此真实终端运行 mach clean system-finish。'}
    copy_program()
    r = admin_command(['/usr/bin/sudo', '-n', str(TARGET), '--install'])
    if r['returncode']:
        raise RuntimeError(r['output'])
    reclaim = admin_command(['/usr/bin/sudo', '-n', str(TARGET), '--reclaim'], timeout=1800)
    if reclaim['returncode']:
        raise RuntimeError('系统配置已安装，但回收未通过：' + reclaim['output'])
    return {'status': 'success', 'result': reclaim}


def finish():
    """认证后的元数据权限修复与固定只读盘点，不重跑首次回收。"""
    auth = auth_status()
    if auth:
        return auth
    copy_program()
    results = {}
    for action in ('repair-status', 'inventory', 'status'):
        r = admin_command(['/usr/bin/sudo', '-n', str(TARGET), '--' + action], timeout=600)
        results[action] = r
        if r['returncode']:
            return {'status': 'degraded', 'failed_action': action, 'results': results, 'reclaim_repeated': False}
    return {'status': 'success', 'results': results, 'reclaim_repeated': False}
