import os

from machinepilot.plugins.smart_health import engine as health

PAGE = os.sysconf('SC_PAGE_SIZE')


def base(**extra):
    sample = {key: 0 for key in ('cpu_percent', 'memory_percent', 'swap_percent', 'disk_percent', 'load_per_cpu')}
    return {**sample, **extra}


def test_parsers_handle_real_formats_and_missing_files():
    assert health.parse_vmstat('nr_free_pages 5\npswpin 100\npswpout 250\n') == (100, 250)
    assert health.parse_vmstat(None) == (None, None)
    psi = 'some avg10=12.50 avg60=5.02 avg300=3.84 total=1\nfull avg10=0.66 avg60=4.77 avg300=3.62 total=2\n'
    assert health.parse_psi(psi) == {'some': 12.5, 'full': 0.66}
    assert health.parse_psi(None) == {'some': None, 'full': None}
    meminfo = 'MemTotal: 100 kB\nZswap:        2048 kB\nZswapped:     8192 kB\n'
    assert health.parse_meminfo_bytes(meminfo, 'Zswap') == 2048 * 1024
    assert health.parse_meminfo_bytes(meminfo, 'Zswapped') == 8192 * 1024
    assert health.parse_meminfo_bytes(meminfo, 'Missing') is None


def test_parse_swaps_units_escapes_and_usb(monkeypatch):
    text = ('Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n'
            '/swap.img                               file\t\t16777212\t14131832\t-1\n'
            '/mnt/my\\040disk/swap                     file\t\t1024\t0\t-2\n'
            '/dev/sdb2                               partition\t8388604\t4096\t5\n')
    devices = health.parse_swaps(text)
    assert devices[0] == {'path': '/swap.img', 'type': 'file', 'size_bytes': 16777212 * 1024, 'used_bytes': 14131832 * 1024, 'priority': -1}
    assert devices[1]['path'] == '/mnt/my disk/swap'
    assert health.parse_swaps(None) == []
    real = os.path.realpath
    monkeypatch.setattr(health.os.path, 'realpath', lambda path: '/sys/devices/pci0000:00/0000:00:14.0/usb2/2-1/block/sdb/sdb2' if path == '/sys/class/block/sdb2' else real(path))
    assert health._usb(devices[2]) is True
    assert health._usb(devices[0]) is False


def test_swap_rate_needs_baseline_and_rejects_reset():
    first = base(at=100.0, swap_pages_in=1000, swap_pages_out=2000)
    assert health.evaluate(first, {})['sample']['swap_io_mb_per_second'] is None
    previous = health.evaluate(first, {})
    second = base(at=110.0, swap_pages_in=1000 + 10000, swap_pages_out=2000 + 15000)
    rate = health.evaluate(second, {}, previous)['sample']['swap_io_mb_per_second']
    assert rate == round(25000 * PAGE / 10 / 1e6, 3)
    reset = base(at=120.0, swap_pages_in=5, swap_pages_out=5)
    assert health.evaluate(reset, {}, previous)['sample']['swap_io_mb_per_second'] is None
    stale = base(at=100.0, swap_pages_in=2000, swap_pages_out=3000)
    assert health.evaluate(stale, {}, previous)['sample']['swap_io_mb_per_second'] is None
    missing = base(at=110.0, swap_pages_in=None, swap_pages_out=None)
    assert health.evaluate(missing, {}, previous)['sample']['swap_io_mb_per_second'] is None
    assert 'swap_io_mb_per_second' not in first


def test_swap_io_and_pressure_anomalies_after_consecutive_samples():
    step = int(30e6 / PAGE) * 10  # 10 秒内换入+换出约 60 MB/s
    previous, pages = None, 0
    for index in range(4):
        sample = base(at=10.0 * index, swap_pages_in=pages, swap_pages_out=pages, memory_pressure_some_avg10=40.0,
                      swap_top=[{'pid': 1, 'name': 'java', 'swap_bytes': 9}, {'pid': 2, 'name': 'chrome', 'swap_bytes': 3}])
        previous = health.evaluate(sample, {'consecutive_samples': 3}, previous)
        pages += step
        metrics = {item['metric'] for item in previous['anomalies']}
        # 首个样本无速率基线，因此 swap_io 比 PSI 晚一个样本触发。
        assert ('memory_pressure_some_avg10' in metrics) == (index >= 2)
        assert ('swap_io_mb_per_second' in metrics) == (index >= 3)
    assert previous is not None
    assert previous['counters']['swap_io_mb_per_second'] == 3
    assert previous['actions_taken'] == []
    advice = previous['memory_advice']
    assert any('java、chrome' in line for line in advice)
    assert any('PSI' in line for line in advice)


def test_missing_metrics_reset_counter_and_keep_baseline():
    policy = {'consecutive_samples': 1}
    first = health.evaluate(base(memory_pressure_some_avg10=50.0), policy)
    assert first['counters']['memory_pressure_some_avg10'] == 1
    assert first['baseline']['memory_pressure_some_avg10'] == 50.0
    second = health.evaluate(base(memory_pressure_some_avg10=None), policy, first)
    assert second['counters']['memory_pressure_some_avg10'] == 0
    assert second['baseline']['memory_pressure_some_avg10'] == 50.0
    assert not any(item['metric'] == 'memory_pressure_some_avg10' for item in second['anomalies'])
    legacy = health.evaluate(base(), policy)
    assert 'swap_io_mb_per_second' not in legacy['baseline'] and legacy['memory_advice'] == []


def test_advice_for_zswap_and_usb_swap():
    sample = base(zswap={'enabled': False, 'compressor': 'lzo', 'pool_bytes': 0, 'stored_bytes': 0},
                  swap_devices=[{'path': '/dev/sdb2', 'type': 'partition', 'size_bytes': 1, 'used_bytes': 4096, 'priority': 5, 'usb': True}])
    advice = health.evaluate(sample, {})['memory_advice']
    assert '未启用 zswap：运行 sudo mach memory install' in advice
    assert '外置 USB swap 正在使用；拔盘前先运行 sudo mach memory detach' in advice
    idle = base(zswap={'enabled': None}, swap_devices=[{'path': '/dev/sdb2', 'type': 'partition', 'used_bytes': 0, 'usb': True}])
    assert health.evaluate(idle, {})['memory_advice'] == []


def test_compressed_churn_is_not_disk_or_usb_traffic():
    first = base(at=100, memory_pressure_some_avg10=0, swap_pages_in=1, swap_pages_out=2,
                 zswap_pages_in=100, zswap_pages_out=200)
    policy = {'consecutive_samples': 1}
    previous = health.evaluate(first, policy)
    now = {**first, 'at': 110, 'zswap_pages_in': 1000100, 'zswap_pages_out': 1000200}
    quiet = health.evaluate(now, policy, previous)
    assert quiet['sample']['zswap_io_mb_per_second'] == round(2000000 * PAGE / 10 / 1e6, 3)
    assert quiet['sample']['swap_io_mb_per_second'] == 0
    assert quiet['memory_advice'] == [] and quiet['anomalies'] == []
    busy = health.evaluate({**now, 'memory_pressure_some_avg10': 20}, policy, previous)
    assert any('压缩池' in line and '并发' in line for line in busy['memory_advice'])
    assert busy['actions_taken'] == []
    reset = health.evaluate({**now, 'zswap_pages_in': 1}, policy, previous)
    assert reset['sample']['zswap_io_mb_per_second'] is None


def test_collect_smoke_returns_memory_keys():
    sample = health.collect()
    for key in ('swap_pages_in', 'swap_pages_out', 'memory_pressure_some_avg10', 'memory_pressure_full_avg10', 'zswap', 'swap_devices', 'swap_top'):
        assert key in sample
    assert set(sample['zswap']) == {'enabled', 'compressor', 'pool_bytes', 'stored_bytes'}
    assert len(sample['swap_top']) <= 5 and all(item['swap_bytes'] > 0 for item in sample['swap_top'])
    assert all('usb' in device for device in sample['swap_devices'])
