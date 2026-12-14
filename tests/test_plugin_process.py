"""Actual model-free sandbox acceptance; command construction/mocks do not prove OS isolation."""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import time

import pytest

from praxismesh.plugins import PluginError, PluginManager, UnsupportedPlugin
from praxismesh.plugins.sandbox import BubblewrapSandbox, SandboxLimits, _workspace
from praxismesh.plugins.sources import OWNER_MARKER, PackageLimits, copy_package


@pytest.fixture(scope="module")
def sandbox():
    value = BubblewrapSandbox()
    status = value.support()
    if not status["supported"]:
        pytest.skip(f"Host does not support the actual sandbox: {status['reason']}")
    return value


def install(tmp_path, body, *, sandbox=None, permissions=(), limits=None):
    source = tmp_path / "source"
    source.mkdir()
    (source / "worker.py").write_text(body, encoding="utf-8")
    (source / "praxismesh-plugin.toml").write_text(
        'schema_version=1\nid="example.process"\nname="Offline process example"\nversion="1.0.0"\n'
        'description="Actual boundary test"\nrequires_praxismesh=">=2.0.0a1,<3"\n'
        f'permissions={json.dumps(["process.execute", *permissions])}\nprofiles=["developer"]\n'
        '[[extensions]]\nid="main"\npoint="tool"\nkind="process"\n'
        'command=["/usr/bin/python3","-I","/plugin/worker.py"]\n', encoding="utf-8")
    manager = PluginManager(tmp_path / "state", platform_version="2.0.0a1", sandbox=sandbox, limits=limits)
    manager.install_directory(source)
    return manager


def enable(manager, *permissions):
    return manager.enable("example.process", granted_permissions=["process.execute", *permissions])


def invoke(manager, **kwargs):
    return asyncio.run(manager.invoke("example.process", "main", **kwargs))["result"]


def test_default_host_still_never_executes_third_party_process(tmp_path):
    manager = install(tmp_path, 'raise RuntimeError("Must not execute")')
    with pytest.raises(UnsupportedPlugin):
        enable(manager)
    assert manager.get("example.process")["enabled"] is False


def test_real_process_protocol_and_manager_lifecycle(tmp_path, sandbox):
    manager = install(tmp_path, 'import sys,json\nr=json.load(sys.stdin)\nprint(json.dumps(r))', sandbox=sandbox)
    assert manager.get("example.process")["execution_supported"] is True
    with pytest.raises(PluginError, match="not explicitly granted"):
        manager.enable("example.process")
    enable(manager)
    result = invoke(manager, arguments={"goal": "Offline test"})
    assert result["data"]["schema"] == "agentos.plugin-process/1"
    assert result["data"]["arguments"] == {"goal": "Offline test"}
    assert result["data"]["workspace"] is None
    assert result["execution"]["returncode"] == 0
    assert result["execution"]["max_processes"] == 1
    manager.disable("example.process")
    with pytest.raises(PluginError, match="Plugin is disabled"):
        invoke(manager)
    manager.uninstall("example.process")
    assert (tmp_path / "source/worker.py").exists()


def test_no_host_home_environment_state_or_package_writes(tmp_path, sandbox, monkeypatch):
    monkeypatch.setenv("PRIVATE_TEST_TOKEN", "test-value-not-a-credential")
    secret = tmp_path / "state/platform.sqlite3"
    body = f'''import os,json,pathlib
r={{"secret": pathlib.Path({str(secret)!r}).exists(), "host_home":pathlib.Path({str(Path.home())!r}).exists(),
   "token":os.environ.get("PRIVATE_TEST_TOKEN"), "pwd":os.getcwd(), "workspace":pathlib.Path("/workspace").exists()}}
try:
    pathlib.Path("/plugin/new.py").write_text("not allowed")
    r["package_write"]=True
except OSError:
    r["package_write"]=False
print(json.dumps(r))
'''
    manager = install(tmp_path, body, sandbox=sandbox)
    secret.write_text("Test private state only")
    enable(manager)
    result = invoke(manager)["data"]
    assert result == {"secret": False, "host_home": False, "token": None, "pwd": "/tmp",
                      "workspace": False, "package_write": False}
    assert secret.read_text() == "Test private state only"


def test_network_fork_and_threads_are_actually_denied(tmp_path, sandbox):
    body = '''import json,os,socket,threading
r={}
for name,call in [("fork",os.fork),("socket",socket.socket),("socketpair",socket.socketpair)]:
    try:
        call()
        r[name]="unexpected_allowed"
    except OSError as e:
        r[name]=e.errno
try:
    t=threading.Thread(target=lambda: None); t.start(); t.join()
    r["thread"]="unexpected_allowed"
except RuntimeError:
    r["thread"]="denied"
print(json.dumps(r))
'''
    manager = install(tmp_path, body, sandbox=sandbox)
    enable(manager)
    assert invoke(manager)["data"] == {"fork": 1, "socket": 1, "socketpair": 1, "thread": "denied"}


def test_workspace_read_only_and_symlink_cannot_expose_host_sibling(tmp_path, sandbox):
    project = tmp_path / "project"
    project.mkdir()
    (project / "source.txt").write_text("project data")
    outside = tmp_path / "outside.txt"
    outside.write_text("private sibling")
    (project / "escape").symlink_to(outside)
    body = '''import json,pathlib
p=pathlib.Path("/workspace")
r={"text":(p/"source.txt").read_text(),"escaped":(p/"escape").exists()}
try:
    (p/"new.txt").write_text("denied"); r["wrote"]=True
except OSError:
    r["wrote"]=False
print(json.dumps(r))
'''
    manager = install(tmp_path, body, sandbox=sandbox, permissions=["workspace.read"])
    enable(manager, "workspace.read")
    assert invoke(manager, workspace=project)["data"] == {"text": "project data", "escaped": False, "wrote": False}
    assert not (project / "new.txt").exists()


def test_explicit_workspace_write_requires_read_and_write_grants(tmp_path, sandbox):
    project = tmp_path / "project"
    project.mkdir()
    manager = install(tmp_path, 'import pathlib\npathlib.Path("/workspace/result.txt").write_text("delivered")\nprint("{}")',
                      sandbox=sandbox, permissions=["workspace.read", "workspace.write"])
    with pytest.raises(PluginError):
        enable(manager, "workspace.read")
    enable(manager, "workspace.read", "workspace.write")
    result = invoke(manager, workspace=project, workspace_access="read-write")
    assert result["execution"]["workspace_access"] == "read-write"
    assert (project / "result.txt").read_text() == "delivered"


def test_workspace_cannot_be_mounted_without_grants(tmp_path, sandbox):
    project = tmp_path / "project"
    project.mkdir()
    manager = install(tmp_path, 'print("{}")', sandbox=sandbox)
    enable(manager)
    with pytest.raises(PluginError) as error:
        invoke(manager, workspace=project)
    assert error.value.code == "permission_denied"


@pytest.mark.parametrize("which", ["root", "home", "state", "state_child", "state_parent"])
def test_workspace_rejects_home_and_any_platform_state_overlap(tmp_path, sandbox, which):
    manager = install(tmp_path, 'print("{}")', sandbox=sandbox, permissions=["workspace.read"])
    enable(manager, "workspace.read")
    child = manager.root / "private"
    child.mkdir()
    paths = {"root": Path("/"), "home": Path.home(), "state": manager.root.parent,
             "state_child": child, "state_parent": tmp_path}
    with pytest.raises(PluginError) as error:
        invoke(manager, workspace=paths[which])
    assert error.value.code == "unsafe_workspace"


def test_workspace_mount_pins_inode_before_paths_can_be_swapped(tmp_path, sandbox, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    (project / "source.txt").write_text("original")
    manager = install(tmp_path, 'import pathlib,json\nprint(json.dumps({"text":pathlib.Path("/workspace/source.txt").read_text()}))',
                      sandbox=sandbox, permissions=["workspace.read"])
    enable(manager, "workspace.read")
    original = asyncio.create_subprocess_exec

    async def swap(*args, **kwargs):
        project.rename(tmp_path / "original-project")
        project.symlink_to(manager.root.parent, target_is_directory=True)
        return await original(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", swap)
    assert invoke(manager, workspace=project)["data"] == {"text": "original"}


def test_mount_and_filter_descriptors_are_not_exposed_to_plugin(tmp_path, sandbox):
    project = tmp_path / "project"
    project.mkdir()
    body = '''import os,json
fds=[]
for name in os.listdir("/proc/self/fd"):
    if int(name)>2:
        try:
            fds.append(os.readlink("/proc/self/fd/"+name))
        except FileNotFoundError:
            pass
print(json.dumps({"fds":fds}))
'''
    manager = install(tmp_path, body, sandbox=sandbox, permissions=["workspace.read"])
    enable(manager, "workspace.read")
    assert invoke(manager, workspace=project)["data"] == {"fds": []}


def test_project_inside_home_is_allowed_but_whole_home_is_not(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = home / "project"
    project.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    assert _workspace(project, "read-only", {"workspace.read"}, ()) == project
    with pytest.raises(PluginError):
        _workspace(home, "read-only", {"workspace.read"}, ())


def test_workspace_mount_symlink_is_rejected(tmp_path, sandbox):
    project = tmp_path / "project"
    project.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(project, target_is_directory=True)
    manager = install(tmp_path, 'print("{}")', sandbox=sandbox, permissions=["workspace.read"])
    enable(manager, "workspace.read")
    with pytest.raises(PluginError) as error:
        invoke(manager, workspace=alias)
    assert error.value.code == "unsafe_workspace"


def test_network_permission_never_turns_into_shared_host_network(tmp_path, sandbox):
    manager = install(tmp_path, 'print("{}")', sandbox=sandbox, permissions=["network"])
    with pytest.raises(UnsupportedPlugin, match="provides no network"):
        enable(manager, "network")
    assert manager.get("example.process")["execution_supported"] is False


@pytest.mark.parametrize("body,code", [
    ('print("{bad}")', "invalid_output"), ('print("[]")', "invalid_output"),
    ('print(\'{"a":1,"a":2}\')', "invalid_output"), ('print(\'{"a":NaN}\')', "invalid_output"),
    ('print("{}\\n{}")', "invalid_output"), ('raise SystemExit(7)', "process_failed"),
])
def test_invalid_output_and_nonzero_never_report_success(tmp_path, sandbox, body, code):
    manager = install(tmp_path, body, sandbox=sandbox)
    enable(manager)
    with pytest.raises(PluginError) as error:
        invoke(manager)
    assert error.value.code == code


@pytest.mark.parametrize("target", ["stdout", "stderr"])
def test_shared_output_budget_is_enforced_during_streaming(tmp_path, sandbox, target):
    runner = BubblewrapSandbox(limits=replace(sandbox.limits, output_bytes=1024))
    manager = install(tmp_path, f'import sys\nprint("x"*5000,file=sys.{target})', sandbox=runner)
    enable(manager)
    with pytest.raises(PluginError) as error:
        invoke(manager)
    assert error.value.code == "output_limit"


def test_wall_timeout_terminates_real_process(tmp_path, sandbox):
    runner = BubblewrapSandbox(limits=replace(sandbox.limits, wall_seconds=0.2))
    manager = install(tmp_path, 'import time\ntime.sleep(60)', sandbox=runner)
    enable(manager)
    started = time.monotonic()
    with pytest.raises(PluginError) as error:
        invoke(manager)
    assert error.value.code == "timeout"
    assert time.monotonic() - started < 3


def test_cpu_budget_is_enforced_by_kernel(tmp_path, sandbox):
    runner = BubblewrapSandbox(limits=replace(sandbox.limits, cpu_seconds=1, wall_seconds=5))
    manager = install(tmp_path, 'while True: pass', sandbox=runner)
    enable(manager)
    started = time.monotonic()
    with pytest.raises(PluginError) as error:
        invoke(manager)
    assert error.value.code == "process_failed"
    assert time.monotonic() - started < 4


def test_memory_and_file_limits_are_enforced_by_kernel(tmp_path, sandbox):
    body = '''import pathlib,json
r={}
try:
    x=bytearray(512*1024*1024); r["memory"]="unbounded"
except MemoryError:
    r["memory"]="bounded"
try:
    pathlib.Path("/tmp/large").write_bytes(b"x"*(2*1024*1024)); r["file"]="unbounded"
except OSError:
    r["file"]="bounded"
print(json.dumps(r))
'''
    manager = install(tmp_path, body, sandbox=sandbox)
    enable(manager)
    assert invoke(manager)["data"] == {"memory": "bounded", "file": "bounded"}


def test_cancellation_reaps_owned_process_and_execution_snapshot(tmp_path, sandbox, monkeypatch):
    manager = install(tmp_path, 'import time\ntime.sleep(60)', sandbox=sandbox)
    enable(manager)
    original = asyncio.create_subprocess_exec
    spawned = []
    snapshots = []

    async def scenario():
        ready = asyncio.Event()

        async def capture(*args, **kwargs):
            child = await original(*args, **kwargs)
            spawned.append(child)
            index = args.index("/plugin")
            snapshots.append(Path(args[index - 1]))
            ready.set()
            return child

        monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
        task = asyncio.create_task(manager.invoke("example.process", "main"))
        await asyncio.wait_for(ready.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert len(spawned) == 1 and spawned[0].returncode is not None
    assert snapshots and not snapshots[0].exists()
    with pytest.raises(ProcessLookupError):
        os.kill(spawned[0].pid, 0)


def test_missing_seccomp_is_explicit_unsupported_not_unfiltered_execution(monkeypatch):
    def missing(*args):
        raise OSError("library unavailable")
    monkeypatch.setattr("praxismesh.plugins.sandbox.ctypes.CDLL", missing)
    status = BubblewrapSandbox().support()
    assert status["supported"] is False
    assert "library unavailable" in status["reason"]


def test_snapshot_skip_owner_marker_is_opt_in_and_never_trusts_metadata(tmp_path):
    source = tmp_path / "installed"
    source.mkdir()
    (source / OWNER_MARKER).write_text("not trusted and not parsed")
    (source / "worker.py").write_text('print("{}")')
    with pytest.raises(PluginError):
        copy_package(source, tmp_path / "ordinary", PackageLimits())
    copy_package(source, tmp_path / "execution", PackageLimits(), skip_owner_marker=True)
    assert not (tmp_path / "execution" / OWNER_MARKER).exists()
    assert (tmp_path / "execution/worker.py").is_file()


@pytest.mark.parametrize("change", [{"cpu_seconds": 0}, {"wall_seconds": float("nan")},
                                    {"memory_bytes": True}, {"output_bytes": 100000},
                                    {"temporary_bytes": 0}])
def test_invalid_resource_limits_fail_before_process_start(change):
    with pytest.raises(PluginError) as error:
        SandboxLimits(**change)
    assert error.value.code == "invalid_limits"
