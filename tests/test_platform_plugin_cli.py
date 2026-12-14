"""Root CLI -> Manager -> fixed-scope HostServices -> actual Platform, with zero Runtime calls."""
import json
from pathlib import Path

import pytest

from praxismesh.cli import main
from praxismesh.sdk import Platform


@pytest.fixture
def state(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Read-only plugin CLI must not start models/runtimes")
    monkeypatch.setattr(Platform, "run", forbidden)
    home = tmp_path / "state"
    project = tmp_path / "project"
    project.mkdir()
    (project / "hello.py").write_text("def hello():\n    return 1\n")
    with Platform(home) as app:
        workspace = app.workspaces.attach(project)
        task = app.tasks.create(workspace.id, "Current task goal", acceptance=("Read-only verification",), slice_id="slice-a")
        other = app.tasks.create(workspace.id, "Another task fragment", acceptance=("Isolation verification",), slice_id="slice-b")
        run = app.tasks.create_run(task.id, "fixture")
        other_run = app.tasks.create_run(other.id, "fixture")
        engine = app.context(run_id=run.id)
        own_scope = engine.scope_for_run(run.id)
        other_scope = engine.scope_for_run(other_run.id)
        memories = {}
        for name, scope, target in [("public", own_scope, "workspace"), ("private", own_scope, "task"),
                                    ("session", own_scope, "session"), ("other", other_scope, "task")]:
            memories[name] = engine.write(scope, "needle " + name, source="fixture:" + name, target=target)["id"]
        document = app.scan(workspace.id)
    return {"home": home, "workspace": workspace, "task": task, "run": run,
            "other_run": other_run, "memories": memories, "document": document, "tmp_path": tmp_path}


def call(state, capsys, *arguments):
    code = main(["--data-home", str(state["home"]), "plugin", *arguments])
    captured = capsys.readouterr()
    return code, json.loads(captured.out) if captured.out.strip() else None, captured.err


def install(state, capsys, *, grant=True):
    source = Path(__file__).resolve().parents[1] / "examples/platform-plugin"
    code, value, error = call(state, capsys, "install", str(source))
    assert code == 0 and not error and value["enabled"] is False
    if grant:
        code, value, error = call(state, capsys, "enable", "example.platform", "--grant", "workspace.read", "--grant", "context.read")
        assert code == 0 and not error and value["enabled"] is True


def invoke(state, capsys, extension="memory", *, arguments=None, options=()):
    path = state["tmp_path"] / "arguments.json"
    path.write_text(json.dumps({"query": "needle"} if arguments is None else arguments))
    return call(state, capsys, "invoke", "example.platform", extension, "--arguments", str(path), *options)


def test_workspace_cli_reads_only_public_memory(state, capsys):
    install(state, capsys)
    code, value, error = invoke(state, capsys, options=("--platform-context", "--workspace-id", state["workspace"].id))
    assert code == 0 and not error
    assert {record["id"] for record in value["result"]["records"]} == {state["memories"]["public"]}
    assert value["instruction_priority"] == "data_only"
    assert value["result"]["records"][0]["source"] == "fixture:public"


def test_run_cli_derives_real_slice_and_session(state, capsys):
    install(state, capsys)
    code, value, error = invoke(state, capsys, options=("--platform-context", "--run-id", state["run"].id))
    assert code == 0 and not error
    assert {row["id"] for row in value["result"]["records"]} == {state["memories"][name] for name in ("public", "private", "session")}
    with Platform(state["home"]) as app:
        assert app.tasks.get_run(state["run"].id).status == "pending"


def test_map_cli_reuses_saved_document_with_unknown_understanding(state, capsys):
    install(state, capsys)
    code, value, error = invoke(state, capsys, "map", arguments={"limit": 1},
                                options=("--platform-context", "--workspace-id", state["workspace"].id))
    assert code == 0 and not error
    result = value["result"]
    assert result["status"] == state["document"]["status"]
    assert result["regions"][0]["id"] == state["document"]["physical"]["regions"][0]["id"]
    assert result["runtime_verified"] is False and result["model_understanding"] == "unknown"


def test_task_cli_reads_current_run_task_not_user_supplied_id(state, capsys):
    source = state["tmp_path"] / "task-plugin"
    source.mkdir()
    (source / "praxismesh-plugin.toml").write_text('''schema_version=1
id="example.task"
name="Read-only task"
description="Bound through an actual Run"
version="1.0.0"
requires_praxismesh=">=2.0.0a1,<3"
permissions=["context.read"]
profiles=[]
[[extensions]]
id="current"
point="tool"
kind="declarative"
handler="capability.call"
[extensions.config]
capability="task.get"
''')
    assert call(state, capsys, "install", str(source))[0] == 0
    assert call(state, capsys, "enable", "example.task", "--grant", "context.read")[0] == 0
    arguments = state["tmp_path"] / "task-arguments.json"
    arguments.write_text("{}")
    command = ("invoke", "example.task", "current", "--arguments", str(arguments), "--platform-context", "--run-id", state["run"].id)
    code, value, error = call(state, capsys, *command)
    assert code == 0 and not error
    assert value["result"]["id"] == state["task"].id and value["result"]["goal"] == state["task"].goal
    arguments.write_text(json.dumps({"task_id": "foreign"}))
    code, _, error = call(state, capsys, *command)
    assert code == 2 and "only trusted hosts bind" in error


@pytest.mark.parametrize("options, message", [
    (("--platform-context",), "requires --workspace-id or --run-id"),
    (("--run-id", "missing"), "requires explicit --platform-context"),
    (("--platform-context", "--run-id", "missing"), "Run does not exist"),
    (("--platform-context", "--workspace-id", "missing"), "Workspace does not exist"),
])
def test_cli_context_is_explicit_and_requires_real_identity(state, capsys, options, message):
    install(state, capsys)
    code, _, error = invoke(state, capsys, options=options)
    assert code == 2 and message in error


def test_cli_rejects_conflicting_workspace_and_run(state, capsys):
    install(state, capsys)
    with pytest.raises(SystemExit) as error:
        invoke(state, capsys, options=("--platform-context", "--workspace-id", state["workspace"].id,
                                       "--run-id", state["other_run"].id))
    assert error.value.code == 2
    capsys.readouterr()


@pytest.mark.parametrize("key", ["workspace_id", "task_id", "run_id", "slice_id", "session_owner"])
def test_json_arguments_cannot_override_cli_binding(state, capsys, key):
    install(state, capsys)
    code, _, error = invoke(state, capsys, arguments={"query": "needle", key: "foreign"},
                            options=("--platform-context", "--run-id", state["run"].id))
    assert code == 2 and "only trusted hosts bind" in error


def test_without_flag_does_not_expose_host_services(state, capsys):
    install(state, capsys)
    code, _, error = invoke(state, capsys)
    assert code == 2 and "HostServices" in error


def test_platform_flag_does_not_grant_manifest_permissions(state, capsys):
    install(state, capsys, grant=False)
    assert call(state, capsys, "enable", "example.platform")[0] == 2
    code, _, error = invoke(state, capsys, options=("--platform-context", "--workspace-id", state["workspace"].id))
    assert code == 2 and "Plugin is disabled" in error


def test_access_flag_cannot_turn_readonly_host_into_writer(state, capsys):
    install(state, capsys)
    code, value, error = invoke(state, capsys, options=("--platform-context", "--workspace-id", state["workspace"].id,
                                                       "--access", "read-write"))
    assert code == 0 and not error
    assert {row["id"] for row in value["result"]["records"]} == {state["memories"]["public"]}
    with Platform(state["home"]) as app:
        engine = app.context(workspace_id=state["workspace"].id)
        assert engine.get(engine.workspace_scope(state["workspace"].id), state["memories"]["public"])["content"] == "needle public"


def test_platform_services_are_not_silently_ignored_by_process_mode(state, capsys):
    install(state, capsys)
    arguments = state["tmp_path"] / "arguments.json"
    arguments.write_text("{}")
    code, _, error = call(state, capsys, "--process-sandbox", "invoke", "example.platform", "map", "--arguments", str(arguments),
                          "--platform-context", "--workspace-id", state["workspace"].id)
    assert code == 2 and "do not support HostServices RPC" in error
