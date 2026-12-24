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
                assert cmd[-1] == str(path)
                assert cmd[1:-1] in ([], ['--priority', str(max(row['priority'] for row in active))])
                priority = int(cmd[2]) if len(cmd) == 4 else -1
                active.append({**memory.parse_swaps(SWAPS)[1], 'path': str(path), 'priority': priority})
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


@pytest.fixture
def registered(usb, tmp_path, monkeypatch):
    monkeypatch.setattr(memory, 'CONFIG', tmp_path / 'memory.json')
    monkeypatch.setattr(memory, 'LIBEXEC', tmp_path / 'libexec')
    monkeypatch.setattr(memory, 'UNIT', tmp_path / 'unit')
    monkeypatch.setattr(memory, 'SYSCTL', tmp_path / 'sysctl')
    memory.LIBEXEC.write_bytes(Path(memory.__file__).read_bytes())
    memory.UNIT.write_text(memory.unit_text())
    memory.SYSCTL.write_text(memory.sysctl_text())
    memory.CONFIG.write_text(json.dumps({**USB, 'managed_by': 'machinepilot-memory'}))
    monkeypatch.setattr(memory, 'configured', lambda: json.loads(memory.CONFIG.read_text()))
    memory.attach(memory.configured())
    return usb


def test_explicit_shared_switch_boot_and_revert(registered):
    rows, active, calls = registered
    assert memory.main(['mode', 'shared']) == 0
    assert [row['priority'] for row in active] == [100, 100]
    assert memory.configured() == {**USB, 'managed_by': 'machinepilot-memory', 'usb_mode': 'shared'}
    assert memory.set_mode('shared')['actions'] == []
    assert calls.count('/usr/sbin/swapoff') == 1
    active.pop()
    active[0]['priority'] = 73
    active.append({**active[0], 'path': '/second.img', 'priority': 85})
    assert memory.attach(memory.configured(), optional=True) == ['swapon ' + rows[0]['path']]
    assert [row['priority'] for row in active] == [73, 85, 85]
    with pytest.raises(memory.MemoryError_, match='不是低优先级'):
        memory.attach(USB)
    assert memory.main(['mode', 'overflow']) == 0
    assert [row['priority'] for row in active] == [73, 85, -1]
    assert memory.configured()['usb_mode'] == 'overflow'


@pytest.mark.parametrize('block', ['serial', 'headroom', 'priority', 'missing', 'mode'])
def test_blocked_switch_keeps_live_swap_and_boot_policy(registered, block):
    rows, active, calls = registered
    if block == 'serial':
        rows[1]['serial'] = 'other'
    elif block == 'headroom':
        active[1]['used_bytes'] = 31 << 30
    elif block == 'priority':
        active[0]['priority'] = -1
    elif block == 'missing':
        active.pop(0)
    before = memory.CONFIG.read_bytes()
    with pytest.raises(memory.MemoryError_):
        memory.set_mode('bad' if block == 'mode' else 'shared')
    assert '/usr/sbin/swapoff' not in calls and calls.count('/usr/sbin/swapon') == 1
    assert memory.CONFIG.read_bytes() == before


@pytest.mark.parametrize('failure', ['swapoff', 'swapon', 'identity', 'persist'])
def test_switch_failure_reports_partial_state_without_retry(registered, monkeypatch, capsys, failure):
    rows, active, _ = registered
    old_run = memory.run
    attempts = []

    def fail_step(cmd):
        name = Path(cmd[0]).name
        if name in ('swapoff', 'swapon'):
            attempts.append(name)
            if name == failure:
                raise memory.MemoryError_(name)
        result = old_run(cmd)
        if name == 'swapoff' and failure == 'identity':
            rows[0]['partuuid'] = 'other'
        return result

    def fail_replace(_path, _target):
        raise OSError('persist')

    monkeypatch.setattr(memory, 'run', fail_step)
    if failure == 'persist':
        monkeypatch.setattr(Path, 'replace', fail_replace)
    assert memory.main(['mode', 'shared']) == 1
    assert 'swapon --show' in capsys.readouterr().out
    assert 'usb_mode' not in memory.configured()
    assert attempts == (['swapoff'] if failure in ('swapoff', 'identity') else ['swapoff', 'swapon'])
    expected = {'swapoff': [100, -1], 'swapon': [100], 'identity': [100], 'persist': [100, 100]}
    assert [row['priority'] for row in active] == expected[failure]


def test_switch_does_not_persist_failed_readback(registered, monkeypatch):
    _, active, _ = registered
    old_run = memory.run

    def wrong_priority(cmd):
        output = old_run(cmd)
        if cmd[0] == '/usr/sbin/swapon':
            active[-1]['priority'] = -1
        return output

    monkeypatch.setattr(memory, 'run', wrong_priority)
    with pytest.raises(memory.MemoryError_, match='未确认'):
        memory.set_mode('shared')
    assert 'usb_mode' not in memory.configured()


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


def test_hot_upgrade_keeps_baseline_and_never_switches_swap(tmp_path, monkeypatch):
    for name in ('CONFIG', 'SYSCTL', 'UNIT', 'LIBEXEC'):
        monkeypatch.setattr(memory, name, tmp_path / name)
    monkeypatch.setattr(memory, 'require_root', lambda: None)
    monkeypatch.setattr(memory, 'attach', lambda *a, **kw: pytest.fail('不应操作在线 swap'))
    monkeypatch.setattr(memory, 'run', lambda *a, **kw: pytest.fail('不应重启服务'))
    monkeypatch.setattr(memory, 'PREVIOUS_LIBEXEC', memory.hashlib.sha256(b'old').hexdigest())
    memory.UNIT.write_text(memory.unit_text())
    memory.LIBEXEC.write_text('old')
    memory.SYSCTL.write_text('# Managed by MachinePilot memory\nvm.watermark_scale_factor = 125\nvm.page-cluster = 0\n')
    before = {'sysfs': {k: 'original' for k in memory.SYSFS if k != memory.THP_DEFRAG},
              'sysctl': {'vm.watermark_scale_factor': '10', 'vm.page-cluster': '3'}}
    memory.CONFIG.write_text(json.dumps({'managed_by': 'machinepilot-memory', 'previous': before, **USB}))
    boost = memory.sysctl_path('vm.watermark_boost_factor')
    state = {**memory.SYSFS, **{memory.sysctl_path(k): v for k, v in memory.SYSCTLS.items()}}
    state.update({memory.THP_DEFRAG: 'always defer defer+madvise [madvise] never', boost: '15000'})
    writes = []

    def write(path, value):
        writes.append((path, value))
        state[path] = value

    monkeypatch.setattr(memory, 'read', state.get)
    monkeypatch.setattr(memory, 'write_value', write)
    assert memory.main(['upgrade']) == 0
    monkeypatch.setattr(memory, 'TUNED_LIBEXEC', memory.hashlib.sha256(b'tuned').hexdigest())
    memory.LIBEXEC.write_text('tuned')
    assert memory.main(['upgrade']) == 0
    assert memory.main(['upgrade']) == 0
    assert writes == [(memory.THP_DEFRAG, 'defer'), (boost, '2500')]
    before['sysfs'][memory.THP_DEFRAG] = 'madvise'
    before['sysctl']['vm.watermark_boost_factor'] = '15000'
    assert memory.configured() == {'managed_by': 'machinepilot-memory', 'previous': before, **USB}
    assert memory.SYSCTL.read_text() == memory.sysctl_text()
    assert memory.LIBEXEC.read_bytes() == Path(memory.__file__).read_bytes()
    memory.LIBEXEC.write_text('local edit')
    assert memory.main(['upgrade']) == 1
    assert memory.LIBEXEC.read_text() == 'local edit'


def test_rates_separate_disk_compression_and_usb(monkeypatch):
    monkeypatch.setattr(memory.os, 'sysconf', lambda _: 4096)
    first = {'pswpin': 3, 'pswpout': 45, 'zswpin': 2, 'compact_stall': 3,
             'diskseq': 7, 'partition': 3, 'sectors_in': 10, 'sectors_out': 12}
    last = {**first, 'pswpin': 1003, 'pswpout': 2, 'zswpin': 2002, 'sectors_out': 2012, 'compact_stall': 9}
    rates = memory.rates(first, last, 2)
    assert rates['in_mb_per_second'] == 2.05 and rates['zswap_in_mb_per_second'] == 4.1
    assert rates['out_mb_per_second'] is None and rates['zswap_out_mb_per_second'] is None
    assert rates['usb_read_mb_per_second'] == 0 and rates['usb_write_mb_per_second'] == 0.51
    assert rates['compact_stalls_per_second'] == 3
    assert memory.rates(first, {**last, 'diskseq': 8}, 2)['usb_write_mb_per_second'] is None
    assert memory.rates(first, {**last, 'partition': 4}, 2)['usb_write_mb_per_second'] is None
    assert all(v is None for v in memory.rates(first, last, 0).values())


def test_top_memory_groups_anonymous_pages_and_swap(tmp_path):
    for pid in ('1', '2', '3'):
        path = tmp_path / pid
        path.mkdir()
        (path / 'status').write_text('Name:\tnode\nRssAnon: 42 kB\nVmSwap: 9 kB\nRssFile: 1234 kB\n')
    (tmp_path / '2/status').write_text('Name:\tworker\n')
    assert memory.top_memory(tmp_path) == [{'name': 'node', 'count': 2, 'anon_bytes': 84 * 1024, 'swap_bytes': 18 * 1024}]
    (tmp_path / '2/comm').write_text('pyright-langser\n')
    (tmp_path / '3/status').write_text('Name:\tnode\nPPid:\t2\nRssAnon: 320 kB\nVmSwap: 90 kB\n')
    groups = memory.top_memory(tmp_path)
    assert groups[0]['name'] == 'pyright-langserver (node)' and groups[0]['anon_bytes'] == 320 * 1024
    assert groups[1]['name'] == 'node' and groups[1]['count'] == 1


def test_tune_preserves_disabled_compaction_and_detects_ignored_write(monkeypatch):
    monkeypatch.setattr(memory, 'require_root', lambda: None)
    state = {**memory.SYSFS, **{memory.sysctl_path(k): v for k, v in memory.SYSCTLS.items()}}
    state[memory.THP_DEFRAG] = 'always defer defer+madvise madvise [never]'
    boost = memory.sysctl_path('vm.watermark_boost_factor')
    state[boost] = '15000'
    monkeypatch.setattr(memory, 'read', state.get)
    writes = []
    monkeypatch.setattr(memory, 'write_value', lambda path, value: writes.append((path, value)))
    result = memory.apply(tune_only=True)
    assert result['status'] == 'degraded' and '读回不一致' in result['errors'][0]
    assert writes == [(boost, '2500')]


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
