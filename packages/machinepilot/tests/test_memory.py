"""内存管理只使用模拟块设备，NTFS 回归使用自建的普通文件镜像。"""
import json
import os
import subprocess
from pathlib import Path

import pytest

from machinepilot import memory

SWAPS = """Filename                                Type            Size            Used            Priority
/swap.img                               file            16777212        14783920        -1
/dev/sda1                               partition       33554428        1048576         -2
"""
UUID = 'abcd1234-abcd-1234-abcd-123456789abc'
USB = {'usb_swap_uuid': UUID, 'usb_serial': 'demo', 'usb_partuuid': '12345678-02'}


def test_parse_swaps_and_meminfo():
    rows = memory.parse_swaps(SWAPS)
    assert rows[0] == {'path': '/swap.img', 'type': 'file', 'size_bytes': 16777212 * 1024,
                       'used_bytes': 14783920 * 1024, 'priority': -1}
    assert rows[1]['priority'] == -2
    assert memory.parse_meminfo('MemAvailable:    6291456 kB\nZswap:  0 kB\n') == {'MemAvailable': 6291456 * 1024, 'Zswap': 0}


def test_detach_requires_headroom_for_usb_pages():
    swaps = memory.parse_swaps(SWAPS)
    tight = memory.detach_check({'MemAvailable': 0}, swaps, {'/dev/sda1'})
    assert tight['need_bytes'] == 1048576 * 1024 and not tight['allowed']
    roomy = memory.detach_check({'MemAvailable': 8 << 30}, swaps, {'/dev/sda1'})
    assert roomy['allowed']
    assert memory.detach_check({'MemAvailable': 0}, swaps, set())['need_bytes'] == 0


def test_sysctl_and_unit_render_root_owned_copy():
    text = memory.sysctl_text()
    assert 'vm.watermark_scale_factor = 125' in text and 'vm.page-cluster = 0' in text
    unit = memory.unit_text()
    assert f'ExecStart=/usr/bin/python3 -I {memory.LIBEXEC} apply' in unit
    assert 'Priority' not in unit
    assert list(memory.SYSFS)[-2:] == ['/sys/module/zswap/parameters/enabled', '/sys/kernel/mm/lru_gen/min_ttl_ms']
    assert list(memory.SYSFS).index('/sys/module/zswap/parameters/compressor') < list(memory.SYSFS).index('/sys/module/zswap/parameters/enabled')


def test_root_actions_refuse_without_root(monkeypatch, capsys):
    monkeypatch.setattr(memory.os, 'geteuid', lambda: 1000)
    assert memory.main(['apply']) == 1
    assert '需要 root' in capsys.readouterr().out


@pytest.mark.parametrize('args', [['--usb-device', '/dev/sda', '--wipe'], ['--usb-swap-uuid', UUID], ['--confirm-serial', 'demo']])
def test_no_repartition_or_incomplete_registration(args):
    with pytest.raises(SystemExit):
        memory.main(['install', *args])


@pytest.fixture
def usb(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, 'BY_UUID', tmp_path)
    path = tmp_path / UUID
    path.touch()
    rows = [{'type': 'part', 'path': str(path), 'fstype': 'swap', 'uuid': UUID, 'partuuid': USB['usb_partuuid'], 'mountpoints': []},
            {'type': 'disk', 'tran': 'usb', 'serial': 'demo'}]
    active = memory.parse_swaps(SWAPS)[:1]
    active[0]['priority'] = 100
    calls = []

    def run(cmd):
        calls.append(cmd[0])
        match Path(cmd[0]).name:
            case 'lsblk':
                return json.dumps({'blockdevices': rows}) if '--json' in cmd else 'part nvme\ndisk nvme\n'
            case 'findmnt':
                return '/dev/nvme0n1p2'
            case 'blkid':
                return f'TYPE=swap\nUUID={UUID}\n'
            case 'swapon':
                assert cmd[1:] == [str(path)]
                active.append({**memory.parse_swaps(SWAPS)[1], 'path': str(path), 'priority': -1})
            case 'swapoff':
                assert cmd[1:] == [str(path)]
                active.pop()
            case _:
                pytest.fail(f'不应调用 {cmd}')
    monkeypatch.setattr(memory, 'run', run)
    monkeypatch.setattr(memory, 'current_swaps', lambda: active.copy())
    monkeypatch.setattr(memory, 'configured', lambda: USB)
    monkeypatch.setattr(memory, 'require_root', lambda: None)
    monkeypatch.setattr(memory, 'read', lambda _: 'MemAvailable: 8192000 kB')
    return rows, active, calls


def test_attach_idempotent_and_detach_verifies_stop(usb):
    rows, active, calls = usb
    assert memory.attach(USB) == ['swapon ' + rows[0]['path']]
    assert not memory.attach(USB)
    assert calls.count('/usr/sbin/swapon') == 1
    result = memory.detach()
    assert result['detached'] == [rows[0]['path']] and 'safe_to_unplug' not in result
    assert len(active) == 1


@pytest.mark.parametrize(('row', 'field', 'bad'), [(0, 'fstype', 'ntfs'), (0, 'partuuid', 'wrong'), (0, 'uuid', 'other'),
                                                   (0, 'mountpoints', ['/data']), (1, 'serial', 'other'), (1, 'tran', 'sata')])
def test_refuse_data_disks_and_identity_drift(usb, row, field, bad):
    rows, _, calls = usb
    rows[row][field] = bad
    with pytest.raises(memory.MemoryError_):
        memory.attach(USB)
    assert '/usr/sbin/swapon' not in calls


def test_linux7_default_priority_tie_is_not_overflow(usb):
    rows, active, calls = usb
    active[0]['priority'] = -1
    with pytest.raises(memory.MemoryError_, match='pri=100'):
        memory.attach(USB, optional=True)
    assert '/usr/sbin/swapon' not in calls
    active.append({**memory.parse_swaps(SWAPS)[1], 'path': rows[0]['path'], 'priority': -1})
    with pytest.raises(memory.MemoryError_, match='不是低优先级'):
        memory.attach(USB)
    assert memory.detach()['detached'] == [rows[0]['path']]
    active[0]['priority'] = 100
    assert memory.attach(USB, optional=True)
    assert [row['priority'] for row in active] == [100, -1]


def test_missing_primary_or_missing_usb(usb):
    rows, active, calls = usb
    active.clear()
    with pytest.raises(memory.MemoryError_, match='主 swap'):
        memory.attach(USB)
    Path(rows[0]['path']).unlink()
    assert memory.attach(USB, optional=True) == []
    with pytest.raises(memory.MemoryError_, match='不可见'):
        memory.detach()
    assert '/usr/sbin/swapon' not in calls


def test_install_repeat_and_restore_uses_first_baseline(tmp_path, monkeypatch):
    for name in ['CONFIG', 'SYSCTL', 'UNIT', 'LIBEXEC']:
        monkeypatch.setattr(memory, name, tmp_path / name)
    monkeypatch.setattr(memory, 'require_root', lambda: None)
    monkeypatch.setattr(memory, 'run', lambda cmd: None)
    state = dict.fromkeys([*memory.SYSFS, *map(memory.sysctl_path, memory.SYSCTLS)], '0')
    monkeypatch.setattr(memory, 'read', state.get)
    monkeypatch.setattr(memory, 'write_value', lambda key, value: state.update({key: value}))
    assert memory.main(['install']) == 0
    assert memory.main(['install']) == 0
    assert state['/sys/module/zswap/parameters/enabled'] == 'Y'
    assert memory.main(['uninstall']) == 0
    assert set(state.values()) == {'0'} and not list(tmp_path.iterdir())
    memory.UNIT.write_text('external')
    assert memory.main(['install']) == 1
    assert memory.UNIT.read_text() == 'external'


def test_repair_copy_rejects_devices_links_and_truncated_images(tmp_path, monkeypatch):
    monkeypatch.setattr(memory.os, 'geteuid', lambda: 1000)
    image = tmp_path / 'truncated.img'
    image.write_bytes(b'NTFS')
    link = tmp_path / 'link'
    link.symlink_to(image)
    for path in [Path('/dev/null'), tmp_path, link, image]:
        with pytest.raises(memory.MemoryError_):
            memory.repair_copy(path)
    assert image.read_bytes() == b'NTFS'


@pytest.mark.skipif(os.geteuid() == 0 or not all(Path(p).exists() for p in ('/usr/sbin/mkntfs', '/usr/bin/ntfsfix', '/usr/sbin/ntfsresize')),
                    reason='需要非 root 用户及 ntfs-3g 工具')
def test_mft_record_three_on_disposable_image(tmp_path):
    image = tmp_path / 'master.img'
    with image.open('xb') as f:
        f.truncate(64 << 20)
    subprocess.run(['/usr/sbin/mkntfs', '-F', '-Q', '-s', '512', '-c', '4096', image], check=True, capture_output=True)
    with image.open('r+b') as f:
        mirror = int.from_bytes(f.read(64)[56:64], 'little') * 4096
        offset = mirror + 3 * 1024
        f.seek(offset)
        record = f.read(1024)
        assert record.startswith(b'FILE')
        f.seek(offset + 8)
        f.write(bytes([record[8] ^ 1]))
    stamp = image.stat().st_mtime_ns
    result = memory.repair_copy(image)
    assert result['status'] == 'degraded' and result['ntfsfix_recheck'] == 'passed'
    assert 'chkdsk' in result['error']
    assert image.stat().st_mtime_ns == stamp
    with image.open('rb') as master, Path(result['working_copy']).open('rb') as copy:
        master.seek(offset + 8)
        copy.seek(offset + 8)
        assert master.read(1) != copy.read(1) == record[8:9]
