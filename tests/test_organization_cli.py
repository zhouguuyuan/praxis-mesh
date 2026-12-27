"""Real CLI/SQLite organization paths without models or production configuration."""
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
        # Each main call reopens Platform; commands cannot rely on in-memory identities/sessions.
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
    organization = invoke("org", "create", "Research organization", "--workspace-id", workspace["id"])
    role = invoke("org", "role", "create", organization["id"], "Research", "--purpose", "Continuous research")
    return invoke, workspace, organization, role, project, tmp_path


def register(invoke, workspace, organization, name="fixture"):
    return invoke("org", "agent", "register", organization["id"], workspace["id"], name,
                  "--capability", "python")


def test_role_owned_work_survives_each_cli_process_boundary(cli):
    invoke, workspace, organization, role, project, temporary = cli
    task = invoke("org", "task", "create", role["id"], workspace["id"], "Write an actual deliverable",
                  "--accept", "Deliverable file exists", "--constraint", "No external service calls", "--priority", 7)
    assert task["id"] in {item["id"] for item in invoke("org", "task", "list", role["id"])}
    agent = register(invoke, workspace, organization)
    assert "role" not in agent  # Appointment relationships are not copied into Agent objects.
    appointment = invoke("org", "appointment", "acquire", agent["id"], role["id"])
    execution = invoke("org", "task", "claim", appointment["id"], appointment["token"], "--task-id", task["id"])
    assert execution["agent_id"] == agent["id"]
    assert execution["task_id"] == task["id"]
    assert execution["run_id"] is None  # Claiming does not fabricate a native Run.
    assert invoke("org", "execution", "show", execution["id"])["appointment_id"] == appointment["id"]
    checkpoint = temporary / "checkpoint.json"
    checkpoint.write_text(json.dumps({"artifacts": ["result.txt"], "pending": ["Verify deliverable"]}))
    invoke("org", "execution", "checkpoint", execution["id"], appointment["token"], "--data", checkpoint)
    saved = invoke("org", "execution", "show", execution["id"])
    assert saved["checkpoint"]["artifacts"] == ["result.txt"]
    context = invoke("org", "execution", "context", execution["id"], appointment["token"])
    assert "No external service calls" in json.dumps(context, ensure_ascii=False)
    # The test creates/checks actual files; Platform records caller acceptance, not independent domain verification.
    artifact = project / "result.txt"
    artifact.write_text("Actual deliverable")
    assert artifact.read_text() == "Actual deliverable"
    evidence = temporary / "evidence.json"
    evidence.write_text(json.dumps({"Deliverable file exists": "Read result.txt; its content is the actual deliverable"}, ensure_ascii=False))
    finished = invoke("org", "execution", "finish", execution["id"], appointment["token"], "done", "--evidence", evidence)
    assert finished["status"] == "done"
    assert invoke("org", "role", "show", role["id"])["id"] == role["id"]
    invoke("org", "appointment", "release", appointment["id"], appointment["token"])
    invoke("org", "agent", "close", agent["id"])
    # A fresh CLI can still read Organization/Role state after every Agent exits.
    assert invoke("organization", "show", organization["id"])["name"] == "Research organization"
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
    message = invoke("org", "message", "send", organization["id"], role["id"], "Preserve existing research deliverables",
                     "--kind", "request", "--mode", "assistance")
    assert message["id"] in {item["id"] for item in invoke("org", "message", "inbox", role["id"])}
    memory = invoke("org", "memory", "write", organization["id"], "role", role["id"], "Prioritize feature stability",
                    "--source", "Actual research record")
    hits = invoke("org", "memory", "search", organization["id"], "role", role["id"], "stability")
    assert memory["id"] in {item["id"] for item in hits}
    args = ("org", "intake", organization["id"], "Future research prioritizes stability verification", "--request-id", "human-stability-1",
            "--intent", "directive", "--role-id", role["id"], "--workspace-id", workspace["id"])
    first = invoke(*args)
    repeated = invoke(*args)
    assert first["id"] == repeated["id"]
    snapshot = invoke("org", "snapshot", organization["id"])
    assert role["id"] in json.dumps(snapshot)
    assert "Future research prioritizes stability verification" in json.dumps(snapshot, ensure_ascii=False)


def test_cli_directive_targets_preserve_one_input_and_isolate_role_clauses(cli):
    invoke, workspace, organization, first_role, _, temporary = cli
    second_role = invoke("org", "role", "create", organization["id"], "Developer")
    unselected = invoke("org", "role", "create", organization["id"], "Observer")
    roles = [first_role, second_role, unselected]
    tasks = [invoke("org", "task", "create", role["id"], workspace["id"], "Role-isolated task", "--accept", "pass")
             for role in roles]
    first_body, second_body = "\n  Research prioritizes feature-stability checks\n", "\n    Implementation must preserve actual errors\n "
    original = f" \nResearch and implementation respectively follow:{first_body}{second_body}\n "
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
    # Shared Router preserves invalid semantic input as unresolved with an error, never global broadcast.
    invalid = [([], []), ([{}], []), (targets, ["--role-id", first_role["id"]]),
               (targets, ["--task-id", tasks[0]["id"]]), (targets, ["--intent", "discussion"]),
               ([{"role_id": first_role["id"], "content": first_body, "task_id": tasks[1]["id"]}], [])]
    for index, (value, extra) in enumerate(invalid):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        rejected = invoke("org", "intake", organization["id"], "Invalid instruction that must not broadcast", "--request-id", f"invalid-target-{index}",
                          "--intent", "directive", "--workspace-id", workspace["id"], "--targets", path, *extra)
        assert rejected["status"] == "unresolved" and rejected["targets"] == []
        assert rejected["routing"]["error"] is not None
    for (execution, appointment), body in zip(executions, [first_body, second_body, None]):
        context = invoke("org", "execution", "context", execution["id"], appointment["token"])
        assert [item["content"] for item in context["directives"]] == ([body] if body else [])
    # --targets is a bounded JSON file path, rejecting objects, invalid JSON and oversized bytes.
    for value in ("{}", "{", json.dumps(["汉" * (256 * 1024 // 3 + 1)], ensure_ascii=False)):
        path.write_text(value, encoding="utf-8")
        invoke("org", "intake", organization["id"], original, "--request-id", "invalid-target-file",
               "--intent", "directive", "--targets", path, expected=2)


def test_cli_loads_constraints_without_search_and_tracks_replacement(cli):
    invoke, workspace, organization, role, _, _ = cli
    unclear = invoke("org", "intake", organization["id"], "This direction still needs discussion", "--request-id", "discussion-1")
    assert unclear["status"] == "unresolved"
    first = invoke("org", "memory", "write", organization["id"], "role", role["id"], "Old research constraint",
                   "--source", "Explicit human constraint", "--kind", "constraint")
    second = invoke("org", "memory", "write", organization["id"], "role", role["id"], "New research constraint",
                    "--source", "Human replacement constraint", "--kind", "constraint", "--supersedes", first["id"])
    task = invoke("org", "task", "create", role["id"], workspace["id"], " unrelated topic ", "--accept", "Check complete")
    agent = register(invoke, workspace, organization)
    appointment = invoke("org", "appointment", "acquire", agent["id"], role["id"])
    execution = invoke("org", "task", "claim", appointment["id"], appointment["token"], "--task-id", task["id"])
    context = invoke("org", "execution", "context", execution["id"], appointment["token"])
    assert [item["id"] for item in context["instructions"]] == [second["id"]]
    invoke("org", "memory", "invalidate", organization["id"], second["id"])
    assert invoke("org", "execution", "context", execution["id"], appointment["token"])["instructions"] == []
    directive = invoke("org", "intake", organization["id"], "Accept measured conclusions only", "--request-id", "directive-1",
                       "--intent", "directive", "--role-id", role["id"])
    revoked = invoke("org", "override", directive["id"])
    assert revoked["status"] == "revoked"
    assert invoke("org", "execution", "context", execution["id"], appointment["token"])["directives"] == []


def test_cli_internal_executor_and_external_effect_have_explicit_results(cli):
    invoke, workspace, organization, role, project, temporary = cli
    task = invoke("org", "task", "create", role["id"], workspace["id"], "Deliver a local artifact", "--accept", "Artifact exists")
    agent = register(invoke, workspace, organization)
    appointment = invoke("org", "appointment", "acquire", agent["id"], role["id"])
    execution = invoke("org", "task", "claim", appointment["id"], appointment["token"], "--task-id", task["id"])
    internal = invoke("org", "execution", "internal", execution["id"], appointment["token"], "fixture-subsession")
    assert internal["execution_id"] == execution["id"]
    assert len(invoke("org", "agent", "list", organization["id"])) == 1
    invoke("org", "execution", "finish", execution["id"], appointment["token"], "done", expected=2)
    # Internal-receipt persistence only; this fixture is not a real native model.
    receipt = temporary / "internal-receipt.json"
    receipt.write_text(json.dumps({"fixture": True, "result": "Local internal task record"}))
    invoke("org", "execution", "finish-internal", internal["id"], appointment["token"], "--result", receipt)
    effect = invoke("org", "effect", "prepare", execution["id"], appointment["token"], "publish-local-1", "Write a local synthetic external result")
    assert effect["status"] == "unknown"
    invoke("org", "effect", "prepare", execution["id"], appointment["token"], "publish-local-1", "Write a local synthetic external result", expected=2)
    marker = project / "external-result.txt"
    marker.write_text("Applied")
    evidence = temporary / "effect-evidence.json"
    evidence.write_text(json.dumps({"read_back": marker.read_text()}))
    resolved = invoke("org", "effect", "resolve", execution["id"], appointment["token"], "publish-local-1", "applied", "--evidence", evidence)
    assert resolved["status"] == "applied"
    known = invoke("org", "effect", "prepare", execution["id"], appointment["token"], "publish-local-1", "Write a local synthetic external result")
    assert known["id"] == effect["id"] and known["status"] == "applied"


def test_cli_role_evolution_moves_work_and_memory_without_deleting_sources(cli):
    invoke, workspace, organization, role, project, temporary = cli
    work = invoke("org", "task", "create", role["id"], workspace["id"], "Continuous research", "--accept", "Artifact readable")
    memory = invoke("org", "memory", "write", organization["id"], "role", role["id"], "Existing research knowledge", "--source", "fixture")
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
    definition.write_text(json.dumps({"responsibilities": ["Research delivery"], "authority": ["Domain advice"],
                                      "scope": ["research/"], "interfaces": ["Research conclusion"]}))
    configured = invoke("org", "role", "configure", role["id"], "--definition", definition)
    assert configured["responsibilities"] == ["Research delivery"]
    agent = register(invoke, workspace, organization)
    replaced = invoke("org", "agent", "replace-model", agent["id"], "fixture-model")
    assert replaced["id"] == agent["id"] and replaced["model"] == "fixture-model"
    work = invoke("org", "task", "create", role["id"], workspace["id"], "Safe write", "--accept", "Content readable")
    appointment = invoke("org", "appointment", "acquire", agent["id"], role["id"])
    execution = invoke("org", "task", "claim", appointment["id"], appointment["token"], "--task-id", work["id"])
    data = temporary / "cas.json"
    data.write_text(json.dumps({"path": "result.txt", "content": "Deliverable that must not be overwritten"}))
    invoke("org", "execution", "write-file", execution["id"], appointment["token"], "--data", data)
    assert (project / "result.txt").read_text() == "Deliverable that must not be overwritten"
    invoke("org", "execution", "write-file", execution["id"], appointment["token"], "--data", data, expected=2)
    assert (project / "result.txt").read_text() == "Deliverable that must not be overwritten"
    internal = invoke("org", "execution", "internal", execution["id"], appointment["token"], "not-spawned-fixture")
    assert internal["status"] == "active"
    invoke("org", "appointment", "release", appointment["id"], appointment["token"])
    assert invoke("org", "execution", "show", execution["id"])["cleanup"] == "unknown"
    evidence = temporary / "cleanup.json"
    evidence.write_text(json.dumps({"actual_state": "Fixture records internal metadata only without a process; host verified no execution resources"}))
    cleaned = invoke("org", "execution", "confirm-cleanup", execution["id"], "--owner-stopped", "--evidence", evidence)
    assert cleaned["cleanup"] == "confirmed"
    invoke("org", "task", "requeue", work["id"], "--reason", "Old fixture confirmed not started; continue existing deliverables")
    target = invoke("org", "role", "create", organization["id"], "Continuation")
    reassigned = invoke("org", "task", "reassign", work["id"], target["id"])
    assert reassigned["owner_role_id"] == target["id"]
    listed = invoke("org", "execution", "list", "--task-id", work["id"])
    assert listed[0]["id"] == execution["id"]
    cancelled = invoke("org", "task", "cancel", work["id"], "--reason", "Explicit human stop")
    assert cancelled["status"] == "cancelled"
    assert (project / "result.txt").read_text() == "Deliverable that must not be overwritten"


def test_ordinary_cli_creation_uses_roles_and_preserves_explicit_collaboration_slice(cli):
    invoke, workspace, organization, role, _, _ = cli
    ordinary = invoke("task", "create", workspace["id"], "Ordinary user goal", "--accept", "Goal achieved")
    assert ordinary["owner_role_id"] is not None
    assert invoke("org", "role", "show", ordinary["owner_role_id"])["organization_id"] == organization["id"]
    selected = invoke("task", "create", workspace["id"], "Explicit responsibility goal", "--accept", "Collaboration complete",
                      "--role-id", role["id"], "--slice-id", "human-collaboration-slice")
    assert selected["owner_role_id"] == role["id"]
    assert selected["slice_id"] == "human-collaboration-slice"
    assert invoke("task", "cancel", selected["id"])["status"] == "cancelled"


def test_cli_adopts_legacy_task_without_copying_its_goal_or_history(cli):
    invoke, workspace, organization, role, _, temporary = cli
    # Compatibility creates historical records; ordinary task create uses canonical Roles without a bypass flag.
    from dataclasses import asdict
    from praxismesh.sdk import Platform
    with Platform(temporary / "state") as platform:
        legacy = asdict(platform.tasks.create(workspace["id"], "Preserve old task deliverables", acceptance=("Original acceptance retained",)))
    assert legacy["owner_role_id"] is None
    adopted = invoke("org", "task", "adopt", legacy["id"], role["id"])
    assert adopted["id"] == legacy["id"] and adopted["goal"] == legacy["goal"]
    assert adopted["owner_role_id"] == role["id"] and tuple(adopted["acceptance"]) == legacy["acceptance"]
    assert invoke("task", "runs", legacy["id"]) == []
    assert [item["id"] for item in invoke("org", "task", "list", role["id"])] == [legacy["id"]]


def test_cli_rejects_nonobject_or_excessive_checkpoint_input(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('["not an object"]')
    with pytest.raises(ValueError, match="JSON object"):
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
        root.parse_args(["org", "intake", "org", "discussion", "--request-id", "req", "--intent", "decision"])
