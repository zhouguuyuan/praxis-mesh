import copy

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from machinepilot.api.server import create_app
from machinepilot.core.application import Application
from machinepilot.core.models import Schedule
from machinepilot.layout import Layout


@pytest.mark.parametrize('value', [
    pytest.param({'trigger': 'cron', 'cron': '* * *'}, id='too-few-cron-fields'),
    pytest.param({'trigger': 'cron', 'cron': '0 * * * * *'}, id='six-cron-fields'),
    pytest.param({'trigger': 'cron', 'cron': '61 * * * *'}, id='minute-out-of-range'),
    pytest.param({'trigger': 'cron', 'cron': '0 3 * 13 *'}, id='month-out-of-range'),
    pytest.param({'trigger': 'cron', 'cron': '0 3 * * someday'}, id='unknown-weekday'),
    pytest.param({'trigger': 'interval', 'timezone': 'Not/A_Real_Zone'}, id='unknown-timezone'),
    pytest.param({'timezone': ''}, id='empty-timezone'),
    pytest.param({'timezone': '../UTC'}, id='invalid-timezone-path'),
    pytest.param({'trigger': 'anomaly'}, id='missing-anomaly-source'),
    pytest.param({'trigger': 'anomaly', 'event_source': ' '}, id='blank-anomaly-source'),
    pytest.param({'trigger': 'anomaly', 'event_source': 'source with spaces'}, id='invalid-anomaly-source-id'),
    pytest.param({'owner': 'systemd', 'unit': ' '}, id='blank-systemd-unit'),
])
def test_invalid_schedule_is_rejected_before_persistence(value):
    with pytest.raises(ValidationError):
        Schedule.model_validate(value)


@pytest.mark.parametrize('value', [
    {},
    {'owner': 'daemon', 'trigger': 'cron', 'cron': '0 3 * * mon-fri', 'timezone': 'UTC'},
    {'owner': 'daemon', 'trigger': 'cron', 'cron': '0 3 * * sun', 'timezone': 'Asia/Shanghai'},
    {'owner': 'daemon', 'trigger': 'interval', 'interval_seconds': 60, 'timezone': 'local'},
    {'owner': 'daemon', 'trigger': 'anomaly', 'event_source': 'host'},
    {'owner': 'systemd', 'unit': 'fixture.timer'},
])
def test_valid_schedule_round_trip(value):
    schedule = Schedule.model_validate(value)
    assert Schedule.model_validate(schedule.model_dump(mode='json')) == schedule


def test_validation_details_do_not_echo_rejected_permission_input(tmp_path):
    service = Application(Layout.resolve(tmp_path / 'control'))
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        token = client.get('/api/session').json()['csrf_token']
        response = client.post('/api/resources',
                               headers={'Origin': 'http://127.0.0.1', 'X-Mach-CSRF': token},
                               json={'resource': {'id': 'host', 'name': 'fixture', 'plugin': 'smart-health',
                                                  'permissions': {'write': 'fixture-sensitive-input'}}})
        assert response.status_code == 422, response.text
        assert 'body.resource.permissions.write' in response.json()['details']
        assert 'fixture-sensitive-input' not in response.text


def test_invalid_schedule_update_preserves_saved_revision_and_can_be_corrected(tmp_path):
    service = Application(Layout.resolve(tmp_path / 'control'))
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        token = client.get('/api/session').json()['csrf_token']
        headers = {'Origin': 'http://127.0.0.1', 'X-Mach-CSRF': token}
        value = {'id': 'host', 'name': '调度校验', 'plugin': 'smart-health',
                 'schedule': {'owner': 'daemon', 'trigger': 'cron', 'cron': '61 * * * *'}}
        rejected = client.post('/api/resources', headers=headers, json={'resource': value})
        assert rejected.status_code == 422, rejected.text
        assert 'body.resource.schedule' in rejected.json()['details']
        assert 'Cron' in rejected.json()['details']
        assert '调度校验' not in rejected.json()['details']
        assert not service.registry.filename('host').exists()
        value['schedule']['cron'] = '0 3 * * sun'
        created = client.post('/api/resources', headers=headers, json={'resource': value})
        assert created.status_code == 200, created.text
        saved = created.json()
        assert saved['enabled'] is False
        path = service.registry.filename('host')
        before = path.read_bytes()
        invalid = copy.deepcopy(saved)
        invalid['schedule']['timezone'] = 'Not/A_Real_Zone'
        rejected = client.post('/api/resource/host/save', headers=headers,
                               json={'resource': invalid, 'revision': saved['revision']})
        assert rejected.status_code == 422, rejected.text
        assert path.read_bytes() == before
        corrected = copy.deepcopy(saved)
        corrected['schedule']['timezone'] = 'UTC'
        updated = client.post('/api/resource/host/save', headers=headers,
                              json={'resource': corrected, 'revision': saved['revision']})
        assert updated.status_code == 200, updated.text
        assert updated.json()['revision'] == saved['revision'] + 1
        assert updated.json()['schedule']['timezone'] == 'UTC'
