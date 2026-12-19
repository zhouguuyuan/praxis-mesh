"""主机内存与 swap 优化：zswap、MGLRU 抗颠簸、回收水位、外置 USB 溢出 swap。

只用标准库：`sudo mach memory install` 把本文件复制为 root 所有的
/usr/local/libexec/machinepilot-memory，开机由 systemd 以 root 调用它，
之后不再以 root 执行用户可写的源码树。只登记现有的 USB swap 分区，
不格式化或重分区。NTFS 修复只操作独立镜像的新副本。
"""
import argparse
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

# 顺序有意义：先换压缩算法再启用 zswap。
SYSFS = {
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


def swap_rate(seconds=1.0):
    def counters():
        values = dict(line.split() for line in (read('/proc/vmstat') or '').splitlines())
        return int(values.get('pswpin', 0)), int(values.get('pswpout', 0))
    first = counters()
    time.sleep(seconds)
    second = counters()
    page = os.sysconf('SC_PAGE_SIZE')
    return {'in_mb_per_second': round((second[0] - first[0]) * page / seconds / 1e6, 2),
            'out_mb_per_second': round((second[1] - first[1]) * page / seconds / 1e6, 2)}


def status():
    meminfo = parse_meminfo(read('/proc/meminfo') or '')
    psi = read('/proc/pressure/memory') or ''
    return {'installed': CONFIG.is_file(), 'config': configured(),
            'memory_available_bytes': meminfo.get('MemAvailable'),
            'zswap': {Path(p).name: read(p) for p in SYSFS if '/zswap/' in p} |
                     {'pool_bytes': meminfo.get('Zswap'), 'stored_bytes': meminfo.get('Zswapped')},
            'mglru_min_ttl_ms': read('/sys/kernel/mm/lru_gen/min_ttl_ms'),
            'sysctl': {k: read(sysctl_path(k)) for k in [*SYSCTLS, 'vm.swappiness']},
            'swaps': parse_swaps(read('/proc/swaps') or ''), 'swap_rate': swap_rate(),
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


def attach(config, *, optional=False):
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
    swaps = current_swaps()
    active = next((row for row in swaps if row['path'] == path), None)
    # Linux 7.0 的默认值固定为 -1，加入顺序不再保证优先级。先检查主交换区再写入。
    primary = [row['priority'] for row in swaps if row['path'] != path and internal_swap(row)]
    if not primary:
        raise MemoryError_('未发现已启用的主 swap，拒绝将 USB 盘用作主交换区')
    if active:
        if active['priority'] >= min(primary):
            raise MemoryError_('USB swap 已在线但不是低优先级，请先 detach；切勿直接拔盘')
        return []
    if min(primary) < 0:
        raise MemoryError_('内置 swap 仍为默认负优先级；先在 fstab 设置 pri=100，正常重启后再接入 USB')
    run(['/usr/sbin/swapon', str(link)])
    active = next((row for row in current_swaps() if row['path'] == path), None)
    if not active or active['priority'] >= min(primary):
        raise MemoryError_('未确认外置 swap 已低于内置优先级；查看 swapon --show，切勿拔盘')
    return ['swapon ' + path]


def apply():
    require_root()
    errors = [error for path, value in SYSFS.items() if (error := write_value(path, value))]
    errors += [error for key, value in SYSCTLS.items() if (error := write_value(sysctl_path(key), value))]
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


def detach():
    require_root()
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


def managed_config():
    config = configured()
    if not isinstance(config, dict) or (CONFIG.exists() and config.get('managed_by') != 'machinepilot-memory'):
        raise MemoryError_('内存配置不是本工具生成的，拒绝覆盖')
    for target, expected in ((UNIT, unit_text()), (SYSCTL, sysctl_text()), (LIBEXEC, Path(__file__).read_text())):
        if target.is_symlink() or (target.exists() and (not config or target.read_text() != expected)):
            raise MemoryError_(f'{target} 非托管或已被修改，拒绝覆盖或移除')
    return config


def install(args):
    require_root()
    config = managed_config()
    config['managed_by'] = 'machinepilot-memory'
    if 'previous' not in config:  # 只记录首次安装前的原值，供 uninstall 恢复。
        config['previous'] = {'sysfs': {p: read(p) for p in SYSFS}, 'sysctl': {k: read(sysctl_path(k)) for k in SYSCTLS}}
    if args.usb_swap_uuid:
        if config.get('usb_swap_uuid') not in (None, args.usb_swap_uuid):
            raise MemoryError_('请先停用并卸载旧配置，再登记另一分区')
        config.update(usb_identity(args.usb_swap_uuid, args.confirm_serial))
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(config, indent=2, ensure_ascii=False) + '\n')
    SYSCTL.write_text(sysctl_text())
    LIBEXEC.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(__file__, LIBEXEC)
    os.chmod(LIBEXEC, 0o755)
    UNIT.write_text(unit_text())
    run(['/usr/bin/systemctl', 'daemon-reload'])
    run(['/usr/bin/systemctl', 'enable', UNIT.name])
    return {'installed': [str(CONFIG), str(SYSCTL), str(LIBEXEC), str(UNIT)], **apply()}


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
    sub.add_parser('status', help='zswap、swap 设备、换页速率、内存压力、USB 盘')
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
            result = status()
        elif args.action == 'repair-copy':
            result = repair_copy(args.image)
        elif args.action == 'install':
            result = install(args)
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
