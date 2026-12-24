"""离线接入识别与可选 JSON advisor。模型建议不是删除授权。"""
import collections
import json
import os
import subprocess
import time
from pathlib import Path

from . import config
from .engine import Blocked


def inspect(root):
    root = Path(root).expanduser().absolute()
    if not root.is_dir() or root.resolve() != root:
        raise ValueError('需要存在、无祖先链接的精确目录')
    if not root.is_relative_to(config.HOME) or root == config.HOME:
        raise ValueError('仅接入当前用户 HOME 内的精确目录')
    counts = collections.Counter()
    ages = collections.Counter()
    total = 0
    seen = set()
    deadline = time.monotonic() + 15
    scanned = 0
    truncated = False
    for base, dirs, files in os.walk(root, followlinks=False):
        depth = len(Path(base).relative_to(root).parts)
        dirs[:] = [x for x in dirs if x not in {'.git', '.ssh', '.gnupg', 'secret', 'memory', 'LocalHistory'}]
        if depth >= 3:
            dirs.clear()
        for name in files:
            if scanned >= 10000 or time.monotonic() > deadline:
                truncated = True
                break
            p = Path(base) / name
            s = p.lstat()
            if p.is_symlink():
                continue
            scanned += 1
            counts[p.suffix[:20] or '(无后缀)'] += 1
            days = (time.time() - s.st_mtime) / 86400
            ages['<7d' if days < 7 else '7-29d' if days < 30 else '30d+'] += 1
            if (s.st_dev, s.st_ino) not in seen:
                total += s.st_blocks * 512
                seen.add((s.st_dev, s.st_ino))
        if truncated:
            break
    p = {'id': 'folder-' + str(int(time.time() * 1000)), 'name': root.name,
         'kind': 'directory', 'root': str(root), 'enabled': False,
         'retention_days': 14, 'interval_hours': 24, 'exclude': [],
         'origin': '离线目录规则识别，未读取正文'}
    decision = 'review_required'
    if root == config.HOME / '.claude/projects':
        p.update(id='claude-sessions', name='Claude 过期会话', kind='claude_sessions', min_keep=3)
        decision = 'recognized'
    elif root == config.HOME / '.claude/AgentOS/tmp':
        p.update(id='claude-outputs', name='Claude 临时任务输出', kind='claude_outputs', retention_days=7)
        decision = 'recognized'
    elif root in {config.HOME / '.cache/uv', config.HOME / '.cache/pip', config.HOME / '.npm/_cacache'}:
        action = 'npm' if root.name == '_cacache' else root.name
        p.update(id=action + '-cache', name=action + ' 官方缓存', kind='package_cache', action=action,
                 interval_hours=168)
        decision = 'recognized'
    elif root.name.lower() in {'log', 'logs', 'tmp', 'temp', 'jcef_cache', 'thumbnails'} or root.parent.name == 'codex-runtimes':
        decision = 'recognized'
    # 专业目录不能偷偷降级为通用目录。
    try:
        config.validate_policy(p)
    except ValueError as exc:
        return {'decision': 'blocked', 'error': str(exc), 'facts': {'files_sampled': scanned}}
    facts = {'files_sampled': scanned, 'sample_allocated_bytes': total, 'age_buckets': dict(ages),
             'extensions': dict(counts.most_common(30)), 'truncated': truncated,
             'max_depth': 3, 'content_read': False}
    return {'decision': decision, 'facts': facts, 'proposal': p}


def advisor(report, argv):
    if not argv or not isinstance(argv, list) or not all(isinstance(x, str) for x in argv) or not Path(argv[0]).is_absolute():
        raise ValueError('advisor 需为明确的绝对可执行路径 argv 数组；不使用 shell')
    request = {'version': 1, 'facts': report['facts'],
               'allowed_kinds': ['directory'],
               'instruction': '只输出一项 disabled 的 T-C policy JSON；root 必须为 __ROOT__；禁止命令、代码、扩大范围。',
               'policy_schema': config.schema()['properties']['policies']['items']}
    # 不发送本机绝对根、目录名称、正文或凭据。调用由用户手动明确选择，不进入定时链。
    # 本地离线 advisor 无 HOME、无网络、无宿主可写目录；不授予清理执行权限。
    from .runner import command
    sandbox = ['/usr/bin/bwrap', '--unshare-all', '--die-with-parent', '--new-session',
               '--ro-bind', '/usr', '/usr', '--ro-bind', '/lib', '/lib',
               '--ro-bind', '/lib64', '/lib64', '--symlink', 'usr/bin', '/bin',
               '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
               '--clearenv', '--setenv', 'PATH', '/usr/bin:/bin', '--setenv', 'HOME', '/tmp',
               '--ro-bind', argv[0], '/advisor', '--chdir', '/tmp', '/advisor', *argv[1:]]
    result = command(sandbox, input_text=json.dumps(request, ensure_ascii=False), timeout=60)
    if result['returncode']:
        raise Blocked('advisor 沙箱执行失败，目录保持待审：' + result['output'])
    if result['output_truncated']:
        raise ValueError('advisor 输出超出16KiB')
    p = config.parse(result['output'])
    return accept_proposal(p, report['proposal']['root'])


def accept_proposal(p, root):
    if not isinstance(p, dict) or p.get('enabled') is not False:
        raise ValueError('advisor/导入提案必须明确 disabled，不能自行启用')
    if p.get('root') not in {'__ROOT__', str(root)}:
        raise ValueError('提案改变了调用方选定根目录')
    if p.get('kind') != 'directory':
        raise ValueError('advisor 只能建议普通目录，专业类型只能由内置规则接入')
    proposed = dict(p, root=str(root))
    config.validate_policy(proposed)
    return proposed
