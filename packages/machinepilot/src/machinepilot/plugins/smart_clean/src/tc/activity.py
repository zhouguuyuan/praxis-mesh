"""宿主只读活动探测 → 新鲜元数据 → 受限执行器；不读取文件正文。"""
import os
import stat
import time

from . import config
from .engine import Blocked, ide_running, scan_live_references


def produce():
    path = config.STATE / 'activity.json'
    # 清掉旧快照，避免本轮失败后被消费者当成本轮结果。
    path.unlink(missing_ok=True)
    context = scan_live_references()
    # 只保留判据需要的进程名与 IDE 标记，不落盘完整 argv 或潜在凭据。
    commands = [(comm, 'pycharm' if ide_running({'commands': [(comm, cmd)]}) else '')
                for comm, cmd in context['commands']]
    config.atomic_json(path, {'at': time.time(), 'uid': os.getuid(), 'refs': sorted(context['refs']),
                              'sessions': sorted(context['sessions']), 'commands': commands})
    return {'status': 'success', 'references': len(context['refs'])}


def consume():
    from .runner import command
    r = command(['/usr/bin/systemctl', '--user', 'start', '--wait', 'mach-clean-activity.service'], timeout=20)
    if r['returncode']:
        raise Blocked('宿主只读活动预检失败，保留：' + r['output'])
    path = config.STATE / 'activity.json'
    s = path.lstat()
    if path.is_symlink() or s.st_uid != os.getuid() or not stat.S_ISREG(s.st_mode) or s.st_mode & 0o077:
        raise Blocked('活动快照身份/权限不符')
    value = config.parse(path.read_text())
    age = time.time() - value['at']
    if value['uid'] != os.getuid() or not 0 <= age <= 2:
        raise Blocked('活动快照过期或身份错误；未删除')
    return {'refs': set(value['refs']), 'sessions': set(value['sessions']), 'commands': value['commands']}
