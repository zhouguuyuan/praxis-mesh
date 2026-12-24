import os
from pathlib import Path

import pytest

from machinepilot.config import ConfigError
from machinepilot.plugins.smart_dependency.engine import _copy


def test_candidate_copy_skips_fifo_links_and_environment(tmp_path):
    source=tmp_path/'source';source.mkdir();target=tmp_path/'candidate';target.mkdir()
    (source/'main.py').write_text('print("fixture")\n')
    os.mkfifo(source/'pipe')
    (source/'symlink').symlink_to(source/'main.py')
    (source/'hard-a').write_text('not copied');os.link(source/'hard-a',source/'hard-b')
    (source/'.venv').mkdir();(source/'.venv/private').write_text('not copied')
    _copy(source,target,10000)
    assert sorted(path.name for path in target.iterdir())==['main.py']
    assert (source/'main.py').read_text()=='print("fixture")\n'


@pytest.mark.parametrize('limit',[{'budget':1},{'budget':1000,'max_entries':1},{'budget':1000,'scan_seconds':0}])
def test_candidate_copy_budgets_do_not_modify_source(tmp_path,limit):
    source=tmp_path/'source';source.mkdir();target=tmp_path/'candidate';target.mkdir()
    (source/'a').write_text('original');(source/'b').write_text('second')
    with pytest.raises(ConfigError,match='预算'):_copy(source,target,**limit)
    assert (source/'a').read_text()=='original' and (source/'b').read_text()=='second'
