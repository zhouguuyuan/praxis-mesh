#!/usr/bin/env python3
"""Noninteractive installation with a foreground local instance; stdout is JSON status, logs go to stderr."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import venv
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

SOURCE = Path(__file__).resolve().parents[1]
MARKER = "praxismesh-bootstrap/1\n"


class BootstrapError(Exception):
    pass


def emit(**value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def interrupted(signum, frame):
    raise KeyboardInterrupt


def run(command, *, cwd=None):
    # Own only this invocation’s build process group; cancellation/timeouts reclaim npm/pip descendants.
    child = subprocess.Popen(command, cwd=cwd, stdout=sys.stderr, stderr=sys.stderr,
                             stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        code = child.wait(timeout=900)
        if code:
            raise subprocess.CalledProcessError(code, command)
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()


def claim_prefix(prefix):
    """Private-directory markers prevent accidental takeover; locks prevent installation over an active instance."""
    for path in (prefix, *prefix.parents):
        if path.is_symlink():
            raise BootstrapError(f"Instance path must not traverse symbolic links: {path}")
    try:
        prefix.mkdir(parents=True, mode=0o700)
    except FileExistsError:
        metadata = prefix.stat()
        if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077):
            raise BootstrapError("Existing prefix is not a private current-user directory; choose a new empty path")
        marker = prefix / ".praxismesh-bootstrap"
        if marker.is_symlink() or not marker.is_file() or marker.read_bytes() != MARKER.encode():
            raise BootstrapError("Directory was not created by bootstrap; takeover refused. Choose a new prefix")
    else:
        fd = os.open(prefix / ".praxismesh-bootstrap", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(MARKER)
    fd = os.open(prefix / ".lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    lock = os.fdopen(fd, "r+")
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        lock.close()
        raise BootstrapError("Instance lock is not a regular file")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        lock.close()
        raise BootstrapError("Instance is installing or running in foreground; stop your own instance first, without automatic takeover") from exc
    for name in ("venv", "data", "api-token"):
        if (prefix / name).is_symlink():
            lock.close()
            raise BootstrapError(f"Symbolic-link instance file refused: {name}")
    return lock


def source_candidate(destination, *, api_only):
    """Copy packaging/UI inputs only, excluding .git, installations, environment files and user state."""
    destination.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(SOURCE / name, destination / name)
    for name in ("setup.cfg", "RUST-LICENSES.txt", "native/Cargo.toml", "native/Cargo.lock", "native/src/lib.rs"):
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE / name, target)
    shutil.copytree(SOURCE / "praxismesh", destination / "praxismesh",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "_web"))
    if api_only:
        return destination
    if not shutil.which("npm"):
        raise BootstrapError("Complete workbench requires Node >=22.12 and npm; install them or explicitly choose --api-only")
    web = destination / "apps" / "web"
    web.mkdir(parents=True)
    original = SOURCE / "apps" / "web"
    for name in ("package.json", "package-lock.json", "index.html", "tsconfig.json", "vite.config.ts"):
        shutil.copy2(original / name, web / name)
    for name in ("src", "licenses", "public"):
        if (original / name).is_dir():
            shutil.copytree(original / name, web / name)
    run(["npm", "--prefix", str(web), "ci", "--no-audit", "--no-fund"], cwd=destination)
    run(["npm", "--prefix", str(web), "run", "build"], cwd=destination)
    run([sys.executable, "-I", str(SOURCE / "tools" / "prepare_web.py"),
         "--dist", str(web / "dist"), "--package-root", str(destination / "praxismesh")], cwd=destination)
    return destination


def inspect_install(python):
    result = subprocess.run([str(python), "-I", "-c", """
import json
from importlib.resources import files
from praxismesh import __version__
from _praxismesh_context_kernel import fuse, vectors
import fastapi, uvicorn
root = files('praxismesh').joinpath('_web')
print(json.dumps({'version': __version__, 'workbench_bundled':
    root.joinpath('index.html').is_file() and root.joinpath('assets').is_dir()}))
"""], check=True, stdout=subprocess.PIPE, stderr=sys.stderr, text=True, timeout=30)
    return json.loads(result.stdout)


def install(prefix, *, wheel=None, api_only=False):
    if not wheel and (not shutil.which("cargo") or not shutil.which("rustc")):
        raise BootstrapError("Source builds require Rust and Cargo on PATH. Install stable Rust or use --wheel with a compatible build.")
    environment = prefix / "venv"
    python = environment / "bin" / "python"
    if environment.exists():
        if not (environment / "pyvenv.cfg").is_file() or not python.is_file():
            raise BootstrapError("Instance venv is incomplete; evidence retained. Choose a new prefix before retrying")
    else:
        venv.EnvBuilder(with_pip=False).create(environment)
    run([str(python), "-I", "-m", "ensurepip", "--upgrade"], cwd=prefix)
    with tempfile.TemporaryDirectory(prefix="build-", dir=prefix) as scratch:
        candidate = wheel or source_candidate(Path(scratch) / "source", api_only=api_only)
        run([str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check",
             "--no-input", "--force-reinstall", f"{candidate}[api]"], cwd=scratch)
    result = inspect_install(python)
    if not api_only and not result["workbench_bundled"]:
        raise BootstrapError("Package lacks a complete workbench; select a bundled-workbench wheel or explicitly choose --api-only")
    return result


def install_client(prefix, *, client, client_home, scope):
    """The platform’s sole producer merges client installation; bootstrap writes no separate settings/permissions."""
    command = [str(prefix / "venv" / "bin" / "python"), "-I", "-m", "praxismesh",
               "--data-home", str(prefix / "data"), "integration", "install", "--client", client,
               "--client-home", str(client_home), "--scope", scope, "--apply"]
    result = subprocess.run(command, check=False, cwd=prefix, stdout=subprocess.PIPE, stderr=sys.stderr,
                            text=True, timeout=30)
    try:
        metadata = json.loads(result.stdout)
    except ValueError as exc:
        raise BootstrapError("Client installation returned no JSON; inspect stderr. Integration is not reported successful") from exc
    if result.returncode or metadata.get("status") not in {"installed", "unchanged"}:
        raise BootstrapError(f"Client integration failed: exit={result.returncode},status={metadata.get('status')};"
                             "Inspect conflicts through integration plan/status; other integrations will not be overwritten")
    return metadata


def choose_port(port):
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise BootstrapError(f"Port {port} is unavailable; existing services will not be stopped. Choose another --port, with 0 for automatic selection") from exc
        return probe.getsockname()[1]


def await_ready(child, url, token_file, *, require_web, timeout=30):
    # Explicit loopback access bypasses proxies so local credentials cannot reach external HTTP proxies.
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise BootstrapError(f"Service exited before readiness, exit={child.returncode}; inspect stderr. Deployment is not reported successful")
        try:
            token = token_file.read_text(encoding="ascii").strip()
            request = Request(url + "/api/health", headers={"Authorization": "Bearer " + token})
            with opener.open(request, timeout=1) as response:
                health = json.load(response)
            if health.get("status") != "ready" or health.get("database") != "ok":
                raise BootstrapError("Health response did not confirm persistent database readiness")
            if require_web:
                if not health.get("workbench_bundled"):
                    raise BootstrapError("API is available but the workbench is not installed; complete deployment is not reported successful")
                with opener.open(url + "/", timeout=1) as response:
                    if response.status != 200 or "text/html" not in response.headers.get("Content-Type", ""):
                        raise BootstrapError("Workbench HTTP check failed")
            return health
        except (OSError, URLError):
            time.sleep(0.1)
    raise BootstrapError("Service failed authenticated readiness within 30 seconds; inspect stderr without taking over existing services")


def open_browser(prefix, url):
    command = [str(prefix / "venv" / "bin" / "python"), "-I", "-m", "praxismesh",
               "--data-home", str(prefix / "data"), "open", "--url", url,
               "--token-file", str(prefix / "api-token")]
    result = subprocess.run(command, check=False, cwd=prefix, stdout=subprocess.PIPE, stderr=sys.stderr,
                            text=True, timeout=15)
    if result.returncode:
        raise BootstrapError("Cannot open local browser; use the instance’s praxismesh open in a desktop terminal. Authentication remains enabled")
    try:
        metadata = json.loads(result.stdout)
    except ValueError as exc:
        raise BootstrapError("Browser launcher returned no valid result") from exc
    if not isinstance(metadata, dict) or metadata.get("opened") is not True:
        raise BootstrapError("Browser launcher did not confirm opening; automatic login success will not be reported")
    return metadata


def install_service(prefix, port, *, enable_linger=False, open_workbench=False):
    """常驻服务由已安装平台的唯一 service producer 写入；bootstrap 不另写 unit."""
    port = choose_port(port)
    unit = f"praxismesh-{prefix.name}.service"
    command = [str(prefix / "venv" / "bin" / "python"), "-I", "-m", "praxismesh",
               "--data-home", str(prefix / "data"), "service", "install", "--unit", unit,
               "--port", str(port), "--token-file", str(prefix / "api-token")]
    if enable_linger:
        command.append("--enable-linger")
    result = subprocess.run(command, check=False, cwd=prefix, stdout=subprocess.PIPE, stderr=sys.stderr,
                            text=True, timeout=90)
    try:
        metadata = json.loads(result.stdout)
    except ValueError as exc:
        raise BootstrapError("Service installation failed; see stderr for details") from exc
    if result.returncode or metadata.get("status") != "installed":
        raise BootstrapError(f"Service not ready: {metadata.get('next') or metadata}")
    if open_workbench:
        metadata["browser"] = open_browser(prefix, metadata["url"])
    return metadata


def serve(prefix, port, *, api_only, installed, client=None, client_home=None, client_scope="user",
          open_workbench=False):
    port = choose_port(port)
    url = f"http://127.0.0.1:{port}"
    token_file = prefix / "api-token"
    child = subprocess.Popen([str(prefix / "venv" / "bin" / "python"), "-I", "-m", "praxismesh",
                              "--data-home", str(prefix / "data"), "serve", "--port", str(port),
                              "--token-file", str(token_file)], cwd=prefix,
                             stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr)
    try:
        health = await_ready(child, url, token_file, require_web=not api_only)
        if health["version"] != installed["version"]:
            raise BootstrapError("Service version differs from independent installation check; deployment is not reported successful")
        if client:
            installed["client"] = install_client(prefix, client=client, client_home=client_home, scope=client_scope)
        if open_workbench:
            installed["browser"] = open_browser(prefix, url)
        emit(status="ready", url=url, prefix=str(prefix), data_home=str(prefix / "data"),
             token_file=str(token_file), pid=child.pid, **installed)
        code = child.wait()
        emit(status="stopped" if code == 0 else "error", exit_code=code)
        return code if code >= 0 else 128 - code
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))
    parser.add_argument("--prefix", type=Path, default=base / "praxismesh" / "instances" / "local",
                        help="Private instance directory; unknown directories are never taken over, separate from existing platform data-home by default")
    parser.add_argument("--port", type=int, default=0, help="Listen on 127.0.0.1 only; automatically select a free port by default")
    parser.add_argument("--wheel", type=Path, help="Explicit trusted local release wheel; no Node requirement or automatic release download")
    parser.add_argument("--api-only", action="store_true", help="Explicit Core/API-only installation without workbench requirement")
    parser.add_argument("--no-serve", action="store_true", help="Installation verification only; report installed, never service ready")
    parser.add_argument("--open-browser", action="store_true", help="Open the authenticated local workbench after service readiness, without manual Bearer entry")
    parser.add_argument("--client", choices=["claude-code", "codex"], help="Install selected-client skills/supported hooks too; omission leaves clients unchanged")
    parser.add_argument("--client-home", type=Path, help="Explicit user HOME/project root; producer adds .claude/.agents, and --client is required")
    parser.add_argument("--service", action="store_true",
                        help="Install praxismesh-<prefix>.service under systemd --user and return instead of running in the foreground")
    parser.add_argument("--enable-linger", action="store_true", help="With --service, explicitly keep the service running after logout")
    parser.add_argument("--client-scope", choices=["user", "project"], default="user")
    args = parser.parse_args(argv)
    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        if sys.version_info < (3, 11) or sys.platform != "linux":
            raise BootstrapError("Current bootstrap supports Linux/Python >=3.11; use README manual installation for other systems")
        if args.open_browser and (args.no_serve or args.api_only):
            raise BootstrapError("--open-browser requires a workbench service and cannot combine with --no-serve or --api-only")
        if args.service and (args.no_serve or args.api_only):
            raise BootstrapError("--service requires a full workbench; cannot combine with --no-serve or --api-only")
        if args.enable_linger and not args.service:
            raise BootstrapError("--enable-linger requires --service")
        if not 0 <= args.port <= 65535:
            raise BootstrapError("Port must be within 0–65535")
        if bool(args.client) != bool(args.client_home) or (not args.client and args.client_scope != "user"):
            raise BootstrapError("Client integration requires explicit --client and --client-home; project scope also requires --client-scope project")
        client_home = args.client_home.expanduser().absolute() if args.client_home else None
        if client_home is not None and not client_home.is_dir():
            raise BootstrapError("--client-home must be an existing user HOME/project root; no guessed/new client users")
        prefix = args.prefix.expanduser().absolute()
        wheel = args.wheel.expanduser().absolute() if args.wheel else None
        if wheel and (not wheel.is_file() or wheel.suffix != ".whl"):
            raise BootstrapError("--wheel must be an explicitly selected existing trusted .whl file")
        if not args.no_serve:
            choose_port(args.port)
        with claim_prefix(prefix):
            if (prefix / 'data' / 'service.json').exists():
                raise BootstrapError('This prefix has a registered service. Run praxismesh service uninstall in its venv to stop the owned unit and retain data before reinstalling. A running service venv cannot be overwritten')
            installed = install(prefix, wheel=wheel, api_only=args.api_only)
            if args.no_serve:
                if args.client:
                    installed["client"] = install_client(prefix, client=args.client, client_home=client_home,
                                                         scope=args.client_scope)
                emit(status="installed", prefix=str(prefix), data_home=str(prefix / "data"), **installed)
                return 0
            if args.service:
                service = install_service(prefix, args.port, enable_linger=args.enable_linger,
                                          open_workbench=args.open_browser)
                if args.client:
                    installed["client"] = install_client(prefix, client=args.client, client_home=client_home,
                                                         scope=args.client_scope)
                emit(status="ready", mode="service", url=service["url"], prefix=str(prefix),
                     data_home=str(prefix / "data"), token_file=str(prefix / "api-token"),
                     service={k: service.get(k) for k in ("unit", "unit_file", "adopted_backup", "linger")},
                     **{**installed, **({"browser": service["browser"]} if "browser" in service else {})})
                return 0
            return serve(prefix, args.port, api_only=args.api_only, installed=installed, client=args.client,
                         client_home=client_home, client_scope=args.client_scope, open_workbench=args.open_browser)
    except KeyboardInterrupt:
        emit(status="stopped")
        return 130
    except (BootstrapError, OSError, ValueError, subprocess.SubprocessError) as exc:
        emit(status="error", error=str(exc), next="Inspect stderr/--help; retain existing data without automatic retry or service takeover")
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
