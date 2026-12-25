"""子 Agent 调度契约：真实临时 Platform/SQLite 与合成子进程，不连接模型服务。"""
import sys

import pytest

from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.fixture
def setup(tmp_path, monkeypatch):
    from praxismesh import compute, plugin_targets

    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setenv("PRAXISMESH_RESOURCE_STATE_DIR", str(tmp_path / "resource-pool"))
    monkeypatch.setattr(compute, "_host_resources", lambda: {
        "mem_available_mb": 8192, "swap_used_pct": 0, "cpu_busy_units": 0,
    })
    monkeypatch.setattr(plugin_targets, "describe", lambda manager, name: {
        "default_pool": {"targets": ["small-slot"]},
        "targets": [
            {"id": "small-slot", "available": True, "capabilities": [], "super_member": False},
            {"id": "large-slot", "available": True, "capabilities": [], "super_member": True},
        ],
    })
    script = tmp_path / "synthetic-child.py"
    script.write_text('''
import json, sys
from pathlib import Path
prompt = sys.stdin.read()
tag = "alpha" if "生成 alpha.txt" in prompt else "beta" if "生成 beta.txt" in prompt else "once"
if "fail-me" in prompt:
    print(json.dumps({"type": "result", "subtype": "error", "is_error": True, "result": "failed"}))
    sys.exit(1)
Path("child-prompt-" + tag + ".txt").write_text(prompt)
Path(tag + ".txt").write_text(tag)
Path(tag + ".model").write_text(sys.argv[1])
print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "done"}))
''')
    factory_calls = []

    class SyntheticRuntime(ClaudeCodeRuntime):
        def command(self, request):
            return [sys.executable, "-I", str(script), request.model or "<none>"]

    def factory(name, home, **options):
        factory_calls.append((name, options.copy()))
        return SyntheticRuntime(home, executable=sys.executable)

    with Platform(tmp_path / "state", runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        organization = platform.organization.create("fixture", workspace_id=workspace.id)
        yield platform, workspace, organization, project, factory_calls


def _parent(platform, workspace, organization, *, role_name="Implementation"):
    role = platform.organization.create_role(organization.id, role_name)
    task = platform.organization.create_task(
        role.id, workspace.id, "协调两个独立叶子交付", ("两个产物均已验收",),
        constraints=("不可触碰父任务其他文件",),
    )
    agent = platform.organization.register(
        organization.id, workspace.id, "orchestra", model="large-slot"
    )
    appointment = platform.organization.acquire(agent.id, role.id)
    execution = platform.organization.claim(appointment.id, appointment.token, task.id)
    return task, appointment, execution


def test_dispatch_runs_leaf_tasks_without_promoting_parent(setup):
    platform, workspace, organization, project, factory_calls = setup
    parent, appointment, execution = _parent(platform, workspace, organization)

    first = platform.dispatch_sub(
        execution.id, appointment.token, key="leaf-a", goal="生成 alpha.txt",
        acceptance=("alpha.txt 内容为 alpha",), context="只处理 alpha",
    )
    second = platform.dispatch_sub(
        execution.id, appointment.token, key="leaf-b", goal="生成 beta.txt",
        acceptance=("beta.txt 内容为 beta",), context="只处理 beta",
    )

    assert first.status == second.status == "succeeded"
    assert first.id != second.id
    assert (project / "alpha.txt").read_text() == "alpha"
    assert (project / "beta.txt").read_text() == "beta"
    assert (project / "alpha.model").read_text() == "<none>"
    assert (project / "beta.model").read_text() == "<none>"
    rows = platform.subtasks(execution.id, appointment.token)
    assert [(row["key"], row["goal"], row["acceptance"], row["status"], row["run_id"])
            for row in rows] == [
        ("leaf-a", "生成 alpha.txt", ["alpha.txt 内容为 alpha"], "succeeded", first.id),
        ("leaf-b", "生成 beta.txt", ["beta.txt 内容为 beta"], "succeeded", second.id),
    ]
    assert platform.tasks.get(parent.id).status == "running"
    assert all(name == "orchestra" and options.get("sub_only") is True
               for name, options in factory_calls)
    assert all(options.get("model") is None for _, options in factory_calls)
    alpha_prompt = (project / "child-prompt-alpha.txt").read_text()
    beta_prompt = (project / "child-prompt-beta.txt").read_text()
    for prompt, own_goal, other_goal in (
        (alpha_prompt, "生成 alpha.txt", "生成 beta.txt"),
        (beta_prompt, "生成 beta.txt", "生成 alpha.txt"),
    ):
        assert own_goal in prompt
        assert other_goal not in prompt
        assert "不可触碰父任务其他文件" in prompt
        assert "协调两个独立叶子交付" not in prompt

    assert platform.tasks.get(parent.id).status == "running"
    from praxismesh.organization_usage import _collect
    usage = _collect(platform.organization, organization.id)
    leaf_receipts = [row for row in usage if row["source"] == "subtask_run"]
    assert {row["run_id"] for row in leaf_receipts} == {first.id, second.id}
    assert all(row["execution_id"] == execution.id and row["agent_id"] == execution.agent_id
               and row["role_id"] == appointment.role_id for row in leaf_receipts)
    evidence_a = {"alpha.txt 内容为 alpha": "已读回验证"}
    accepted = platform.accept_sub(execution.id, appointment.token, "leaf-a", evidence_a)
    assert platform.accept_sub(execution.id, appointment.token, "leaf-a", evidence_a) == accepted
    assert platform.tasks.get(parent.id).status == "running"
    platform.accept_sub(execution.id, appointment.token, "leaf-b", {"beta.txt 内容为 beta": "已读回验证"})
    assert platform.tasks.get(parent.id).status != "done"
    finished = platform.organization.finish(
        execution.id, appointment.token, "done", {"两个产物均已验收": "两个叶子均已逐项验收"}
    )
    assert finished.status == "done" and platform.tasks.get(parent.id).status == "done"


def test_explicit_sub_must_be_in_default_pool_and_duplicate_key_is_idempotent(setup):
    platform, workspace, organization, _project, factory_calls = setup
    parent, appointment, execution = _parent(platform, workspace, organization)
    with pytest.raises(ValueError):
        platform.dispatch_sub(
            execution.id, appointment.token, key="outside", goal="不可运行",
            acceptance=("拒绝",), sub="large-slot",
        )
    assert not factory_calls

    first = platform.dispatch_sub(
        execution.id, appointment.token, key="once", goal="生成 once.txt",
        acceptance=("once.txt 存在",), sub="small-slot",
    )
    again = platform.dispatch_sub(
        execution.id, appointment.token, key="once", goal="生成 once.txt",
        acceptance=("once.txt 存在",), sub="small-slot",
    )
    assert again.id == first.id
    assert len(factory_calls) == 1
    assert factory_calls[0][1].get("model") == "small-slot"
    assert factory_calls[0][1].get("sub_only") is True
    assert (_project / "once.model").read_text() == "small-slot"
    assert platform.tasks.get(parent.id).status == "running"


def test_planning_and_implementation_roles_are_scheduler_only(setup):
    platform, workspace, organization, project, factory_calls = setup
    for role_name in ("Implementation", "Planning"):
        parent, appointment, execution = _parent(
            platform, workspace, organization, role_name=role_name
        )
        with pytest.raises(PermissionError):
            platform.run_execution(execution.id, appointment.token)
        with pytest.raises(PermissionError):
            platform.run(parent.id, runtime="orchestra")
        assert not factory_calls
        assert not (project / "alpha.txt").exists()
        assert not (project / "beta.txt").exists()
        assert platform.tasks.get(parent.id).status == "running"


def test_stale_parent_token_cannot_dispatch_or_accept(setup):
    platform, workspace, organization, _project, factory_calls = setup
    parent, appointment, execution = _parent(platform, workspace, organization)
    with pytest.raises(PermissionError):
        platform.dispatch_sub(
            execution.id, appointment.token + 1, key="stale", goal="不能运行",
            acceptance=("拒绝",),
        )
    with pytest.raises(PermissionError):
        platform.accept_sub(execution.id, appointment.token + 1, "stale", "证据")
    assert not factory_calls
    assert platform.tasks.get(parent.id).status == "running"


def test_orchestra_parent_requires_accepted_current_leaf_and_exact_evidence(setup):
    platform, workspace, organization, _project, _factory_calls = setup
    parent, appointment, execution = _parent(platform, workspace, organization)
    with pytest.raises(ValueError, match="至少有一项"):
        platform.organization.finish(
            execution.id, appointment.token, "done", {"两个产物均已验收": "证据"}
        )
    platform.dispatch_sub(execution.id, appointment.token, key="one", goal="生成 alpha.txt",
                          acceptance=("alpha.txt 内容为 alpha",))
    with pytest.raises(ValueError, match="恰好覆盖"):
        platform.accept_sub(execution.id, appointment.token, "one", {"wrong": "证据"})
    with pytest.raises(ValueError, match="恰好覆盖"):
        platform.accept_sub(execution.id, appointment.token, "one", {"alpha.txt 内容为 alpha": " "})


def test_non_super_parent_is_rejected_before_leaf_runtime(setup):
    platform, workspace, organization, _project, factory_calls = setup
    role = platform.organization.create_role(organization.id, "Non-Super")
    task = platform.organization.create_task(role.id, workspace.id, "父任务", ("已完成",))
    agent = platform.organization.register(organization.id, workspace.id, "orchestra", model="small-slot")
    appointment = platform.organization.acquire(agent.id, role.id)
    execution = platform.organization.claim(appointment.id, appointment.token, task.id)
    with pytest.raises(PermissionError, match="super_member"):
        platform.dispatch_sub(execution.id, appointment.token, key="blocked", goal="不运行",
                              acceptance=("验收",))
    assert not factory_calls
    assert platform.subtasks(execution.id, appointment.token) == []


def test_failed_leaf_requires_new_replacement_and_parent_accepts_only_replacement(setup):
    platform, workspace, organization, _project, factory_calls = setup
    parent, appointment, execution = _parent(platform, workspace, organization)
    failed_run = platform.dispatch_sub(execution.id, appointment.token, key="bad", goal="fail-me",
                                       acceptance=("旧叶子已修复",))
    assert failed_run.status == "failed"
    failed = platform.subtasks(execution.id, appointment.token)[0]
    assert failed["status"] == "failed"
    assert platform.tasks.get(parent.id).status == "running"
    assert len(factory_calls) == 1
    with pytest.raises(ValueError, match="不能自动重放"):
        platform.dispatch_sub(execution.id, appointment.token, key="bad", goal="fail-me",
                              acceptance=("旧叶子已修复",))
    replacement = platform.dispatch_sub(
        execution.id, appointment.token, key="fixed", goal="生成 once.txt",
        acceptance=("新叶子已修复",), replaces="bad",
    )
    assert replacement.status == "succeeded"
    with pytest.raises(ValueError, match="至少有一项"):
        platform.organization.finish(execution.id, appointment.token, "done",
                                     {"两个产物均已验收": "父证据"})
    platform.accept_sub(execution.id, appointment.token, "fixed", {"新叶子已修复": "实际结果已验证"})
    assert platform.organization.finish(execution.id, appointment.token, "done",
                                        {"两个产物均已验收": "新叶子已验收"}).status == "done"


def test_run_execution_rejects_super_member_parent_too(setup):
    platform, workspace, organization, _project, factory_calls = setup
    parent, appointment, execution = _parent(platform, workspace, organization)
    with pytest.raises(PermissionError, match="dispatch_sub"):
        platform.run_execution(execution.id, appointment.token)
    assert not factory_calls


def test_lifecycle_rejects_non_super_before_registering_or_claiming(setup):
    platform, _workspace, organization, project, _factory_calls = setup
    with pytest.raises(PermissionError, match="Super member"):
        platform.organization_lifecycle.start(
            project, "orchestra", org_id=organization.id, model="small-slot"
        )
    assert platform.organization.agents(organization.id) == []
    assert platform.organization.store.connection.execute(
        "SELECT COUNT(*) FROM appointments"
    ).fetchone()[0] == 0
