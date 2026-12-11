"""原生 Session 属于具体 Runtime；身份和任务连续性不代表会话可以跨客户端恢复。"""
import sys
from pathlib import Path

import pytest

from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.mark.parametrize("organization_owned", [False, True], ids=["legacy-task", "role-task"])
def test_session_from_another_runtime_is_rejected_before_adapter_creation(tmp_path, organization_owned):
    project = tmp_path / "project"
    project.mkdir()
    native = tmp_path / "native"
    native.write_text(
        "#!" + sys.executable + "\nimport json,sys\n"
        "sys.stdin.read()\n"
        'print(json.dumps({"type":"result","subtype":"error_during_execution",'
        '"is_error":True,"session_id":"original-session","errors":["model unavailable"]}))\n'
        "sys.exit(7)\n",
        encoding="utf-8",
    )
    native.chmod(0o700)
    created = []

    def factory(name, home, **options):
        created.append(name)
        return ClaudeCodeRuntime(home, executable=str(native))

    with Platform(tmp_path / "state", runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        if organization_owned:
            org = service.create("会话归属", workspace_id=workspace.id)
            role = service.create_role(org.id, "交付")
            agent = service.register(org.id, workspace.id, "claude-code")
            appointment = service.acquire(agent.id, role.id)
            task = service.create_task(role.id, workspace.id, "保留任务并更换 Runtime", ("成果已验证",))
            execution = service.claim(appointment.id, appointment.token, task.id)
            first = platform.run_execution(execution.id, appointment.token)
            service.replace_model(agent.id, "explicit-model", runtime="codex")
            service.requeue(task.id, reason="已确认原生进程退出，显式更换客户端")
            successor = service.claim(appointment.id, appointment.token, task.id)
        else:
            task = platform.tasks.create(workspace.id, "不能跨 Runtime 恢复 Session", acceptance=("成果已验证",))
            first = platform.run(task.id, "claude-code")
        assert first.status == "failed" and first.session_id == "original-session"
        assert created == ["claude-code"]

        with pytest.raises(PermissionError, match="Runtime"):
            if organization_owned:
                platform.run_execution(successor.id, appointment.token, session_id=first.session_id)
            else:
                platform.run(task.id, "codex", session_id=first.session_id)

        assert created == ["claude-code"]
        assert [run.id for run in platform.tasks.runs(task.id)] == [first.id]
        if organization_owned:
            assert service.get_agent(agent.id).runtime == "codex"
            assert platform.tasks.get(task.id).owner_role_id == role.id
            assert service.get_execution(successor.id).run_id is None
            assert successor.checkpoint["run_id"] == first.id


def test_same_runtime_resume_uses_persisted_session_after_restart(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    native = tmp_path / "native"
    native.write_text(
        "#!" + sys.executable + "\nimport json,sys\nfrom pathlib import Path\n"
        "sys.stdin.read()\n"
        'assert "--resume=original-session" in sys.argv\n'
        'Path("result.txt").write_text("preserved session")\n'
        'print(json.dumps({"type":"result","subtype":"success","is_error":False,'
        '"result":"done","session_id":"original-session"}))\n',
        encoding="utf-8",
    )
    native.chmod(0o700)
    home = tmp_path / "state"
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "恢复已登记会话", acceptance=("成果已验证",))
        previous = platform.tasks.create_run(task.id, "claude-code")
        platform.tasks.finish_run(previous.id, "unknown", {}, 0, "original-session")
        # 同一 Task 的另一 Runtime 可以有相同的局部 Session ID，不改变前者归属。
        other = platform.tasks.create_run(task.id, "codex")
        platform.tasks.finish_run(other.id, "unknown", {}, 0, "original-session")

    with Platform(home, runtime_factory=lambda name, state: ClaudeCodeRuntime(state, executable=str(native))) as platform:
        run = platform.run(task.id, "claude-code", session_id="original-session")
        assert run.status == "succeeded"
        assert (Path(project) / "result.txt").read_text() == "preserved session"
        assert platform.tasks.get(task.id).status == "awaiting_acceptance"
        assert len(platform.tasks.runs(task.id)) == 3
