"""显式部署独立 Python 插件；快照安装本身仍不运行包代码。

只在用户选择 deploy 时创建专有环境；平台进程仅解释有界部署数据，
不会 import 下载的模块。未知/失败保留私有日志，不重试、不接管服务。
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
        raise PluginError("unsupported_deployment", "插件没有有界的普通部署描述文件")
    try:
        data = tomllib.loads(path.read_text())
    except (ValueError, UnicodeError) as exc:
        raise PluginError("invalid_deployment", "部署描述不是有效 TOML") from exc
    required = {"schema_version", "distribution", "version", "runtime", "configuration"}
    if (not required <= data.keys() or data.keys() - (required | {"service"})
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["distribution"], str)
            or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", data["distribution"])):
        raise PluginError("invalid_deployment", "不支持的 Python 插件部署描述")
    runtime, config = data["runtime"], data["configuration"]
    if (not isinstance(runtime, dict) or not {"name", "module", "arguments"} <= runtime.keys()
            or runtime.keys() - {"name", "module", "arguments", "native"}
            or not isinstance(runtime["module"], str)
            or not re.fullmatch(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", runtime["module"])
            or not isinstance(runtime["arguments"], list) or not 1 <= len(runtime["arguments"]) <= 32):
        raise PluginError("invalid_deployment", "Runtime 须声明模块和有界 argv，不接受 Shell")
    from ..runtime.api import runtime_name
    runtime_name(runtime["name"])
    placeholders = {"{config}", "{cwd}", "{timeout}", "{gateway_url}"}
    for arg in runtime["arguments"]:
        if (not isinstance(arg, str) or not arg or len(arg) > 2000 or any(ord(c) < 32 for c in arg)
                or (("{" in arg or "}" in arg) and arg not in placeholders)):
            raise PluginError("invalid_deployment", "Runtime 参数只允许完整的受支持占位符")
    if "native" in runtime:
        native = runtime["native"]
        if (not isinstance(native, dict) or native.keys() != {"module", "arguments", "discovery_arguments", "channels"}
                or not isinstance(native["module"], str)
                or not re.fullmatch(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", native["module"])
                or not isinstance(native["channels"], list) or not 1 <= len(native["channels"]) <= 16
                or any(not isinstance(item, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", item) for item in native["channels"])
                or len(set(native["channels"])) != len(native["channels"])):
            raise PluginError("invalid_deployment", "原生入口须声明模块、argv、只读发现命令和明确渠道")
        for key in ("arguments", "discovery_arguments"):
            arguments = native[key]
            allowed = {"{channel}", "{cwd}", "{timeout}"} if key == "arguments" else set()
            if (not isinstance(arguments, list) or not 1 <= len(arguments) <= 32
                    or any(not isinstance(arg, str) or not arg or len(arg) > 2000
                           or any(ord(c) < 32 for c in arg)
                           or (("{" in arg or "}" in arg) and arg not in allowed) for arg in arguments)
                    or any(arguments.count(value) != 1 for value in allowed)):
                raise PluginError("invalid_deployment", "原生入口仅允许完整渠道/项目/超时占位符，发现命令不接受占位符")
    if (not isinstance(config, dict) or config.keys() != {"filename", "content"}
            or not isinstance(config["filename"], str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}", config["filename"])
            or config["filename"] in {".", ".."}
            or not isinstance(config["content"], str) or len(config["content"].encode()) > 16 * 1024):
        raise PluginError("invalid_deployment", "初始配置须为有界文本和单个文件名")
    if "service" in data:
        service = data["service"]
        if (not isinstance(service, dict) or service.keys() != {"module"}
                or not isinstance(service["module"], str)
                or not re.fullmatch(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", service["module"])):
            raise PluginError("invalid_deployment", "服务描述只接受明确的 Python 模块")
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
            raise PluginError("deployment_failed", f"插件安装退出 {returncode}；检查私有日志 {log}，未自动重试")
    except subprocess.TimeoutExpired as exc:
        raise PluginError("deployment_failed", f"插件安装超时；检查私有日志 {log}，未启用插件") from exc


@contextmanager
def _deployment_lock(manager):
    import fcntl
    lock = manager.root / "deployment.lock"
    if lock.is_symlink():
        raise PluginError("unsafe_state", "部署锁不能是链接")
    with lock.open("a+") as stream:
        os.chmod(lock, 0o600)
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PluginError("deployment_busy", "已有插件部署在运行；不重复安装") from exc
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
        raise PluginError("deployment_conflict", "插件不能覆盖内置或宿主显式注册的 Runtime")
    grants = _permissions(granted_permissions)
    if not REQUIRED_PERMISSIONS <= grants:
        raise PluginError("permission_required", "部署须明确授予 network/process.execute/workspace.read/workspace.write")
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
        raise PluginError("deployment_conflict", "已安装来源或版本与市场条目不一致；请显式选择版本后重试")
    manifest = plugin["manifest"]
    if set(manifest["permissions"]) != REQUIRED_PERMISSIONS or grants != REQUIRED_PERMISSIONS:
        raise PluginError("invalid_permission", "此部署器只支持明确的四项执行权限；不补造权限")
    snapshot = manager._slot(plugin_id, plugin["version"])
    spec = descriptor(snapshot / DEPLOYMENT_FILE)
    if spec["version"] != plugin["version"]:
        raise PluginError("incompatible", "部署描述与市场快照版本不一致")
    if spec["runtime"]["name"] != plugin_id:
        raise PluginError("invalid_deployment", "Runtime 名称必须与插件 ID 相同，不能覆盖其他适配器")
    root = manager.root / "deployments" / plugin_id / plugin["version"]
    _safe_directory(root)
    marker = root / OWNER_MARKER
    if marker.is_symlink():
        raise PluginError("unsafe_state", "部署所有权文件不能是链接")
    if marker.exists():
        saved = json.loads(marker.read_text())
        if saved != {"revision": entry["revision"], "plugin_id": plugin_id}:
            raise PluginError("unsafe_state", "现有部署来源不一致，不覆盖")
    elif any(root.iterdir()):
        raise PluginError("unsafe_state", "部署目录存在未知内容；不会接管或删除")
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
        raise PluginError("unsafe_state", "安装日志不能是链接")
    log.touch(mode=0o600, exist_ok=True)
    python = root / "venv" / "bin" / "python"
    if python.parent.parent.is_symlink():
        raise PluginError("unsafe_state", "插件环境不能是链接")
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
        raise PluginError("unsafe_state", "插件配置不能是链接")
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
        raise PluginError("invalid_action", "服务仅支持 on/off/status")
    plugin = _version(manager, plugin_id, selected_version) if selected_version else manager.get(plugin_id)
    deployment = plugin["source"].get("deployment")
    if not deployment or not deployment.get("service"):
        raise PluginError("unsupported_deployment", "插件尚未部署常驻服务")
    if action == "on" and (not plugin["enabled"] or not REQUIRED_PERMISSIONS <= set(plugin["granted_permissions"])):
        raise PluginError("permission_required", "启动服务前须明确启用插件并授予其权限")
    if plugin_id == 'orchestra' and 'external_orchestra' in deployment:
        from .external_orchestra import status
        if action != 'status':
            raise PluginError('deployment_conflict', '外部实例由 Orchestra 自行管理，插件不能启停；切换部署前请先解除绑定')
        return status(deployment['external_orchestra'])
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
            raise PluginError("service_failed", "服务操作超时；未自动重试，请检查插件私有日志") from exc
        finally:
            ProcessRuntime._terminate_group(process)
        output.seek(0)
        raw = output.read(64 * 1024 + 1)
        error.seek(0)
        stderr = error.read(64 * 1024)
    log = Path(deployment["home"]) / "service.log"
    if log.is_symlink():
        raise PluginError("unsafe_state", "服务日志不能是链接")
    with log.open("ab") as stream:
        os.chmod(log, 0o600)
        stream.write(f"action={action} exit={returncode}\n".encode() + raw + b"\nstderr:\n" + stderr + b"\n")
    if len(raw) > 64 * 1024:
        raise PluginError("service_failed", "服务收据超过预算")
    try:
        result = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise PluginError("service_failed", "服务没有返回可验证的 JSON 收据") from exc
    if returncode or not isinstance(result, dict) or result.get("status") == "error":
        raise PluginError("service_failed", f"软件已安装，但服务操作失败；执行 praxismesh {plugin_id} status 并检查私有日志 {log}，不自动重试")
    if action == "on" and result.get("status") != "ready":
        raise PluginError("service_failed", "服务尚未通过实际健康检查")
    if result.get("url") is not None:
        from ..gateway_view import validate_gateway_url
        try:
            validate_gateway_url(result["url"])
        except ValueError as exc:
            raise PluginError("service_failed", "服务返回了不受支持的本机地址") from exc
    if action == "off" and result.get("running") is not False:
        raise PluginError("service_failed", "服务停止尚未获得确认")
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
        raise PluginError("permission_required", "升级或切回须重新明确授予四项执行权限；不自动扩大权限")
    return grants


def _check_deployment(manager, plugin, *, require_config=True, allow_missing_config=False):
    from .sources import OWNER_MARKER
    item = plugin["source"].get("deployment")
    root = manager.root / "deployments" / plugin["id"] / plugin["version"]
    if not item or item.get("home") != str(root) or item.get("python") != str(root / "venv/bin/python"):
        raise PluginError("unsupported_deployment", "目标版本尚未隔离部署；请先使用市场升级")
    marker = root / OWNER_MARKER
    for path in (root, marker, root / "venv", *((Path(item["config"]),) if require_config else ())):
        if any(p.is_symlink() for p in (path, *path.parents)):
            raise PluginError("unsafe_state", "部署、配置或所有权路径不能包含链接")
    try:
        owner = json.loads(marker.read_text())
    except (OSError, ValueError) as exc:
        raise PluginError("unsafe_state", "部署所有权无法确认") from exc
    if (owner != {"revision": plugin["source"].get("revision"), "plugin_id": plugin["id"]}
            or not Path(item["python"]).is_file()
            or (require_config and (not Path(item["config"]).resolve().is_relative_to(root.parent)
                                    or (not Path(item["config"]).is_file()
                                        and not (allow_missing_config and item["runtime"].get("native")
                                                 and not Path(item["config"]).exists()))))):
        raise PluginError("unsafe_state", "已有环境或插件私有配置无法确认；不接管外部状态")
    spec = descriptor(manager._slot(plugin["id"], plugin["version"]) / DEPLOYMENT_FILE)
    if (spec["version"] != plugin["version"] or spec["runtime"] != item["runtime"]
            or spec.get("service") != item.get("service")):
        raise PluginError("unsafe_state", "部署描述与已登记环境不一致")
    return item


def upgrade(manager, registry, plugin_id, *, granted_permissions, version, revision, runner=None):
    """先安装候选，再切换；索引变化要求重新确认，不覆盖同版本来源。"""
    from packaging.version import Version
    with _deployment_lock(manager):
        entry = registry.get(plugin_id)
        if entry["version"] != version or entry["revision"] != revision:
            raise PluginError("deployment_conflict", "市场版本已变化，请刷新并重新确认目标版本与提交")
        current = manager.get(plugin_id)
        _check_grants(current, granted_permissions)
        _check_deployment(manager, current, allow_missing_config=True)
        if Version(version) <= Version(current["version"]):
            raise PluginError("deployment_conflict", "升级目标必须是更新版本；已有版本请显式切回")
        if any(current["source"].get(key) != entry.get(key) for key in ("repository", "subdirectory")):
            raise PluginError("deployment_conflict", "升级不能更换已部署插件的来源")
        _deploy(manager, registry, plugin_id, granted_permissions=granted_permissions,
                runner=runner or _run, start_service=False, prepare_only=True)
        return _activate(manager, plugin_id, version, granted_permissions=granted_permissions, expected=current)


def activate(manager, plugin_id, version, *, granted_permissions):
    """显式切换已经部署的版本；不下载、不重新安装、不删除旧数据。"""
    with _deployment_lock(manager):
        return _activate(manager, plugin_id, version, granted_permissions=granted_permissions)


def _activate(manager, plugin_id, version, *, granted_permissions, expected=None):
    current = manager.get(plugin_id)
    if expected and any(current[key] != expected[key] for key in ("version", "enabled", "granted_permissions", "source")):
        raise PluginError("deployment_conflict", "安装期间插件状态已变化；保留候选环境，不切换服务")
    old = _check_deployment(manager, current, allow_missing_config=True)
    target = _version(manager, plugin_id, version)
    _check_grants(target, granted_permissions)
    new = _check_deployment(manager, target, allow_missing_config=True)
    if any(target["source"].get(key) != current["source"].get(key) for key in ("repository", "subdirectory")):
        raise PluginError("deployment_conflict", "切回不能更换插件来源")
    if version == current["version"]:
        raise PluginError("deployment_conflict", "目标已经是当前版本，无需切换")
    if bool(old.get("service")) != bool(new.get("service")):
        raise PluginError("deployment_conflict", "目标版本改变了服务契约；不自动停止或创建不同类型的服务")
    from .sdk import _permissions
    with manager._transaction() as conn:
        _, _, manifest = manager._load(conn, plugin_id, version)
        manager._can_enable(manifest, _permissions(granted_permissions))
    observed = _control_service(manager, plugin_id, "status") if old.get("service") else {"running": False}
    if type(observed.get("running")) is not bool:
        raise PluginError("service_failed", "旧服务运行状态未知；不切换版本")
    was_running = observed["running"]
    if was_running or not (old["runtime"].get("native") and new["runtime"].get("native")):
        # 仅两版均支持原生且旧服务实际停止时允许缺失文件；不放宽托管恢复条件。
        _check_deployment(manager, current)
    if old.get("service"):
        # 即使 inactive，也撤销旧 unit 的开机启用，避免稍后旧版意外复活。
        _control_service(manager, plugin_id, "off")
    switched = False
    try:
        with manager._transaction() as conn:
            row, _, manifest = manager._load(conn, plugin_id, version)
            if (row["selected_version"] != current["version"] or bool(row["enabled"]) != current["enabled"]
                    or json.loads(row["grants_json"]) != current["granted_permissions"]):
                raise PluginError("deployment_conflict", "插件状态已变化；不覆盖并发选择或权限")
            from .sdk import _permissions
            grants = _permissions(granted_permissions)
            manager._can_enable(manifest, grants)
            # 配置沿用原路径；新服务拥有独立运行目录/账本，旧数据始终留在旧版。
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
        # 不把清理失败伪称回退成功，也不并行启动两个无法确认的服务。
        if switched and new.get("service"):
            try:
                _control_service(manager, plugin_id, "off", selected_version=version)
            except Exception as cleanup:
                manager.disable(plugin_id)
                raise PluginError("rollback_failed", f"切换失败且新版停止未确认；已禁用新执行，未启动旧服务。检查私有服务日志：{new['home']}") from cleanup
        with manager._transaction() as conn:
            row, _, _ = manager._load(conn, plugin_id)
            if row["selected_version"] not in {current["version"], version}:
                raise PluginError("rollback_failed", "插件已有并发版本选择；未覆盖用户选择，旧服务恢复未确认") from exc
            retained = set(current["granted_permissions"]) & set(json.loads(row["grants_json"]))
            enabled = current["enabled"] and bool(row["enabled"])
            conn.execute("UPDATE plugins SET selected_version=?,enabled=?,grants_json=? WHERE id=?",
                         (current["version"], int(enabled), json.dumps(sorted(retained)), plugin_id))
        try:
            if was_running and enabled:
                _control_service(manager, plugin_id, "on")
        except Exception as restore:
            raise PluginError("rollback_failed", f"已选择旧版本，但旧服务恢复未确认；检查私有日志：{old['home']}") from restore
        raise PluginError("switch_failed", "切换失败；已恢复旧版本选择及允许恢复的原服务状态。候选环境和私有日志已保留") from exc


def deployed(home):
    from ..core.store import data_home
    from .manager import PluginManager
    base = data_home(home)
    if not (base / "plugins" / "registry.sqlite3").is_file() or find_spec("packaging") is None:
        return []
    return [row for row in PluginManager(base).list() if row["enabled"] and row["compatible"]
            and row["source"].get("deployment")]


def runtime_for(name, home, *, sub_only=False, **options):
    from .manager import PluginManager
    from ..runtime.process import ProcessRuntime, RuntimeEvent
    from urllib.parse import urlsplit

    manager = PluginManager(home)
    plugin = manager.get(name)
    if not plugin["enabled"] or not REQUIRED_PERMISSIONS <= set(plugin["granted_permissions"]):
        raise PluginError("disabled", "部署插件未启用或权限不足")
    deployment = plugin["source"].get("deployment")
    if not deployment or not plugin["compatible"]:
        raise PluginError("unsupported_deployment", "插件尚未部署或版本不兼容")
    spec = deployment["runtime"]
    external = deployment.get('external_orchestra') if name == 'orchestra' else None
    mode = options.pop("execution_mode", "managed")
    channel = options.pop("channel", None)
    if mode not in {"managed", "native"}:
        raise ValueError("插件执行模式只支持 managed/native")
    # 不导入可选发行包；仅透传已知选项，具体组合由绑定的 Orchestra CLI 统一判定。
    dispatch_args = []
    for option in ("harness", "host_channel", "executor"):
        value = options.pop(option, None)
        if value is not None:
            if not isinstance(value, str) or not value or value.startswith("-") or not value.isprintable():
                raise ValueError(f"{option} 需要非空客户端或通道标识，不能是命令选项")
            dispatch_args.extend(["--" + option.replace("_", "-"), value])
    if (sub_only or dispatch_args) and (name != "orchestra" or mode != "managed"):
        raise PluginError("unsupported_deployment", "sub_only 和客户端派工选项仅适用于 Orchestra managed Runtime")
    if mode == "native":
        _check_deployment(manager, plugin, require_config=False)
        selected = spec.get("native")
        if not selected or channel not in selected["channels"]:
            raise PluginError("unsupported_deployment", "该插件版本未声明所选原生任务渠道；请升级插件或明确选择受支持渠道")
        if "config" in options or "gateway_url" in options:
            raise ValueError("原生模式不接受网关配置或端点，不会忽略显式连接参数")
        bindings = {"{channel}": channel}
    else:
        if channel is not None:
            raise ValueError("channel 仅适用于明确的原生执行模式")
        selected = spec
        if external is not None:
            if 'config' in options or 'gateway_url' in options:
                raise ValueError('已绑定独立 Orchestra，不能混用另一个配置或网关')
            bindings = {}
        else:
            config = Path(options.pop("config", deployment["config"])).expanduser().absolute()
            gateway_url = options.pop("gateway_url", deployment.get("service_state", {}).get("url"))
            if gateway_url is not None:
                parts = urlsplit(gateway_url)
                if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
                        or parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment):
                    raise ValueError("外部资源端点必须为明确的无凭据本机 HTTP 地址")
            bindings = {"{config}": str(config), "{gateway_url}": gateway_url}
    class DeployedRuntime(ProcessRuntime):
        def __init__(self):
            self.arguments = bindings
            executable = external['python'] if mode == 'managed' and external is not None else deployment['python']
            super().__init__(home, executable=executable, **options)

        def command(self, request):
            # 启动时再次检查停用/卸载，不把已创建 adapter 当作永久授权。
            current = manager.get(name)
            if (not current["enabled"] or current["version"] != plugin["version"]
                    or not REQUIRED_PERMISSIONS <= set(current["granted_permissions"])):
                raise PluginError("disabled", "插件已停用、权限已撤销或版本已切换")
            if mode == "native" and not 1 <= request.timeout <= 3600:
                raise ValueError("原生任务超时须为 1–3600 秒；不会放宽或截断原生策略")
            if mode == 'managed' and current['source'].get('deployment', {}).get('external_orchestra') != external:
                raise PluginError('deployment_conflict', '实例绑定已改变；不执行过期派工')
            if mode == 'managed' and external is not None:
                from .external_orchestra import managed_command
                command = managed_command(external, request)
            else:
                values = self.arguments | {"{cwd}": str(Path(request.cwd).resolve()), "{timeout}": str(request.timeout)}
                if mode == "managed":
                    if "{gateway_url}" in selected["arguments"] and values["{gateway_url}"] is None:
                        raise PluginError("service_not_ready", "托管模式须先启动插件自有服务或显式指定端点；不会自动连接其他网关")
                    values["{config}"] = str(Path(values["{config}"]).resolve(strict=True))
                command = [self.executable, "-I", "-m", selected["module"], *[values.get(arg, arg) for arg in selected["arguments"]]]
            command.extend(dispatch_args)
            if sub_only:
                command.append("--sub-only")
            if request.model:
                if request.model.startswith("-") or any(ord(c) < 32 for c in request.model):
                    raise ValueError("model 不接受命令选项或控制字符")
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
