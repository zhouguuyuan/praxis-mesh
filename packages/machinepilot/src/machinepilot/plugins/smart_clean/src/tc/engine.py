"""只预览默认；精确根、活动保护、逐文件身份复核，不递归 rm 整目录。"""
import errno
import fnmatch
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from .config import HOME, validate_policy  # noqa: F401 - 兼容引用 engine.HOME 的调用方

UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
PROTECTED = {'memory', 'LocalHistory', 'scratch', 'scratches', '.git', '.ssh', '.gnupg',
             '.venv', 'venv', 'secret', 'secrets', 'credentials.json', 'settings.json', 'settings.local.json',
             'CLAUDE.md', '.env', 'auth.json', 'tokens.json', 'Cookies', 'Login Data', 'Web Data',
             'backups', 'backup', 'Archive', 'archive'}
# 显示锁、会话 socket 目录等由系统/会话管理，不论多旧都不碰。
SYSTEM_TMP_KEEP = ('.X*-lock', '.X11-unix', '.ICE-unix', '.XIM-unix', '.font-unix', '.Test-unix',
                   'systemd-private-*', 'snap-private-tmp', 'tmux-*', 'ssh-*', 'pulse-*', '.com.google.Chrome.*')
# 这些认证/会话管理守护进程不是已注册缓存的消费者；不读取其受保护内存或凭据。
INFRA = {'systemd', '(sd-pam)', 'gpg-agent', 'ssh-agent', 'gcr-ssh-agent'}


class Blocked(RuntimeError):
    pass


class Protected(Blocked):
    """已识别且有意保留的对象，不等于扫描失败。"""


def live_references():
    if os.environ.get('TC_ACTIVITY_SOURCE') == 'systemd':
        from .activity import consume
        return consume()
    return scan_live_references()


def scan_live_references():
    refs, sessions, commands = set(), set(), []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            comm = (proc / 'comm').read_text().strip()
            if comm in INFRA:
                continue
            cmd = (proc / 'cmdline').read_bytes().replace(b'\0', b' ').decode(errors='replace')
            commands.append((comm, cmd))
            paths = []
            try:
                paths.append(os.readlink(proc / 'cwd'))
            except FileNotFoundError:
                pass
            for fd in (proc / 'fd').iterdir():
                try:
                    paths.append(os.readlink(fd).removesuffix(' (deleted)'))
                except FileNotFoundError:
                    pass
            for p in paths:
                if p.startswith('/'):
                    refs.add(p)
                m = re.search(r'/claude-\d+/[^/]+/([0-9a-f-]{36})(?:/|$)', p)
                if m:
                    sessions.add(m[1])
            for m in re.finditer(r'(?:--resume|--session-id)\s+([0-9a-f-]{36})', cmd):
                sessions.add(m[1])
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError as exc:
            # 退出时 fd 可能先变为不可读，短暂处于 R/D，再变为单线程 Z 或消失。
            # 仅在拒绝访问时给内核一次收尾机会；未证实退出的进程仍阻断整项。
            time.sleep(0.05)
            try:
                status = (proc / 'status').read_bytes().splitlines()
            except (FileNotFoundError, ProcessLookupError):
                continue
            except OSError:
                status = []
            if (any(line.split()[:2] == [b'State:', b'Z'] for line in status)
                    and any(line.split() == [b'Threads:', b'1'] for line in status)):
                continue
            raise Blocked('活动消费者信息不可读；保留本策略候选：' + str(proc) + ' (' + str(exc) + ')') from exc
    return {'refs': refs, 'sessions': sessions, 'commands': commands}


def ide_running(context):
    return any(comm.lower().startswith('pycharm') or
               (comm == 'java' and ('pycharm' in cmd.lower() or '/jbr/bin/java' in cmd.lower()))
               for comm, cmd in context['commands'])


def stamp(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns)


@dataclass
class Candidate:
    roots: list
    records: list
    allocated: int
    newest: float

    @property
    def label(self):
        return ', '.join(str(p) for p in self.roots)


def tree(paths, *, budget, exclusions=(), volatile=False):
    """volatile=True 用于共享 tmpfs：符号链接只作为叶子删除链接本身，仍保留仓库和凭据。"""
    records, blocks, newest, seen = [], 0, 0, set()
    for root in paths:
        stack = [Path(root)]
        while stack:
            p = stack.pop()
            budget[0] -= 1
            if budget[0] < 0 or time.monotonic() > budget[1]:
                raise Blocked('本批扫描预算已用完；未执行删除，请缩小目录')
            s = p.lstat()
            link = stat.S_ISLNK(s.st_mode)
            if (link and not volatile) or (p.parent.resolve() / p.name) != p or (not link and p.resolve() != p):
                raise Protected('符号链接或祖先链接，保留：' + str(p))
            if s.st_uid != os.getuid():
                raise Blocked('非当前用户所属文件，保留：' + str(p))
            if p.name in PROTECTED or any(fnmatch.fnmatch(str(p), pat) or fnmatch.fnmatch(p.name, pat) for pat in exclusions):
                raise Protected('命中保护/排除项：' + str(p))
            if link:
                records.append((p, stamp(s)))
                newest = max(newest, s.st_mtime)
                continue
            if not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)):
                raise Blocked('特殊文件，保留：' + str(p))
            records.append((p, stamp(s)))
            newest = max(newest, s.st_mtime)
            if (s.st_dev, s.st_ino) not in seen:
                blocks += s.st_blocks * 512
                seen.add((s.st_dev, s.st_ino))
            if stat.S_ISDIR(s.st_mode):
                with os.scandir(p) as entries:
                    for entry in entries:
                        # /tmp 的独立预算也包含待检查项，不能先装入任意宽的目录再判超限。
                        if volatile and len(stack) >= budget[0]:
                            raise Blocked('本批扫描预算已用完；未执行删除，请缩小目录')
                        stack.append(Path(entry.path))
    return Candidate(list(paths), records, blocks, newest)


def referenced(c, context):
    # 两次扫描之间可能恢复同一会话，即便尚未重新打开某个旧输出。
    if any(root.suffix == '.output' and root.parent.name == 'tasks'
           and root.parent.parent.name in context['sessions'] for root in c.roots):
        return True
    if any((root.stem if root.suffix == '.jsonl' else root.name) in context['sessions'] for root in c.roots):
        return True
    return any(ref == str(root) or ref.startswith(str(root) + '/')
               for root in c.roots for ref in context['refs'])


def collect(policy, *, context=None, now=None):
    validate_policy(policy)
    root = Path(policy['root'])
    if not root.is_dir():
        raise Blocked('目录不存在或不可读：' + str(root))
    context = context if context is not None else live_references()
    context = dict(context, sessions=set(context['sessions']) | set(policy.get('pinned_sessions', [])))
    now = time.time() if now is None else now
    cutoff = now - policy.get('retention_days', 14) * 86400
    budget = [200000, time.monotonic() + 100]
    groups = []
    skipped = []

    def keep_expired(candidate):
        # 及时释放未到期组的逐文件身份；会话仍须先按完整列表计算 min_keep。
        if candidate.newest < cutoff:
            groups.append(candidate)

    kind = policy['kind']
    if kind == 'claude_sessions':
        for project in root.iterdir():
            if not project.is_dir() or project.is_symlink() or not project.name.startswith('-'):
                continue
            project_groups = []
            ids = {p.stem for p in project.iterdir() if p.suffix == '.jsonl' and UUID.fullmatch(p.stem)}
            for sid in ids:
                paths = [project / (sid + '.jsonl')]
                directory = project / sid
                if directory.exists():
                    paths.append(directory)
                try:
                    c = tree(paths, budget=budget, exclusions=policy.get('exclude', []))
                    # 所有成功扫描的会话都参与最近排序；确定保留的组不再占用逐文件记录。
                    keep_records = c.newest < cutoff and sid not in context['sessions']
                    project_groups.append((sid, c.newest, c if keep_records else None))
                    del c
                except Protected as exc:
                    skipped.append(str(exc))
                except (OSError, Blocked) as exc:
                    raise Blocked('会话扫描未完成，整项保留：' + str(exc)) from exc
            project_groups.sort(key=lambda row: row[1], reverse=True)
            for index, (sid, _, candidate) in enumerate(project_groups):
                if index < policy.get('min_keep', 3) or sid in context['sessions']:
                    skipped.append('保留最近/活动会话：' + sid)
                elif candidate is not None:
                    groups.append(candidate)
    elif kind == 'claude_outputs':
        native = root / ('claude-' + str(os.getuid()))
        if native.exists():
            for project in native.iterdir():
                if not project.is_dir() or project.is_symlink() or not project.name.startswith('-'):
                    continue
                for session in project.iterdir():
                    if not UUID.fullmatch(session.name) or session.name in context['sessions'] or session.is_symlink():
                        continue
                    tasks = session / 'tasks'
                    if not tasks.is_dir() or tasks.is_symlink():
                        continue
                    for p in tasks.iterdir():
                        if p.suffix == '.output':
                            try:
                                keep_expired(tree([p], budget=budget, exclusions=policy.get('exclude', [])))
                            except Protected as exc:
                                skipped.append(str(exc))
                            except (OSError, Blocked) as exc:
                                raise Blocked('输出扫描未完成，整项保留：' + str(exc)) from exc
        for p in root.iterdir():
            if re.fullmatch(r'uutils_sort[A-Za-z0-9]+', p.name):
                try:
                    keep_expired(tree([p], budget=budget))
                except Protected as exc:
                    skipped.append(str(exc))
                except (OSError, Blocked) as exc:
                    raise Blocked('会话扫描未完成，整项保留：' + str(exc)) from exc
    elif kind == 'system_tmp':
        # bind mount 可能与 /tmp 同设备，不可只用 st_dev 判断。保留含任何挂载的整个顶层条目。
        mounts = set()
        for line in Path('/proc/self/mountinfo').read_text().splitlines():
            mount = Path(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), line.split()[4]))
            if root in mount.parents:
                mounts.add(mount.relative_to(root).parts[0])
        for p in sorted(root.iterdir()):
            try:
                s = p.lstat()
                if s.st_uid != os.getuid() or not (stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode)):
                    continue
                if p.name in mounts or any(fnmatch.fnmatch(p.name, pat) for pat in SYSTEM_TMP_KEEP):
                    skipped.append('系统/会话临时条目，保留：' + str(p))
                    continue
                # 整组按最新 mtime 判定；顶层已够新就保留，顶层旧仍须核对每个后代。
                if s.st_mtime >= cutoff:
                    continue
                # 每个顶层条目独立计数预算，一个巨型 venv 不会让后续条目全部扣留。
                keep_expired(tree([p], budget=[50000, budget[1]], exclusions=policy.get('exclude', []), volatile=True))
            except (Blocked, OSError) as exc:
                skipped.append(str(exc))
    else:
        raise ValueError('该适配器不是目录策略')
    eligible = []
    for c in groups:
        if referenced(c, context):
            skipped.append('活动引用：' + c.label)
        else:
            eligible.append(c)
    return eligible, skipped


def open_parent(path):
    """逐级 openat，不跟随任何祖先链接。"""
    parts = path.absolute().parts
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in parts[1:-1]:
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def remove_candidate(c, context):
    if referenced(c, context):
        raise Blocked('执行前发现活动引用：' + c.label)
    # 先验证整组；之后也只删除预览过的普通文件，不递归删除后来新增内容。
    for path, expected in c.records:
        if stamp(path.lstat()) != expected or path.parent.resolve() != path.parent:
            raise Blocked('执行前文件身份/内容已改变：' + str(path))
    deleted, allocated = 0, 0
    for path, expected in sorted(c.records, key=lambda row: len(row[0].parts), reverse=True):
        fd = open_parent(path)
        try:
            s = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if (s.st_dev, s.st_ino) != expected[:2]:
                raise Blocked('删除时对象已替换：' + str(path))
            if stat.S_ISDIR(s.st_mode):
                try:
                    os.rmdir(path.name, dir_fd=fd)
                except OSError as exc:
                    if exc.errno != errno.ENOTEMPTY:
                        raise
            else:
                if stamp(s) != expected:
                    raise Blocked('删除时文件已改变：' + str(path))
                os.unlink(path.name, dir_fd=fd)
                allocated += s.st_blocks * 512 if s.st_nlink == 1 else 0
                deleted += 1
        finally:
            os.close(fd)
    return deleted, allocated
