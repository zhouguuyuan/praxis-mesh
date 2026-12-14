"""Plugin lifecycle, actual declarative consumption and installation safety without networking/third-party execution."""
import asyncio
from copy import deepcopy
import gzip
import io
import json
from pathlib import Path
import tarfile

import pytest

from praxismesh.plugins import HostServices, Manifest, PackageLimits, PluginError, PluginManager, PluginSDK, Registry, UnsupportedPlugin
from praxismesh.plugins.sources import OWNER_MARKER, extract_github, github_source

SHA = "a" * 40


def manifest(plugin_id="example.context", version="1.0.0", *, permissions=None, profiles=None,
             point="context_provider", handler="context.template", config=None, process=False):
    extension = {"id": "main", "point": point, "kind": "process" if process else "declarative"}
    if process:
        extension["command"] = ["python3", "plugin.py"]
    else:
        extension.update(handler=handler, config=config if config is not None else {"template": "Workspace: $workspace_name"})
    return {"schema_version": 1, "id": plugin_id, "name": "Example plugin", "version": version,
            "description": "Local declarative capability for testing", "requires_praxismesh": ">=2.0.0.dev1,<3",
            "permissions": permissions or [], "profiles": profiles or ["developer"], "extensions": [extension]}


def toml(value):
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(toml(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ",".join(toml(key) + "=" + toml(item) for key, item in value.items()) + "}"
    raise TypeError(value)


def manifest_bytes(data):
    return ("\n".join(f"{key} = {toml(value)}" for key, value in data.items()) + "\n").encode()


def package(root, data=None):
    root.mkdir(parents=True)
    (root / "praxismesh-plugin.toml").write_bytes(manifest_bytes(data or manifest()))
    (root / "plugin.py").write_text("raise AssertionError('Installed packages must not be imported or executed')\n")
    (root / "setup.py").write_text("raise AssertionError('Installation scripts must not execute')\n")
    return root


def manager(tmp_path, **kwargs):
    return PluginManager(tmp_path / "state", platform_version="2.0.0.dev1", **kwargs)


def invoke(manager_, **kwargs):
    return asyncio.run(manager_.invoke("example.context", "main", {"workspace_name": "Test project"}, **kwargs))


def archive(data=None, extra=None):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        content = manifest_bytes(data or manifest())
        info = tarfile.TarInfo("repository-commit/praxismesh-plugin.toml")
        info.size = len(content)
        tar.addfile(info, io.BytesIO(content))
        if extra:
            extra(tar)
    return buffer.getvalue()


def test_manifest_version_compatibility_and_roundtrip():
    parsed = Manifest.parse(manifest_bytes(manifest()))
    assert parsed.version == "1.0.0"
    assert parsed.compatible("2.0.0.dev1")
    assert not parsed.compatible("3.0.0")
    assert Manifest.from_json(json.loads(json.dumps(parsed.to_dict()))) == parsed
    assert Manifest.parse(manifest(version="1.0rc1")).version == "1.0rc1"


@pytest.mark.parametrize("mutate", [
    lambda data: data.update(id="../outside"),
    lambda data: data.update(version="main"),
    lambda data: data.update(requires_praxismesh="not a specifier"),
    lambda data: data.update(schema_version=True),
    lambda data: data.update(permissions=["*"]),
    lambda data: data.update(permissions=["network", "network"]),
    lambda data: data.update(profiles=["minimal"]),
    lambda data: data.update(unknown="extra"),
    lambda data: data.update(extensions=[]),
    lambda data: data["extensions"][0].update(point="unknown"),
    lambda data: data["extensions"][0].update(kind="python_import"),
    lambda data: data["extensions"].append(deepcopy(data["extensions"][0])),
    lambda data: data["extensions"][0].update(command=["sh"]),
])
def test_bad_manifest_rejected(mutate):
    data = manifest()
    mutate(data)
    with pytest.raises(PluginError):
        Manifest.parse(data)


def test_install_enable_invoke_disable_uninstall_preserves_user_source(tmp_path):
    source = package(tmp_path / "source")
    before = {path.name: path.read_bytes() for path in source.iterdir()}
    service = manager(tmp_path)
    record = service.install_directory(source)
    assert record["enabled"] is False
    assert record["execution_supported"] is True
    with pytest.raises(PluginError, match="Plugin is disabled"):
        invoke(service)
    service.enable("example.context")
    result = invoke(service)
    assert result["result"]["content"] == "Workspace: Test project"
    assert result["instruction_priority"] == "data_only"
    assert result["result"]["source"].startswith("plugin:example.context@1.0.0/")
    assert PluginManager(tmp_path / "state", platform_version="2.0.0.dev1").get("example.context")["enabled"] is True
    service.disable("example.context")
    with pytest.raises(PluginError, match="Plugin is disabled"):
        invoke(service)
    outcome = service.uninstall("example.context")
    assert outcome["source_deleted"] is False
    assert service.list() == []
    assert {path.name: path.read_bytes() for path in source.iterdir()} == before


def test_same_version_never_overwritten_and_new_version_selected_explicitly(tmp_path):
    first = package(tmp_path / "first")
    second = package(tmp_path / "second", manifest(version="1.1.0", config={"template": "New version: $workspace_name"}))
    service = manager(tmp_path)
    service.install_directory(first)
    service.enable("example.context")
    with pytest.raises(PluginError) as error:
        service.install_directory(first)
    assert error.value.code == "already_installed"
    record = service.install_directory(second)
    assert record["version"] == "1.0.0"
    assert record["installed_version"] == "1.1.0"
    assert record["selected_unchanged"] is True
    assert len(service.versions("example.context")) == 2
    selected = service.select_version("example.context", "1.1.0")
    assert selected["enabled"] is True
    assert invoke(service)["result"]["content"].startswith("New version")
    service.select_version("example.context", "1.0.0")
    assert invoke(service)["result"]["content"].startswith("Workspace")


def test_new_permissions_disable_upgrade_without_grant_and_preserve_old_version(tmp_path):
    source = package(tmp_path / "v1")
    upgrade = package(tmp_path / "v2", manifest(version="2.0.0", permissions=["network"]))
    service = manager(tmp_path)
    service.install_directory(source)
    service.enable("example.context")
    service.install_directory(upgrade)
    assert service.select_version("example.context", "2.0.0")["enabled"] is False
    with pytest.raises(PluginError) as error:
        service.enable("example.context")
    assert error.value.code == "permission_required"
    assert service.enable("example.context", granted_permissions=["network"])["enabled"] is True
    with pytest.raises(PluginError):
        service.enable("example.context", granted_permissions=["workspace.write"])
    assert service.select_version("example.context", "1.0.0")["granted_permissions"] == []


def test_process_plugin_is_metadata_only_and_cannot_be_enabled_or_run(tmp_path):
    data = manifest(permissions=["process.execute"], point="runtime", process=True)
    service = manager(tmp_path)
    record = service.install_directory(package(tmp_path / "source", data))
    assert record["execution_supported"] is False
    assert "OS" in record["extensions"][0]["reason"]
    with pytest.raises(UnsupportedPlugin):
        service.enable("example.context", granted_permissions=["process.execute"])
    assert service.get("example.context")["enabled"] is False
    service.uninstall("example.context")


def test_host_capability_real_callback_requires_declared_and_granted_permissions(tmp_path):
    data = manifest(point="tool", handler="capability.call", permissions=["workspace.read"],
                    config={"capability": "project.summary", "arguments": {"prefix": "Module"}})
    service = manager(tmp_path)
    service.install_directory(package(tmp_path / "source", data))
    service.enable("example.context", granted_permissions=["workspace.read"])
    host = HostServices()
    calls = []

    async def summary(arguments, invocation):
        calls.append((arguments, invocation.plugin_id))
        return {"text": arguments["prefix"] + ":" + arguments["workspace_name"]}

    host.register("project.summary", summary, required_permissions=["workspace.read"])
    result = invoke(service, host=host)
    assert result["result"]["text"] == "Module:Test project"
    assert calls == [({"prefix": "Module", "workspace_name": "Test project"}, "example.context")]
    with pytest.raises(PluginError):
        host.register("project.summary", summary)
    assert host.capabilities()[0]["required_permissions"] == ["workspace.read"]


def test_host_permission_check_cannot_be_bypassed_by_plugin_declaration(tmp_path):
    service = manager(tmp_path)
    data = manifest(point="tool", handler="capability.call", config={"capability": "source.read"})
    service.install_directory(package(tmp_path / "source", data))
    service.enable("example.context")
    host = HostServices()
    calls = []
    host.register("source.read", lambda args, context: calls.append(args), required_permissions=["workspace.read"])
    with pytest.raises(PluginError) as error:
        invoke(service, host=host)
    assert error.value.code == "permission_denied"
    assert calls == []


def test_workflow_consumes_host_capabilities_in_order_and_stops_on_native_denial(tmp_path):
    data = manifest(point="workflow", handler="workflow.sequence", config={"steps": [
        {"capability": "step.record", "arguments": {"number": 1}},
        {"capability": "step.record", "arguments": {"number": 2}},
        {"capability": "step.record", "arguments": {"number": 3}},
    ]})
    service = manager(tmp_path)
    service.install_directory(package(tmp_path / "source", data))
    service.enable("example.context")
    host, calls = HostServices(), []

    def record(arguments, context):
        calls.append(arguments["number"])
        if arguments["number"] == 2:
            raise PermissionError("Native approval denied")
        return arguments

    host.register("step.record", record)
    with pytest.raises(PermissionError):
        invoke(service, host=host)
    assert calls == [1, 2]


def test_workflow_invalid_later_step_does_not_execute_earlier_step(tmp_path):
    data = manifest(point="workflow", handler="workflow.sequence", config={"steps": [
        {"capability": "step.record"}, {"capability": "step.record", "shell": "not allowed"}]})
    service = manager(tmp_path)
    service.install_directory(package(tmp_path / "source", data))
    service.enable("example.context")
    host, calls = HostServices(), []
    host.register("step.record", lambda args, context: calls.append(args))
    with pytest.raises(PluginError):
        invoke(service, host=host)
    assert calls == []


def test_profiles_do_not_auto_grant_permissions_and_minimal_disables_every_plugin(tmp_path):
    service = manager(tmp_path)
    service.install_directory(package(tmp_path / "one"))
    service.install_directory(package(tmp_path / "two", manifest(plugin_id="example.network", permissions=["network"])))
    result = service.apply_profile("Developer")
    assert result["enabled"] == ["example.context"]
    assert result["blocked"][0]["id"] == "example.network"
    assert service.profile() == "developer"
    result = service.apply_profile("Minimal")
    assert result["enabled"] == []
    assert all(not plugin["enabled"] for plugin in service.list())
    assert service.apply_profile("Custom", custom=["example.context"])["enabled"] == ["example.context"]
    with pytest.raises(PluginError):
        service.apply_profile("Custom", custom=["missing.plugin"])
    assert service.get("example.context")["enabled"] is True


def test_github_install_accepts_only_pinned_commit_and_never_executes_archive(tmp_path):
    service, calls = manager(tmp_path), []

    def downloader(url, limit):
        calls.append((url, limit))
        return archive()

    record = service.install_github("example/repository", SHA, downloader=downloader)
    assert record["source"] == {"kind": "github", "repository": "example/repository", "revision": SHA}
    assert record["enabled"] is False
    assert calls[0][0] == f"https://codeload.github.com/example/repository/tar.gz/{SHA}"
    assert list(service.staging.iterdir()) == []
    for revision in ["main", "v1.0.0", "a" * 39, "../bad", "x" * 40]:
        with pytest.raises(PluginError):
            service.install_github("example/repository", revision, downloader=downloader)
    assert len(calls) == 1
    for repository in ["https://evil.test/a", "example/..", "x/y/z", "../x"]:
        with pytest.raises(PluginError):
            github_source(repository, SHA)


def test_registry_identity_and_version_are_enforced_before_activation(tmp_path):
    document = {"schema": "agentos.plugin-index/1", "plugins": [{"id": "example.context", "repository": "example/repository",
                "revision": SHA, "version": "1.0.0", "description": "Example declarative plugin"}]}
    registry = Registry(document)
    entry = registry.get("example.context")
    entry["id"] = "mutated"
    assert registry.entries()[0]["id"] == "example.context"
    service = manager(tmp_path)
    record = service.install_from_registry(registry, "example.context", downloader=lambda *args: archive())
    assert record["version"] == "1.0.0"
    other = manager(tmp_path / "other")
    with pytest.raises(PluginError) as error:
        other.install_from_registry(registry, "example.context", downloader=lambda *args: archive(manifest(plugin_id="wrong.id")))
    assert error.value.code == "identity_mismatch"
    assert other.list() == []
    with pytest.raises(PluginError):
        Registry({"schema": "agentos.plugin-index/1", "plugins": [{**document["plugins"][0], "revision": "main"}]})


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "traversal", "absolute", "fifo", "duplicate", "multiroot"])
def test_unsafe_archives_rejected_without_source_or_core_damage(tmp_path, kind):
    def extra(tar):
        info = tarfile.TarInfo("repository-commit/bad")
        if kind == "symlink":
            info.type, info.linkname = tarfile.SYMTYPE, "/etc"
        elif kind == "hardlink":
            info.type, info.linkname = tarfile.LNKTYPE, "repository-commit/praxismesh-plugin.toml"
        elif kind == "traversal":
            info.name = "repository-commit/../../escape"
        elif kind == "absolute":
            info.name = "/escape"
        elif kind == "fifo":
            info.type = tarfile.FIFOTYPE
        elif kind == "duplicate":
            info.name = "repository-commit/praxismesh-plugin.toml"
        elif kind == "multiroot":
            info.name = "otherroot/file"
        tar.addfile(info, io.BytesIO())
    service = manager(tmp_path)
    with pytest.raises(PluginError):
        service.install_github("example/repository", SHA, downloader=lambda *args: archive(extra=extra))
    assert service.list() == []
    assert not (tmp_path / "escape").exists()
    assert list(service.staging.iterdir()) == []


def test_download_and_decompression_limits_are_bounded(tmp_path):
    service = manager(tmp_path, limits=PackageLimits(max_download_bytes=100))
    with pytest.raises(PluginError) as error:
        service.install_github("example/repository", SHA, downloader=lambda *args: b"x" * 101)
    assert error.value.code == "download_limit"
    destination = tmp_path / "extract"
    destination.mkdir()
    with pytest.raises(PluginError) as error:
        extract_github(gzip.compress(b"x" * 10000), destination, PackageLimits(max_tar_bytes=1000))
    assert error.value.code == "archive_limit"


def test_local_links_and_package_budgets_rejected(tmp_path):
    source = package(tmp_path / "source")
    outside = tmp_path / "outside.txt"
    outside.write_text("user data")
    (source / "linked.txt").symlink_to(outside)
    service = manager(tmp_path)
    with pytest.raises(PluginError):
        service.install_directory(source)
    assert outside.read_text() == "user data"
    (source / "linked.txt").unlink()
    small = manager(tmp_path / "small", limits=PackageLimits(max_file_bytes=10))
    with pytest.raises(PluginError):
        small.install_directory(source)
    assert service.list() == [] and small.list() == []


def test_incompatible_plugin_and_index_version_mismatch_are_not_installed(tmp_path):
    data = manifest()
    data["requires_praxismesh"] = ">=3"
    service = manager(tmp_path)
    with pytest.raises(PluginError) as error:
        service.install_directory(package(tmp_path / "source", data))
    assert error.value.code == "incompatible"
    with pytest.raises(PluginError) as error:
        service.install_github("example/repository", SHA, expected_version="9.0.0", downloader=lambda *args: archive())
    assert error.value.code == "version_mismatch"
    assert service.list() == []


def test_uninstall_refuses_unknown_ownership_and_preserves_registration(tmp_path):
    service = manager(tmp_path)
    source = package(tmp_path / "source")
    service.install_directory(source)
    marker = service.packages / "example.context" / "1.0.0" / OWNER_MARKER
    marker.write_text('{"schema":99}')
    with pytest.raises(PluginError) as error:
        service.uninstall("example.context")
    assert error.value.code == "ownership_unknown"
    assert service.get("example.context")["version"] == "1.0.0"
    assert source.is_dir()


def test_state_symlink_refused_without_writing_target(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    state = tmp_path / "state"
    state.symlink_to(outside, target_is_directory=True)
    with pytest.raises(PluginError):
        PluginManager(state)
    assert list(outside.iterdir()) == []


def test_host_registration_sdk_and_data_budget(tmp_path):
    sdk = PluginSDK()
    sdk.register_handler("integration", "official.echo", lambda context, host: {"echo": context.arguments})
    service = manager(tmp_path, sdk=sdk)
    data = manifest(point="integration", handler="official.echo", config={})
    service.install_directory(package(tmp_path / "source", data))
    service.enable("example.context")
    assert invoke(service)["result"] == {"echo": {"workspace_name": "Test project"}}
    with pytest.raises(PluginError):
        asyncio.run(service.invoke("example.context", "main", {"too_big": "x" * 70000}))
    with pytest.raises(PluginError):
        sdk.register_handler("integration", "official.echo", lambda *args: None)


def test_repository_example_matches_documented_usage(tmp_path):
    service = manager(tmp_path)
    source = Path(__file__).resolve().parents[1] / "examples/plugin"
    service.install_directory(source)
    service.enable("example.context")
    result = asyncio.run(service.invoke("example.context", "summary", {
        "workspace_name": "Example project", "task_goal": "Describe current module responsibilities"}))
    assert "Example project" in result["result"]["content"]
    assert "Describe current module responsibilities" in result["result"]["content"]
    service.disable("example.context")
    service.uninstall("example.context")
    assert service.list() == []
    assert (source / "praxismesh-plugin.toml").is_file()


def test_uninstall_later_ownership_failure_restores_earlier_version(tmp_path):
    service = manager(tmp_path)
    service.install_directory(package(tmp_path / "v1"))
    service.install_directory(package(tmp_path / "v2", manifest(version="1.1.0")))
    first = service.packages / "example.context/1.0.0"
    second = service.packages / "example.context/1.1.0"
    (second / OWNER_MARKER).write_text('{"bad":"ownership"}')
    with pytest.raises(PluginError) as error:
        service.uninstall("example.context")
    assert error.value.code == "ownership_unknown"
    assert first.is_dir() and second.is_dir()
    assert len(service.versions("example.context")) == 2
    assert list(service.staging.iterdir()) == []


def test_uninstall_failed_restore_preserves_recovery_files(tmp_path, monkeypatch):
    import praxismesh.plugins.manager as module
    service = manager(tmp_path)
    service.install_directory(package(tmp_path / "v1"))
    service.install_directory(package(tmp_path / "v2", manifest(version="1.1.0")))
    second = service.packages / "example.context/1.1.0"
    (second / OWNER_MARKER).write_text('{"bad":"ownership"}')
    real_rename = module.os.rename

    def refuse_restore(source, target):
        if "uninstall-" in str(source) and str(service.packages) in str(target):
            raise PermissionError("Simulated recovery denied")
        return real_rename(source, target)

    monkeypatch.setattr(module.os, "rename", refuse_restore)
    with pytest.raises(PluginError) as error:
        service.uninstall("example.context")
    assert error.value.code == "uninstall_recovery_required"
    recovery = list(service.staging.glob("uninstall-*"))
    assert len(recovery) == 1
    assert list(recovery[0].rglob(OWNER_MARKER))
    assert (recovery[0] / "0/praxismesh-plugin.toml").is_file()
    assert len(service.versions("example.context")) == 2


def test_template_amplification_is_rejected_before_building_large_output(tmp_path):
    service = manager(tmp_path)
    data = manifest(config={"template": "$value" * 1000})
    service.install_directory(package(tmp_path / "source", data))
    service.enable("example.context")
    with pytest.raises(PluginError) as error:
        asyncio.run(service.invoke("example.context", "main", {"value": "x" * 40000}))
    assert error.value.code == "data_limit"


def test_template_missing_variable_is_actionable_not_silent(tmp_path):
    service = manager(tmp_path)
    service.install_directory(package(tmp_path / "source"))
    service.enable("example.context")
    with pytest.raises(PluginError) as error:
        asyncio.run(service.invoke("example.context", "main", {}))
    assert error.value.code == "missing_template_argument"
