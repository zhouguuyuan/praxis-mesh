from fastapi.testclient import TestClient

from praxismesh import resource_budget
from praxismesh.sdk import Platform
from praxismesh.server import create_app

TOKEN = 'workbench-test-only-token'
AUTH = {'Authorization': f'Bearer {TOKEN}'}


def test_resources_are_private_and_preserve_unknown(tmp_path, monkeypatch):
    pool = tmp_path / 'empty'
    monkeypatch.setattr(resource_budget, 'default_state_dir', lambda: pool)
    app = create_app(tmp_path / 'state', token=TOKEN)
    url = '/api/system/resources'
    with TestClient(app, base_url='http://127.0.0.1') as client:
        assert client.get(url).status_code == 401
        result = client.get(url, headers=AUTH)
        assert result.headers['cache-control'] == 'no-store'
        assert result.json()['leases'] == 0
        assert not pool.exists()
        sample = resource_budget.snapshot(pool, dict)
        sample['active_leases'] = [{'pid': 1, 'label': 'private-job'}]
        sample['errors'].append('private-path')
        monkeypatch.setattr(resource_budget, 'snapshot', lambda root: sample)
        result = client.get(url, headers=AUTH)
        assert result.json()['status'] == 'UNKNOWN'
        assert result.json()['cpu_available'] is None
        assert result.json()['leases'] is None
        assert 'private-' not in result.text


def test_recent_runs_are_scoped_and_bounded(tmp_path):
    home = tmp_path / 'state'
    with Platform(home) as service:
        for name in ('alpha', 'beta'):
            root = tmp_path / name
            root.mkdir()
            space = service.workspaces.attach(root)
            for i in range(21 if name == 'beta' else 1):
                task = service.tasks.create(space.id, 'private-goal', acceptance=('ok',))
                service.tasks.create_run(task.id, name)
    with TestClient(create_app(home, token=TOKEN), base_url='http://127.0.0.1') as client:
        url = f'/api/workspaces/{space.id}/runs'
        assert client.get(url).status_code == 401
        result = client.get(url, headers=AUTH)
        rows = result.json()['runs']
        assert len(rows) == 20
        assert all(row['runtime'] == 'beta' for row in rows)
        assert set(rows[0]) == {'id', 'task_id', 'runtime', 'status', 'created_at'}
        assert rows == sorted(rows, key=lambda r: (r['created_at'], r['id']), reverse=True)
        missing = client.get('/api/workspaces/missing/runs', headers=AUTH)
        assert missing.status_code == 400
        assert missing.json() == client.get('/api/tasks?workspace_id=missing', headers=AUTH).json()
