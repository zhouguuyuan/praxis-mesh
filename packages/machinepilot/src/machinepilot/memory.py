"""主机内存与 swap 优化：zswap、MGLRU 抗颠簸、回收水位、外置 USB swap 分担或溢出。

只用标准库：`sudo mach memory install` 把本文件复制为 root 所有的
/usr/local/libexec/machinepilot-memory，开机由 systemd 以 root 调用它，
之后不再以 root 执行用户可写的源码树。只登记现有的 USB swap 分区，
不格式化或重分区。NTFS 修复只操作独立镜像的新副本。
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

LIBEXEC = Path('/usr/local/libexec/machinepilot-memory')
CONFIG = Path('/etc/machinepilot/memory.json')
SYSCTL = Path('/etc/sysctl.d/90-machinepilot-memory.conf')
UNIT = Path('/etc/systemd/system/machinepilot-memory.service')
BY_UUID = Path('/dev/disk/by-uuid')
GIB = 1 << 30
THP_DEFRAG = '/sys/kernel/mm/transparent_hugepage/defrag'
# 只允许从已核对的托管版本热升级，不能覆盖本机自行修改的程序。
PREVIOUS_LIBEXEC = '1ec559a7124659d27bec813a045cf55f027f99aa74f7676c6347b72d36d8a4d2'  # dd8ec0c
TUNED_LIBEXEC = '3efc230ae89b07c2ed5204f35d64ca7876bdbf2a5106055b648534b7e8b3ad20'  # e2b53ce
USB_MODES = ('overflow', 'shared')

# 顺序有意义：先换压缩算法再启用 zswap。
SYSFS = {
    # 大页分配不在请求线程上同步回收和整理，保留后台大页合并。
    THP_DEFRAG: 'defer',
    '/sys/module/zswap/parameters/compressor': 'zstd',
    '/sys/module/zswap/parameters/max_pool_percent': '25',
    '/sys/module/zswap/parameters/shrinker_enabled': 'Y',
    '/sys/module/zswap/parameters/enabled': 'Y',
    # MGLRU：保护最近 1s 的工作集不被回收，颠簸时让 oomd/OOM 介入而不是整机卡死。
    '/sys/kernel/mm/lru_gen/min_ttl_ms': '1000',
}
SYSCTLS = {
    # 提前唤醒 kswapd，减少前台进程直接回收造成的卡顿。
    'vm.watermark_scale_factor': '125',
    # 换入命中 zswap 时逐页解压，预读 8 页多为浪费。
    'vm.page-cluster': '0',
    # 提高基础水位后，限制碎片化附加回收目标为高水位的 25%，而非默认 150%。
    'vm.watermark_boost_factor': '2500',
}


class MemoryError_(RuntimeError):
    pass


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def run(argv, **kwargs):
    result = subprocess.run(argv, capture_output=True, text=True, timeout=600, check=False, **kwargs)
    if result.returncode:
        raise MemoryError_(' '.join(argv) + ' 失败：' + (result.stderr or result.stdout).strip()[-2000:])
    return result.stdout


def parse_swaps(text):
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 5:
            path = parts[0].replace('\\040', ' ')
            rows.append({'path': path, 'type': parts[1], 'size_bytes': int(parts[2]) * 1024,
                         'used_bytes': int(parts[3]) * 1024, 'priority': int(parts[4])})
    return rows


def parse_meminfo(text):
    return {key: int(value.split()[0]) * 1024 for key, value in
            (line.split(':', 1) for line in text.splitlines() if ':' in line)}


def sysctl_text():
    return '# Managed by MachinePilot memory\n' + ''.join(f'{k} = {v}\n' for k, v in SYSCTLS.items())


def sysctl_path(key):
    return Path('/proc/sys') / key.replace('.', '/')


def usb_disks():
    disks = []
    for block in sorted(Path('/sys/block').glob('sd*')):
        if '/usb' not in os.path.realpath(block):
            continue
        serial = None
        for link in Path('/dev/disk/by-id').glob('usb-*'):
            if os.path.realpath(link) == '/dev/' + block.name:
                serial = link.name
        disks.append({'device': '/dev/' + block.name, 'size_bytes': int(read(block / 'size') or 0) * 512,
                      'rotational': read(block / 'queue/rotational') == '1', 'by_id': serial,
                      'partitions': sorted(p.name for p in block.glob(block.name + '*'))})
    return disks


def configured():
    try:
        return json.loads(CONFIG.read_text())
    except FileNotFoundError:
        return {}


def setting(path):
    value = read(path)
    if path == THP_DEFRAG and value:
        # sysfs 展示所有选项，写回时只接受方括号中的当前值。
        match = re.search(r'\[([^\]]+)\]', value)
        if match:
            return match[1]
    return value


def counters(usb_uuid):
    values = {k: int(v) for k, v in (line.split() for line in (read('/proc/vmstat') or '').splitlines())}
    if usb_uuid:
        path = (BY_UUID / usb_uuid).resolve()
        if any(row['path'] == str(path) for row in current_swaps()):
            block = Path('/sys/class/block') / path.name
            seq = read(block / '../diskseq')
            partition = read(block / 'partition')
            fields = (read(block / 'stat') or '').split()
            if len(fields) >= 7 and seq and partition and seq == read(block / '../diskseq'):
                values.update(diskseq=int(seq), partition=int(partition),
                              sectors_in=int(fields[2]), sectors_out=int(fields[6]))
    return values


def rates(first, second, elapsed):
    def rate(key, scale: float = 1):
        if elapsed <= 0 or key not in first or key not in second or second[key] < first[key]:
            return None
        return round((second[key] - first[key]) * scale / elapsed, 2)

    mb = os.sysconf('SC_PAGE_SIZE') / 1e6
    same_usb = all(k in first and first[k] == second.get(k) for k in ('diskseq', 'partition'))
    return {'in_mb_per_second': rate('pswpin', mb), 'out_mb_per_second': rate('pswpout', mb),
            'zswap_in_mb_per_second': rate('zswpin', mb), 'zswap_out_mb_per_second': rate('zswpout', mb),
            'zswap_writeback_mb_per_second': rate('zswpwb', mb),
            'usb_read_mb_per_second': rate('sectors_in', 512 / 1e6) if same_usb else None,
            'usb_write_mb_per_second': rate('sectors_out', 512 / 1e6) if same_usb else None,
            'direct_scan_mb_per_second': rate('pgscan_direct', mb),
            'compact_stalls_per_second': rate('compact_stall'), 'compact_fails_per_second': rate('compact_fail')}


def swap_rate(seconds=1.0, usb_uuid=None):
    first = counters(usb_uuid)
    start = time.monotonic()
    time.sleep(seconds)
    second = counters(usb_uuid)
    return rates(first, second, time.monotonic() - start)


def top_memory(proc=Path('/proc')):
    """按进程名汇总匿名驻留和 swap，避免把多进程共享的文件映射反复相加。"""
    groups = {}
    for path in proc.glob('[0-9]*/status'):
        try:
            fields = dict(line.split(':', 1) for line in path.read_text(errors='replace').splitlines() if ':' in line)
        except OSError:
            continue
        if not {'Name', 'RssAnon', 'VmSwap'} <= fields.keys():
            continue
        name = fields['Name'].strip()
        # pipx 包装器下的 Pyright 实际内存由子进程 Node 持有。只读父进程名，不记录命令行。
        parent = fields.get('PPid', '').strip()
        if name in ('node', 'MainThread') and parent.isdecimal() and read(proc / parent / 'comm') == 'pyright-langser':
            name = 'pyright-langserver (node)'
        group = groups.setdefault(name, {'name': name, 'count': 0, 'anon_bytes': 0, 'swap_bytes': 0})
        group['count'] += 1
        group['anon_bytes'] += int(fields['RssAnon'].split()[0]) * 1024
        group['swap_bytes'] += int(fields['VmSwap'].split()[0]) * 1024
    return sorted(groups.values(), key=lambda row: row['anon_bytes'] + row['swap_bytes'], reverse=True)[:8]


def status(seconds=1):
    config = configured()
    sample = swap_rate(seconds, config.get('usb_swap_uuid'))
    meminfo = parse_meminfo(read('/proc/meminfo') or '')
    psi = read('/proc/pressure/memory') or ''
    return {'installed': CONFIG.is_file(), 'config': config,
            'thp_defrag': setting(THP_DEFRAG), 'top_memory': top_memory(),
            'ram_bytes': {k: meminfo.get(k) for k in ('MemTotal', 'AnonPages', 'Shmem', 'Inactive(file)',
                                                       'SReclaimable', 'SUnreclaim', 'SwapCached')},
            'memory_available_bytes': meminfo.get('MemAvailable'),
            'zswap': {Path(p).name: read(p) for p in SYSFS if '/zswap/' in p} |
                     {'pool_bytes': meminfo.get('Zswap'), 'stored_bytes': meminfo.get('Zswapped')},
            'mglru_min_ttl_ms': read('/sys/kernel/mm/lru_gen/min_ttl_ms'),
            'sysctl': {k: read(sysctl_path(k)) for k in [*SYSCTLS, 'vm.swappiness']},
            'swaps': current_swaps(), 'swap_rate': sample,
            'pressure': dict(re.findall(r'^(some|full) avg10=([\d.]+)', psi, re.MULTILINE)),
            'usb_disks': usb_disks()}


def require_root():
    if os.geteuid() != 0:
        raise MemoryError_('需要 root，请在交互式终端用 sudo 调用 mach memory 对应子命令')


def write_value(path, value):
    try:
        Path(path).write_text(value)
        return None
    except OSError as error:
        return f'{path}: {error}'


def repair_copy(image):
    """仅在新建的工作副本上修复已知的 MFT 镜像差异，绝不打开原件写入。"""
    if os.geteuid() == 0:
        raise MemoryError_('repair-copy 仅以普通用户运行，不要使用 sudo')
    if image.is_symlink() or not image.is_file():
        raise MemoryError_('只接受普通 NTFS 分区镜像文件，不接受设备、目录或符号链接')
    image = image.resolve(strict=True)
    with image.open('rb') as source:
        boot = source.read(512)
        size = os.fstat(source.fileno()).st_size
    sector = int.from_bytes(boot[11:13], 'little')
    sectors = int.from_bytes(boot[40:48], 'little')
    if (boot[3:11] != b'NTFS    ' or boot[510:] != b'\x55\xaa' or sector not in (512, 1024, 2048, 4096)
            or not sectors or (sectors + 1) * sector > size):
        raise MemoryError_('不是完整的 NTFS 分区镜像，请核对救援记录和容量')
    preview = subprocess.run(['/usr/bin/ntfsfix', '-n', str(image)], text=True, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, env={**os.environ, 'LC_ALL': 'C'}, timeout=120, check=False)
    if preview.returncode == 0:
        return {'status': 'success', 'repaired': False, 'note': '未复现镜像差异；这不是完整的文件系统检查'}
    if ('$MFTMirr does not match $MFT (record 3)' not in preview.stdout or
            'Correcting differences in $MFTMirr record 3...OK' not in preview.stdout):
        raise MemoryError_('并非可识别的第 3 条镜像差异，停止自动修复：' + preview.stdout[-1200:])
    work = Path(tempfile.mkdtemp(prefix='ntfs-work-', dir=image.parent)) / 'partition.img'
    try:
        # 支持写时复制的文件系统不必再占用一整份分区容量。
        clone = subprocess.run(['/usr/bin/cp', '--reflink=always', '--', str(image), str(work)],
                               capture_output=True, check=False)
        if clone.returncode:
            if shutil.disk_usage(work.parent).free < size + GIB:
                raise MemoryError_('不支持写时复制，空闲空间不足以另存工作副本')
            shutil.copyfile(image, work)
        work.chmod(0o600)
        run(['/usr/bin/ntfsfix', str(work)])
        run(['/usr/bin/ntfsfix', '-n', str(work)])
    except (OSError, MemoryError_, subprocess.SubprocessError) as error:
        raise MemoryError_(f'副本修复未完成：{work}；{error}') from error
    result = {'working_copy': str(work), 'ntfsfix_recheck': 'passed', 'original_modified': False}
    try:
        result['resize_info'] = run(['/usr/sbin/ntfsresize', '--info', str(work)])
    except (OSError, MemoryError_, subprocess.SubprocessError) as error:
        return {**result, 'status': 'degraded', 'error': str(error), 'note': '不能缩容；需进一步检查，勿覆盖原件'}
    return {**result, 'status': 'success', 'note': '仅工作副本通过初检；仍需验证文件与备份仓库'}


def usb_identity(uuid, serial):
    """登记时及每次激活前均验证实际分区；不能仅凭卷标或 sdX 编号。"""
    if not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', uuid):
        raise MemoryError_('需要现有 Linux swap 分区的完整 UUID，不接受设备名或卷标')
    link = BY_UUID / uuid
    rows = json.loads(run(['/usr/bin/lsblk', '--json', '--list', '--inverse', '--output',
                           'PATH,TYPE,TRAN,SERIAL,UUID,PARTUUID,FSTYPE,MOUNTPOINTS', str(link)]))['blockdevices']
    if len(rows) != 2:
        raise MemoryError_('只支持直接位于 USB 磁盘上的独立 swap 分区')
    part, disk = rows
    if (part['type'] != 'part' or part['fstype'] != 'swap' or part['uuid'] != uuid or not part['partuuid']
            or disk['type'] != 'disk' or disk['tran'] != 'usb' or not serial or disk['serial'] != serial):
        raise MemoryError_('不是已确认序列号的 USB swap 分区；拒绝激活')
    if any(m and m != '[SWAP]' for m in part['mountpoints'] or []):
        raise MemoryError_('目标分区仍在挂载')
    signature = run(['/usr/sbin/blkid', '-p', '-o', 'export', str(link)])
    tags = dict(line.split('=', 1) for line in signature.splitlines() if '=' in line)
    if tags.get('TYPE') != 'swap' or tags.get('UUID') != uuid or part['path'] != os.path.realpath(link):
        raise MemoryError_('磁盘签名或设备路径已变化，拒绝激活')
    return {'usb_swap_uuid': uuid, 'usb_partuuid': part['partuuid'], 'usb_serial': serial}


def current_swaps():
    return parse_swaps(Path('/proc/swaps').read_text())


def internal_swap(row):
    device = row['path']
    if row['type'] == 'file':
        device = run(['/usr/bin/findmnt', '--noheadings', '--output', 'SOURCE', '--target', device]).strip().split('[')[0]
    if not device.startswith('/dev/'):
        return False
    parents = run(['/usr/bin/lsblk', '--inverse', '--raw', '--noheadings', '--output', 'TYPE,TRAN', device])
    disks = [line.split() for line in parents.splitlines() if line.startswith('disk ')]
    return bool(disks) and all(len(d) == 2 and d[1] in {'ata', 'sata', 'nvme', 'mmc', 'sas'} for d in disks)


def swap_priorities(path):
    swaps = current_swaps()
    active = next((row['priority'] for row in swaps if row['path'] == path), None)
    primary = [row['priority'] for row in swaps if row['path'] != path and internal_swap(row)]
    if not primary:
        raise MemoryError_('未发现已启用的主 swap，拒绝将 USB 盘用作主交换区')
    return active, primary


def matches_mode(mode, active, primary):
    if active is None:
        return False
    if mode == 'shared':
        return active == max(primary) and active >= 0
    return active < min(primary)


def attach(config, *, optional=False, switch=False):
    mode = config.get('usb_mode', 'overflow')
    if mode not in USB_MODES:
        raise MemoryError_('未知 USB swap 模式，拒绝接入')
    uuid = config.get('usb_swap_uuid')
    if not uuid:
        if optional:
            return []
        raise MemoryError_('尚未通过 install --usb-swap-uuid 登记外置 swap')
    link = BY_UUID / uuid
    if optional and not link.exists():
        return []
    identity = usb_identity(uuid, config['usb_serial'])
    if identity['usb_partuuid'] != config['usb_partuuid']:
        raise MemoryError_('PARTUUID 已变化，拒绝激活')
    path = os.path.realpath(link)
    active, primary = swap_priorities(path)
    if matches_mode(mode, active, primary):
        return []
    if active is not None and not switch:
        reason = '不是低优先级' if mode == 'overflow' else '未与内置最高优先级同级'
        raise MemoryError_(f'USB swap 已在线但{reason}，请用 mode {mode} 显式切换；切勿拔盘')
    if min(primary) < 0:
        raise MemoryError_('内置 swap 仍为默认负优先级；先在 fstab 设置 pri=100，正常重启后再接入 USB')
    if active is not None:
        # 仅用户显式切换模式时回收 USB；重新接入前再次校验身份和主交换区。
        stopped = detach(config)['detached']
        return [*('swapoff ' + device for device in stopped), *attach(config)]
    options = ['--priority', str(max(primary))] if mode == 'shared' else []
    run(['/usr/sbin/swapon', *options, str(link)])
    if not matches_mode(mode, *swap_priorities(path)):
        raise MemoryError_(f'未确认外置 swap 满足 {mode}；查看 swapon --show，切勿拔盘')
    return ['swapon ' + path]


def set_mode(mode):
    require_root()
    config = managed_config()
    if not config.get('usb_swap_uuid') or not all(p.is_file() for p in (LIBEXEC, UNIT, SYSCTL)):
        raise MemoryError_('请先安装并登记 USB swap')
    updated = {**config, 'usb_mode': mode}
    # 先准备持久配置，内核确认实际优先级后才替换；失败时保留旧开机策略。
    with tempfile.TemporaryDirectory(dir=CONFIG.parent) as directory:
        pending = Path(directory) / CONFIG.name
        pending.write_text(json.dumps(updated, indent=2, ensure_ascii=False) + '\n')
        pending.chmod(0o644)
        try:
            actions = attach(updated, switch=True)
            if config != updated:
                pending.replace(CONFIG)
        except (MemoryError_, OSError, ValueError, subprocess.SubprocessError) as error:
            raise MemoryError_(f'{error}；开机策略未更新，在线状态可能已变化，请检查 swapon --show，切勿拔盘') from error
    return {'status': 'success', 'usb_mode': mode, 'actions': actions, 'swaps': current_swaps()}


def apply(*, tune_only=False):
    require_root()
    errors = []
    for path, value in [*SYSFS.items(), *((sysctl_path(k), v) for k, v in SYSCTLS.items())]:
        current = setting(path)
        if current is None:
            errors.append(f'{path} 不可读，跳过')
        elif current == value or (path == THP_DEFRAG and current == 'never'):
            continue
        elif error := write_value(path, value):
            errors.append(error)
        elif setting(path) != value:
            errors.append(f'{path} 写入后读回不一致')
    if tune_only:
        return {'status': 'degraded' if errors else 'success', 'errors': errors, 'swap_action': 'unchanged'}
    attached = []
    try:
        attached = attach(configured(), optional=True)
    except (MemoryError_, OSError, subprocess.SubprocessError) as error:
        errors.append(str(error))
    return {'status': 'degraded' if errors else 'success', 'errors': errors, 'attached': attached}


def detach_check(meminfo, swaps, usb_paths):
    """拔盘前把 USB swap 上的页读回：只有内存+其它 swap 余量足够才允许，否则会触发 OOM。"""
    need = sum(row['used_bytes'] for row in swaps if row['path'] in usb_paths)
    spare = meminfo.get('MemAvailable', 0) + sum(row['size_bytes'] - row['used_bytes']
                                                  for row in swaps if row['path'] not in usb_paths)
    return {'need_bytes': need, 'spare_bytes': spare, 'allowed': spare > need + GIB}


def detach(config=None):
    require_root()
    if config is None:
        config = configured()
    uuid = config.get('usb_swap_uuid')
    if not uuid or not (BY_UUID / uuid).exists():
        raise MemoryError_('登记的外置分区不可见，无法确认是否仍在使用；请检查 swapon --show')
    if usb_identity(uuid, config['usb_serial'])['usb_partuuid'] != config['usb_partuuid']:
        raise MemoryError_('分区身份不一致，不能安全停用')
    path = os.path.realpath(BY_UUID / uuid)
    swaps = current_swaps()
    usb = {row['path'] for row in swaps if row['path'] == path}
    check = detach_check(parse_meminfo(read('/proc/meminfo') or ''), swaps, usb)
    if usb and not check['allowed']:
        raise MemoryError_(f'内存余量不足以收回 USB swap 上的 {check["need_bytes"] >> 20} MiB；先关闭部分程序再试，此时不要拔盘')
    if usb:
        run(['/usr/sbin/swapoff', str(BY_UUID / uuid)])
    if any(row['path'] == path for row in current_swaps()):
        raise MemoryError_('外置 swap 仍在使用，切勿拔盘')
    return {'status': 'success', 'detached': sorted(usb), **check,
            'note': '仅确认该交换区已停用；拔盘前还须卸载同一硬盘盒上的所有文件系统并检查其它交换区'}


def unit_text():
    return ('# Managed by MachinePilot memory\n[Unit]\nDescription=MachinePilot memory tuning (zswap, MGLRU, USB overflow swap)\n'
            'After=swap.target local-fs.target systemd-udev-settle.service\n\n[Service]\nType=oneshot\nRemainAfterExit=yes\n'
            f'ExecStart=/usr/bin/python3 -I {LIBEXEC} apply\n\n[Install]\nWantedBy=multi-user.target\n')


def managed_config(*, upgrade=False):
    if CONFIG.is_symlink():
        raise MemoryError_('拒绝覆盖链接配置')
    config = configured()
    if not isinstance(config, dict) or (CONFIG.exists() and config.get('managed_by') != 'machinepilot-memory'):
        raise MemoryError_('内存配置不是本工具生成的，拒绝覆盖')
    if upgrade:
        previous = config.get('previous')
        if (not isinstance(previous, dict) or not all(isinstance(previous.get(k), dict) for k in ('sysfs', 'sysctl'))
                or not all(not p.is_symlink() and p.is_file() for p in (UNIT, SYSCTL, LIBEXEC))):
            raise MemoryError_('缺少已安装的配置或原始参数，不能热升级')
    expected = {UNIT: unit_text(), SYSCTL: sysctl_text(), LIBEXEC: Path(__file__).read_text()}
    if upgrade:
        installed = hashlib.sha256(LIBEXEC.read_bytes()).hexdigest()
        if installed in (PREVIOUS_LIBEXEC, TUNED_LIBEXEC):
            del expected[LIBEXEC]
        # 允许在新 sysctl 已落盘、程序尚未替换时中断后重试。
        if installed == PREVIOUS_LIBEXEC and SYSCTL.read_text() != expected[SYSCTL]:
            expected[SYSCTL] = '# Managed by MachinePilot memory\nvm.watermark_scale_factor = 125\nvm.page-cluster = 0\n'
    for target, text in expected.items():
        if target.is_symlink() or (target.exists() and (not config or target.read_text() != text)):
            raise MemoryError_(f'{target} 非托管或已被修改，拒绝覆盖或移除')
    return config


def install(args):
    require_root()
    upgrade = args.action == 'upgrade'
    config = managed_config(upgrade=upgrade)
    config['managed_by'] = 'machinepilot-memory'
    # 热升级只补录新增项；不把已调优的值误记为卸载基线。
    previous = config.setdefault('previous', {'sysfs': {}, 'sysctl': {}})
    for path in SYSFS:
        previous['sysfs'].setdefault(path, setting(path))
    for key in SYSCTLS:
        previous['sysctl'].setdefault(key, read(sysctl_path(key)))
    if not upgrade and args.usb_swap_uuid:
        if config.get('usb_swap_uuid') not in (None, args.usb_swap_uuid):
            raise MemoryError_('请先停用并卸载旧配置，再登记另一分区')
        config.update(usb_identity(args.usb_swap_uuid, args.confirm_serial))
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    LIBEXEC.parent.mkdir(parents=True, exist_ok=True)
    contents = {CONFIG: json.dumps(config, indent=2, ensure_ascii=False) + '\n',
                SYSCTL: sysctl_text(), LIBEXEC: Path(__file__).read_text(), UNIT: unit_text()}
    for target, text in contents.items():
        if target.is_file() and target.read_text() == text:
            continue
        with tempfile.TemporaryDirectory(dir=target.parent) as directory:
            temp = Path(directory) / target.name
            temp.write_text(text)
            temp.chmod(0o755 if target == LIBEXEC else 0o644)
            temp.replace(target)
    if not upgrade:
        run(['/usr/bin/systemctl', 'daemon-reload'])
        run(['/usr/bin/systemctl', 'enable', UNIT.name])
    return {'installed': list(map(str, contents)), **apply(tune_only=upgrade)}


def uninstall():
    require_root()
    config = managed_config()
    if not config:
        raise MemoryError_('未安装内存优化服务')
    result = detach() if config.get('usb_swap_uuid') else {}
    if UNIT.exists():
        run(['/usr/bin/systemctl', 'disable', '--now', UNIT.name])
    previous = config['previous']
    # 先关 zswap 再还原算法；池中已压缩页随换入自然消失，不强制 swapoff。
    errors = [e for p, v in reversed(list(previous.get('sysfs', {}).items())) if v is not None and (e := write_value(p, v))]
    errors += [e for k, v in previous.get('sysctl', {}).items() if v is not None and (e := write_value(sysctl_path(k), v))]
    if not errors:
        for path in (UNIT, SYSCTL, LIBEXEC, CONFIG):
            path.unlink(missing_ok=True)
        run(['/usr/bin/systemctl', 'daemon-reload'])
    return {'status': 'degraded' if errors else 'success', 'errors': errors, 'usb': result,
            'note': 'USB 盘上的分区与数据保持不动'}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='mach memory', description='内存/swap 优化：status、repair-copy 以普通用户运行；其余需要 sudo')
    sub = parser.add_subparsers(dest='action', required=True)
    report = sub.add_parser('status', help='RAM 大户、压缩池、换页、碎片整理与 USB 实际读写速率')
    report.add_argument('--seconds', type=int, default=1, help='采样时长，1–60 秒')
    sub.add_parser('upgrade', help='热升级已托管的内存调优，保留登记和卸载基线，不切换在线交换区')
    mode = sub.add_parser('mode', help='立即切换并保存 USB swap 模式；只重新接入已登记的 USB 分区')
    mode.add_argument('usb_mode', choices=USB_MODES, help='shared：同级分担；overflow：仅溢出（默认）')
    install_parser = sub.add_parser('install', help='启用 zswap(zstd)、MGLRU 抗颠簸、回收水位，并开机自动应用')
    install_parser.add_argument('--usb-swap-uuid', help='登记已有 USB swap 分区的 UUID，不会分区或格式化')
    install_parser.add_argument('--confirm-serial', help='核对 lsblk 显示的父盘序列号')
    repair = sub.add_parser('repair-copy', help='以普通用户修复 NTFS 分区镜像的副本，不修改原镜像或原盘')
    repair.add_argument('image', type=Path)
    for name, text in (('apply', '重新应用（开机 service 调用）'), ('attach', '重新插盘后启用已登记的 USB swap'),
                       ('detach', '拔盘前收回 USB swap'), ('uninstall', '移除配置并恢复原内核参数')):
        sub.add_parser(name, help=text)
    args = parser.parse_args(argv)
    if args.action == 'install' and bool(args.usb_swap_uuid) != bool(args.confirm_serial):
        parser.error('--usb-swap-uuid 与 --confirm-serial 必须同时指定')
    try:
        if args.action == 'status':
            if not 1 <= args.seconds <= 60:
                parser.error('--seconds 需要 1–60 秒')
            result = status(args.seconds)
        elif args.action == 'repair-copy':
            result = repair_copy(args.image)
        elif args.action in ('install', 'upgrade'):
            result = install(args)
        elif args.action == 'mode':
            result = set_mode(args.usb_mode)
        elif args.action == 'apply':
            result = apply()
        elif args.action == 'attach':
            require_root()
            result = {'status': 'success', 'attached': attach(configured())}
        elif args.action == 'detach':
            result = detach()
        else:
            result = uninstall()
    except (MemoryError_, OSError, ValueError, subprocess.SubprocessError) as error:
        result = {'status': 'failed', 'error': str(error)}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get('status', 'success') == 'success' else 1


if __name__ == '__main__':
    raise SystemExit(main())
