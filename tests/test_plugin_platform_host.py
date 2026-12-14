"""Install a declarative plugin and consume real read-only Platform services without network or Runtime execution."""
import asyncio
import json
from pathlib import Path

import pytest

from praxismesh.plugins import PluginError, PluginManager, UnsupportedPlugin
from praxismesh.plugins.platform_host import platform_host
from praxismesh.sdk import Platform


@pytest.fixture
def platform(tmp_path):
    def forbidden(*args, **kwargs):
        raise AssertionError("Read-only plugins must not start a Runtime")
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / "main.py").write_text("def hello():\n    return 1\n")
    with Platform(tmp_path / "state", runtime_factory=forbidden) as platform:
        current = platform.workspaces.attach(workspace)
        task = platform.tasks.create(current.id, "Read project summary", acceptance=("Read-only results stay within the bound scope",), slice_id="slice-a")
        run = platform.tasks.create_run(task.id, "fixture")
        yield platform, current, task, run


def install(tmp_path, capability="context.search", *, permissions=("context.read",), workflow=False):
    package = tmp_path / "package"
    package.mkdir()
    config = ('steps = [{capability="project.map"}, {capability="task.get"}]' if workflow
              else 'capability = ' + json.dumps(capability))
    (package / "praxismesh-plugin.toml").write_text(
        'schema_version = 1\nid = "example.platform"\nname = "Read-only platform plugin"\n'
        'version = "1.0.0"\ndescription = "Integration test"\nrequires_praxismesh = ">=2.0.0.dev1,<3"\n'
        'profiles = ["developer"]\npermissions = ' + json.dumps(list(permissions)) + '\n'
        '[[extensions]]\nid = "main"\nkind = "declarative"\npoint = "' + ('workflow' if workflow else 'tool') + '"\n'
        'handler = "' + ('workflow.sequence' if workflow else 'capability.call') + '"\n'
        '[extensions.config]\n' + config + '\n')
    manager = PluginManager(tmp_path / "plugins-state")
    manager.install_directory(package)
    return manager


def invoke(manager, host, arguments=None):
    return asyncio.run(manager.invoke("example.platform", "main", arguments, host=host))


def enabled(tmp_path, capability="context.search", *, permissions=("context.read",), workflow=False):
    manager = install(tmp_path, capability, permissions=permissions, workflow=workflow)
    manager.enable("example.platform", granted_permissions=permissions)
    return manager


def seed(platform, workspace, task, run):
    peer = platform.tasks.create(workspace.id, "Same-slice task", acceptance=("Check isolation",), slice_id=task.slice_id)
    other = platform.tasks.create(workspace.id, "Different-slice task", acceptance=("Check isolation",), slice_id="slice-b")
    peer_run = platform.tasks.create_run(peer.id, "fixture")
    other_run = platform.tasks.create_run(other.id, "fixture")
    engine = platform.context(run_id=run.id)
    own = engine.scope_for_run(run.id)
    rows = {}
    for name, scope, target in [
        ("global", own, "global"), ("workspace", own, "workspace"),
        ("own", own, "task"), ("session", own, "session"),
        ("peer", engine.scope_for_run(peer_run.id), "task"),
        ("peer-session", engine.scope_for_run(peer_run.id), "session"),
        ("other", engine.scope_for_run(other_run.id), "task"),
    ]:
        rows[name] = engine.write(scope, "needle " + name, source="fixture:" + name, target=target)
    return engine, own, rows


def test_installed_plugin_reads_saved_map_without_scanning_or_starting(platform, tmp_path):
    app, workspace, task, run = platform
    host = platform_host(app, run_id=run.id)
    manager = enabled(tmp_path, "project.map", permissions=("workspace.read",))
    before = app.events(workspace.id)
    assert invoke(manager, host)["result"]["status"] == "missing"
    assert app.project_map(workspace.id) is None
    assert app.events(workspace.id) == before
    app.scan(workspace.id)
    result = invoke(manager, host)
    assert result["instruction_priority"] == "data_only"
    value = result["result"]
    assert value["status"] == "complete"
    assert value["runtime_verified"] is False
    assert value["model_understanding"] == "unknown"
    assert value["regions"][0]["responsibility"] is None
    assert value["regions"][0]["understanding"] == "unknown"
    assert app.tasks.get_run(run.id).status == "pending"
    assert app.tasks.get(task.id).status != "succeeded"


def test_run_search_keeps_slice_session_and_workspace_isolation(platform, tmp_path):
    app, workspace, task, run = platform
    engine, scope, rows = seed(app, workspace, task, run)
    second_root = tmp_path / "other-project"
    second_root.mkdir()
    other_workspace = app.workspaces.attach(second_root)
    other_engine = app.context(workspace_id=other_workspace.id)
    other_engine.write(other_engine.workspace_scope(other_workspace.id), "needle foreign", source="foreign")
    manager = enabled(tmp_path)
    host = platform_host(app, run_id=run.id)
    result = invoke(manager, host, {"query": "needle"})["result"]
    assert {row["id"] for row in result["records"]} == {rows[key]["id"] for key in ("global", "workspace", "own", "peer", "session")}
    assert all(row["instruction_priority"] == "data_only" and row["source"].startswith("fixture:")
               for row in result["records"])
    engine.invalidate(scope, rows["own"]["id"])
    assert rows["own"]["id"] not in {row["id"] for row in invoke(manager, host, {"query": "needle"})["result"]["records"]}


def test_workspace_binding_cannot_read_task_or_session(platform, tmp_path):
    app, workspace, task, run = platform
    _, _, rows = seed(app, workspace, task, run)
    host = platform_host(app, workspace_id=workspace.id)
    manager = enabled(tmp_path)
    result = invoke(manager, host, {"query": "needle"})["result"]["records"]
    assert {row["id"] for row in result} == {rows[key]["id"] for key in ("global", "workspace")}
    assert {row["name"] for row in host.capabilities()} == {"project.map", "context.search"}


def test_task_get_reads_only_bound_task_without_changing_status(platform, tmp_path):
    app, workspace, task, run = platform
    manager = enabled(tmp_path, "task.get")
    value = invoke(manager, platform_host(app, run_id=run.id))["result"]
    assert value["id"] == task.id and value["goal"] == task.goal
    assert value["status"] == app.tasks.get(task.id).status
    assert value["goal_truncated"] is False
    assert "context" not in value and "progress" not in value


@pytest.mark.parametrize("key", ["workspace_id", "run_id", "task_id", "slice_id", "session_owner", "scope"])
def test_plugin_cannot_override_bound_identity(platform, tmp_path, key):
    app, workspace, _, run = platform
    manager = enabled(tmp_path)
    with pytest.raises(PluginError, match="only trusted hosts bind") as error:
        invoke(manager, platform_host(app, run_id=run.id), {"query": "needle", key: "foreign"})
    assert error.value.code == "invalid_data"


@pytest.mark.parametrize("arguments", [
    {}, {"query": ""}, {"query": " "}, {"query": 1}, {"query": "x" * 401},
    {"query": "x", "limit": True}, {"query": "x", "limit": 0},
    {"query": "x", "limit": 11}, {"query": "x", "limit": 1.0},
])
def test_search_rejects_invalid_input(platform, tmp_path, arguments):
    app, workspace, _, _ = platform
    manager = enabled(tmp_path)
    with pytest.raises(PluginError) as error:
        invoke(manager, platform_host(app, workspace_id=workspace.id), arguments)
    assert error.value.code == "invalid_data"


@pytest.mark.parametrize("arguments", [{"offset": -1}, {"offset": True}, {"offset": 1.5},
                                       {"limit": 11}, {"limit": 0}, {"limit": False}])
def test_map_pagination_rejects_invalid_input(platform, tmp_path, arguments):
    app, workspace, _, _ = platform
    manager = enabled(tmp_path, "project.map", permissions=("workspace.read",))
    with pytest.raises(PluginError) as error:
        invoke(manager, platform_host(app, workspace_id=workspace.id), arguments)
    assert error.value.code == "invalid_data"


def test_map_pages_use_stable_real_region_ids(platform, tmp_path):
    app, workspace, _, _ = platform
    root = tmp_path / "project"
    for index in range(15):
        directory = root / f"module{index}"
        directory.mkdir()
        (directory / "code.py").write_text("value = 1\n")
    document = app.scan(workspace.id)
    manager = enabled(tmp_path, "project.map", permissions=("workspace.read",))
    host = platform_host(app, workspace_id=workspace.id)
    first = invoke(manager, host, {"limit": 10})["result"]
    second = invoke(manager, host, {"offset": first["next_offset"]})["result"]
    actual = [row["id"] for page in (first, second) for row in page["regions"]]
    assert actual == [region["id"] for region in document["physical"]["regions"]]
    assert second["next_offset"] is None


def test_map_preserves_inference_unknown_validation_and_truncation(platform, tmp_path, monkeypatch):
    app, workspace, _, _ = platform
    document = app.scan(workspace.id)
    region = document["physical"]["regions"][0]
    region["understanding"] = "model_inferred"
    region["responsibility"] = "模型职责🙂" * 1000
    document["semantic"]["model_understanding"] = "model_inferred"
    document["semantic"].pop("runtime_verified")
    monkeypatch.setattr(app, "project_map", lambda workspace_id: document)
    manager = enabled(tmp_path, "project.map", permissions=("workspace.read",))
    result = invoke(manager, platform_host(app, workspace_id=workspace.id))["result"]
    assert result["model_understanding"] == "model_inferred"
    assert result["runtime_verified"] is None
    assert result["regions"][0]["understanding"] == "model_inferred"
    assert result["regions"][0]["responsibility_truncated"] is True
    assert region["responsibility"].startswith(result["regions"][0]["responsibility"])
    assert len(result["regions"][0]["responsibility"].encode()) <= 2048


def test_binding_rejects_changed_run_ownership(platform, tmp_path):
    app, workspace, task, run = platform
    host = platform_host(app, run_id=run.id)
    other = app.tasks.create(workspace.id, "Another task slice", acceptance=("Preserve isolation",), slice_id="other-slice")
    # Simulate host migration/repair; old bindings must not silently gain another slice’s visibility.
    with app.store.transaction() as db:
        db.execute("UPDATE runs SET task_id=? WHERE id=?", (other.id, run.id))
    manager = enabled(tmp_path, "task.get")
    with pytest.raises(PluginError) as error:
        invoke(manager, host)
    assert error.value.code == "scope_changed"


def test_memory_snippets_are_bounded_and_do_not_mutate_source(platform, tmp_path):
    app, workspace, _, _ = platform
    engine = app.context(workspace_id=workspace.id)
    scope = engine.workspace_scope(workspace.id)
    content = "needle " + "内容🙂" * 4000
    source = "来源🙂" * 400
    for _ in range(10):
        record = engine.write(scope, content, source=source)
    manager = enabled(tmp_path)
    value = invoke(manager, platform_host(app, workspace_id=workspace.id), {"query": "needle"})["result"]
    assert len(value["records"]) == 10
    assert len(json.dumps(value, ensure_ascii=False).encode()) < 64 * 1024
    for row in value["records"]:
        assert row["content_truncated"] and row["source_truncated"]
        assert content.startswith(row["content"]) and source.startswith(row["source"])
        assert len(row["content"].encode()) <= 3072 and len(row["source"].encode()) <= 1024
    assert engine.get(scope, record["id"])["content"] == content


def test_permissions_still_require_explicit_grants(platform, tmp_path):
    app, workspace, _, _ = platform
    manager = install(tmp_path)
    with pytest.raises(PluginError) as error:
        manager.enable("example.platform")
    assert error.value.code == "permission_required"
    manager.enable("example.platform", granted_permissions=["context.read"])
    assert invoke(manager, platform_host(app, workspace_id=workspace.id), {"query": "x"})["result"]["records"] == []


def test_host_rejects_permission_not_declared_by_plugin(platform, tmp_path):
    app, workspace, _, _ = platform
    manager = enabled(tmp_path, "project.map", permissions=("context.read",))
    with pytest.raises(PluginError) as error:
        invoke(manager, platform_host(app, workspace_id=workspace.id))
    assert error.value.code == "permission_denied"


@pytest.mark.parametrize("capability", ["task.get", "context.write", "task.run", "shell.execute"])
def test_workspace_host_exposes_no_task_or_write_execution_capability(platform, tmp_path, capability):
    app, workspace, _, _ = platform
    manager = enabled(tmp_path, capability)
    with pytest.raises(UnsupportedPlugin):
        invoke(manager, platform_host(app, workspace_id=workspace.id))


@pytest.mark.parametrize("kind", ["neither", "both", "missing-workspace", "missing-run"])
def test_binding_requires_exactly_one_real_identity(platform, kind):
    app, workspace, _, run = platform
    kwargs = {"neither": {}, "both": {"workspace_id": workspace.id, "run_id": run.id},
              "missing-workspace": {"workspace_id": "missing"}, "missing-run": {"run_id": "missing"}}[kind]
    with pytest.raises(ValueError):
        platform_host(app, **kwargs)


def test_shipped_example_installs_and_consumes_real_platform(platform, tmp_path):
    app, workspace, _, _ = platform
    app.scan(workspace.id)
    engine = app.context(workspace_id=workspace.id)
    memory = engine.write(engine.workspace_scope(workspace.id), "Example knowledge: maps are static observations", source="example")
    manager = PluginManager(tmp_path / "example-state")
    manager.install_directory(Path(__file__).resolve().parents[1] / "examples/platform-plugin")
    manager.enable("example.platform", granted_permissions=["workspace.read", "context.read"])
    result = asyncio.run(manager.invoke("example.platform", "overview",
                                       host=platform_host(app, workspace_id=workspace.id)))
    assert result["result"]["steps"][0]["status"] == "complete"
    assert result["result"]["steps"][1]["records"][0]["id"] == memory["id"]


def test_workflow_consumes_same_platform_services_without_runtime(platform, tmp_path):
    app, workspace, task, run = platform
    manager = enabled(tmp_path, permissions=("workspace.read", "context.read"), workflow=True)
    before = app.events(workspace.id, task_id=task.id)
    result = invoke(manager, platform_host(app, run_id=run.id))["result"]
    assert result["steps"][0]["status"] == "missing"
    assert result["steps"][1]["id"] == task.id
    assert app.events(workspace.id, task_id=task.id) == before
    assert app.tasks.get_run(run.id).status == "pending"
