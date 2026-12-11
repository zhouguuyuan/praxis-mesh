"""严格单轮排期回归：纯函数正负控制及临时目录持久化，不启动模型或命令。"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.coop import agents, scheduling, workspace
from AgentOS.core import persistence, schema
from AgentOS.core.errors import AgentOSError
from AgentOS.missions.decomposition import tasks
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.missions.planning import planner
from AgentOS.missions.specifications.spec import MissionSpec


MISSION_ID = "AGOS-MIS-0001"


def task(number=1, *, status="OPEN", deps=(), role="domain-engineer", caps=(), files=()):
    return {
        "task_id": f"AGOS-TSK-{number:04d}", "goal": "实现一个可独立验证的改动",
        "owner": {"role": role, "agent": ""}, "status": status,
        "depends_on": list(deps), "required_capabilities": list(caps),
        "owned_files": list(files), "evidence": [], "history": [],
    }


def agent(number=1, *, role="DOMAIN_ENGINEER", caps=(), status="IDLE"):
    return {
        "agent_id": f"AGOS-AGT-{number:04d}", "name": f"执行者-{number}",
        "role": role, "capabilities": list(caps), "status": status,
    }


def plan(rows, pool=None, **kwargs):
    return scheduling.plan_ready_tasks(
        task_rows=rows, available_agents=[agent()] if pool is None else pool, **kwargs
    )


def selected(result):
    return [item["task_id"] for item in result["assignments"]]


def test_light_task_allows_exactly_one_child_without_fake_dispatch():
    result = plan([task(files=["src/order.py"])])
    assert selected(result) == ["AGOS-TSK-0001"]
    assert result["status"] == "PLANNED"
    assert result["assignments"][0]["status"] == "PLANNED"
    assert result["assignments"][0]["owned_files"] == ["src/order.py"]
    assert result["blocked"] == []


@pytest.mark.parametrize("upstream_status", ["OPEN", "BLOCKED"])
def test_dependency_not_done_cannot_enter_same_wave(upstream_status):
    rows = [task(status=upstream_status), task(2, deps=["AGOS-TSK-0001"])]
    result = plan(rows, [agent(), agent(2)])
    assert "AGOS-TSK-0002" not in selected(result)
    blocker = next(row for row in result["blocked"] if row["task_id"] == "AGOS-TSK-0002")
    assert blocker == {
        "task_id": "AGOS-TSK-0002", "reason": "dependency-not-done",
        "detail": ["AGOS-TSK-0001"],
    }


def test_only_done_dependencies_release_downstream():
    result = plan([task(status="DONE"), task(2, deps=["AGOS-TSK-0001"])])
    assert selected(result) == ["AGOS-TSK-0002"]


@pytest.mark.parametrize(
    "rows,message",
    [
        ([task(deps=["AGOS-TSK-0099"])], "依赖不存在"),
        ([task(deps=["AGOS-TSK-0001"])], "成环"),
        ([task(deps=["AGOS-TSK-0002"]), task(2, deps=["AGOS-TSK-0001"])], "成环"),
        ([task(status="DONE", deps=["AGOS-TSK-0002"]),
          task(2, status="DONE", deps=["AGOS-TSK-0001"])], "成环"),
        ([task(), task()], "重复"),
        ([task(status="READY")], "状态非法"),
        ([task(status="TODO")], "状态非法"),
    ],
)
def test_bad_dag_raises_even_without_execution_resources(rows, message):
    with pytest.raises(AgentOSError, match=message):
        plan(rows, [])


@pytest.mark.parametrize("bad_rows", [None, {}, [None], [{"task_id": ""}]])
def test_malformed_dag_is_an_error_not_an_empty_success(bad_rows):
    with pytest.raises(AgentOSError):
        plan(bad_rows)


def test_depends_on_string_is_rejected_instead_of_iterated_as_characters():
    row = task()
    row["depends_on"] = "AGOS-TSK-0001"
    with pytest.raises(AgentOSError, match="depends_on"):
        plan([row])


def test_matching_requires_both_role_and_every_capability():
    pool = [
        agent(1, role="MISSION_OWNER", caps=["python", "pytest"]),
        agent(2, caps=["python"]),
        agent(3, caps=["python", "pytest", "sql"]),
    ]
    result = plan([task(caps=["python", "pytest"])], pool)
    assert result["assignments"][0]["agent_id"] == "AGOS-AGT-0003"
    assert result["assignments"][0]["role"] == "DOMAIN_ENGINEER"


def test_no_matching_profile_is_reported_without_fallback_to_superior():
    result = plan([task(caps=["python"])], [agent(role="MISSION_OWNER", caps=["python"])])
    assert result["assignments"] == []
    assert result["blocked"][0]["reason"] == "role-capability-mismatch"


@pytest.mark.parametrize("status", ["ACTIVE", "BUSY", "CLOSED", "UNKNOWN", None])
def test_only_idle_agents_can_receive_a_task(status):
    result = plan([task()], [agent(status=status)])
    assert result["assignments"] == []
    assert result["blocked"][0]["reason"] == "no-idle-agent"


def test_single_agent_is_not_round_robin_overallocated():
    result = plan([task(), task(2)])
    assert selected(result) == ["AGOS-TSK-0001"]
    assert result["blocked"][0]["reason"] == "no-idle-agent"


def test_duplicate_agent_id_cannot_create_fake_parallel_capacity():
    with pytest.raises(AgentOSError, match="Agent id 重复"):
        plan([task(), task(2)], [agent(), agent()])


@pytest.mark.parametrize("field,bad", [("required_capabilities", "python"), ("owned_files", "a.py")])
def test_bad_execution_metadata_fails_closed(field, bad):
    row = task()
    row[field] = bad
    with pytest.raises(AgentOSError):
        plan([row])


@pytest.mark.parametrize("left,right", [
    ("src/a.py", "./src/a.py"),
    ("src/a.py", "src/temp/../a.py"),
    ("src", "src/a.py"),
    ("src/a.py", "src"),
])
def test_exclusive_aliases_and_parent_paths_never_share_a_wave(left, right):
    result = plan([task(files=[left]), task(2, files=[right])], [agent(), agent(2)])
    assert selected(result) == ["AGOS-TSK-0001"]
    assert result["blocked"][0]["reason"] == "owned-files-conflict"


def test_similar_prefixes_are_not_false_conflicts():
    result = plan([task(files=["src/a.py"]), task(2, files=["src/a.py.backup"])],
                  [agent(), agent(2)])
    assert selected(result) == ["AGOS-TSK-0001", "AGOS-TSK-0002"]


def test_active_workspace_blocks_even_if_session_matches_agent():
    claims = [{"status": "ACTIVE", "session_id": "AGOS-AGT-0001", "owned_files": ["src"]}]
    result = plan([task(files=["src/a.py"])], active_workspaces=claims)
    assert result["assignments"] == []
    assert result["blocked"][0]["reason"] == "owned-files-conflict"
    claims[0]["status"] = "RELEASED"
    assert selected(plan([task(files=["src/a.py"])], active_workspaces=claims))


@pytest.mark.parametrize("path", ["", " ", ".", "..", "../a.py", "/tmp/a.py", "src/*.py", "a\\b.py"])
def test_ambiguous_or_escaping_owned_paths_are_rejected(path):
    with pytest.raises(AgentOSError, match="独占路径"):
        plan([task(files=[path])])


def test_planning_is_deterministic_and_does_not_mutate_inputs():
    rows = [task(2, files=["b.py"]), task(1, files=["./a.py"], caps=["python"])]
    pool = [agent(2, caps=["python"]), agent(1, caps=["python"])]
    claims = [{"status": "RELEASED", "owned_files": ["a.py"]}]
    before = deepcopy((rows, pool, claims))
    first = plan(rows, pool, active_workspaces=claims)
    second = plan(list(reversed(rows)), list(reversed(pool)), active_workspaces=claims)
    assert first == second
    assert (rows, pool, claims) == before
    first["assignments"][0]["owned_files"].append("unrelated.py")
    assert (rows, pool, claims) == before


def test_manual_assignment_cannot_bypass_dependency_checks():
    with pytest.raises(AgentOSError, match="dependency-not-done"):
        plan([task(), task(2, deps=["AGOS-TSK-0001"])],
             requested_assignments=[{"task_id": "AGOS-TSK-0002", "agent_id": "AGOS-AGT-0001"}])


@pytest.mark.parametrize("status", ["ASSIGNED", "RUNNING", "SUCCESS", "DONE"])
def test_manual_assignment_cannot_self_report_dispatch_or_completion(status):
    with pytest.raises(AgentOSError, match="PLANNED"):
        plan([task()], requested_assignments=[{
            "task_id": "AGOS-TSK-0001", "agent_id": "AGOS-AGT-0001", "status": status,
        }])


def test_manual_assignment_cannot_spoof_role_or_overallocate_agent():
    with pytest.raises(AgentOSError, match="职责不匹配"):
        plan([task()], requested_assignments=[{
            "task_id": "AGOS-TSK-0001", "agent_id": "AGOS-AGT-0001", "role": "MISSION_OWNER",
        }])
    with pytest.raises(AgentOSError, match="no-idle-agent"):
        plan([task(), task(2)], requested_assignments=[
            {"task_id": "AGOS-TSK-0001", "agent_id": "AGOS-AGT-0001"},
            {"task_id": "AGOS-TSK-0002", "agent_id": "AGOS-AGT-0001"},
        ])


def test_manual_assignment_cannot_force_concurrent_file_conflicts():
    with pytest.raises(AgentOSError, match="owned-files-conflict"):
        plan([task(files=["a.py"]), task(2, files=["./a.py"])], [agent(), agent(2)],
             requested_assignments=[
                 {"task_id": "AGOS-TSK-0001", "agent_id": "AGOS-AGT-0001"},
                 {"task_id": "AGOS-TSK-0002", "agent_id": "AGOS-AGT-0002"},
             ])


def make_mission(root: Path):
    return Mission.create(str(root), MissionSpec(mission_id=MISSION_ID, goal="严格调度测试"))


def test_task_execution_fields_survive_both_schema_contracts_and_round_trip(tmp_path):
    mission = make_mission(tmp_path)
    row = tasks.add(mission, task_id="AGOS-TSK-0001", goal="轻量实现", owner_role="domain-engineer",
                    required_capabilities=["python"], owned_files=["src/a.py"])
    assert schema.validate_named(row, "task") == []
    assert schema.validate_named(mission.data, "mission") == []
    mission.save(str(tmp_path))
    reloaded = Mission.load(str(tmp_path), MISSION_ID)
    assert reloaded.data["tasks"][0]["required_capabilities"] == ["python"]
    assert reloaded.data["tasks"][0]["owned_files"] == ["src/a.py"]


def test_public_scheduler_persists_only_a_plan_and_keeps_task_state(tmp_path):
    mission = make_mission(tmp_path)
    tasks.add(mission, task_id="AGOS-TSK-0001", goal="轻量实现", owner_role="domain-engineer",
              required_capabilities=["python"], owned_files=["src/a.py"])
    tasks.add(mission, task_id="AGOS-TSK-0002", goal="下游", owner_role="domain-engineer",
              depends_on=["AGOS-TSK-0001"])
    mission.save(str(tmp_path))
    registered = agents.register_agent(name="实现者", role="DOMAIN_ENGINEER", capabilities=["python"], root=str(tmp_path))
    result = scheduling.schedule_ready_tasks(mission_id=MISSION_ID, root=str(tmp_path))
    assert selected(result) == ["AGOS-TSK-0001"]
    assert result["status"] == "PLANNED"
    assert scheduling.get_schedule(result["schedule_id"], root=str(tmp_path)) == result
    assert agents.get_agent(registered["agent_id"], root=str(tmp_path))["status"] == "IDLE"
    assert [r["status"] for r in Mission.load(str(tmp_path), MISSION_ID).data["tasks"]] == ["OPEN", "OPEN"]
    assert workspace.list_workspaces(root=str(tmp_path)) == []
    assert not (tmp_path / "coop" / "workspaces").exists()


def test_public_scheduler_does_not_swallow_missing_mission_or_corrupt_json(tmp_path):
    with pytest.raises(AgentOSError, match="Mission 不存在"):
        scheduling.schedule_ready_tasks(mission_id=MISSION_ID, root=str(tmp_path))
    path = Path(persistence.mission_path(str(tmp_path), MISSION_ID))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        scheduling.schedule_ready_tasks(mission_id=MISSION_ID, root=str(tmp_path))
    assert not (tmp_path / "coop" / "scheduling").exists()


def test_public_manual_schedule_rejects_invalid_rows_before_persisting(tmp_path):
    mission = make_mission(tmp_path)
    tasks.add(mission, task_id="AGOS-TSK-0001", goal="实现", owner_role="domain-engineer")
    mission.save(str(tmp_path))
    agents.register_agent(name="实现者", role="DOMAIN_ENGINEER", root=str(tmp_path))
    with pytest.raises(AgentOSError, match="不存在的 Task"):
        scheduling.create_schedule(mission_id=MISSION_ID, plan_name="坏排期",
                                   assignments=[{}], root=str(tmp_path))
    assert not (tmp_path / "coop" / "scheduling").exists()
    result = scheduling.create_schedule(mission_id=MISSION_ID, plan_name="单任务排期", assignments=[{
        "task_id": "AGOS-TSK-0001", "agent_id": "AGOS-AGT-0001",
    }], root=str(tmp_path))
    assert result["status"] == "PLANNED"


def test_cross_mission_dependency_blocks_scheduling(tmp_path):
    mission = make_mission(tmp_path)
    mission.data["mission_dependencies"] = [{"on": "AGOS-MIS-0002", "why": "等待上游", "owner": "集成负责人"}]
    mission.save(str(tmp_path))
    with pytest.raises(AgentOSError, match="Mission 依赖未满足"):
        scheduling.schedule_ready_tasks(mission_id=MISSION_ID, root=str(tmp_path))
    assert not (tmp_path / "coop" / "scheduling").exists()


def test_planner_and_scheduler_reject_cycles_even_in_done_nodes():
    rows = [task(status="DONE", role="legacy-custom-owner", deps=["AGOS-TSK-0002"]),
            task(2, status="DONE", role="legacy-custom-owner", deps=["AGOS-TSK-0001"])]
    mission = Mission({"mission_id": MISSION_ID, "status": "IN_PROGRESS", "tasks": rows})
    with pytest.raises(AgentOSError, match="成环"):
        planner.plan(mission)
    with pytest.raises(AgentOSError, match="成环"):
        plan(rows)


def test_workspace_claim_uses_the_same_normalized_conflict_rules(tmp_path):
    first = workspace.claim_workspace(session_id="first", owned_files=["./src/a.py"], root=str(tmp_path))
    assert first["owned_files"] == ["src/a.py"]
    with pytest.raises(AgentOSError, match="所有权冲突"):
        workspace.claim_workspace(session_id="second", owned_files=["src/temp/../a.py"], root=str(tmp_path))
    with pytest.raises(AgentOSError, match="所有权冲突"):
        workspace.claim_workspace(session_id="second", owned_files=["src"], root=str(tmp_path))
    workspace.release_workspace(first["workspace_id"], root=str(tmp_path))
    assert workspace.claim_workspace(session_id="second", owned_files=["src/a.py"], root=str(tmp_path))["status"] == "ACTIVE"


@pytest.mark.parametrize("specialist_first", [True, False])
def test_generic_task_preserves_the_only_python_agent(specialist_first):
    rows = [task(), task(2, caps=["python"])]
    pool = [agent(1, caps=["python"]), agent(2)]
    if not specialist_first:
        pool = [agent(1), agent(2, caps=["python"])]
    before = deepcopy((rows, pool))
    result = plan(rows, pool)
    assigned = {row["task_id"]: row["agent_id"] for row in result["assignments"]}
    specialist = "AGOS-AGT-0001" if specialist_first else "AGOS-AGT-0002"
    generalist = "AGOS-AGT-0002" if specialist_first else "AGOS-AGT-0001"
    assert assigned == {"AGOS-TSK-0001": generalist, "AGOS-TSK-0002": specialist}
    assert result["blocked"] == []
    assert plan(list(reversed(rows)), list(reversed(pool))) == result
    assert (rows, pool) == before


def test_matching_can_follow_a_multi_task_augmenting_path():
    # 初始匹配为任务 1→Agent 1、任务 2→Agent 2。
    # 任务 3 只能用 Agent 1；须重排为 3→1、1→2、2→3，而不是只找单跳空位。
    rows = [task(caps=["python"]), task(2, caps=["sql"]), task(3, caps=["gpu"])]
    pool = [agent(1, caps=["python", "gpu"]), agent(2, caps=["python", "sql"]), agent(3, caps=["sql"])]
    result = plan(rows, pool)
    assert {row["task_id"]: row["agent_id"] for row in result["assignments"]} == {
        "AGOS-TSK-0001": "AGOS-AGT-0002", "AGOS-TSK-0002": "AGOS-AGT-0003",
        "AGOS-TSK-0003": "AGOS-AGT-0001",
    }
    assert result["blocked"] == []


def test_failed_augmentation_preserves_existing_assignments():
    rows = [task(caps=["python"]), task(2, caps=["python"]), task(3)]
    pool = [agent(1, caps=["python"]), agent(2)]
    result = plan(rows, pool)
    assert {row["task_id"]: row["agent_id"] for row in result["assignments"]} == {
        "AGOS-TSK-0001": "AGOS-AGT-0001", "AGOS-TSK-0003": "AGOS-AGT-0002",
    }
    assert result["blocked"] == [{"task_id": "AGOS-TSK-0002", "reason": "no-idle-agent", "detail": []}]


@pytest.mark.parametrize("barrier", ["dependency", "files", "workspace"])
def test_scarce_resource_matching_does_not_bypass_execution_barriers(barrier):
    rows = [task(), task(2, caps=["python"])]
    kwargs = {}
    if barrier == "dependency":
        rows[1]["depends_on"] = ["AGOS-TSK-0001"]
        reason = "dependency-not-done"
    elif barrier == "files":
        rows[0]["owned_files"] = ["a.py"]
        rows[1]["owned_files"] = ["./a.py"]
        reason = "owned-files-conflict"
    else:
        rows[1]["owned_files"] = ["src/a.py"]
        kwargs["active_workspaces"] = [{"status": "ACTIVE", "owned_files": ["src"]}]
        reason = "owned-files-conflict"
    result = plan(rows, [agent(1, caps=["python"]), agent(2)], **kwargs)
    assert selected(result) == ["AGOS-TSK-0001"]
    assert result["blocked"][0]["reason"] == reason


def test_explicit_assignments_are_not_silently_reallocated():
    rows = [task(), task(2, caps=["python"])]
    pool = [agent(1, caps=["python"]), agent(2)]
    requests = [{"task_id": "AGOS-TSK-0001", "agent_id": "AGOS-AGT-0001"}]
    result = plan(rows, pool, requested_assignments=requests)
    assert result["assignments"][0]["agent_id"] == "AGOS-AGT-0001"
    with pytest.raises(AgentOSError, match="no-idle-agent"):
        plan(rows, pool, requested_assignments=[*requests, {
            "task_id": "AGOS-TSK-0002", "agent_id": "AGOS-AGT-0001",
        }])


def test_historical_done_custom_role_releases_downstream_without_rewriting_history(tmp_path):
    mission = make_mission(tmp_path)
    historical = task(status="DONE", role="legacy-custom-owner")
    mission.data["tasks"] = [historical]
    child = tasks.add(mission, task_id="AGOS-TSK-0002", goal="接续历史任务", owner_role="domain-engineer",
                      depends_on=[historical["task_id"]])
    mission.save(str(tmp_path))
    before = deepcopy(mission.data)
    agents.register_agent(name="实现者", role="DOMAIN_ENGINEER", root=str(tmp_path))
    result = scheduling.schedule_ready_tasks(mission_id=MISSION_ID, root=str(tmp_path))
    assert selected(result) == [child["task_id"]]
    assert Mission.load(str(tmp_path), MISSION_ID).data == before


@pytest.mark.parametrize("status", ["OPEN", "BLOCKED"])
def test_custom_role_is_rejected_for_unfinished_tasks(status):
    with pytest.raises(AgentOSError, match="角色必须是"):
        plan([task(status=status, role="legacy-custom-owner")])


def test_done_custom_role_is_not_a_manual_dispatch_escape_hatch():
    with pytest.raises(AgentOSError, match="task-not-open"):
        plan([task(status="DONE", role="legacy-custom-owner")], requested_assignments=[{
            "task_id": "AGOS-TSK-0001", "agent_id": "AGOS-AGT-0001", "role": "legacy-custom-owner",
        }])


@pytest.mark.parametrize("role", ["legacy-custom-owner", "super", "sub", "", None])
def test_new_task_and_agent_reject_the_same_unsupported_roles_without_side_effects(tmp_path, role):
    mission = make_mission(tmp_path)
    before = deepcopy(mission.data)
    with pytest.raises(AgentOSError, match="role|角色必须是"):
        tasks.add(mission, task_id="AGOS-TSK-0001", goal="不可执行的自定义职责", owner_role=role)
    with pytest.raises(AgentOSError, match="role|角色必须是"):
        agents.register_agent(name="不可执行者", role=role, root=str(tmp_path))
    assert mission.data == before
    assert not (tmp_path / "coop" / "agents").exists()


@pytest.mark.parametrize("role", tasks.AGENT_ROLES)
def test_each_supported_role_has_the_same_creation_and_scheduling_contract(tmp_path, role):
    mission = make_mission(tmp_path)
    alias = role.lower().replace("_", "-")
    row = tasks.add(mission, task_id="AGOS-TSK-0001", goal="合法职责任务", owner_role=alias)
    profile = agents.register_agent(name="执行者", role=alias, root=str(tmp_path))
    assert agents.ROLES == tasks.AGENT_ROLES
    assert row["owner"]["role"] == profile["role"] == role
    result = plan([row], [profile])
    assert selected(result) == [row["task_id"]]
    assert result["assignments"][0]["role"] == role


def test_planner_documentation_keeps_plan_and_runtime_boundaries_separate():
    mission = Mission({"mission_id": MISSION_ID, "status": "IN_PROGRESS", "tasks": []})
    boundary = planner.plan(mission)["boundary"]
    assert "PLANNED 排期，不启动会话、不占租约" in boundary
    assert "真正把任务交给某个执行资源" not in planner.__doc__
    assert "PLANNED" in planner.__doc__
    for unfinished in ("符号链接边界", "原子派发", "可信角色绑定"):
        assert unfinished in boundary
    assert "仍未完成" in boundary
