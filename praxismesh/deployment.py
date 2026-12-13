"""部署诊断与 systemd --user 常驻服务；只管理带本平台标记的 unit，不接管他人 unit。"""
from __future__ import annotations

import getpass
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from . import __version__

SCHEMA = "praxismesh.deployment/1"
MARKER = "# praxismesh-managed-unit/1 data-home="
DEFAULT_UNIT = "praxismesh.service"
DEFAULT_PORT = 8766


class ServiceError(ValueError):
    pass


def _tool(name):
    # 测试与非常规发行版通过环境注入替身，不对真实 user manager 写入。
    return os.environ.get(f"PRAXISMESH_{name.upper()}", name)


def _run(*command, timeout=20):
    try:
        return subprocess.run(command, check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return subprocess.CompletedProcess(command, 127, "", f"{command[0]}: not found")


def _systemctl(*arguments):
    return _run(_tool("systemctl"), "--user", *arguments)


def unit_directory():
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"


def _unit_name(unit):
    if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,200}\.service", unit or ""):
        raise ServiceError("unit 名须为 <name>.service，仅含字母、数字和 _.@-")
    return unit


def manager_available():
    return _systemctl("show-environment").returncode == 0


def unit_state(unit):
    result = _systemctl("show", unit, "-p", "LoadState,ActiveState,SubState,UnitFileState,FragmentPath")
    values = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    return {"load": values.get("LoadState") or "unknown", "active": values.get("ActiveState") or "unknown",
            "sub": values.get("SubState") or "unknown", "enabled": values.get("UnitFileState") or "unknown",
            "fragment": values.get("FragmentPath") or None}


def linger_state():
    result = _run(_tool("loginctl"), "show-user", getpass.getuser(), "-p", "Linger", "--value")
    value = result.stdout.strip()
    return value if result.returncode == 0 and value in {"yes", "no"} else "unknown"


def _owner(path):
    """返回 unit 文件记录的 data-home；不存在为 None，非自有 unit 为空字符串。"""
    if not (path.exists() or path.is_symlink()):
        return None
    if path.is_symlink() or not path.is_file():
        return ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(MARKER):
            return line[len(MARKER):]
    return ""


def _quote(argument):
    # systemd 的 ExecStart 引号规则近似 shell；% 是 specifier 前缀，须转义。
    argument = str(argument)
    if any(ord(c) < 32 for c in argument):
        raise ServiceError('服务参数不能包含控制字符')
    argument = argument.replace("%", "%%").replace('$', '$$')
    if re.fullmatch(r"[A-Za-z0-9_./:@=+-]+", argument):
        return argument
    return '"' + argument.replace("\\", "\\\\").replace('"', '\\"') + '"'


def unit_text(home, *, port, python, gateway_url=None, token_file=None):
    command = [python, "-I", "-m", "praxismesh", "--data-home", str(home), "serve", "--port", str(port)]
    if token_file:
        command += ["--token-file", str(token_file)]
    if gateway_url:
        command += ["--gateway-url", gateway_url]
    return "\n".join([
        f"{MARKER}{home}",
        "# 由 praxismesh service install 生成；service uninstall 只删除带此标记的文件。",
        "[Unit]",
        "Description=PraxisMesh workbench (loopback only)",
        "",
        "[Service]",
        "Type=exec",
        "ExecStart=" + " ".join(_quote(part) for part in command),
        "Restart=on-failure",
        "RestartSec=3",
        "TimeoutStopSec=20",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])


def _port_free(port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _service_record(home):
    try:
        value = json.loads((Path(home) / "service.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _health(url, token_file):
    from .serve_credentials import read_token
    try:
        token = read_token(Path(token_file))
    except (OSError, ValueError) as exc:
        return {"status": "unknown", "error": f"无法读取私有认证文件：{type(exc).__name__}"}
    request = Request(url + "/api/health", headers={"Authorization": "Bearer " + token})
    try:
        from .workbench_open import _NoRedirect
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=3) as response:
            value = json.load(response)
        return {"status": value.get("status", "unknown"), "version": value.get("version"),
                "database": value.get("database"), "workbench_bundled": value.get("workbench_bundled")}
    except (OSError, URLError, ValueError) as exc:
        return {"status": "unreachable", "error": str(getattr(exc, "reason", exc))}


def _await_health(url, token_file, timeout=25):
    deadline = time.monotonic() + timeout
    while True:
        health = _health(url, token_file)
        if health["status"] == "ready" or time.monotonic() > deadline:
            return health
        time.sleep(0.3)


def install(home, *, port=DEFAULT_PORT, unit=DEFAULT_UNIT, adopt=False, enable_linger=False,
            gateway_url=None, token_file=None, python=None):
    home = Path(home)
    unit = _unit_name(unit)
    if not 1 <= port <= 65535:
        raise ServiceError("端口必须在 1–65535")
    if not manager_available():
        raise ServiceError("当前没有可用的 systemd --user 管理器（容器/WSL/CI）；请改用前台 praxismesh serve，"
                           "并由 supervisor 管理，见 docs/deployment.md 的 S3")
    path = unit_directory() / unit
    for other in unit_directory().glob('*.service'):
        if other != path and _owner(other) == str(home):
            raise ServiceError(f'{home} 已由 {other.name} 使用；多实例必须隔离 data-home 和 unit')
    owner = _owner(path)
    state = unit_state(unit)
    if state["fragment"] and Path(state["fragment"]) != path:
        raise ServiceError(f"{unit} 已由 {state['fragment']} 提供，不在用户 unit 目录内；换用 --unit 其他名称")
    backup = None
    if owner is not None and owner != str(home):
        if not adopt:
            reason = "非 PraxisMesh 管理" if owner == "" else f"属于另一个实例（data-home={owner}）"
            raise ServiceError(f"{path} 已存在且{reason}；不会覆盖。另选 --unit，或确认后加 --adopt 备份并接管")
        if path.is_symlink() or not path.is_file():
            raise ServiceError(f"{path} 不是普通文件，拒绝接管")
        backup = path.with_name(f"{unit}.bak-{time.strftime('%Y%m%d%H%M%S')}")
        shutil.copy2(path, backup)
    if state["active"] not in {"active", "activating", "reloading"} and not _port_free(port):
        raise ServiceError(f"端口 {port} 已被其他进程占用；不会停止它，请换 --port")
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{unit}.tmp")
    temporary.write_text(unit_text(home, port=port, python=python or sys.executable, gateway_url=gateway_url,
                                   token_file=token_file), encoding="utf-8")
    os.replace(temporary, path)
    record = home / "service.json"
    record.write_text(json.dumps({"unit": unit, "port": port}), encoding="utf-8")
    for step in (("daemon-reload",), ("enable", unit), ("restart", unit)):
        result = _systemctl(*step)
        if result.returncode:
            raise ServiceError(f"systemctl --user {' '.join(step)} 失败（exit={result.returncode}）：{result.stderr.strip()}；"
                               f"查看 praxismesh service logs --unit {unit}")
    linger = {"requested": enable_linger}
    if enable_linger:
        result = _run(_tool("loginctl"), "enable-linger", getpass.getuser())
        linger["result"] = "enabled" if result.returncode == 0 else f"failed: {result.stderr.strip()}"
    url = f"http://127.0.0.1:{port}"
    health = _await_health(url, token_file or home / "api-token")
    status = "installed" if health["status"] == "ready" and (not enable_linger or linger.get('result') == 'enabled') else "error"
    return {"status": status, "unit": unit, "unit_file": str(path), "adopted_backup": str(backup) if backup else None,
            "url": url, "data_home": str(home), "health": health, "linger": linger,
            "next": None if status == "installed" else f"服务未通过健康检查；运行 praxismesh service logs --unit {unit}"}


def uninstall(home, *, unit=None):
    home = Path(home)
    unit = _unit_name(unit or _service_record(home).get("unit") or DEFAULT_UNIT)
    path = unit_directory() / unit
    owner = _owner(path)
    if owner is None:
        raise ServiceError(f"{path} 不存在；没有需要卸载的自有 unit")
    if owner != str(home):
        raise ServiceError(f"{path} 不属于当前 data-home，拒绝停用或删除")
    result = _systemctl("disable", "--now", unit)
    if result.returncode:
        raise ServiceError(f"systemctl --user disable --now {unit} 失败：{result.stderr.strip()}")
    path.unlink()
    _systemctl("daemon-reload")
    (home / "service.json").unlink(missing_ok=True)
    backups = sorted(str(item) for item in path.parent.glob(f"{unit}.bak-*"))
    return {"status": "uninstalled", "unit": unit, "data_home": str(home), "data_preserved": True,
            "adopted_backups": backups}


def logs(home, *, unit=None, lines=200):
    unit = _unit_name(unit or _service_record(home).get("unit") or DEFAULT_UNIT)
    command = [_tool("journalctl"), "--user", "-u", unit, "-n", str(lines), "--no-pager"]
    try:
        return subprocess.run(command, check=False).returncode
    except FileNotFoundError:
        raise ServiceError("没有 journalctl；无 systemd 场景请查看前台进程的 stderr") from None


def _install_method():
    root = Path(__file__).resolve().parents[1]
    if (root / ".git").exists() and (root / "pyproject.toml").is_file():
        return "source", root
    prefix = Path(sys.prefix)
    if "uv" in prefix.parts and "tools" in prefix.parts:
        return "uv-tool", prefix
    if (prefix.parent / ".praxismesh-bootstrap").is_file():
        return "bootstrap", prefix.parent
    return ("venv" if sys.prefix != sys.base_prefix else "system"), prefix


def _scenario(available):
    if not available:
        return "no-systemd"
    if os.environ.get("SSH_CONNECTION") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return "remote-ssh"
    return "desktop"


def ssh_target():
    """SSH_CONNECTION 的服务端地址就是用户刚连入的地址；否则退回主机名。"""
    parts = os.environ.get("SSH_CONNECTION", "").split()
    host = parts[2] if len(parts) == 4 else socket.gethostname()
    return f"{getpass.getuser()}@{host}"


def _commands(method, location, home, unit, port, python):
    base = shlex.join([python, "-I", "-m", "praxismesh", "--data-home", str(home)])
    restart = f"systemctl --user restart {unit}"
    upgrade = {
        "source": f"git -C {shlex.quote(str(location))} pull --ff-only && "
                  f"{shlex.quote(python)} -m pip install -e {shlex.quote(str(location) + '[api]')} && {restart}",
        "uv-tool": f"uv tool upgrade praxismesh && {restart}",
        "bootstrap": f"{base} service uninstall && python3 scripts/bootstrap.py --prefix {shlex.quote(str(location))} --service --port {port}",
    }.get(method, f"{shlex.quote(python)} -m pip install --upgrade /path/to/praxismesh-<新版本>.whl && {restart}")
    rollback = {
        "source": f"git -C {shlex.quote(str(location))} checkout <上一版本标签或提交> && "
                  f"{shlex.quote(python)} -m pip install -e {shlex.quote(str(location) + '[api]')} && {restart}",
        "uv-tool": f"uv tool install --force praxismesh==<上一版本> && {restart}",
    }.get(method, f"{shlex.quote(python)} -m pip install --force-reinstall /path/to/praxismesh-<上一版本>.whl && {restart}")
    return {
        "open": f"{base} open",
        "tunnel": f"ssh -N -L {port}:127.0.0.1:{port} {ssh_target()}",
        "remote_login": f"{base} open --print-url",
        "restart": restart,
        "logs": f"{base} service logs",
        "upgrade": upgrade,
        "rollback": rollback,
        "uninstall": f"{base} service uninstall",
        "install_service": f"{base} service install --port {port}",
        "foreground": f"{base} serve --port {port}",
        "health": f"{base} doctor",
    }


def report(home, *, probe=True, running_version=None):
    """部署快照：probe=True 时经真实认证 HTTP 检查运行实例；不输出 Bearer 内容。"""
    from .workbench_open import _descriptor
    home = Path(home)
    try:
        descriptor = _descriptor(home / "workbench.json")
    except (OSError, ValueError):
        descriptor = {}
    record = _service_record(home)
    unit = record.get("unit") or DEFAULT_UNIT
    url = descriptor.get("url") or f"http://127.0.0.1:{record.get('port', DEFAULT_PORT)}"
    port = int(url.rsplit(":", 1)[1])
    try:
        installed = metadata.version("praxismesh")
    except metadata.PackageNotFoundError:
        installed = None
    method, location = _install_method()
    available = manager_available()
    service = {"manager": "systemd-user" if available else "unavailable", "unit": unit,
               "managed": None, "load": "unknown", "active": "unknown", "enabled": "unknown",
               "linger": linger_state() if available else "unknown"}
    if available:
        owner = _owner(unit_directory() / unit)
        # 同名宿主 unit 不属于临时 data-home；不能借其 active 冒充本实例状态。
        if owner == str(home):
            service.update({k: v for k, v in unit_state(unit).items() if k != "fragment"})
        service["managed"] = None if owner is None else owner == str(home)
    if probe:
        health = _health(url, descriptor.get("token_file") or home / "api-token")
    else:
        health = {"status": "ready" if running_version else "unknown", "version": running_version}
    running = health.get("version")
    scenario = _scenario(available)
    problems = []
    if health["status"] != "ready":
        problems.append({"code": "service_unreachable", "severity": "error",
                         "message": f"{url} 未通过认证健康检查：{health.get('error') or health['status']}",
                         "fix": "启动服务：praxismesh service install（有 systemd）或前台 praxismesh serve"})
    if running and installed and running != installed:
        problems.append({"code": "version_mismatch", "severity": "warning",
                         "message": f"运行中 {running}，磁盘已安装 {installed}",
                         "fix": f"重启以加载新版本：systemctl --user restart {unit}"})
    if service["managed"] is False:
        problems.append({"code": "unit_not_managed", "severity": "warning",
                         "message": f"{unit} 存在但不是本实例管理的 unit",
                         "fix": "保持现状，或确认后 praxismesh service install --adopt（先备份再接管）"})
    if scenario == "remote-ssh" and service["enabled"] == "enabled" and service["linger"] == "no":
        problems.append({"code": "linger_disabled", "severity": "warning",
                         "message": "SSH 退出后用户服务会被停止",
                         "fix": "praxismesh service install --enable-linger 或 loginctl enable-linger $USER"})
    return {
        "schema": SCHEMA, "scenario": scenario, "install_method": method,
        "versions": {"installed": installed, "running": running, "code": __version__},
        "listen": {"url": url, "host": "127.0.0.1", "port": port, "exposure": "loopback-only"},
        "data_home": str(home), "service": service, "health": health,
        "problems": problems, "ok": not any(item["severity"] == "error" for item in problems),
        "commands": _commands(method, location, home, unit, port, sys.executable),
    }
