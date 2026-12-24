"""宿主活动检查不能误伤无消费者的僵尸进程，也不能忽略活进程。"""
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean/src'))
from tc import engine  # noqa: E402  # pyright: ignore[reportMissingImports]


@pytest.mark.parametrize('state,threads,blocked', [('Z', 1, False), ('Z', 2, True), ('S', 1, True), (None, 0, False)])
def test_unreadable_fds(tmp_path, state, threads, blocked):
    proc = tmp_path / '42'
    proc.mkdir()
    if state:
        (proc / 'status').write_text(f'State:\t{state} (test)\nThreads:\t{threads}\n')
    (proc / 'comm').write_text('client')
    (proc / 'cmdline').write_bytes(b'client')
    with patch.object(engine, 'Path', return_value=tmp_path), patch.object(engine.os, 'readlink', side_effect=PermissionError):
        if blocked:
            with pytest.raises(engine.Blocked):
                engine.scan_live_references()
        else:
            assert not engine.scan_live_references()['refs']


def test_process_disappears_during_fd_teardown(tmp_path):
    proc = tmp_path / '42'
    proc.mkdir()
    status = proc / 'status'
    status.write_text('State:\tD (exiting)\nThreads:\t1\n')
    (proc / 'comm').write_text('client')
    (proc / 'cmdline').write_bytes(b'client')
    with (patch.object(engine, 'Path', return_value=tmp_path),
          patch.object(engine.os, 'readlink', side_effect=PermissionError),
          patch.object(engine.time, 'sleep', side_effect=lambda _: status.unlink())):
        assert not engine.scan_live_references()['refs']


def test_resumed_session_preserves_closed_output(tmp_path):
    path = tmp_path / 'resumed/tasks/btest.output'
    path.parent.mkdir(parents=True)
    path.touch()
    item = engine.tree([path], budget=[2, float('inf')])
    with pytest.raises(engine.Blocked):
        engine.remove_candidate(item, {'refs': set(), 'sessions': {'resumed'}})
    assert path.exists()
