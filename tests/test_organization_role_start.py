"""OrganizationLifecycle.start explicit human_role_id and actual CLI/API consumption."""
import json

import pytest
from fastapi.testclient import TestClient

from praxismesh.cli import main
from praxismesh.organization_lifecycle import OrganizationLifecycle
from praxismesh.sdk import Platform
from praxismesh.server import create_app

TOKEN = "organization-role-start-test"
HEADERS = {"Authorization": "Bearer " + TOKEN}


@pytest.fixture
def setup(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="fixture"\n', encoding="utf-8")
    with Platform(tmp_path / "data") as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        organization = platform.organization.create("Development organization", workspace_id=workspace.id)
        role_a = platform.organization.create_role(organization.id, "Backend", requirements=("python",))
        role_b = platform.organization.create_role(organization.id, "Frontend")
        yield platform, workspace, organization, role_a, role_b, project, tmp_path


def _task(platform, workspace, role, goal="Deliver explicit artifact", **options):
    return platform.organization.create_task(role.id, workspace.id, goal, ("Artifact verified",), **options)


def test_explicit_role_with_empty_queue_acquires_appointment_and_stays_on_role(setup):
    platform, workspace, organization, role_a, role_b, project, _ = setup
    # Another Role has ready work; explicitly selecting empty role_a must not silently switch.
    _task(platform, workspace, role_b, "Other Role task")
    lifecycle = OrganizationLifecycle(platform)

    result = lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                             human_role_id=role_a.id)

    assert result.appointment is not None
    assert result.appointment.role_id == role_a.id
    assert result.appointment.status == "active"
    assert result.execution is None
    assert result.reason == "no_ready_work"
    assert result.agent.work_status == "idle"
    with pytest.raises(PermissionError, match="execute=True"):
        lifecycle.work_once(result)


def test_explicit_role_claims_by_priority_only_within_selected_role(setup):
    platform, workspace, organization, role_a, role_b, project, _ = setup
    _task(platform, workspace, role_b, "Higher priority in another Role", human=True, priority=999)
    low = _task(platform, workspace, role_a, "Low priority", priority=1)
    high = _task(platform, workspace, role_a, "High priority", priority=50)
    human_marked = _task(platform, workspace, role_a, "Human marked", human=True, priority=-10)
    lifecycle = OrganizationLifecycle(platform)

    result = lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                             human_role_id=role_a.id)

    assert result.reason == "claimed"
    assert result.appointment.role_id == role_a.id
    assert result.execution is not None
    assert result.execution.task_id == human_marked.id
    assert platform.tasks.get(high.id).status == "ready"
    assert platform.tasks.get(low.id).status == "ready"


def test_occupied_explicit_role_does_not_switch_to_other_role(setup):
    platform, workspace, organization, role_a, role_b, project, _ = setup
    _task(platform, workspace, role_b, "Other Role has available seats/work")
    lifecycle = OrganizationLifecycle(platform)

    first = lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                            human_role_id=role_a.id)
    assert first.appointment is not None and first.appointment.role_id == role_a.id

    second = lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                             human_role_id=role_a.id)
    assert second.appointment is None
    assert second.execution is None
    assert second.reason == "roles_unavailable"


def test_mismatched_task_and_role_rejected_before_register_and_matching_pair_claims(setup):
    platform, workspace, organization, role_a, role_b, project, _ = setup
    task_a_low = _task(platform, workspace, role_a, "Specified task", priority=-5)
    task_a_high = _task(platform, workspace, role_a, "Higher-priority task", priority=100)
    task_b = _task(platform, workspace, role_b, "Role B’s task")
    lifecycle = OrganizationLifecycle(platform)

    with pytest.raises(ValueError, match="outside the selected responsibility"):
        lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                        human_role_id=role_a.id, human_task_id=task_b.id)
    assert platform.organization.agents(organization.id) == []

    selected = lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                               human_role_id=role_a.id, human_task_id=task_a_low.id)
    assert selected.appointment.role_id == role_a.id
    assert selected.execution.task_id == task_a_low.id
    assert platform.tasks.get(task_a_high.id).status == "ready"


def test_insufficient_capabilities_cross_org_and_archived_role_rejected_before_register(setup):
    platform, workspace, organization, role_a, _role_b, project, _ = setup
    other_org = platform.organization.create("Other organization", workspace_id=workspace.id)
    other_role = platform.organization.create_role(other_org.id, "OtherRole")
    archived_role = platform.organization.create_role(organization.id, "ArchivedRole")
    platform.organization.archive_role(archived_role.id)
    lifecycle = OrganizationLifecycle(platform)

    with pytest.raises(ValueError, match="lacks capabilities"):
        lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("shell",),
                        human_role_id=role_a.id)
    with pytest.raises(ValueError, match="outside the current organization"):
        lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                        human_role_id=other_role.id)
    with pytest.raises(ValueError, match="archived"):
        lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                        human_role_id=archived_role.id)
    with pytest.raises(ValueError, match="does not exist"):
        lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                        human_role_id="role-missing")

    assert platform.organization.agents(organization.id) == []
    assert platform.organization.agents(other_org.id) == []


def test_start_reaps_expired_running_lease_for_takeover(setup):
    platform, workspace, organization, role_a, _, project, _ = setup
    now = [1000.0]
    platform.organization.clock = lambda: now[0]
    work = _task(platform, workspace, role_a, "Task requiring takeover after lease expiry")
    lifecycle = OrganizationLifecycle(platform)

    first = lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                            human_role_id=role_a.id)
    assert first.execution.task_id == work.id
    assert platform.tasks.get(work.id).status == "running"

    # Advance beyond lease/heartbeat expiry without manual reap/tick.
    now[0] = first.appointment.expires_at + 1.0
    second = lifecycle.start(project, "fixture", org_id=organization.id, capabilities=("python",),
                             human_role_id=role_a.id)

    assert second.agent.id != first.agent.id
    assert second.appointment is not None and second.appointment.role_id == role_a.id
    assert second.execution is not None and second.execution.task_id == work.id
    assert second.reason == "claimed"
    assert platform.organization.get_appointment(first.appointment.id).status == "expired"
    assert platform.organization.get_execution(first.execution.id).status == "interrupted"


def test_cli_lifecycle_start_with_role_id(tmp_path, capsys):
    home = tmp_path / "state"
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="fixture"\n', encoding="utf-8")

    def invoke(*arguments, expected=0):
        code = main(["--data-home", str(home), *map(str, arguments)])
        captured = capsys.readouterr()
        assert code == expected, captured.err or captured.out
        return json.loads(captured.out) if expected == 0 else json.loads(captured.err)

    workspace = invoke("workspace", "attach", project, "--kind", "persistent")
    org = invoke("org", "create", "CLI organization", "--workspace-id", workspace["id"])
    role_a = invoke("org", "role", "create", org["id"], "RoleA", "--requirement", "python")
    role_b = invoke("org", "role", "create", org["id"], "RoleB")
    invoke("org", "task", "create", role_b["id"], workspace["id"], "Role B task", "--accept", "ok")

    empty_start = invoke("org", "lifecycle", "start", str(project), "fixture",
                         "--organization-id", org["id"], "--role-id", role_a["id"], "--capability", "python")
    assert empty_start["appointment"]["role_id"] == role_a["id"]
    assert empty_start["execution"] is None
    assert empty_start["reason"] == "no_ready_work"

    # Release this appointment, create Role A work and verify --role-id claiming.
    invoke("org", "appointment", "release", empty_start["appointment"]["id"], empty_start["appointment"]["token"])
    task_a = invoke("org", "task", "create", role_a["id"], workspace["id"], "Role A task", "--accept", "ok")
    claimed = invoke("org", "lifecycle", "start", str(project), "fixture",
                     "--organization-id", org["id"], "--role-id", role_a["id"], "--capability", "python")
    assert claimed["appointment"]["role_id"] == role_a["id"]
    assert claimed["execution"]["task_id"] == task_a["id"]
    assert claimed["reason"] == "claimed"


def test_api_lifecycle_start_with_human_role_id(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="fixture"\n', encoding="utf-8")

    with TestClient(create_app(tmp_path / "state", token=TOKEN), base_url="http://127.0.0.1:8765",
                    headers=HEADERS) as client:
        workspace = client.post("/api/workspaces", json={"path": str(project), "kind": "persistent"}).json()
        org = client.post("/api/organizations", json={"name": "API organization", "workspace_id": workspace["id"]}).json()
        role_a = client.post(f"/api/organizations/{org['id']}/roles",
                             json={"name": "RoleA", "requirements": ["python"]}).json()
        role_b = client.post(f"/api/organizations/{org['id']}/roles", json={"name": "RoleB"}).json()
        client.post(f"/api/roles/{role_b['id']}/tasks",
                    json={"workspace_id": workspace["id"], "goal": "Role B task", "acceptance": ["ok"]})

        # Insufficient capabilities reject before Agent registration.
        bad = client.post("/api/organization-lifecycle/start", json={
            "cwd": str(project), "runtime": "fixture", "org_id": org["id"],
            "human_role_id": role_a["id"], "capabilities": [],
        })
        assert bad.status_code == 400
        assert client.get(f"/api/organizations/{org['id']}/snapshot").json()["agents"] == []

        empty_resp = client.post("/api/organization-lifecycle/start", json={
            "cwd": str(project), "runtime": "fixture", "org_id": org["id"],
            "human_role_id": role_a["id"], "capabilities": ["python"],
        })
        assert empty_resp.status_code == 201, empty_resp.text
        empty_data = empty_resp.json()
        assert empty_data["appointment"]["role_id"] == role_a["id"]
        assert empty_data["execution"] is None
        assert empty_data["reason"] == "no_ready_work"

        # Release, create Role A task and claim through the same API route.
        client.post(f"/api/appointments/{empty_data['appointment']['id']}/release",
                    json={"token": empty_data["appointment"]["token"]})
        task_a = client.post(f"/api/roles/{role_a['id']}/tasks",
                             json={"workspace_id": workspace["id"], "goal": "Role A task", "acceptance": ["ok"]}).json()
        claimed_resp = client.post("/api/organization-lifecycle/start", json={
            "cwd": str(project), "runtime": "fixture", "org_id": org["id"],
            "human_role_id": role_a["id"], "capabilities": ["python"],
        })
        assert claimed_resp.status_code == 201, claimed_resp.text
        claimed_data = claimed_resp.json()
        assert claimed_data["appointment"]["role_id"] == role_a["id"]
        assert claimed_data["execution"]["task_id"] == task_a["id"]
        assert claimed_data["reason"] == "claimed"
