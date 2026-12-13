import json
from io import BytesIO
from unittest.mock import patch

from machinepilot import deployment, platform_cli
from machinepilot.layout import Layout


def test_isolated_snapshot_does_not_query_host_service(tmp_path):
    layout = Layout.resolve(tmp_path)
    with patch('subprocess.run', side_effect=AssertionError('不得查询宿主 unit')):
        result = deployment.snapshot(layout, port=18999, probe=False)
    assert result['unit'] is None and result['mode'] == 'isolated-foreground'
    assert result['service_manager']['active'] == 'unknown'
    assert result['isolation']['namespace_verified'] is False
    assert result['business_timers_changed'] is False
    assert '18999:127.0.0.1:18999' in result['commands']['tunnel']


def test_doctor_wrong_instance_is_nonzero(tmp_path, monkeypatch, capsys):
    class Reply(BytesIO):
        def __enter__(self): return self
        def __exit__(self, *args): self.close()
    class Opener:
        def open(self, *args, **kwargs): return Reply(json.dumps({'paths': {'config': '/other-instance'}}).encode())
    monkeypatch.setattr(deployment, 'build_opener', lambda *a: Opener())
    assert platform_cli.dispatch(['console', 'doctor', '--port', '18999'], Layout.resolve(tmp_path)) == 2
    result = json.loads(capsys.readouterr().out)
    assert result['health']['status'] == 'unreachable'
    assert '不属于' in result['health']['error']


def test_quote_exec_expansion_and_isolated_unit_gate(tmp_path):
    from machinepilot.config import ConfigError
    import pytest
    with pytest.raises(ConfigError, match='隔离'):
        deployment.install(Layout.resolve(tmp_path))
