"""Explicit deployment of standalone Python plugins; snapshot installation itself runs no package code.

Create a private environment only when the user selects deploy. The platform interprets bounded deployment data
without importing downloaded modules. Preserve private logs on unknown/failure states; do not retry or take over services.
"""
from __future__ import annotations

from contextlib import contextmanager
from importlib.resources import files
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib

from .manifest import PluginError
from .sources import OWNER_MARKER

DEPLOYMENT_FILE = "praxismesh-deployment.toml"
REQUIRED_PERMISSIONS = frozenset({"network", "process.execute", "workspace.read", "workspace.write"})


def marketplace():
    from .manager import Registry
    return Registry(json.loads(files("praxismesh.plugins").joinpath("index.json").read_text()))


def descriptor(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
        raise PluginError("unsupported_deployment", "Plugin has no bounded regular deployment descriptor")
    try:
        data = tomllib.loads(path.read_text())
    except (ValueError, UnicodeError) as exc:
        raise PluginError("invalid_deployment", "Deployment descriptor is not valid TOML") from exc
    required = {"schema_version", "distribution", "version", "runtime", "configuration"}
    if (not required <= data.keys() or data.keys() - (required | {"service"})
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["distribution"], str)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", data["distribution"])):
        raise PluginError("invalid_deployment", "Unsupported Python plugin deployment descriptor")
    runtime, config = data["runtime"], data["configuration"]
    if (not isinstance(runtime, dict) or not {"name", "module", "arguments"} <= runtime.keys()
            or runtime.keys() - {"name", "module", "arguments", "native"}
            or not isinstance(runtime["module"], str)
            or not re.fullmatch(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", runtime["module"])
            or not isinstance(runtime["arguments"], list) or not 1 <= len(runtime["arguments"]) <= 32):
        raise PluginError("invalid_deployment", "Runtime must declare a module and bounded argv; Shell is unsupported")
    from ..runtime.api import runtime_name
    runtime_name(runtime["name"])
    placeholders = {"{config}", "{cwd}", "{timeout}", "{gateway_url}"}
    for arg in runtime["arguments"]:
        if (not isinstance(arg, str) or not arg or len(arg) > 2000 or any(ord(c) < 32 for c in arg)
                or (("{" in arg or "}" in arg) and arg not in placeholders)):
            raise PluginError("invalid_deployment", "Runtime arguments permit only complete supported placeholders")
    if "native" in runtime:
        native = runtime["native"]
        if (not isinstance(native, dict) or native.keys() != {"module", "arguments", "discovery_arguments", "channels"}
                or not isinstance(native["module"], str)
                or not re.fullmatch(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", native["module"])
                or not isinstance(native["channels"], list) or not 1 <= len(native["channels"]) <= 16
                or any(not isinstance(item, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", item) for item in native["channels"])
                or len(set(native["channels"])) != len(native["channels"])):
            raise PluginError("invalid_deployment", "Native entry must declare module, argv, read-only discovery command and explicit channel")
        for key in ("arguments", "discovery_arguments"):
            arguments = native[key]
            allowed = {"{channel}", "{cwd}", "{timeout}"} if key == "arguments" else set()
            if (not isinstance(arguments, list) or not 1 <= len(arguments) <= 32
                    or any(not isinstance(arg, str) or not arg or len(arg) > 2000
                           or any(ord(c) < 32 for c in arg)
                           or (("{" in arg or "}" in arg) and arg not in allowed) for arg in arguments)
                    or any(arguments.count(value) != 1 for value in allowed)):
                raise PluginError("invalid_deployment", "Native entry permits complete channel/project/timeout placeholders only; discovery commands permit none")
    if (not isinstance(config, dict) or config.keys() != {"filename", "content"}
            or not isinstance(config["filename"], str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}", config["filename"])
            or config["filename"] in {".", ".."}
            or not isinstance(config["content"], str) or len(config["content"].encode()) > 16 * 1024):
        raise PluginError("invalid_deployment", "Initial configuration must be bounded text with a single filename")
    if "service" in data:
        service = data["service"]
        if (not isinstance(service, dict) or service.keys() != {"module"}
                or not isinstance(service["module"], str)
                or not re.fullmatch(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", service["module"])):
            raise PluginError("invalid_deployment", "Service descriptor accepts an explicit Python module only")
    return data


def _run(command, *, cwd, log, proxy=None):
    environment = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT") if key in os.environ}
    environment.update(HOME=str(cwd), PYTHONNOUSERSITE="1")
    if proxy:
        environment.update(HTTP_PROXY=proxy, HTTPS_PROXY=proxy, NO_PROXY="127.0.0.1,localhost,::1")
    try:
        with log.open("ab") as stream:
            process = subprocess.Popen(command, cwd=cwd, env=environment, stdin=subprocess.DEVNULL,
                                       stdout=stream, stderr=stream, start_new_session=True)
            try:
                returncode = process.wait(timeout=240)
            finally:
                from ..runtime.process import ProcessRuntime
                ProcessRuntime._terminate_group(process)
        if returncode:
            raise PluginError("deployment_failed", f"Plugin installation exited {returncode}; inspect private logs {log}; no automatic retry")
    except subprocess.TimeoutExpired as exc:
        raise PluginError("deployment_failed", f"Plugin installation timed out; inspect private logs {log}; plugin was not enabled") from exc


@contextmanager
def _deployment_lock(manager):
    import fcntl
    lock = manager.root / "deployment.lock"
    if lock.is_symlink():
        raise PluginError("unsafe_state", "Deployment lock must not be a link")
    with lock.open("a+") as stream:
        os.chmod(lock, 0o600)
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PluginError("deployment_busy", "Plugin deployment is already running; installation will not be duplicated") from exc
        yield


def deploy(manager, registry, plugin_id, *, granted_permissions, runner=None, start_service=True):
    with _deployment_lock(manager):
        return _deploy(manager, registry, plugin_id, granted_permissions=granted_permissions,
                       runner=runner or _run, start_service=start_service)


def _version(manager, plugin_id, selected_version):
    with manager._transaction() as conn:
        row, installed, manifest = manager._load(conn, plugin_id, selected_version)
        return {"id": plugin_id, "version": manifest.version, "manifest": manifest.to_dict(),
                "source": json.loads(installed["source_json"]), "enabled": bool(row["enabled"]),
                "granted_permissions": json.loads(row["grants_json"])}


def _deploy(manager, registry, plugin_id, *, granted_permissions, runner, start_service, prepare_only=False):
    from .manager import _safe_directory
    from .sdk import _permissions

    entry = registry.get(plugin_id)
    from ..runtime import runtime_names
    if plugin_id in runtime_names():
        raise PluginError("deployment_conflict", "Plugins cannot replace built-in or explicitly host-registered runtimes")
    grants = _permissions(granted_permissions)
    if not REQUIRED_PERMISSIONS <= grants:
        raise PluginError("permission_required", "Deployment requires explicit network/process.execute/workspace.read/workspace.write grants")
    try:
        plugin = _version(manager, plugin_id, entry["version"]) if prepare_only else manager.get(plugin_id)
    except PluginError as exc:
        if exc.code != "not_found":
            raise
        manager.install_from_registry(registry, plugin_id)
        plugin = _version(manager, plugin_id, entry["version"])
    if (plugin["version"] != entry["version"] or plugin["source"].get("revision") != entry["revision"]
            or plugin["source"].get("repository") != entry["repository"]
            or plugin["source"].get("subdirectory") != entry.get("subdirectory")):
        raise PluginError("deployment_conflict", "Installed source/version differs from the marketplace entry; explicitly select a version before retrying")
    manifest = plugin["manifest"]
    if set(manifest["permissions"]) != REQUIRED_PERMISSIONS or grants != REQUIRED_PERMISSIONS:
        raise PluginError("invalid_permission", "This deployer requires the four explicit execution permissions; it does not invent grants")
    snapshot = manager._slot(plugin_id, plugin["version"])
    spec = descriptor(snapshot / DEPLOYMENT_FILE)
    if spec["version"] != plugin["version"]:
        raise PluginError("incompatible", "Deployment descriptor differs from the marketplace snapshot version")
    if spec["runtime"]["name"] != plugin_id:
        raise PluginError("invalid_deployment", "Runtime name must equal the plugin ID and cannot replace other adapters")
    root = manager.root / "deployments" / plugin_id / plugin["version"]
    _safe_directory(root)
    marker = root / OWNER_MARKER
    if marker.is_symlink():
        raise PluginError("unsafe_state", "Deployment ownership file must not be a link")
    if marker.exists():
        saved = json.loads(marker.read_text())
        if saved != {"revision": entry["revision"], "plugin_id": plugin_id}:
            raise PluginError("unsafe_state", "Existing deployment has a different source; it will not be overwritten")
    elif any(root.iterdir()):
        raise PluginError("unsafe_state", "Deployment directory contains unknown content; it will not be taken over or deleted")
    else:
        marker.write_text(json.dumps({"revision": entry["revision"], "plugin_id": plugin_id}))
        marker.chmod(0o600)
    with manager._transaction() as conn:
        installed = conn.execute("SELECT source_json FROM versions WHERE id=? AND version=?", (plugin_id, plugin["version"])).fetchone()
        previous = json.loads(installed[0]).get("deployment")
    if previous and Path(previous["python"]).is_file():
        if prepare_only:
            return {"deployment": previous, "changed": False}
        manager.enable(plugin_id, granted_permissions=grants)
        service = _control_service(manager, plugin_id, "on") if start_service and previous.get("service") else None
        return {"status": "installed_unconfigured", "changed": False, "plugin": manager.get(plugin_id),
                "deployment": previous, "service": service}
    log = root / "install.log"
    if log.is_symlink():
        raise PluginError("unsafe_state", "Installation log must not be a link")
    log.touch(mode=0o600, exist_ok=True)
    python = root / "venv" / "bin" / "python"
    if python.parent.parent.is_symlink():
        raise PluginError("unsafe_state", "Plugin environment must not be a link")
    with tempfile.TemporaryDirectory(prefix="install-", dir=root) as scratch:
        cwd = Path(scratch)
        if not python.is_file():
            runner([sys.executable, "-I", "-m", "venv", str(root / "venv")], cwd=cwd, log=log)
        runner([str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
                "--proxy", "http://127.0.0.1:7890", "install", "--no-input", "--no-cache-dir",
                "--index-url", "https://pypi.org/simple", str(snapshot)], cwd=cwd, log=log)
        runner([str(python), "-I", "-c", "from importlib.metadata import version; import sys; "
                "assert version(sys.argv[1]) == sys.argv[2]", spec["distribution"], spec["version"]], cwd=cwd, log=log)
    config = root / spec["configuration"]["filename"]
    if config.is_symlink():
        raise PluginError("unsafe_state", "Plugin configuration must not be a link")
    if not config.exists():
        with config.open("x", encoding="utf-8") as stream:
            stream.write(spec["configuration"]["content"])
        config.chmod(0o600)
    deployment = {"python": str(python), "runtime": spec["runtime"], "config": str(config),
                  "home": str(root), "service": spec.get("service"),
                  "log": str(log), "status": "installed_unconfigured",
                  "service_state": {"status": "not_started", "running": False}}
    with manager._transaction() as conn:
        row = conn.execute("SELECT source_json FROM versions WHERE id=? AND version=?", (plugin_id, plugin["version"])).fetchone()
        source = json.loads(row[0])
        source["deployment"] = deployment
        conn.execute("UPDATE versions SET source_json=? WHERE id=? AND version=?",
                     (json.dumps(source), plugin_id, plugin["version"]))
    if prepare_only:
        return {"deployment": deployment, "changed": True}
    manager.enable(plugin_id, granted_permissions=grants)
    service = _control_service(manager, plugin_id, "on") if start_service and deployment.get("service") else None
    return {"status": "installed_unconfigured", "changed": True, "plugin": manager.get(plugin_id),
            "deployment": deployment, "service": service}


def control_service(manager, plugin_id, action):
    with _deployment_lock(manager):
        return _control_service(manager, plugin_id, action)


def _control_service(manager, plugin_id, action, *, selected_version=None):
    if action not in {"on", "off", "status"}:
        raise PluginError("invalid_action", "Service supports on/off/status only")
    plugin = _version(manager, plugin_id, selected_version) if selected_version else manager.get(plugin_id)
    deployment = plugin["source"].get("deployment")
    if not deployment or not deployment.get("service"):
        raise PluginError("unsupported_deployment", "Plugin has no deployed resident service")
    if action == "on" and (not plugin["enabled"] or not REQUIRED_PERMISSIONS <= set(plugin["granted_permissions"])):
        raise PluginError("permission_required", "Explicitly enable the plugin and grant its permissions before starting the service")
    command = [deployment["python"], "-I", "-m", deployment["service"]["module"], action,
               "--home", deployment["home"]]
    if action == "on":
        command += ["--config", deployment["config"]]
    from ..runtime.process import ProcessRuntime
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as error:
        process = subprocess.Popen(command, cwd=deployment["home"], stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=error, start_new_session=True)
        try:
            returncode = process.wait(timeout=40)
        except subprocess.TimeoutExpired as exc:
            raise PluginError("service_failed", "Service operation timed out; no automatic retry; inspect private plugin logs") from exc
        finally:
            ProcessRuntime._terminate_group(process)
        output.seek(0)
        raw = output.read(64 * 1024 + 1)
        error.seek(0)
        stderr = error.read(64 * 1024)
    log = Path(deployment["home"]) / "service.log"
    if log.is_symlink():
        raise PluginError("unsafe_state", "Service log must not be a link")
    with log.open("ab") as stream:
        os.chmod(log, 0o600)
        stream.write(f"action={action} exit={returncode}\n".encode() + raw + b"\nstderr:\n" + stderr + b"\n")
    if len(raw) > 64 * 1024:
        raise PluginError("service_failed", "Service receipt exceeds the budget")
    try:
        result = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise PluginError("service_failed", "Service returned no verifiable JSON receipt") from exc
    if returncode or not isinstance(result, dict) or result.get("status") == "error":
        raise PluginError("service_failed", f"Software is installed, but the service operation failed; run praxismesh {plugin_id} status and inspect private logs {log}; no automatic retry")
    if action == "on" and result.get("status") != "ready":
        raise PluginError("service_failed", "Service has not passed an actual health check")
    if result.get("url") is not None:
        from ..gateway_view import validate_gateway_url
        try:
            validate_gateway_url(result["url"])
        except ValueError as exc:
            raise PluginError("service_failed", "Service returned an unsupported local address") from exc
    if action == "off" and result.get("running") is not False:
        raise PluginError("service_failed", "Service stop is not confirmed")
    with manager._transaction() as conn:
        row = conn.execute("SELECT source_json FROM versions WHERE id=? AND version=?", (plugin_id, plugin["version"])).fetchone()
        source = json.loads(row[0])
        source["deployment"]["service_state"] = result
        conn.execute("UPDATE versions SET source_json=? WHERE id=? AND version=?",
                     (json.dumps(source), plugin_id, plugin["version"]))
    return result


def _check_grants(plugin, granted_permissions):
    from .sdk import _permissions
    grants = _permissions(granted_permissions)
    if grants != REQUIRED_PERMISSIONS or set(plugin["manifest"]["permissions"]) != REQUIRED_PERMISSIONS:
        raise PluginError("permission_required", "Upgrade/rollback requires explicitly granting all four execution permissions again; permissions are never expanded automatically")
    return grants


def _check_deployment(manager, plugin, *, require_config=True, allow_missing_config=False):
    from .sources import OWNER_MARKER
    item = plugin["source"].get("deployment")
    root = manager.root / "deployments" / plugin["id"] / plugin["version"]
    if not item or item.get("home") != str(root) or item.get("python") != str(root / "venv/bin/python"):
        raise PluginError("unsupported_deployment", "Target version has not been deployed in isolation; use marketplace upgrade first")
    marker = root / OWNER_MARKER
    for path in (root, marker, root / "venv", *((Path(item["config"]),) if require_config else ())):
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise PluginError("unsafe_state", "Deployment, configuration and ownership paths must not contain links")
    try:
        owner = json.loads(marker.read_text())
    except (OSError, ValueError) as exc:
        raise PluginError("unsafe_state", "Deployment ownership cannot be verified") from exc
    if (owner != {"revision": plugin["source"].get("revision"), "plugin_id": plugin["id"]}
            or not Path(item["python"]).is_file()
            or (require_config and (not Path(item["config"]).resolve().is_relative_to(root.parent)
                                    or (not Path(item["config"]).is_file()
                                        and not (allow_missing_config and item["runtime"].get("native")
                                                 and not Path(item["config"]).exists()))))):
        raise PluginError("unsafe_state", "Existing environment or private plugin configuration cannot be verified; external state will not be taken over")
    spec = descriptor(manager._slot(plugin["id"], plugin["version"]) / DEPLOYMENT_FILE)
    if (spec["version"] != plugin["version"] or spec["runtime"] != item["runtime"]
            or spec.get("service") != item.get("service")):
        raise PluginError("unsafe_state", "Deployment descriptor differs from the registered environment")
    return item


def upgrade(manager, registry, plugin_id, *, granted_permissions, version, revision, runner=None):
    """Install the candidate before switching; index changes require confirmation, never overwriting same-version sources."""
    from packaging.version import Version
    with _deployment_lock(manager):
        entry = registry.get(plugin_id)
        if entry["version"] != version or entry["revision"] != revision:
            raise PluginError("deployment_conflict", "Marketplace version changed; refresh and reconfirm target version and commit")
        current = manager.get(plugin_id)
        _check_grants(current, granted_permissions)
        _check_deployment(manager, current, allow_missing_config=True)
        if Version(version) <= Version(current["version"]):
            raise PluginError("deployment_conflict", "Upgrade target must be newer; explicitly activate an existing version instead")
        if any(current["source"].get(key) != entry.get(key) for key in ("repository", "subdirectory")):
            raise PluginError("deployment_conflict", "Upgrade cannot change the deployed plugin’s source")
        _deploy(manager, registry, plugin_id, granted_permissions=granted_permissions,
                runner=runner or _run, start_service=False, prepare_only=True)
        return _activate(manager, plugin_id, version, granted_permissions=granted_permissions, expected=current)


def activate(manager, plugin_id, version, *, granted_permissions):
    """Explicitly activate an already deployed version without downloading, reinstalling or deleting old data."""
    with _deployment_lock(manager):
        return _activate(manager, plugin_id, version, granted_permissions=granted_permissions)


def _activate(manager, plugin_id, version, *, granted_permissions, expected=None):
    current = manager.get(plugin_id)
    if expected and any(current[key] != expected[key] for key in ("version", "enabled", "granted_permissions", "source")):
        raise PluginError("deployment_conflict", "Plugin state changed during installation; candidate environment retained without switching services")
    old = _check_deployment(manager, current, allow_missing_config=True)
    target = _version(manager, plugin_id, version)
    _check_grants(target, granted_permissions)
    new = _check_deployment(manager, target, allow_missing_config=True)
    if any(target["source"].get(key) != current["source"].get(key) for key in ("repository", "subdirectory")):
        raise PluginError("deployment_conflict", "Rollback cannot change the plugin source")
    if version == current["version"]:
        raise PluginError("deployment_conflict", "Target is already the active version; no switch needed")
    if bool(old.get("service")) != bool(new.get("service")):
        raise PluginError("deployment_conflict", "Target version changes the service contract; different service types are not stopped or created automatically")
    from .sdk import _permissions
    with manager._transaction() as conn:
        _, _, manifest = manager._load(conn, plugin_id, version)
        manager._can_enable(manifest, _permissions(granted_permissions))
    observed = _control_service(manager, plugin_id, "status") if old.get("service") else {"running": False}
    if type(observed.get("running")) is not bool:
        raise PluginError("service_failed", "Old service state is unknown; version will not be switched")
    was_running = observed["running"]
    if was_running or not (old["runtime"].get("native") and new["runtime"].get("native")):
        # Permit missing files only when both versions support native execution and the old service actually stopped; retain managed recovery conditions.
        _check_deployment(manager, current)
    if old.get("service"):
        # Disable the old unit’s boot activation even when inactive, preventing later unintended revival.
        _control_service(manager, plugin_id, "off")
    switched = False
    try:
        with manager._transaction() as conn:
            row, _, manifest = manager._load(conn, plugin_id, version)
            if (row["selected_version"] != current["version"] or bool(row["enabled"]) != current["enabled"]
                    or json.loads(row["grants_json"]) != current["granted_permissions"]):
                raise PluginError("deployment_conflict", "Plugin state changed; concurrent selection or permissions will not be overwritten")
            from .sdk import _permissions
            grants = _permissions(granted_permissions)
            manager._can_enable(manifest, grants)
            # Reuse the original configuration path; the new service owns its runtime directory/ledger, while old data remains with the old version.
            new = {**new, "config": old["config"], "previous_version": current["version"]}
            source = {**target["source"], "deployment": new}
            conn.execute("UPDATE versions SET source_json=? WHERE id=? AND version=?",
                         (json.dumps(source), plugin_id, version))
            conn.execute("UPDATE plugins SET selected_version=?,enabled=?,grants_json=? WHERE id=?",
                         (version, int(current["enabled"]), json.dumps(sorted(grants)), plugin_id))
        switched = True
        service = None
        if new.get("service"):
            service = _control_service(manager, plugin_id, "on" if was_running and current["enabled"] else "status")
        selected = manager.get(plugin_id)
        return {"status": "installed_unconfigured", "changed": True, "plugin": selected,
                "deployment": selected["source"]["deployment"], "service": service,
                "previous_version": current["version"]}
    except Exception as exc:
        # Never report failed cleanup as successful rollback or start two services with unconfirmed state.
        if switched and new.get("service"):
            try:
                _control_service(manager, plugin_id, "off", selected_version=version)
            except Exception as cleanup:
                manager.disable(plugin_id)
                raise PluginError("rollback_failed", f"Switch failed and new service stop is unconfirmed; new execution disabled, old service not started. Inspect private service logs: {new['home']}") from cleanup
        with manager._transaction() as conn:
            row, _, _ = manager._load(conn, plugin_id)
            if row["selected_version"] not in {current["version"], version}:
                raise PluginError("rollback_failed", "Plugin has a concurrent version selection; user selection preserved, old service recovery unconfirmed") from exc
            retained = set(current["granted_permissions"]) & set(json.loads(row["grants_json"]))
            enabled = current["enabled"] and bool(row["enabled"])
            conn.execute("UPDATE plugins SET selected_version=?,enabled=?,grants_json=? WHERE id=?",
                         (current["version"], int(enabled), json.dumps(sorted(retained)), plugin_id))
        try:
            if was_running and enabled:
                _control_service(manager, plugin_id, "on")
        except Exception as restore:
            raise PluginError("rollback_failed", f"Old version selected, but service recovery is unconfirmed; inspect private logs: {old['home']}") from restore
        raise PluginError("switch_failed", "Switch failed; restored old version selection and recoverable service state. Candidate environment and private logs retained") from exc


def deployed(home):
    from ..core.store import data_home
    from .manager import PluginManager
    base = data_home(home)
    if not (base / "plugins" / "registry.sqlite3").is_file() or find_spec("packaging") is None:
        return []
    return [row for row in PluginManager(base).list() if row["enabled"] and row["compatible"]
            and row["source"].get("deployment")]


def runtime_for(name, home, **options):
    from .manager import PluginManager
    from ..runtime.process import ProcessRuntime, RuntimeEvent
    from urllib.parse import urlsplit

    manager = PluginManager(home)
    plugin = manager.get(name)
    if not plugin["enabled"] or not REQUIRED_PERMISSIONS <= set(plugin["granted_permissions"]):
        raise PluginError("disabled", "Deployed plugin is disabled or lacks permissions")
    deployment = plugin["source"].get("deployment")
    if not deployment or not plugin["compatible"]:
        raise PluginError("unsupported_deployment", "Plugin is not deployed or its version is incompatible")
    spec = deployment["runtime"]
    mode = options.pop("execution_mode", "managed")
    channel = options.pop("channel", None)
    if mode not in {"managed", "native"}:
        raise ValueError("Plugin execution mode must be managed/native")
    if mode == "native":
        _check_deployment(manager, plugin, require_config=False)
        selected = spec.get("native")
        if not selected or channel not in selected["channels"]:
            raise PluginError("unsupported_deployment", "This plugin version does not declare the selected native task channel; upgrade or explicitly select a supported channel")
        if "config" in options or "gateway_url" in options:
            raise ValueError("Native mode does not accept gateway configuration/endpoints; explicit connection parameters will not be ignored")
        bindings = {"{channel}": channel}
    else:
        if channel is not None:
            raise ValueError("channel applies only to explicit native execution mode")
        selected = spec
        config = Path(options.pop("config", deployment["config"])).expanduser().absolute()
        gateway_url = options.pop("gateway_url", deployment.get("service_state", {}).get("url"))
        if gateway_url is not None:
            parts = urlsplit(gateway_url)
            if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
                    or parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment):
                raise ValueError("External resource endpoint must be an explicit credential-free local HTTP address")
        bindings = {"{config}": str(config), "{gateway_url}": gateway_url}
    class DeployedRuntime(ProcessRuntime):
        def __init__(self):
            self.arguments = bindings
            super().__init__(home, executable=deployment["python"], **options)

        def command(self, request):
            # Recheck disable/uninstall state at launch; creating an adapter is not permanent authorization.
            current = manager.get(name)
            if (not current["enabled"] or current["version"] != plugin["version"]
                    or not REQUIRED_PERMISSIONS <= set(current["granted_permissions"])):
                raise PluginError("disabled", "Plugin disabled, permissions revoked or version changed")
            if mode == "native" and not 1 <= request.timeout <= 3600:
                raise ValueError("Native task timeout must be1–3600 seconds; native policy is never relaxed or truncated")
            values = self.arguments | {"{cwd}": str(Path(request.cwd).resolve()), "{timeout}": str(request.timeout)}
            if mode == "managed":
                if "{gateway_url}" in selected["arguments"] and values["{gateway_url}"] is None:
                    raise PluginError("service_not_ready", "Managed mode requires starting the plugin-owned service or specifying an endpoint; other gateways are never connected automatically")
                values["{config}"] = str(Path(values["{config}"]).resolve(strict=True))
            command = [self.executable, "-I", "-m", selected["module"], *[values.get(arg, arg) for arg in selected["arguments"]]]
            if request.model:
                if request.model.startswith("-") or any(ord(c) < 32 for c in request.model):
                    raise ValueError("model cannot contain command options or control characters")
                command += ["--model", request.model]
            return command

        def session(self, record):
            return record.get("session_id") if isinstance(record.get("session_id"), str) else None

        def normalize(self, record):
            result = [RuntimeEvent("agent.turn_ended", record)]
            if isinstance(record.get("response"), str):
                result.append(RuntimeEvent("agent.message", {"text": record["response"]}))
            if record.get("usage") is not None:
                result.append(RuntimeEvent("usage.updated", {"usage": record["usage"]}))
            return result

        def capabilities(self):
            return {**super().capabilities(), "automatic_replay": False, "permission_requests": False,
                    "model_selection": "external_owner", "accounts": "external_owner",
                    "native_tasks": bool(spec.get("native")),
                    "execution_modes": "managed,native" if spec.get("native") else "managed"}
    DeployedRuntime.name = name
    return DeployedRuntime()
