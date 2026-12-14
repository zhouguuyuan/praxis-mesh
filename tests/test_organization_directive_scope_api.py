"""HTTP/CLI scope becomes the same persistent directive/execution constraint."""
import json

from fastapi.testclient import TestClient

from praxismesh.cli import main
from praxismesh.sdk import Platform
from praxismesh.server import create_app


def setup(tmp_path):
    home = tmp_path / 'state'
    with Platform(home) as platform:
        service = platform.organization
        roots = [tmp_path / name for name in ('a', 'b')]
        for root in roots:
            root.mkdir()
        workspaces = [platform.workspaces.attach(root) for root in roots]
        org = service.create('Directive entry scope', workspace_id=workspaces[0].id)
        service.link_workspace(org.id, workspaces[1].id)
        role = service.create_role(org.id, 'Generalist', capacity=2)
        tasks = [service.create_task(role.id, workspace.id, 'Inspect actual constraints', ['pass']) for workspace in workspaces]
    return home, org, role, workspaces, tasks


def verify_contexts(home, org, role, tasks, directive_id):
    with Platform(home) as platform:
        service = platform.organization
        for index, task in enumerate(tasks):
            agent = service.register(org.id, task.workspace_id, 'manual')
            lease = service.acquire(agent.id, role.id)
            execution = service.claim(lease.id, lease.token, task.id)
            built = service.build_context(execution.id, lease.token)
            assert [item['id'] for item in built['directives']] == ([directive_id] if index == 0 else [])
            service.release(lease.id, lease.token)


def test_http_persists_workspace_scope_and_refuses_scope_change(tmp_path):
    home, org, role, workspaces, tasks = setup(tmp_path)
    with TestClient(create_app(home, token='directive-local-test'),
                    base_url='http://127.0.0.1:8765',
                    headers={'Authorization': 'Bearer directive-local-test'}) as client:
        body = {'content': 'Applies only to this environment', 'request_id': 'http-scope', 'intent': 'directive',
                'role_id': role.id, 'workspace_id': workspaces[0].id}
        first = client.post(f'/api/organizations/{org.id}/intake', json=body)
        assert first.status_code == 201, first.text
        record = first.json()
        assert record['workspace_id'] == workspaces[0].id and record['status'] == 'active'
        duplicate = client.post(f'/api/organizations/{org.id}/intake', json=body)
        assert duplicate.status_code == 201 and duplicate.json()['id'] == record['id']
        changed = client.post(f"/api/directives/{record['id']}/resolve", json={
            'intent': 'directive', 'role_id': role.id, 'workspace_id': workspaces[1].id})
        assert changed.status_code == 400
        with Platform(home) as persisted:
            assert persisted.organization.get_directive(record['id'])['workspace_id'] == workspaces[0].id
    verify_contexts(home, org, role, tasks, record['id'])


def test_cli_intake_scope_survives_command_and_platform_restarts(tmp_path, capsys):
    home, org, role, workspaces, tasks = setup(tmp_path)
    arguments = ['--data-home', str(home), 'org', 'intake', org.id, 'CLI explicit scope',
                 '--request-id', 'cli-scope', '--intent', 'directive', '--role-id', role.id,
                 '--workspace-id', workspaces[0].id]
    assert main(arguments) == 0
    output = capsys.readouterr()
    assert not output.err
    record = json.loads(output.out)
    assert record['workspace_id'] == workspaces[0].id
    assert main(arguments) == 0
    replay = capsys.readouterr()
    assert json.loads(replay.out)['id'] == record['id']
    verify_contexts(home, org, role, tasks, record['id'])
