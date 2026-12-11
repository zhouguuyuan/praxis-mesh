"""通过真实 CLI/SQLite 验证组织使用路径，不调用模型或生产配置。"""
import json

import pytest

from praxismesh.cli import main, parser
from praxismesh.organization_cli import _object


@pytest.fixture
def cli(tmp_path, capsys):
    home = tmp_path / "state"
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="fixture"\n')

    def invoke(*arguments, expected=0):
        # 每次 main 都重新打开 Platform，跨命令不能依赖内存身份或会话。
        code = main(["--data-home", str(home), *map(str, arguments)])
        captured = capsys.readouterr()
        assert code == expected, captured.err or captured.out
        if expected:
            assert not captured.out
            result = json.loads(captured.err)
            assert result["error"]["message"]
            return result
        assert not captured.err
        return json.loads(captured.out) if captured.out.strip() else None

    workspace = invoke("workspace", "attach", project, "--kind", "persistent")
    organization = invoke("org", "create", "研究组织", "--workspace-id", workspace["id"])
    role = invoke("org", "role", "create", organization["id"], "Research", "--purpose", "持续研究")
    return invoke, workspace, organization, role, project, tmp_path


def register(invoke, workspace, organization, name="fixture"):
    return invoke("org", "agent", "register", organization["id"], workspace["id"], name,
                  "--capability", "python")


def test_role_owned_work_survives_each_cli_process_boundary(cli):
    invoke, workspace, organization, role, project, temporary = cli
    task = invoke("org", "task", "create", role["id"], workspace["id"], "写出实际成果",
                  "--accept", "成果文件存在", "--constraint", "不调用外部服务", "--priority", 7)
    assert task["id"] in {item["id"] for item in invoke("org", "task", "list", role["id"])}
    agent = register(invoke, workspace, organization)
    assert "role" not in agent  # 任职关系不复制进 Agent 对象。
    appointment = invoke("org", "appointment", "acquire", agent["id"], role["id"])
    execution = invoke("org", "task", "claim", appointment["id"], appointment["token"], "--task-id", task["id"])
    assert execution["agent_id"] == agent["id"]
    assert execution["task_id"] == task["id"]
    assert execution["run_id"] is None  # 认领本身不会伪造原生运行。
    assert invoke("org", "execution", "show", execution["id"])["appointment_id"] == appointment["id"]
    checkpoint = temporary / "checkpoint.json"
    checkpoint.write_text(json.dumps({"artifacts": ["result.txt"], "pending": ["验证成果"]}))
    invoke("org", "execution", "checkpoint", execution["id"], appointment["token"], "--data", checkpoint)
    saved = invoke("org", "execution", "show", execution["id"])
    assert saved["checkpoint"]["artifacts"] == ["result.txt"]
    context = invoke("org", "execution", "context", execution["id"], appointment["token"])
    assert "不调用外部服务" in json.dumps(context, ensure_ascii=False)
    # 由测试实际产生文件并检查；平台只保存明确调用方验收，不冒充独立领域验证。
    artifact = project / "result.txt"
    artifact.write_text("实际成果")
    assert artifact.read_text() == "实际成果"
    evidence = temporary / "evidence.json"
    evidence.write_text(json.dumps({"成果文件存在": "result.txt 已读取，内容为实际成果"}, ensure_ascii=False))
    finished = invoke("org", "execution", "finish", execution["id"], appointment["token"], "done", "--evidence", evidence)
    assert finished["status"] == "done"
    assert invoke("org", "role", "show", role["id"])["id"] == role["id"]
    invoke("org", "appointment", "release", appointment["id"], appointment["token"])
    invoke("org", "agent", "close", agent["id"])
    # 全部 Agent 退出后，组织与职责仍可由新 CLI 读取。
    assert invoke("organization", "show", organization["id"])["name"] == "研究组织"
    assert role["id"] in {item["id"] for item in invoke("org", "role", "list", organization["id"])}


def test_cli_preserves_exclusivity_and_fences_stale_operations(cli):
    invoke, workspace, organization, role, _, _ = cli
    second_role = invoke("org", "role", "create", organization["id"], "Developer")
    first = register(invoke, workspace, organization)
    second = register(invoke, workspace, organization)
    appointment = invoke("org", "appointment", "acquire", first["id"], role["id"])
    invoke("org", "appointment", "acquire", second["id"], role["id"], expected=2)
    invoke("org", "appointment", "acquire", first["id"], second_role["id"], expected=2)
    invoke("org", "appointment", "renew", appointment["id"], appointment["token"] + 1, expected=2)
    renewed = invoke("org", "appointment", "renew", appointment["id"], appointment["token"], "--ttl", 120)
    assert renewed["token"] == appointment["token"]
    invoke("org", "appointment", "release", appointment["id"], appointment["token"])
    successor = invoke("org", "appointment", "acquire", second["id"], role["id"])
    assert successor["token"] > appointment["token"]
    invoke("org", "appointment", "release", appointment["id"], appointment["token"], expected=2)
    switched = invoke("org", "appointment", "switch", second["id"], second_role["id"])
    assert switched["role_id"] == second_role["id"]
    assert invoke("org", "appointment", "show", switched["id"])["status"] == "active"


def test_offline_role_inbox_memory_and_human_intake_are_durable(cli):
    invoke, workspace, organization, role, _, _ = cli
    assert invoke("org", "agent", "list", organization["id"]) == []
    message = invoke("org", "message", "send", organization["id"], role["id"], "请保留已有研究成果",
                     "--kind", "request", "--mode", "assistance")
    assert message["id"] in {item["id"] for item in invoke("org", "message", "inbox", role["id"])}
    memory = invoke("org", "memory", "write", organization["id"], "role", role["id"], "feature stability 优先",
                    "--source", "实际研究记录")
    hits = invoke("org", "memory", "search", organization["id"], "role", role["id"], "stability")
    assert memory["id"] in {item["id"] for item in hits}
    args = ("org", "intake", organization["id"], "后续研究优先验证稳定性", "--request-id", "human-stability-1",
            "--intent", "directive", "--role-id", role["id"], "--workspace-id", workspace["id"])
    first = invoke(*args)
    repeated = invoke(*args)
    assert first["id"] == repeated["id"]
    snapshot = invoke("org", "snapshot", organization["id"])
    assert role["id"] in json.dumps(snapshot)
    assert "后续研究优先验证稳定性" in json.dumps(snapshot, ensure_ascii=False)


def test_cli_directive_targets_preserve_one_input_and_isolate_role_clauses(cli):
    invoke, workspace, organization, first_role, _, temporary = cli
    second_role = invoke("org", "role", "create", organization["id"], "Developer")
    unselected = invoke("org", "role", "create", organization["id"], "Observer")
    roles = [first_role, second_role, unselected]
    tasks = [invoke("org", "task", "create", role["id"], workspace["id"], "职责隔离任务", "--accept", "pass")
             for role in roles]
    first_body, second_body = "\n  研究优先检查特征稳定性\n", "\n    实现必须保留真实错误\n "
    original = f" \n研究和实现分别遵守：{first_body}{second_body}\n "
    targets = [{"role_id": first_role["id"], "content": first_body},
               {"role_id": second_role["id"], "content": second_body, "task_id": tasks[1]["id"]}]
    path = temporary / "directive-targets.json"
    path.write_text(json.dumps(targets, ensure_ascii=False), encoding="utf-8")
    args = ("org", "intake", organization["id"], original, "--request-id", "multi-role-1",
            "--intent", "directive", "--workspace-id", workspace["id"], "--targets", path)
    first, repeated = invoke(*args), invoke(*args)
    assert first["id"] == repeated["id"] and first["content"] == original
    assert first["status"] == "active" and first["role_id"] is None and first["task_id"] is None
    assert [(item["role_id"], item["content"], item["task_id"]) for item in first["targets"]] == [
        (first_role["id"], first_body, None), (second_role["id"], second_body, tasks[1]["id"])]
    assert [item["id"] for item in first["targets"]] == [item["id"] for item in repeated["targets"]]
    saved = invoke("org", "snapshot", organization["id"])
    assert len([item for item in saved["directives"] if item["request_id"] == "multi-role-1"]) == 1
    executions = []
    for role, task, body in zip(roles, tasks, [first_body, second_body, None]):
        agent = register(invoke, workspace, organization)
        appointment = invoke("org", "appointment", "acquire", agent["id"], role["id"])
        execution = invoke("org", "task", "claim", appointment["id"], appointment["token"], "--task-id", task["id"])
        executions.append((execution, appointment))
        context = invoke("org", "execution", "context", execution["id"], appointment["token"])
        assert [item["content"] for item in context["directives"]] == ([body] if body else [])
    # 语义非法输入由同一 Router 保存为待定并报告错误，绝不退回全局广播。
    invalid = [([], []), ([{}], []), (targets, ["--role-id", first_role["id"]]),
               (targets, ["--task-id", tasks[0]["id"]]), (targets, ["--intent", "discussion"]),
               ([{"role_id": first_role["id"], "content": first_body, "task_id": tasks[1]["id"]}], [])]
    for index, (value, extra) in enumerate(invalid):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        rejected = invoke("org", "intake", organization["id"], "不能广播的非法指令", "--request-id", f"invalid-target-{index}",
                          "--intent", "directive", "--workspace-id", workspace["id"], "--targets", path, *extra)
        assert rejected["status"] == "unresolved" and rejected["targets"] == []
        assert rejected["routing"]["error"] is not None
    for (execution, appointment), body in zip(executions, [first_body, second_body, None]):
        context = invoke("org", "execution", "context", execution["id"], appointment["token"])
        assert [item["content"] for item in context["directives"]] == ([body] if body else [])
    # --targets 是有界 JSON 文件路径，不接受对象、坏 JSON 或超字节预算载荷。
    for value in ("{}", "{", json.dumps(["汉" * (256 * 1024 // 3 + 1)], ensure_ascii=False)):
        path.write_text(value, encoding="utf-8")
        invoke("org", "intake", organization["id"], original, "--request-id", "invalid-target-file",
               "--intent", "directive", "--targets", path, expected=2)


def test_cli_loads_constraints_without_search_and_tracks_replacement(cli):
    invoke, workspace, organization, role, _, _ = cli
    unclear = invoke("org", "intake", organization["id"], "这个方向还需要讨论", "--request-id", "discussion-1")
    assert unclear["status"] == "unresolved"
    first = invoke("org", "memory", "write", organization["id"], "role", role["id"], "旧的研究约束",
                   "--source", "人类明确约束", "--kind", "constraint")
    second = invoke("org", "memory", "write", organization["id"], "role", role["id"], "新的研究约束",
                    "--source", "人类替代约束", "--kind", "constraint", "--supersedes", first["id"])
    task = invoke("org", "task", "create", role["id"], workspace["id"], " unrelated topic ", "--accept", "检查完成")
    agent = register(invoke, workspace, organization)
    appointment = invoke("org", "appointment", "acquire", agent["id"], role["id"])
    execution = invoke("org", "task", "claim", appointment["id"], appointment["token"], "--task-id", task["id"])
    context = invoke("org", "execution", "context", execution["id"], appointment["token"])
    assert [item["id"] for item in context["instructions"]] == [second["id"]]
    invoke("org", "memory", "invalidate", second["id"])
    assert invoke("org", "execution", "context", execution["id"], appointment["token"])["instructions"] == []
    directive = invoke("org", "intake", organization["id"], "只接受实测结论", "--request-id", "directive-1",
                       "--intent", "directive", "--role-id", role["id"])
    revoked = invoke("org", "override", directive["id"])
    assert revoked["status"] == "revoked"
    assert invoke("org", "execution", "context", execution["id"], appointment["token"])["directives"] == []


def test_cli_internal_executor_and_external_effect_have_explicit_results(cli):
    invoke, workspace, organization, role, project, temporary = cli
    task = invoke("org", "task", "create", role["id"], workspace["id"], "提交本地成果", "--accept", "成果存在")
    agent = register(invoke, workspace, organization)
    appointment = invoke("org", "appointment", "acquire", agent["id"], role["id"])
    execution = invoke("org", "task", "claim", appointment["id"], appointment["token"], "--task-id", task["id"])
    internal = invoke("org", "execution", "internal", execution["id"], appointment["token"], "fixture-subsession")
    assert internal["execution_id"] == execution["id"]
    assert len(invoke("org", "agent", "list", organization["id"])) == 1
    invoke("org", "execution", "finish", execution["id"], appointment["token"], "done", expected=2)
    # 这是内部执行者收据的存储测试，不声称该 fixture 是真实原生模型。
    receipt = temporary / "internal-receipt.json"
    receipt.write_text(json.dumps({"fixture": True, "result": "本地子任务记录"}))
    invoke("org", "execution", "finish-internal", internal["id"], appointment["token"], "--result", receipt)
    effect = invoke("org", "effect", "prepare", execution["id"], appointment["token"], "publish-local-1", "写入本地模拟外部结果")
    assert effect["status"] == "unknown"
    invoke("org", "effect", "prepare", execution["id"], appointment["token"], "publish-local-1", "写入本地模拟外部结果", expected=2)
    marker = project / "external-result.txt"
    marker.write_text("已执行")
    evidence = temporary / "effect-evidence.json"
    evidence.write_text(json.dumps({"read_back": marker.read_text()}))
    resolved = invoke("org", "effect", "resolve", execution["id"], appointment["token"], "publish-local-1", "applied", "--evidence", evidence)
    assert resolved["status"] == "applied"
    known = invoke("org", "effect", "prepare", execution["id"], appointment["token"], "publish-local-1", "写入本地模拟外部结果")
    assert known["id"] == effect["id"] and known["status"] == "applied"


def test_cli_role_evolution_moves_work_and_memory_without_deleting_sources(cli):
    invoke, workspace, organization, role, project, temporary = cli
    work = invoke("org", "task", "create", role["id"], workspace["id"], "持续研究", "--accept", "成果可读")
    memory = invoke("org", "memory", "write", organization["id"], "role", role["id"], "已有研究知识", "--source", "fixture")
    inventory = invoke("org", "evolution", "inventory", role["id"])
    assert inventory["tasks"] == [work["id"]] and inventory["memories"] == [memory["id"]]
    assert invoke("org", "evolution", "resize", role["id"], 2)["capacity"] == 2
    plan = temporary / "split.json"
    plan.write_text(json.dumps({"parts": [{"name": "Research-A"}, {"name": "Research-B"}],
                                "assignments": {work["id"]: "Research-A", memory["id"]: "Research-B"}}))
    split = invoke("org", "evolution", "split", role["id"], "--plan", plan)
    roles = {item["name"]: item for item in split["roles"]}
    assert invoke("org", "task", "list", roles["Research-A"]["id"])[0]["id"] == work["id"]
    merged = invoke("org", "evolution", "merge", "Research-Merged", roles["Research-A"]["id"], roles["Research-B"]["id"])
    assert invoke("org", "evolution", "inventory", merged["role"]["id"])["memories"] == [memory["id"]]
    target = invoke("org", "role", "create", organization["id"], "Delivery")
    transferred = invoke("org", "evolution", "transfer", merged["role"]["id"], target["id"])
    assert transferred["role"]["id"] == target["id"]
    proposals = invoke("org", "evolution", "propose", organization["id"], workspace["id"])
    assert proposals["proposals"][0]["needs_human_confirmation"] is True
    proposal_plan = temporary / "proposals.json"
    proposal_plan.write_text(json.dumps(proposals))
    before = len(invoke("org", "role", "list", organization["id"]))
    invoke("org", "evolution", "apply", organization["id"], workspace["id"], "--plan", proposal_plan, expected=2)
    assert len(invoke("org", "role", "list", organization["id"])) == before
    applied = invoke("org", "evolution", "apply", organization["id"], workspace["id"], "--plan", proposal_plan, "--confirm")
    assert len(applied["roles"]) == 1 and applied["automatic_changes"] is False
    assert invoke("org", "evolution", "metrics", organization["id"])["cost_status"] == "not_measured"
    invoke("org", "evolution", "suggest", organization["id"])
    archived = invoke("org", "evolution", "archive", organization["id"])
    assert not archived["source_deleted"] and not archived["work_deleted"]
    assert (project / "pyproject.toml").is_file()
    assert invoke("task", "show", work["id"])["id"] == work["id"]


def test_cli_role_definition_model_cleanup_and_file_cas_preserve_actual_state(cli):
    invoke, workspace, organization, role, project, temporary = cli
    definition = temporary / "role.json"
    definition.write_text(json.dumps({"responsibilities": ["研究交付"], "authority": ["本领域建议"],
                                      "scope": ["research/"], "interfaces": ["研究结论"]}))
    configured = invoke("org", "role", "configure", role["id"], "--definition", definition)
    assert configured["responsibilities"] == ["研究交付"]
    agent = register(invoke, workspace, organization)
    replaced = invoke("org", "agent", "replace-model", agent["id"], "fixture-model")
    assert replaced["id"] == agent["id"] and replaced["model"] == "fixture-model"
    work = invoke("org", "task", "create", role["id"], workspace["id"], "安全写入", "--accept", "内容可读")
    appointment = invoke("org", "appointment", "acquire", agent["id"], role["id"])
    execution = invoke("org", "task", "claim", appointment["id"], appointment["token"], "--task-id", work["id"])
    data = temporary / "cas.json"
    data.write_text(json.dumps({"path": "result.txt", "content": "不可覆盖的成果"}))
    invoke("org", "execution", "write-file", execution["id"], appointment["token"], "--data", data)
    assert (project / "result.txt").read_text() == "不可覆盖的成果"
    invoke("org", "execution", "write-file", execution["id"], appointment["token"], "--data", data, expected=2)
    assert (project / "result.txt").read_text() == "不可覆盖的成果"
    internal = invoke("org", "execution", "internal", execution["id"], appointment["token"], "not-spawned-fixture")
    assert internal["status"] == "active"
    invoke("org", "appointment", "release", appointment["id"], appointment["token"])
    assert invoke("org", "execution", "show", execution["id"])["cleanup"] == "unknown"
    evidence = temporary / "cleanup.json"
    evidence.write_text(json.dumps({"actual_state": "fixture只登记内部记录，未启动子进程；宿主核实无对应执行资源"}))
    cleaned = invoke("org", "execution", "confirm-cleanup", execution["id"], "--owner-stopped", "--evidence", evidence)
    assert cleaned["cleanup"] == "confirmed"
    invoke("org", "task", "requeue", work["id"], "--reason", "已确认旧fixture未启动进程，继续已有成果")
    target = invoke("org", "role", "create", organization["id"], "Continuation")
    reassigned = invoke("org", "task", "reassign", work["id"], target["id"])
    assert reassigned["owner_role_id"] == target["id"]
    listed = invoke("org", "execution", "list", "--task-id", work["id"])
    assert listed[0]["id"] == execution["id"]
    cancelled = invoke("org", "task", "cancel", work["id"], "--reason", "人类明确停止")
    assert cancelled["status"] == "cancelled"
    assert (project / "result.txt").read_text() == "不可覆盖的成果"


def test_ordinary_cli_creation_uses_roles_and_preserves_explicit_collaboration_slice(cli):
    invoke, workspace, organization, role, _, _ = cli
    ordinary = invoke("task", "create", workspace["id"], "普通用户目标", "--accept", "目标达成")
    assert ordinary["owner_role_id"] is not None
    assert invoke("org", "role", "show", ordinary["owner_role_id"])["organization_id"] == organization["id"]
    selected = invoke("task", "create", workspace["id"], "明确职责目标", "--accept", "协作完成",
                      "--role-id", role["id"], "--slice-id", "human-collaboration-slice")
    assert selected["owner_role_id"] == role["id"]
    assert selected["slice_id"] == "human-collaboration-slice"
    assert invoke("task", "cancel", selected["id"])["status"] == "cancelled"


def test_cli_adopts_legacy_task_without_copying_its_goal_or_history(cli):
    invoke, workspace, organization, role, _, temporary = cli
    # 历史记录由兼容底层创建；普通用户 task create 已走 canonical Role 路径，不提供绕过开关。
    from dataclasses import asdict
    from praxismesh.sdk import Platform
    with Platform(temporary / "state") as platform:
        legacy = asdict(platform.tasks.create(workspace["id"], "保留旧任务成果", acceptance=("原验收保持",)))
    assert legacy["owner_role_id"] is None
    adopted = invoke("org", "task", "adopt", legacy["id"], role["id"])
    assert adopted["id"] == legacy["id"] and adopted["goal"] == legacy["goal"]
    assert adopted["owner_role_id"] == role["id"] and tuple(adopted["acceptance"]) == legacy["acceptance"]
    assert invoke("task", "runs", legacy["id"]) == []
    assert [item["id"] for item in invoke("org", "task", "list", role["id"])] == [legacy["id"]]


def test_cli_rejects_nonobject_or_excessive_checkpoint_input(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('["not an object"]')
    with pytest.raises(ValueError, match="JSON 对象"):
        _object(path)
    path.write_text(" " * (256 * 1024 + 1))
    with pytest.raises(ValueError, match="256 KiB"):
        _object(path)
    path.write_text('{"progress":')
    with pytest.raises(json.JSONDecodeError):
        _object(path)


def test_cli_requires_explicit_tokens_and_declared_intent():
    root = parser()
    claim = root.parse_args(["org", "task", "claim", "apt", "12", "--task-id", "task"])
    assert claim.token == 12 and claim.task_id == "task"
    with pytest.raises(SystemExit):
        root.parse_args(["org", "task", "claim", "apt"])
    with pytest.raises(SystemExit):
        root.parse_args(["org", "intake", "org", "讨论", "--request-id", "req", "--intent", "decision"])
