"""显式部署独立 Python 插件；快照安装本身仍不运行包代码。

只在用户选择 deploy 时创建专有环境；平台进程仅解释有界部署数据，
不会 import 下载的模块。未知/失败保留私有日志，不重试、不接管服务。
"""
from __future__ import annotations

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
    if (not isinstance(runtime, dict) or runtime.keys() != {"name", "module", "arguments"}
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


def deploy(manager, registry, plugin_id, *, granted_permissions, runner=None, start_service=True):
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
        return _deploy(manager, registry, plugin_id, granted_permissions=granted_permissions,
                       runner=runner or _run, start_service=start_service)


def _deploy(manager, registry, plugin_id, *, granted_permissions, runner, start_service):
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
        plugin = manager.get(plugin_id)
    except PluginError as exc:
        if exc.code != "not_found":
            raise
        plugin = manager.install_from_registry(registry, plugin_id)
    if (plugin["version"] != entry["version"] or plugin["source"].get("revision") != entry["revision"]
            or plugin["source"].get("repository") != entry["repository"]):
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
        manager.enable(plugin_id, granted_permissions=grants)
        service = control_service(manager, plugin_id, "on") if start_service and previous.get("service") else None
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
                  "log": str(log), "status": "installed_unconfigured"}
    with manager._transaction() as conn:
        row = conn.execute("SELECT source_json FROM versions WHERE id=? AND version=?", (plugin_id, plugin["version"])).fetchone()
        source = json.loads(row[0])
        source["deployment"] = deployment
        conn.execute("UPDATE versions SET source_json=? WHERE id=? AND version=?",
                     (json.dumps(source), plugin_id, plugin["version"]))
    manager.enable(plugin_id, granted_permissions=grants)
    service = control_service(manager, plugin_id, "on") if start_service and deployment.get("service") else None
    return {"status": "installed_unconfigured", "changed": True, "plugin": manager.get(plugin_id),
            "deployment": deployment, "service": service}


def control_service(manager, plugin_id, action):
    if action not in {"on", "off", "status"}:
        raise PluginError("invalid_action", "服务仅支持 on/off/status")
    plugin = manager.get(plugin_id)
    deployment = plugin["source"].get("deployment")
    if not deployment or not deployment.get("service"):
        raise PluginError("unsupported_deployment", "插件尚未部署常驻服务")
    if action == "on" and (not plugin["enabled"] or not REQUIRED_PERMISSIONS <= set(plugin["granted_permissions"])):
        raise PluginError("permission_required", "启动服务前须明确启用插件并授予其权限")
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
    if action != "status":
        with manager._transaction() as conn:
            row = conn.execute("SELECT source_json FROM versions WHERE id=? AND version=?", (plugin_id, plugin["version"])).fetchone()
            source = json.loads(row[0])
            source["deployment"]["service_state"] = result
            conn.execute("UPDATE versions SET source_json=? WHERE id=? AND version=?",
                         (json.dumps(source), plugin_id, plugin["version"]))
    return result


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
        raise PluginError("disabled", "部署插件未启用或权限不足")
    deployment = plugin["source"].get("deployment")
    if not deployment or not plugin["compatible"]:
        raise PluginError("unsupported_deployment", "插件尚未部署或版本不兼容")
    spec = deployment["runtime"]
    class DeployedRuntime(ProcessRuntime):
        def __init__(self):
            config = Path(options.pop("config", deployment["config"])).expanduser().resolve(strict=True)
            gateway_url = options.pop("gateway_url", deployment.get("service_state", {}).get("url", "http://127.0.0.1:8000"))
            parts = urlsplit(gateway_url)
            if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
                    or parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment):
                raise ValueError("外部资源端点必须为明确的无凭据本机 HTTP 地址")
            self.arguments = {"{config}": str(config), "{gateway_url}": gateway_url}
            super().__init__(home, executable=deployment["python"], **options)

        def command(self, request):
            # 启动时再次检查停用/卸载，不把已创建 adapter 当作永久授权。
            current = manager.get(name)
            if not current["enabled"] or current["version"] != plugin["version"]:
                raise PluginError("disabled", "插件已停用或版本已切换")
            values = self.arguments | {"{cwd}": str(Path(request.cwd).resolve()), "{timeout}": str(request.timeout)}
            command = [self.executable, "-I", "-m", spec["module"], *[values.get(arg, arg) for arg in spec["arguments"]]]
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
                    "model_selection": "external_owner", "accounts": "external_owner"}
    DeployedRuntime.name = name
    return DeployedRuntime()
