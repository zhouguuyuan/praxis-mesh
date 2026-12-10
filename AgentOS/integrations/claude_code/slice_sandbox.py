"""Run a Claude Code command in a task-slice bubblewrap sandbox.

The scheduler supplies the project, slice, session, and private state paths.  A
model process cannot choose any of those values: the manifest and registrar are
created by the host process, and the registry is exposed to the sandbox through
a read-only directory bind.  This module is deliberately a launcher, not an
agent loop or a message gateway.

Example::

    python -m AgentOS.integrations.claude_code.slice_sandbox \
      --project /work/project --slice fundrate --session-id S1 \
      --state-root /var/lib/agentos/fundrate-S1 -- python -c 'print(1)'

An optional fixed Unix-socket relay can expose only the Anthropic HTTP paths
needed by Claude Code.  Without ``--upstream-socket`` networking is disabled
and the command is an offline sandbox.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Sequence

from AgentOS.coop.task_slices import SliceRegistry

_BWRAP = "/usr/bin/bwrap"
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,255}$")
_RELAY_PORT = 18080
_MANIFEST = "/run/agentos/slice.json"
_REGISTRY_MOUNT = "/run/agentos/registry"
_REGISTRAR_MOUNT = "/run/agentos/registrar.sock"
_STATE_MOUNT = "/run/agentos/state"
_ALLOWED_HTTP_PATHS = frozenset(("/v1/messages", "/v1/models", "/v1/messages/count_tokens", "/health"))
_RELAY_SOCKET_MOUNT = "/run/agentos/relay.sock"
_CLAUDE_BINARY_MOUNT = "/run/agentos/claude"
_NATIVE_TEAM_ENV = "CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS"
_FIXED_HTTP_HOST = "127.0.0.1"
_FIXED_HTTP_PORT = 8000
_RELAY_BOOTSTRAP = r'''\
import os, socket, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class H(BaseHTTPRequestHandler):
    def do_GET(self): self._forward()
    def do_POST(self): self._forward()
    def do_HEAD(self): self._forward()
    def log_message(self, *args): pass
    def _forward(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        head = (f"{self.command} {self.path} HTTP/1.1\r\n" +
                "".join(f"{k}: {v}\r\n" for k, v in self.headers.items()) +
                "\r\n").encode() + body
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as u:
                u.settimeout(30); u.connect("/run/agentos/relay.sock"); u.sendall(head)
                while True:
                    chunk = u.recv(65536)
                    if not chunk: break
                    self.wfile.write(chunk); self.wfile.flush()
        except OSError:
            self.send_error(502)

ready_r, ready_w = os.pipe()
if os.fork() == 0:
    os.close(ready_r)
    server = ThreadingHTTPServer(("127.0.0.1", %d), H)
    os.write(ready_w, b"1"); os.close(ready_w); server.serve_forever()
os.close(ready_w); os.read(ready_r, 1); os.close(ready_r)
command = sys.argv[2:] if len(sys.argv) > 1 and sys.argv[1] == "--" else sys.argv[1:]
os.execvpe(command[0], command, os.environ)
''' % _RELAY_PORT


class SandboxError(RuntimeError):
    """A scheduler or sandbox construction error."""


def _identity(value: str, name: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise SandboxError(f"{name} must be a stable identifier")
    return value


def _absolute_dir(value: str, name: str, *, create: bool = False) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise SandboxError(f"{name} must be an absolute path")
    path = path.resolve()
    if create:
        path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir():
        raise SandboxError(f"{name} is not a directory: {path}")
    return path


def _ensure_bwrap() -> None:
    if not os.path.isfile(_BWRAP) or not os.access(_BWRAP, os.X_OK):
        raise SandboxError(f"bubblewrap is required at {_BWRAP}")


def _reject_host_mount_roots(path: Path, name: str) -> None:
    # Binding one of these roots would re-expose host runtime state over the
    # namespace's tmpfs mounts (notably /tmp/claude-* or host /run).
    if path in {Path("/"), Path("/home"), Path("/run"), Path("/tmp"), Path("/var"),
                Path("/etc"), Path("/usr"), Path("/proc"), Path("/dev")}:
        raise SandboxError(f"{name} may not be a host runtime root: {path}")


_WRITABLE_COOP_DIRS = ("messages", "workspaces", "sessions")


def _registry_paths(state_root: Path) -> tuple[Path, Path]:
    coop = state_root / "coop"
    coop.mkdir(parents=True, exist_ok=True)
    for name in _WRITABLE_COOP_DIRS:
        (coop / name).mkdir(exist_ok=True)
    return coop / "task_slices.json", coop / "task_slices.json.lock"


def _mask_project_paths(project: Path) -> list[Path]:
    """Return private project trees, keeping the public coop code mounted later."""
    candidates = {
        project / ".agentos",
        project / ".claude",
        project / ".omc",
        project / ".worktrees",
        project / ".deployment",
        project / "P" / ".deployment",
        project / "tmp",
        project / "AgentOS" / ".agentos",
        project / "AgentOS" / "coop",
        project / "coop",
    }
    return sorted((p for p in candidates if p.exists() or p == project / ".agentos"), key=str)


def _public_coop_paths(mask: Path) -> list[Path]:
    return [
        child for name in ("tools", "agentos", "systemd")
        if (child := mask / name).is_dir()
    ]


def _public_coop_files(mask: Path) -> list[Path]:
    """Return only importable root modules; runtime directories stay masked."""
    return sorted(
        child for child in mask.iterdir()
        if child.is_file() and (child.name == "__init__.py" or child.suffix == ".py")
    )


def _prepare_private_home(state_root: Path) -> Path:
    home = state_root / "home"
    home.mkdir(parents=True, exist_ok=True)
    for child in (".claude", ".config", ".cache"):
        (home / child).mkdir(exist_ok=True)
    os.chmod(home, 0o700)
    return home


def _absolute_file(value: str, name: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise SandboxError(f"{name} must be an absolute path")
    path = path.resolve()
    if not path.is_file() or not os.access(path, os.X_OK):
        raise SandboxError(f"{name} must be an executable file: {path}")
    _reject_host_mount_roots(path, name)
    return path


def _native_transcript_exists(state_root: Path, session_id: str) -> bool:
    """Check only this slice's exact native session transcript.

    Claude Code stores transcripts below ``~/.claude/projects``.  The private
    home is state-root scoped, so this lookup cannot discover another slice's
    session; the filename is matched exactly rather than by prefix.
    """
    projects = state_root / "home" / ".claude" / "projects"
    if not projects.is_dir() or projects.is_symlink():
        return False
    filename = f"{session_id}.jsonl"
    try:
        project_dirs = tuple(projects.iterdir())
    except OSError:
        return False
    for project_dir in project_dirs:
        if not project_dir.is_dir() or project_dir.is_symlink():
            continue
        transcript = project_dir / filename
        try:
            if transcript.is_file() and not transcript.is_symlink():
                return True
        except OSError:
            continue
    return False


def _native_team_command(state_root: Path, session_id: str) -> list[str]:
    command = [_CLAUDE_BINARY_MOUNT, "--teammate-mode", "in-process"]
    command += ["--resume" if _native_transcript_exists(state_root, session_id)
                else "--session-id", session_id]
    return command


def _validate_native_team_command(command: Sequence[str], session_id: str) -> None:
    if not command or command[0] != _CLAUDE_BINARY_MOUNT:
        raise SandboxError(
            f"native-team command must start with mounted Claude binary {_CLAUDE_BINARY_MOUNT}"
        )
    args = list(command[1:])
    for argument in args:
        if ((argument.startswith("-p") and not argument.startswith("--"))
                or argument == "--print" or argument.startswith("--print=")):
            raise SandboxError("native-team requires the interactive Claude CLI, not print mode")
    for index, argument in enumerate(args):
        option = None
        value = None
        if argument in {"--session-id", "--resume"}:
            option = argument
            if index + 1 >= len(args):
                raise SandboxError(f"{option} requires the task-slice session id")
            value = args[index + 1]
        else:
            for candidate in ("--session-id", "--resume"):
                prefix = candidate + "="
                if argument.startswith(prefix):
                    option, value = candidate, argument[len(prefix):]
                    break
        if option is not None and value != session_id:
            raise SandboxError(f"native-team {option} cannot select another session")


def _mount_path(path: Path, project: Path) -> str:
    """Preserve a project path inside the namespace without exposing its parents."""
    return str(path)


def _namespace_dirs(path: Path) -> list[str]:
    current = Path("/")
    result: list[str] = []
    for part in path.parts[1:]:
        current /= part
        result.append(str(current))
    return result


def _base_bwrap(project: Path, state_root: Path) -> list[str]:
    private_home = _prepare_private_home(state_root)
    args = [
        _BWRAP,
        "--die-with-parent",
        "--new-session",
        "--unshare-user",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-net",
        "--cap-drop", "ALL",
        "--tmpfs", "/",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind", "/etc", "/etc",
        "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/sbin", "/sbin",
        "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--tmpfs", "/run",
        "--tmpfs", "/home",
        "--dir", "/run/agentos",
        "--dir", "/home/agent",
        "--bind", str(private_home), "/home/agent",
    ]
    for directory in _namespace_dirs(project):
        args += ["--dir", directory]
    args += ["--bind", str(state_root), _STATE_MOUNT,
             "--bind", str(project), str(project)]
    return args


def _append_private_mounts(args: list[str], project: Path) -> None:
    # Mount the whole coop tree as an empty tmpfs, then put back only public
    # source directories. This is stronger than enumerating today's runtime
    # directories: a newly-created mailbox/session cannot appear later.
    for mask in _mask_project_paths(project):
        args += ["--tmpfs", _mount_path(mask, project)]
        if mask.name == "coop":
            for public in _public_coop_paths(mask):
                args += ["--bind", str(public), str(public)]
            for public_file in _public_coop_files(mask):
                args += ["--ro-bind", str(public_file), str(public_file)]
    # Recreate the scheduler-owned project identity link in the masked tree.
    agentos = project / ".agentos"
    args += ["--dir", str(agentos), "--dir", str(agentos / "coop")]
    args += ["--symlink", f"{_REGISTRY_MOUNT}/task_slices.json", str(agentos / "coop" / "task_slices.json")]
    args += ["--symlink", f"{_REGISTRY_MOUNT}/task_slices.json.lock", str(agentos / "coop" / "task_slices.json.lock")]


def _append_fixed_mounts(args: list[str], registry_dir: Path, manifest: Path, registrar: Path,
                         relay_socket: Path | None = None,
                         claude_binary: Path | None = None) -> None:
    # The directory, rather than one file, is mounted read-only so atomic
    # registry replacement remains visible after the sandbox starts.
    args += ["--ro-bind", str(registry_dir), _REGISTRY_MOUNT]
    # Also cover the writable state bind: otherwise the command could reach
    # the host registry through /run/agentos/state/coop. A directory mount
    # preserves atomic registry replacement visibility.
    args += ["--ro-bind", str(registry_dir), f"{_STATE_MOUNT}/coop"]
    for name in _WRITABLE_COOP_DIRS:
        # Mail/workspace/session data is private to this state root; identity
        # files and their lock remain covered by the read-only parent mount.
        path = registry_dir / name
        args += ["--bind", str(path), f"{_STATE_MOUNT}/coop/{name}"]
    args += ["--ro-bind", str(manifest), _MANIFEST]
    args += ["--bind", str(registrar), _REGISTRAR_MOUNT]
    if relay_socket is not None:
        # The namespace sees only this one connected Unix socket; it has no
        # route to the host loopback or any other Unix endpoint.
        args += ["--ro-bind", str(relay_socket), _RELAY_SOCKET_MOUNT]
    if claude_binary is not None:
        # Bind exactly one executable; never expose the host home directory.
        args += ["--ro-bind", str(claude_binary), _CLAUDE_BINARY_MOUNT]


def _environment(*, state_root: Path, project: Path, slice_id: str, session_id: str,
                 relay: bool, claude_binary: bool = False,
                 native_team: bool = False) -> dict[str, str]:
    model_variables = {
        "ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE",
        "CLAUDE_CODE_PROMPT_CACHE_TTL", "CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL",
    }
    for family in ("FABLE", "HAIKU", "OPUS", "SONNET"):
        model_variables.update({f"ANTHROPIC_DEFAULT_{family}_MODEL",
                                f"ANTHROPIC_DEFAULT_{family}_MODEL_NAME"})
    # 模型凭据由宿主 relay 代持，命令只获得无效占位符以满足原生客户端检查。
    if relay:
        preserved_auth = {"ANTHROPIC_API_KEY": "agentos-host-relay-placeholder"}
    else:
        preserved_auth = {}
    preserved = {name: value for name, value in os.environ.items()
                 if name in model_variables or name in {"LANG", "TZ", "TERM"}}
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        **preserved,
        **preserved_auth,
        "HOME": "/home/agent",
        "USER": "agent",
        "LOGNAME": "agent",
        "XDG_CONFIG_HOME": "/home/agent/.config",
        "XDG_CACHE_HOME": "/home/agent/.cache",
        "TMPDIR": "/tmp",
        "AGENTOS_PROJECT_ROOT": str(project),
        "AGENTOS_STATE_ROOT": _STATE_MOUNT,
        "AGENTOS_SLICE_MANIFEST": _MANIFEST,
        "AGENTOS_REGISTRAR_SOCKET": _REGISTRAR_MOUNT,
        "AGENTOS_TASK_SLICE_ID": slice_id,
        "AGENTOS_SESSION_ID": session_id,
    }
    for name in (
        "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CONFIG_DIR", "XDG_RUNTIME_DIR",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    ):
        env.pop(name, None)
    if claude_binary:
        env["AGENTOS_CLAUDE_BINARY"] = _CLAUDE_BINARY_MOUNT
    if native_team:
        # This must be present in bwrap's launch environment; settings loaded
        # by Claude Code are too late to turn on native teammate creation.
        env[_NATIVE_TEAM_ENV] = "1"
        # 按官方网关配置关闭非必要直连检查，不开放宿主网络或额外代理路由。
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    # A host loopback URL is never usable in the isolated network namespace.
    if not relay:
        env.pop("ANTHROPIC_BASE_URL", None)
    return env


class _Registrar:
    """Fixed-slice registration RPC; it is not a general agent message socket."""

    def __init__(self, path: Path, registry: SliceRegistry, slice_id: str):
        self.path = path
        self.registry = registry
        self.slice_id = slice_id
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="agentos-slice-registrar", daemon=True)
        self._listener: socket.socket | None = None

    def start(self) -> None:
        self.path.unlink(missing_ok=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        old_umask = os.umask(0o177)
        try:
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            listener.bind(str(self.path))
        finally:
            os.umask(old_umask)
        os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)
        listener.listen(8)
        listener.settimeout(0.2)
        self._listener = listener
        self._thread.start()
        if not self._ready.wait(2):
            raise SandboxError("slice registrar did not start")

    def close(self) -> None:
        self._stop.set()
        if self._listener is not None:
            self._listener.close()
        self._thread.join(timeout=2)
        self.path.unlink(missing_ok=True)

    def _serve(self) -> None:
        self._ready.set()
        listener = self._listener
        assert listener is not None
        while not self._stop.is_set():
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(2)
                try:
                    request = _read_json_line(conn)
                    response = self._handle(request)
                except Exception as exc:  # never leak host paths or registry data
                    response = {"ok": False, "error": str(exc)}
                conn.sendall((json.dumps(response, separators=(",", ":")) + "\n").encode())

    def _handle(self, request: Any) -> dict[str, Any]:
        if not isinstance(request, dict) or request.get("op") != "register":
            raise SandboxError("registrar accepts only register")
        if set(request) - {"op", "session_id", "parent_session_id"}:
            raise SandboxError("registrar identity fields are scheduler-owned")
        session_id = _identity(request.get("session_id"), "session_id")
        parent = request.get("parent_session_id")
        if parent is not None:
            parent = _identity(parent, "parent_session_id")
            if self.registry.resolve(parent)["task_slice_id"] != self.slice_id:
                raise SandboxError("parent is outside this task slice")
        member = self.registry.bind(session_id, self.slice_id, parent_session_id=parent)
        return {"ok": True, "session_id": member["session_id"], "task_slice_id": self.slice_id}


def _read_json_line(conn: socket.socket) -> Any:
    data = bytearray()
    while len(data) <= 8192:
        chunk = conn.recv(1024)
        if not chunk:
            break
        data.extend(chunk)
        if b"\n" in chunk:
            break
    if len(data) > 8192 or b"\n" not in data:
        raise SandboxError("registrar request must be one short JSON line")
    return json.loads(bytes(data).split(b"\n", 1)[0])


def register_child(session_id: str, *, parent_session_id: str | None = None,
                   socket_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Register a child through the fixed launch registrar.

    The request intentionally has no slice or coordinator argument.  Native
    SessionStart/SubagentStart adapters can call this using the fixed path from
    ``AGENTOS_REGISTRAR_SOCKET``.
    """
    path = Path(socket_path or os.environ.get("AGENTOS_REGISTRAR_SOCKET", _REGISTRAR_MOUNT))
    request: dict[str, Any] = {"op": "register", "session_id": session_id}
    if parent_session_id is not None:
        request["parent_session_id"] = parent_session_id
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(3)
        conn.connect(str(path))
        conn.sendall((json.dumps(request, separators=(",", ":")) + "\n").encode())
        response = _read_json_line(conn)
    if not isinstance(response, dict) or not response.get("ok"):
        raise SandboxError(str(response.get("error", "registrar rejected registration")))
    return response


def build_command(*, project: str, slice_id: str, session_id: str, state_root: str,
                  command: Sequence[str], relay: bool = False,
                  registry_path: Path | None = None, manifest_path: Path | None = None,
                  registrar_path: Path | None = None, relay_socket: Path | None = None,
                  claude_binary: Path | None = None) -> list[str]:
    """Build the exact bwrap argv after host-owned files have been prepared."""
    project_path = _absolute_dir(project, "project")
    state_path = _absolute_dir(state_root, "state_root", create=True)
    _reject_host_mount_roots(project_path, "project")
    _reject_host_mount_roots(state_path, "state_root")
    if (state_path == project_path or state_path in project_path.parents
            or project_path in state_path.parents):
        raise SandboxError("private state and public project must be disjoint directories")
    slice_id = _identity(slice_id, "slice")
    session_id = _identity(session_id, "session_id")
    if not command:
        raise SandboxError("a command is required after --")
    registry = registry_path or _registry_paths(state_path)[0]
    manifest = manifest_path or state_path / ".slice-manifest.json"
    registrar = registrar_path or state_path / ".slice-registrar.sock"
    args = _base_bwrap(project_path, state_path)
    _append_private_mounts(args, project_path)
    _append_fixed_mounts(args, registry.parent, manifest, registrar, relay_socket=relay_socket,
                         claude_binary=claude_binary)
    args += ["--chdir", str(project_path)]
    if relay:
        args += ["--setenv", "ANTHROPIC_BASE_URL", f"http://127.0.0.1:{_RELAY_PORT}"]
        args += ["/usr/bin/python3", "-c", _RELAY_BOOTSTRAP, "--", *command]
    else:
        args += ["--", *command]
    return args


class _UnixRelay:
    """Small fixed-path HTTP forwarder over a host Unix socket."""

    def __init__(self, path: Path, upstream: Path):
        self.path, self.upstream = path, upstream
        self._auth_headers = []
        for variable, header, prefix in (("ANTHROPIC_API_KEY", b"x-api-key", ""),
                                         ("ANTHROPIC_AUTH_TOKEN", b"Authorization", "Bearer ")):
            value = os.environ.get(variable)
            if value:
                if "\r" in value or "\n" in value:
                    raise SandboxError("invalid model credential header")
                self._auth_headers.append(header + b": " + (prefix + value).encode())
        self._stop = threading.Event()
        self._listener: socket.socket | None = None
        self._thread = threading.Thread(target=self._serve, daemon=True, name="agentos-slice-relay")

    def start(self) -> None:
        self.path.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.path))
        os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)
        listener.listen(8)
        listener.settimeout(0.2)
        self._listener = listener
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._listener is not None:
            self._listener.close()
        self._thread.join(timeout=2)
        self.path.unlink(missing_ok=True)

    def _serve(self) -> None:
        assert self._listener is not None
        while not self._stop.is_set():
            try:
                client, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._proxy, args=(client,), daemon=True).start()

    def _with_host_auth(self, request: bytes) -> bytes:
        head, body = request.split(b"\r\n\r\n", 1)
        lines = head.split(b"\r\n")
        lines = [lines[0], *[line for line in lines[1:]
                  if line.split(b":", 1)[0].lower() not in (b"x-api-key", b"authorization")]]
        return b"\r\n".join([*lines, *self._auth_headers]) + b"\r\n\r\n" + body

    def _proxy(self, client: socket.socket) -> None:
        with client:
            client.settimeout(10)
            try:
                request = self._with_host_auth(_read_http_request(client))
                path = request.split(b" ", 2)[1].split(b"?", 1)[0].decode("ascii")
                if path not in _ALLOWED_HTTP_PATHS:
                    client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                    return
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as upstream:
                    upstream.settimeout(30)
                    upstream.connect(str(self.upstream))
                    upstream.sendall(request)
                    while True:
                        chunk = upstream.recv(65536)
                        if not chunk:
                            break
                        client.sendall(chunk)
            except (OSError, ValueError, IndexError):
                try:
                    client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    pass


class _FixedHttpRelay(_UnixRelay):
    """Forward the fixed local model gateway, never a caller-selected host."""

    def __init__(self, path: Path):
        # The parent implementation owns the Unix listener lifecycle; this
        # adapter deliberately ignores arbitrary upstream socket parameters.
        super().__init__(path, Path("/dev/null"))

    def _proxy(self, client: socket.socket) -> None:
        with client:
            client.settimeout(10)
            try:
                request = self._with_host_auth(_read_http_request(client))
                path = request.split(b" ", 2)[1].split(b"?", 1)[0].decode("ascii")
                if path not in _ALLOWED_HTTP_PATHS:
                    client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                    return
                with socket.create_connection((_FIXED_HTTP_HOST, _FIXED_HTTP_PORT), timeout=30) as upstream:
                    upstream.sendall(request)
                    while True:
                        chunk = upstream.recv(65536)
                        if not chunk:
                            break
                        client.sendall(chunk)
            except (OSError, ValueError, IndexError):
                try:
                    client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    pass


def _read_http_request(conn: socket.socket) -> bytes:
    """Read and rebuild exactly one bounded HTTP request for the upstream."""
    data = bytearray()
    while len(data) <= 16 * 1024 * 1024:
        chunk = conn.recv(65536)
        if not chunk:
            break
        data.extend(chunk)
        if b"\r\n\r\n" in data:
            break
    if len(data) > 16 * 1024 * 1024:
        raise ValueError("request too large")
    header_end = data.find(b"\r\n\r\n")
    if header_end < 0:
        raise ValueError("incomplete HTTP headers")
    header_end += 4
    lines = bytes(data[:header_end]).split(b"\r\n")[:-2]
    if not lines or len(lines[0].split(b" ", 2)) != 3:
        raise ValueError("malformed HTTP request line")
    fields: list[tuple[bytes, bytes]] = []
    content_lengths: list[int] = []
    for line in lines[1:]:
        if b":" not in line:
            raise ValueError("malformed HTTP header")
        name, value = line.split(b":", 1)
        name = name.strip().lower()
        value = value.strip()
        if name == b"transfer-encoding":
            raise ValueError("transfer-encoding is not allowed")
        if name == b"content-length":
            if not value.isdigit():
                raise ValueError("invalid content-length")
            content_lengths.append(int(value))
        if name not in {b"connection", b"proxy-connection", b"content-length"}:
            fields.append((name, value))
    if len(content_lengths) > 1:
        raise ValueError("duplicate content-length")
    body_length = content_lengths[0] if content_lengths else 0
    needed = header_end + body_length
    while len(data) < needed:
        data.extend(conn.recv(min(65536, needed - len(data))))
        if len(data) > 16 * 1024 * 1024:
            raise ValueError("request too large")
    if len(data) != needed:
        raise ValueError("pipelined or trailing request data")
    # A short peek rejects already-pipelined bytes while allowing normal clients
    # that wait for the response. The relay always closes this request upstream.
    conn.settimeout(0.02)
    try:
        if conn.recv(1, socket.MSG_PEEK):
            raise ValueError("pipelined or trailing request data")
    except socket.timeout:
        pass
    request_line = lines[0]
    rebuilt = bytearray(request_line + b"\r\n")
    rebuilt.extend(b"".join(name + b": " + value + b"\r\n" for name, value in fields))
    rebuilt.extend(b"Content-Length: " + str(body_length).encode() + b"\r\nConnection: close\r\n\r\n")
    rebuilt.extend(data[header_end:needed])
    return bytes(rebuilt)


def _manifest(path: Path, *, project: Path, state_root: Path, registry: Path,
              slice_id: str, session_id: str, registrar: Path) -> None:
    document = {
        "schema": "agentos.task_slice_launch/1",
        "project": str(project),
        "state_root": _STATE_MOUNT,
        "task_slice_id": slice_id,
        "session_id": session_id,
        "registry": _REGISTRY_MOUNT + "/task_slices.json",
        "registrar": _REGISTRAR_MOUNT,
    }
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    os.chmod(temp, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    os.replace(temp, path)


def run(*, project: str, slice_id: str, session_id: str, state_root: str,
        command: Sequence[str] | None = None, dry_run: bool = False,
        upstream_socket: str | None = None, gateway_http: bool = False,
        claude_binary: str | None = None, native_team: bool = False) -> int:
    _ensure_bwrap()
    project_path = _absolute_dir(project, "project")
    state_path = _absolute_dir(state_root, "state_root", create=True)
    _reject_host_mount_roots(project_path, "project")
    _reject_host_mount_roots(state_path, "state_root")
    if (state_path == project_path or state_path in project_path.parents
            or project_path in state_path.parents):
        raise SandboxError("private state and public project must be disjoint directories")
    slice_id = _identity(slice_id, "slice")
    session_id = _identity(session_id, "session_id")
    if upstream_socket and gateway_http:
        raise SandboxError("choose either --upstream-socket or --gateway-http")
    if native_team and not claude_binary:
        raise SandboxError("native-team requires --claude-binary")
    claude_binary_path = _absolute_file(claude_binary, "claude_binary") if claude_binary else None
    command = list(command or ())
    if native_team:
        if command:
            _validate_native_team_command(command, session_id)
        else:
            command = _native_team_command(state_path, session_id)
    elif not command:
        raise SandboxError("a command is required after --")
    registry_path = state_path / "coop" / "task_slices.json"
    relay_path = state_path / ".slice-relay.sock"
    if dry_run:
        manifest_path = state_path / ".slice-manifest.json"
        registrar_path = state_path / ".slice-registrar.sock"
        if upstream_socket:
            _absolute_dir(str(Path(upstream_socket).parent), "upstream socket parent")
        return _print_plan(build_command(project=project, slice_id=slice_id, session_id=session_id,
                                         state_root=state_root, command=command,
                                         relay=bool(upstream_socket or gateway_http), registry_path=registry_path,
                                         manifest_path=manifest_path, registrar_path=registrar_path,
                                         relay_socket=relay_path if (upstream_socket or gateway_http) else None,
                                         claude_binary=claude_binary_path))
    registry_path, _ = _registry_paths(state_path)
    registry = SliceRegistry(registry_path)
    if registry_path.exists():
        record = registry._read()
        existing_slices = {member["task_slice_id"] for member in record["members"].values()}
        if existing_slices - {slice_id}:
            raise SandboxError("state_root registry contains another task slice")
    registry.bind(session_id, slice_id)
    runtime_dir = Path(tempfile.mkdtemp(prefix="agentos-slice-", dir="/tmp"))
    manifest_path = runtime_dir / "slice.json"
    registrar_path = runtime_dir / "registrar.sock"
    relay_path = runtime_dir / "relay.sock"
    _manifest(manifest_path, project=project_path, state_root=state_path, registry=registry_path,
              slice_id=slice_id, session_id=session_id, registrar=registrar_path)
    registrar = _Registrar(registrar_path, registry, slice_id)
    relay: _UnixRelay | None = None
    if gateway_http:
        relay = _FixedHttpRelay(relay_path)
    elif upstream_socket:
        upstream = Path(upstream_socket).expanduser()
        if not upstream.is_absolute() or not upstream.exists() or not stat.S_ISSOCK(upstream.stat().st_mode):
            runtime_dir.rmdir()
            raise SandboxError("upstream-socket must be an existing Unix socket")
        relay = _UnixRelay(relay_path, upstream)
    registrar.start()
    if relay:
        relay.start()
    try:
        env = _environment(state_root=state_path, project=project_path, slice_id=slice_id,
                           session_id=session_id, relay=relay is not None,
                           claude_binary=claude_binary_path is not None,
                           native_team=native_team)
        argv = build_command(project=project, slice_id=slice_id, session_id=session_id,
                             state_root=state_root, command=command, relay=relay is not None,
                             registry_path=registry_path, manifest_path=manifest_path,
                             registrar_path=registrar_path,
                             relay_socket=relay_path if relay is not None else None,
                             claude_binary=claude_binary_path)
        completed = subprocess.run(argv, env=env, check=False)
        return int(completed.returncode)
    finally:
        if relay:
            relay.close()
        registrar.close()
        manifest_path.unlink(missing_ok=True)
        runtime_dir.rmdir()


def _print_plan(argv: Sequence[str]) -> int:
    print(json.dumps({"sandbox": "bubblewrap", "argv": list(argv)}, sort_keys=True))
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--slice", dest="slice_id", required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--state-root", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--upstream-socket")
    parser.add_argument("--gateway-http", action="store_true",
                        help="use only the fixed host gateway http://127.0.0.1:8000")
    parser.add_argument("--claude-binary",
                        help="ro-bind exactly this executable at /run/agentos/claude")
    parser.add_argument("--native-team", action="store_true",
                        help="launch the real interactive Claude native-team CLI")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    ns = _parser().parse_args(argv)
    command = list(ns.command)
    if command and command[0] == "--":
        command = command[1:]
    try:
        return run(project=ns.project, slice_id=ns.slice_id, session_id=ns.session_id,
                   state_root=ns.state_root, command=command, dry_run=ns.dry_run,
                   upstream_socket=ns.upstream_socket, gateway_http=ns.gateway_http,
                   claude_binary=ns.claude_binary, native_team=ns.native_team)
    except (SandboxError, OSError, ValueError) as exc:
        print(f"slice-sandbox: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
