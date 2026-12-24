"""领域引擎失败须记录真实终态、释放登记，并保留 Future 异常。"""
import threading

import pytest

from machinepilot.config import ConfigError
from machinepilot.core.application import Application
from machinepilot.core.state import State
from machinepilot.layout import Layout
from machinepilot.process import ProcessCancelled


@pytest.mark.parametrize('engine', ['legacy', 'clean'])
@pytest.mark.parametrize('error_type', [RuntimeError, ConfigError, ProcessCancelled, KeyboardInterrupt])
def test_engine_failure_is_recorded_and_not_swallowed(tmp_path, monkeypatch, engine, error_type):
    service = Application(Layout.resolve(tmp_path / 'control'))
    error = error_type('fixture-engine-error')

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(service.bridge, 'execute' if engine == 'legacy' else 'invoke', fail)
    request = {'resource_id': 'clean:fixture', 'configuration': {}} if engine == 'legacy' else {'path': '/status', 'body': {}}
    try:
        with State(service.layout.paths.state) as state:
            run_id = state.queue('clean:fixture', 'operate', request)
        event = threading.Event()
        with service.executor.mutex:
            service.executor.events[run_id] = event
        worker = service._legacy_run if engine == 'legacy' else service._clean_run
        future = service.executor.pool.submit(worker, run_id, event)
        with pytest.raises(error_type, match='fixture-engine-error'):
            future.result(timeout=5)
        result = service.run(run_id)
        expected = 'unknown' if error_type is ProcessCancelled else 'blocked' if engine == 'legacy' and error_type is ConfigError else 'failed'
        assert result['status'] == expected
        assert result['result']['error'] == 'fixture-engine-error'
        with service.executor.mutex:
            assert run_id not in service.executor.events
    finally:
        service.close()
