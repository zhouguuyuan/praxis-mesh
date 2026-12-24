"""原生清理预检：流式扫描保持排除范围，目录变化时不发出部分规则。"""
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean/src'))
from tc import runner  # noqa: E402  # pyright: ignore[reportMissingImports]


def test_native_single_pass_and_exact_protections(tmp_path):
    root = tmp_path / 'cache'
    allowed = root / 'work'
    allowed.mkdir(parents=True)
    for directory in (root / 'ignored', allowed / 'active', allowed / 'backup'):
        directory.mkdir()
        (directory / 'private.key').touch()
    protected = ['.env.local', 'cache.db-shm', 'index.sqlite3-wal', 'state.sqlite-journal', 'dir/item', 'keep.bak']
    (allowed / 'dir').mkdir()
    for name in [*protected, 'normal', 'dir/other']:
        (allowed / name).touch()
    (allowed / 'link').symlink_to(tmp_path)
    policy = dict(root=str(root), patterns=['work'], exclude=['work/dir/item'])
    with patch.object(runner.os, 'scandir', wraps=os.scandir) as scan:
        text, count = runner.native_config(policy, {'refs': {str(allowed / 'active')}})
    expected = [root / 'ignored', *(allowed / name for name in [*protected, 'active', 'backup', 'link'])]
    assert count == len(expected)
    assert text.splitlines()[1:] == [f'x {runner.quote(p)} - - - - -' for p in sorted(expected)]
    assert scan.call_count == 3  # 根、work、dir 各一次，不进入链接和排除目录。


def test_pending_directory_replaced_by_link_blocks_whole_scan(tmp_path):
    root = tmp_path / 'cache'
    queued = root / 'queued'
    queued.mkdir(parents=True)
    original = os.open

    def replace(path, flags):
        if path == queued:
            queued.rename(tmp_path / 'original')
            queued.symlink_to(tmp_path / 'original')
        return original(path, flags)

    with patch.object(runner.os, 'open', side_effect=replace), pytest.raises(runner.Blocked, match='保护扫描失败'):
        runner.native_config({'root': str(root)}, {'refs': set()})


def test_unreadable_entry_does_not_produce_partial_rules(tmp_path):
    with patch.object(runner.os, 'scandir') as scan, pytest.raises(runner.Blocked, match='保护扫描失败'):
        unreadable = scan.return_value.entry
        unreadable.stat.side_effect = PermissionError('denied')
        scan.return_value.__enter__.return_value = [unreadable]
        runner.native_config({'root': str(tmp_path)}, {'refs': set()})


def test_scan_deadline_releases_directory(tmp_path):
    (tmp_path / 'one').touch()
    with (patch.object(runner.time, 'monotonic', side_effect=[0, 41]),
          patch.object(runner.os, 'close', wraps=os.close) as close,
          pytest.raises(runner.Blocked, match='超预算')):
        runner.native_config({'root': str(tmp_path)}, {'refs': set()})
    close.assert_called_once()
