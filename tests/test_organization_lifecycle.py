"""Actual persistent Agent creation/recovery without installed configuration reads or external models."""
from concurrent.futures import ThreadPoolExecutor
import sys
import threading
import time

import pytest

from praxismesh.organization_lifecycle import OrganizationLifecycle
from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.runtime.process import RuntimeEvent
from praxismesh.sdk import Platform


@pytest.fixture
def setup(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="fixture"\n')
    with Platform(tmp_path / "data") as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        organization = platform.organization.create("Research", workspace_id=workspace.id)
        role = platform.organization.create_role(organization.id, "Research", requirements=("python",))
        yield platform, workspace, organization, role, project


def task(platform, workspace, role, goal="Verify existing deliverables", **options):
    return platform.organization.create_task(role.id, workspace.id, goal, ("Goal verified",), **options)


def test_new_project_creates_one_minimal_organization_but_no_work(tmp_path):
    project = tmp_path / "fresh"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="fresh"\n')
    with Platform(tmp_path / "data") as platform:
        lifecycle = OrganizationLifecycle(platform)
        first = lifecycle.start(project, "fixture")
        second = lifecycle.start(project, "fixture")
        assert first.agent.organization_id == second.agent.organization_id
        assert first.agent.id != second.agent.id
        assert first.agent.work_status == "idle" and first.appointment is first.execution is None
        assert first.reason == "no_ready_work"
        organization = platform.organization.get(first.agent.organization_id)
        assert organization.kind == "temporary"
        assert [role.name for role in platform.organization.roles(organization.id)] == ["Generalist"]
        assert platform.tasks.list(first.agent.workspace_id) == []
        assert list(project.iterdir()) == [project / "pyproject.toml"]


def test_start_prioritizes_human_target_and_never_uses_unqualified_agent(setup):
    platform, workspace, organization, role, project = setup
    low = task(platform, workspace, role, "Explicit human selection", priority=-10)
    high = task(platform, workspace, role, "Higher queue priority", priority=100)
    lifecycle = OrganizationLifecycle(platform)
    unqualified = lifecycle.start(project, "fixture", capabilities=("shell",))
    assert unqualified.reason == "no_ready_work" and unqualified.execution is None
    selected = lifecycle.start(project, "fixture", capabilities=("python",), human_task_id=low.id)
    assert selected.execution.task_id == low.id
    assert selected.appointment.role_id == role.id
    assert platform.tasks.get(high.id).status == "ready"
    assert platform.tasks.runs(low.id) == []
    # Responsibility matching/current appointments do not authorize model execution.
    with pytest.raises(PermissionError, match="execute=True"):
        lifecycle.work_once(selected)
    assert platform.tasks.runs(low.id) == []
    with pytest.raises(ValueError, match="lacks capabilities"):
        lifecycle.start(project, "fixture", capabilities=(), human_task_id=high.id)


def test_ambiguous_organization_requires_explicit_selection_before_register(setup):
    platform, workspace, organization, role, project = setup
    second = platform.organization.create("Second organization", workspace_id=workspace.id)
    lifecycle = OrganizationLifecycle(platform)
    with pytest.raises(ValueError, match="multiple organizations"):
        lifecycle.start(project, "fixture")
    assert platform.organization.agents(organization.id) == []
    assert platform.organization.agents(second.id) == []
    selected = lifecycle.start(project, "fixture", org_id=second.id)
    assert selected.agent.organization_id == second.id
    assert selected.execution is None


def test_lifecycle_tick_does_not_fabricate_heartbeat_and_recovery_inherits_checkpoint(setup):
    platform, workspace, organization, role, project = setup
    now = [1000.0]
    platform.organization.clock = lambda: now[0]
    work = task(platform, workspace, role)
    lifecycle = OrganizationLifecycle(platform)
    selected = lifecycle.start(project, "fixture", capabilities=("python",))
    platform.organization.checkpoint(selected.execution.id, selected.appointment.token,
                                     {"artifacts": ["partial.txt"], "pending": ["Verification"]})
    original_expiry = selected.appointment.expires_at
    now[0] += 10
    assert lifecycle.tick()["expired"] == 0
    assert platform.organization.get_appointment(selected.appointment.id).expires_at == original_expiry
    now[0] = original_expiry + 1
    assert lifecycle.tick()["expired"] == 1
    assert platform.tasks.get(work.id).status == "interrupted"
    assert platform.organization.get_agent(selected.agent.id).lifecycle == "lost"
    recovered = lifecycle.recover(selected.agent.id)
    assert recovered.agent.id == selected.agent.id
    assert recovered.agent.incarnation == selected.agent.incarnation + 1
    assert recovered.execution.task_id == work.id
    assert recovered.execution.checkpoint["artifacts"] == ["partial.txt"]
    assert recovered.appointment.token > selected.appointment.token
    assert platform.tasks.runs(work.id) == []
    with pytest.raises(PermissionError):
        platform.organization.checkpoint(selected.execution.id, selected.appointment.token, {"old": True})


def test_runtime_observation_uses_bound_run_and_keeps_work_separate_from_task(setup):
    platform, workspace, organization, role, project = setup
    work = task(platform, workspace, role)
    lifecycle = OrganizationLifecycle(platform)
    selected = lifecycle.start(project, "fixture", capabilities=("python",))
    run = platform.tasks.create_run(work.id, "fixture", execution_id=selected.execution.id,
                                    token=selected.appointment.token)
    expiry = selected.appointment.expires_at
    event = RuntimeEvent("tool.started", {"name": "shell"}, timestamp=time.time())
    observed = lifecycle.observe(run.id, event)
    assert observed["work_status"] == "waiting"
    assert platform.organization.get_agent(selected.agent.id).lifecycle == "alive"
    assert lifecycle.observe(run.id, event)["reason"] == "stale_event"
    assert platform.organization.get_appointment(selected.appointment.id).expires_at == expiry
    needs_input = RuntimeEvent("runtime.needs_input", {"reason": "native_approval"}, timestamp=time.time())
    platform.organization.pulse(selected.agent.id)
    assert lifecycle.observe(run.id, needs_input)["work_status"] == "needs_input"
    ended = RuntimeEvent("agent.turn_ended", {"result": "done"}, timestamp=time.time())
    lifecycle.observe(run.id, ended)
    assert platform.tasks.get(work.id).status == "running"
    assert platform.tasks.get_run(run.id).status == "pending"
    with pytest.raises(ValueError, match="RuntimeEvent"):
        lifecycle.observe(run.id, {"kind": "runtime.started"})
    with pytest.raises(ValueError, match="bound"):
        lifecycle.observe("invented-run", RuntimeEvent("runtime.started", timestamp=time.time()))
    assert not lifecycle.tick([(run.id, RuntimeEvent("terminal.output", {"data": "done"}, time.time()))])["observations"][0]["observed"]


def test_explicit_work_once_runs_a_real_local_fixture_process(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="fixture"\n')
    executable = tmp_path / "fixture-cli"
    executable.write_text('#!' + sys.executable + '\nimport sys,json,pathlib\n'
                          'prompt=sys.stdin.read()\n'
                          'pathlib.Path("delivered.txt").write_text("Actual local subprocess deliverable")\n'
                          'print(json.dumps({"type":"result","subtype":"success","is_error":False,"result":"done"}))\n')
    executable.chmod(0o700)
    factory = lambda name, home, **options: ClaudeCodeRuntime(home, executable=str(executable))
    with Platform(tmp_path / "data", runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(project)
        organization = platform.organization.create("fixture", workspace_id=workspace.id)
        role = platform.organization.create_role(organization.id, "Generalist")
        work = task(platform, workspace, role)
        lifecycle = OrganizationLifecycle(platform)
        selected = lifecycle.start(project, "claude-code")
        assert not (project / "delivered.txt").exists()
        run = lifecycle.work_once(selected, execute=True)
        assert run.status == "succeeded"
        assert (project / "delivered.txt").read_text() == "Actual local subprocess deliverable"
        # Role execution retains responsibility until explicit acceptance; synthetic receipts do not mark organization tasks Done.
        assert platform.tasks.get(work.id).status == "running"
        saved = platform.organization.get_execution(selected.execution.id)
        assert saved.run_id == run.id and saved.checkpoint["runtime_result"]["receipt"]["subtype"] == "success"
        platform.organization.finish(selected.execution.id, selected.execution.token, "done",
                                      {"Goal verified": "delivered.txt was read and contains the actual local subprocess deliverable"})
        assert platform.tasks.get(work.id).status == "done"


def test_two_initial_startups_do_not_create_ambiguous_auto_organizations(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="fixture"\n')
    home = tmp_path / "data"
    barrier = threading.Barrier(2)

    def enter():
        with Platform(home) as platform:
            barrier.wait(timeout=10)
            return OrganizationLifecycle(platform).start(project, "fixture").agent.organization_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(enter) for _ in range(2)]
        organizations = [future.result(timeout=15) for future in futures]
    assert len(set(organizations)) == 1
    with Platform(home) as platform:
        assert len(platform.organization.list()) == 1
        assert len(platform.organization.agents(organizations[0])) == 2
