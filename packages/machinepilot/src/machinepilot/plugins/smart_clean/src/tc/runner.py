"""原生工具适配与有界结果记录。调度器不执行登记表内的任意命令。"""
import contextlib
import fcntl
import fnmatch
import json
import os
import shutil
import stat
import subprocess
import signal
import tempfile
import threading
import time
from pathlib import Path

from . import config
from .engine import Blocked, PROTECTED, collect, ide_running, live_references, remove_candidate

LEGACY = {'crypto-maintenance': ('crypto-quant-cleanup.service', 'crypto-quant-cleanup.timer'),
          'crypto-coop': ('crypto-quant-coop-gc.service', 'crypto-quant-coop-gc.timer')}


def command(argv, *, input_text=None, timeout=120):
    # 连续排空管道、只留末16KiB，不把领域工具的大输出存进内存或日志文件。
    tail, total = bytearray(), [0]
    with tempfile.TemporaryFile(dir='/tmp') as source:
        source.write((input_text or '').encode())
        source.seek(0)
        proc = subprocess.Popen(argv, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True, env={**os.environ, 'LC_ALL': 'C.UTF-8'})
        def drain():
            while chunk := proc.stdout.read(65536):
                total[0] += len(chunk)
                tail.extend(chunk)
                del tail[:-16000]
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            reader.join(timeout=5)
            raise
        reader.join(timeout=5)
        if reader.is_alive():
            os.killpg(proc.pid, signal.SIGKILL)
            reader.join(timeout=5)
            raise Blocked('命令退出后仍有子进程持有输出管道')
        proc.stdout.close()
    return {'returncode': rc, 'output': tail.decode(errors='replace'),
            'output_truncated': total[0] > 16000}


@contextlib.contextmanager
def exclusive():
    config.STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (config.STATE / 'run.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Blocked('已有清理/预览在运行，本次不重入') from exc
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def state():
    p = config.STATE / 'results.json'
    return config.parse(p.read_text()) if p.exists() else {'latest': {}, 'history': [], 'enabled_since': {}}


def record(result):
    data = state()
    data['latest'][result['id']] = result
    if result.get('mode') == 'apply':
        data.setdefault('last_apply', {})[result['id']] = result['at']
    data['history'] = (data['history'] + [result])[-100:]
    config.atomic_json(config.STATE / 'results.json', data)


def quote(path):
    return json.dumps(str(path).replace('%', '%%'), ensure_ascii=False)


_DATABASE_SUFFIXES = ('.sqlite', '.sqlite3', '.db')
_PROTECTED_SUFFIXES = ('.pem', '.key', '.p12', '.gpg', '.bak') + tuple(
    ext + tail for ext in _DATABASE_SUFFIXES for tail in ('', '-wal', '-shm', '-journal')
)


@contextlib.contextmanager
def _directory_entries(base):
    # 排队后若目录已被替换为链接，拒绝进入；只保留当前目录的描述符。
    try:
        fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with os.scandir(fd) as entries:
                yield entries
        finally:
            os.close(fd)
    except OSError as exc:
        raise Blocked('保护扫描失败，整项保留：' + str(exc)) from exc


def native_config(policy, context):
    root = Path(policy['root'])
    if not root.is_dir():
        raise Blocked('目录不存在：' + str(root))
    if any(c in str(root) for c in '*?[]'):
        raise Blocked('原生根目录包含 glob 字符，不能安全部署')
    if root.stat().st_uid != os.getuid():
        raise Blocked('不是当前用户所属目录')
    for item in policy.get('layout', []):
        if not (root / item).exists():
            raise Blocked('目录布局已变化，需要重新接入：' + item)
    if '/JetBrains/' in str(root) and ide_running(context):
        raise Blocked('IDE 正在使用缓存，本轮保留')
    exclusions = set()
    # 保护已打开对象；根本身被占用则不清理整根。
    for ref in context['refs']:
        p = Path(ref)
        if p == root:
            raise Blocked('目录根正被活动消费者使用')
        if p.is_relative_to(root):
            exclusions.add(p)
    patterns = policy.get('patterns', ['*'])
    exclude = policy.get('exclude', [])
    count = 0
    deadline = time.monotonic() + 40
    pending = [root]
    while pending:
        base = pending.pop()
        with _directory_entries(base) as entries:
            for entry in entries:
                count += 1
                if count > 200000 or time.monotonic() > deadline:
                    raise Blocked('保护扫描超预算，请缩小目录')
                name = entry.name
                mode = entry.stat(follow_symlinks=False).st_mode
                if (stat.S_ISLNK(mode) or name in PROTECTED or name.startswith('.env.')
                        or name.endswith(_PROTECTED_SUFFIXES)
                        or (base == root and not any(fnmatch.fnmatch(name, pat) for pat in patterns))
                        or any(fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(str((base / name).relative_to(root)), pat)
                               for pat in exclude)):
                    exclusions.add(base / name)
                elif stat.S_ISDIR(mode):
                    child = base / name
                    if child not in exclusions:
                        pending.append(child)
    days = policy.get('retention_days', 14)
    # e 只清内容，不删除登记根；mM 显式采用文件/目录 mtime，避免预览访问更新时间影响 TTL。
    text = f'e {quote(root)} - - - mM:{days:g}d -\n'
    for p in sorted(exclusions):
        if any(c in str(p) for c in '*?[]'):
            raise Blocked('保护路径含 glob 字符，保留整项避免排除失真')
        text += f'x {quote(p)} - - - - -\n'
    return text, len(exclusions)


def cache_command(action):
    executables = {'uv': ['uv', 'cache', 'clean', '--cache-dir', str(config.HOME / '.cache/uv'), '--no-config', '--offline'],
                   'pip': ['pip', '--cache-dir', str(config.HOME / '.cache/pip'), 'cache', 'purge'],
                   'npm': ['npm', '--cache', str(config.HOME / '.npm'), 'cache', 'clean', '--force']}
    argv = executables[action].copy()
    executable = shutil.which(argv[0])
    if not executable:
        raise Blocked('官方工具未安装：' + argv[0])
    argv[0] = executable
    return argv


def system_install_state():
    """True=可信安装标记，False=不存在，None=权限不足或标记不可信。"""
    try:
        info = Path('/etc/t-c/installed.json').lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        return None
    return True


def perform(policy, apply=False):
    config.validate_policy(policy)
    started = time.time()
    result = {'id': policy['id'], 'at': started, 'mode': 'apply' if apply else 'preview', 'status': 'failed'}
    before = os.statvfs(config.HOME)
    try:
        kind = policy['kind']
        if kind == 'directory':
            native, protected = native_config(policy, live_references())
            result['protected_paths'] = protected
            result['backend'] = 'systemd-tmpfiles'
            args = ['/usr/bin/systemd-tmpfiles', '--user', '--clean']
            if not apply:
                args.append('--dry-run')
            result.update(command(args + ['-'], input_text=native))
            result['status'] = 'success' if result['returncode'] == 0 else 'failed'
        elif kind in {'claude_sessions', 'claude_outputs', 'system_tmp'}:
            context = live_references()
            candidates, skipped = collect(policy, context=context)
            result.update(candidate_groups=len(candidates), estimated_allocated_bytes=sum(c.allocated for c in candidates),
                          candidates=[c.label for c in candidates[:80]], candidates_truncated=len(candidates) > 80,
                          protected_count=len(skipped), protected_reasons=skipped[:30], deleted_files=0,
                          unlinked_allocated_bytes=0)
            if apply:
                context = live_references()
                failures = []
                for c in candidates:
                    try:
                        n, blocks = remove_candidate(c, context)
                        result['deleted_files'] += n
                        result['unlinked_allocated_bytes'] += blocks
                    except (Blocked, OSError) as exc:
                        failures.append(str(exc))
                if failures:
                    result['execution_skips'] = failures[:30]
                    result['status'] = 'degraded'
                else:
                    result['status'] = 'success'
            else:
                result['status'] = 'success'
        elif kind == 'package_cache':
            context = live_references()
            if any(comm in {'uv', 'pip', 'pip3', 'npm'} for comm, _ in context['commands']):
                raise Blocked('检测到包管理器运行，避免与安装/构建竞争')
            argv = cache_command(policy['action'])
            if apply:
                result.update(command(argv, timeout=180))
            else:
                result.update(returncode=0, output='将调用官方缓存入口（不扫描或删除虚拟环境）：' + ' '.join(argv))
            result['status'] = 'success' if result['returncode'] == 0 else 'failed'
        elif kind == 'legacy_gc':
            _, timer = LEGACY[policy['action']]
            from .deploy import MARKER, PREVIEW_NAMES, SERVICE_NAMES
            managed = (SERVICE_NAMES if apply else PREVIEW_NAMES)[policy['action']]
            unit = config.HOME / '.config/systemd/user' / managed
            if not unit.is_file() or unit.is_symlink() or not unit.read_text().startswith(MARKER):
                raise Blocked('领域受限入口尚未安装：' + managed + '；等待原 owner 交付正式静止 unit 后运行 mach clean prepare ' + policy['id'])
            if apply:
                enabled = command(['/usr/bin/systemctl', '--user', 'is-enabled', timer])
                if enabled['output'].strip() in {'enabled', 'enabled-runtime'}:
                    raise Blocked('旧 timer 尚启用，拒绝重复调度：' + timer)
            result.update(command(['/usr/bin/systemctl', '--user', 'start', '--wait', managed], timeout=970))
            result['service'] = managed
            result['status'] = 'success' if result['returncode'] == 0 else 'failed'
        elif kind == 'system':
            installed = system_install_state()
            if installed is None:
                result.update(status='unverified', output='安装标记不可读或不可信，不能判定为未安装。若已执行过首次回收，请在真实终端认证后运行 mach cleansystem-finish；不重复首次回收。')
            elif installed:
                result.update(status='managed_native', output='已发现管理员安装标记；这不是本次回收成功或timer正在运行的证明。请用 sudo /usr/local/libexec/t-c-system --status 查看原生状态。')
            else:
                result.update(status='needs_admin', output='未发现系统维护安装标记；请先核实原生状态。仅首次安装运行 mach cleansystem-install；已执行过首次回收的运行 mach cleansystem-finish。本次未执行系统回收。')
            result['action'] = policy['action']
    except (Blocked, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        result.update(status='blocked' if isinstance(exc, Blocked) else 'failed', error=str(exc))
    after = os.statvfs(config.HOME)
    result['disk_available_delta_bytes'] = (after.f_bavail - before.f_bavail) * after.f_frsize
    result['duration_seconds'] = round(time.time() - started, 3)
    return result


def retire(policy, result):
    if policy.get('one_shot') and result.get('mode') == 'apply' and result['status'] == 'success':
        data = config.load(config.CONFIG)
        for p in data['policies']:
            if p['id'] == policy['id']:
                p['enabled'] = False
        config.save(data, config.CONFIG)


def run(policies, apply=False):
    results = []
    with exclusive():
        for policy in policies:
            result = perform(policy, apply)
            if apply:
                record(result)
                retire(policy, result)
            results.append(result)
    return results
