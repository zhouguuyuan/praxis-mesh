"""Explicit Linux single-process plugin sandbox; missing boundaries fail closed without unconfined execution.

Uses system bubblewrap, prlimit and libseccomp without installing services/packages or changing host permissions.
Supports single-process JSON stdin/stdout plugins only; no threads, subprocesses or networking.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import errno
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from .manifest import PluginError, UnsupportedPlugin
from .sdk import Invocation, _data
from .sources import PackageLimits, copy_package


@dataclass(frozen=True)
class SandboxLimits:
    wall_seconds: float = 10.0
    cpu_seconds: int = 2
    memory_bytes: int = 256 * 1024 * 1024
    output_bytes: int = 64 * 1024
    file_bytes: int = 1024 * 1024
    temporary_bytes: int = 16 * 1024 * 1024

    def __post_init__(self):
        if (isinstance(self.wall_seconds, bool) or not isinstance(self.wall_seconds, (int, float))
                or not math.isfinite(self.wall_seconds) or not 0 < self.wall_seconds <= 120):
            raise PluginError("invalid_limits", "wall_seconds must be within(0,120]")
        for field, low, high in (
            ("cpu_seconds", 1, 30), ("memory_bytes", 32 * 1024 * 1024, 1024 * 1024 * 1024),
            ("output_bytes", 128, 64 * 1024), ("file_bytes", 1024, 16 * 1024 * 1024),
            ("temporary_bytes", 1024, 64 * 1024 * 1024),
        ):
            value = getattr(self, field)
            if type(value) is not int or not low <= value <= high:
                raise PluginError("invalid_limits", f"{field} must be within[{low},{high}]")


# libseccomp resolves names through the local ABI; never maintain guessed syscall numbers.
# Deny thread/process creation so AS/CPU limits cover the entire plugin and cannot be bypassed through forks.
_DENIED = (
    "clone", "clone3", "fork", "vfork", "unshare", "setns",
    "socket", "socketpair", "socketcall", "connect", "bind", "listen", "accept", "accept4",
    "ptrace", "process_vm_readv", "process_vm_writev", "pidfd_getfd",
    "mount", "umount2", "pivot_root", "move_mount", "open_tree", "fsopen", "fsmount",
    "fspick", "mount_setattr", "bpf", "keyctl", "add_key", "request_key",
    "io_uring_setup", "io_uring_register", "io_uring_enter", "userfaultfd",
    "perf_event_open", "fanotify_init",
)
_HOST_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


@contextmanager
def _filter():
    try:
        lib = ctypes.CDLL("libseccomp.so.2")
        lib.seccomp_init.argtypes = [ctypes.c_uint32]
        lib.seccomp_init.restype = ctypes.c_void_p
        lib.seccomp_release.argtypes = [ctypes.c_void_p]
        lib.seccomp_release.restype = None
        lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
        lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
        lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
        lib.seccomp_rule_add.restype = ctypes.c_int
        lib.seccomp_export_bpf.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.seccomp_export_bpf.restype = ctypes.c_int
    except (OSError, AttributeError) as exc:
        raise UnsupportedPlugin(f"libseccomp unavailable: {exc}") from exc
    context = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW; libseccomp rejects other ABIs by default.
    if not context:
        raise UnsupportedPlugin("Cannot create seccomp filter")
    try:
        for name in _DENIED:
            number = lib.seccomp_syscall_resolve_name(name.encode("ascii"))
            if number == -1:
                raise UnsupportedPlugin(f"libseccomp cannot resolve a required rule {name}")
            result = lib.seccomp_rule_add(context, 0x00050000 | errno.EPERM, number, 0)
            if result < 0:
                raise UnsupportedPlugin(f"seccomp rule {name} creation failed: {result}")
        with tempfile.TemporaryFile() as stream:
            result = lib.seccomp_export_bpf(context, stream.fileno())
            if result < 0:
                raise UnsupportedPlugin(f"seccomp export failed: {result}")
            stream.seek(0)
            yield stream.fileno()
    finally:
        lib.seccomp_release(context)


def _workspace(path, access, permissions, protected):
    if access not in {"read-only", "read-write"}:
        raise PluginError("invalid_access", "Workspace access mode must be read-only/read-write")
    if path is None:
        return None
    needed = {"workspace.read"}
    if access == "read-write":
        needed.add("workspace.write")
    if not needed <= permissions:
        raise PluginError("permission_denied", "Workspace mount lacks explicitly declared and granted read/write permissions")
    candidate = Path(path).expanduser().absolute()
    if any(item.is_symlink() for item in (candidate, *candidate.parents)):
        raise PluginError("unsafe_workspace", "Workspace mount path must not traverse symbolic links")
    if not candidate.is_dir():
        raise PluginError("unsafe_workspace", "Workspace mount must be an existing directory")
    candidate = candidate.resolve(strict=True)
    # Never mount user HOME, platform state or their parents as a workspace.
    # Callers choose authorized directory contents; permission does not promise automatic detection of every project secret.
    home = Path.home().resolve()
    if candidate == home or candidate in home.parents:
        raise PluginError("unsafe_workspace", "Cannot expose the entire user HOME or its parents as a workspace")
    data_home = Path(os.environ.get("PRAXISMESH_DATA_HOME") or
                     Path(os.environ.get("XDG_DATA_HOME", home / ".local/share")) / "praxismesh")
    for private in (data_home, *protected):
        private = Path(private).expanduser().resolve()
        if candidate == private or candidate in private.parents or private in candidate.parents:
            raise PluginError("unsafe_workspace", "Cannot expose platform private state or overlapping directories")
    for system in ("/proc", "/sys", "/dev", "/run", "/etc", "/usr", "/bin", "/lib", "/lib64"):
        root = Path(system).resolve()
        if candidate == root or root in candidate.parents:
            raise PluginError("unsafe_workspace", "System directories cannot be plugin workspaces")
    return candidate


@contextmanager
def _directory(path):
    """Open and retain directory handles with NOFOLLOW at each level; path replacement after validation cannot change the mounted object."""
    if path is None:
        yield None
        return
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in Path(path).parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
    except OSError as exc:
        os.close(descriptor)
        raise PluginError("unsafe_workspace", f"Cannot safely open workspace directory handle: {exc}") from exc
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def _object(raw):
    def pairs(items):
        result = {}
        for name, value in items:
            if name in result:
                raise ValueError("Duplicate JSON field")
            result[name] = value
        return result

    def constant(value):
        raise ValueError(f"does not accept {value}")

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
        if not isinstance(value, dict):
            raise ValueError("Result must be a JSON object")
        return _data(value)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise PluginError("invalid_output", f"Plugin did not return one strict JSON object: {exc}") from exc


class BubblewrapSandbox:
    """Restricted executor explicitly injected into PluginManager by a trusted host; no configuration means no execution.

    No networking, HostServices RPC or multiprocess mode; plugins requiring these are explicitly unsupported.
    Probe runs system true only, never plugin code; success shows this policy can launch on the current host.
    """

    def __init__(self, *, limits: SandboxLimits | None = None):
        self.limits = limits or SandboxLimits()
        self._status = None

    def _command(self, fd, command, *, package=None, workspace_fd=None, access="read-only"):
        bwrap = shutil.which("bwrap", path="/usr/bin:/bin")
        prlimit = shutil.which("prlimit", path="/usr/bin:/bin")
        if sys.platform != "linux" or os.geteuid() == 0 or not bwrap or not prlimit:
            raise UnsupportedPlugin("Requires nonroot Linux and system bubblewrap, prlimit and libseccomp; never runs unconfined")
        limit = self.limits
        argv = [prlimit, f"--cpu={limit.cpu_seconds}:{limit.cpu_seconds}",
                f"--as={limit.memory_bytes}:{limit.memory_bytes}", "--nofile=64:64", "--core=0:0",
                f"--fsize={limit.file_bytes}:{limit.file_bytes}", "--", bwrap,
                "--unshare-all", "--unshare-user", "--disable-userns", "--cap-drop", "ALL",
                "--die-with-parent", "--new-session", "--clearenv"]
        for path in ("/usr", "/lib", "/lib64"):
            if Path(path).is_dir():
                argv += ["--ro-bind", path, path]
        argv += ["--symlink", "usr/bin", "/bin", "--proc", "/proc", "--remount-ro", "/proc",
                 "--dir", "/dev", "--dev-bind", "/dev/null", "/dev/null",
                 "--dev-bind", "/dev/urandom", "/dev/urandom",
                 "--size", str(limit.temporary_bytes), "--tmpfs", "/tmp", "--dir", "/tmp/home",
                 "--setenv", "HOME", "/tmp/home", "--setenv", "TMPDIR", "/tmp",
                 "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "LANG", "C.UTF-8"]
        if package is not None:
            argv += ["--ro-bind", str(package), "/plugin"]
        if workspace_fd is not None:
            argv += ["--ro-bind-fd" if access == "read-only" else "--bind-fd", str(workspace_fd), "/workspace"]
        argv += ["--remount-ro", "/", "--chdir", "/tmp", "--seccomp", str(fd), "--", *command]
        return argv

    def support(self) -> dict:
        if self._status is None:
            try:
                with _filter() as fd:
                    argv = self._command(fd, ["/usr/bin/true"])
                    result = subprocess.run(argv, pass_fds=(fd,), env=_HOST_ENV, cwd="/",
                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3)
                if result.returncode:
                    reason = result.stderr[:2000].decode("utf-8", errors="replace")
                    raise UnsupportedPlugin(f"Sandbox probe exited {result.returncode}:{reason}")
                self._status = {"supported": True, "backend": "bubblewrap", "reason": "Isolation policy launched successfully; single process, no network"}
            except (PluginError, OSError, subprocess.TimeoutExpired) as exc:
                self._status = {"supported": False, "backend": "bubblewrap", "reason": str(exc)}
        return dict(self._status)

    async def invoke(self, invocation: Invocation, package: Path, *, workspace=None,
                     workspace_access="read-only", protected=()):
        if invocation.extension.kind != "process" or "process.execute" not in invocation.permissions:
            raise PluginError("permission_denied", "Process execution requires a process extension and explicit authorization")
        if "network" in invocation.permissions:
            raise UnsupportedPlugin("This sandbox provides no network; declared/granted network permission cannot share host networking")
        location = _workspace(workspace, workspace_access, invocation.permissions, protected)
        command = invocation.extension.command
        if not command or command[0].startswith("-"):
            raise PluginError("invalid_command", "Plugin command must include a nonoption executable")
        status = self.support()
        if not status["supported"]:
            raise UnsupportedPlugin(status["reason"])
        raw = json.dumps({"schema": "agentos.plugin-process/1", "plugin_id": invocation.plugin_id,
                          "version": invocation.version, "extension_id": invocation.extension.id,
                          "arguments": _data(invocation.arguments),
                          "workspace": "/workspace" if location is not None else None,
                          "workspace_access": workspace_access if location is not None else None},
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(raw) > 64 * 1024:
            raise PluginError("data_limit", "Process protocol request exceeds 64 KiB")
        started = time.monotonic()
        # Make another bounded copy of the pinned installed snapshot, protecting read-only packages from concurrent uninstall/version selection.
        with (tempfile.TemporaryDirectory(prefix="praxismesh-plugin-run-") as temporary,
              _filter() as fd, _directory(location) as workspace_fd):
            snapshot = Path(temporary) / "package"
            # Host ownership markers are not distributed package content; this is an execution snapshot, not another installation.
            copy_package(Path(package), snapshot, PackageLimits(), skip_owner_marker=True)
            argv = self._command(fd, command, package=snapshot, workspace_fd=workspace_fd, access=workspace_access)
            inherited = (fd,) if workspace_fd is None else (fd, workspace_fd)
            process = await asyncio.create_subprocess_exec(
                *argv, pass_fds=inherited, env=_HOST_ENV, cwd="/", start_new_session=True,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            tasks = []
            used = 0

            async def write():
                try:
                    process.stdin.write(raw)
                    await process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    process.stdin.close()

            async def read(stream):
                nonlocal used
                chunks = []
                while chunk := await stream.read(4096):
                    used += len(chunk)
                    if used > self.limits.output_bytes:
                        raise PluginError("output_limit", "Plugin stdout+stderr exceeded their shared output budget; terminated")
                    chunks.append(chunk)
                return b"".join(chunks)

            try:
                tasks = [asyncio.create_task(write()), asyncio.create_task(read(process.stdout)),
                         asyncio.create_task(read(process.stderr)), asyncio.create_task(process.wait())]
                _, stdout, stderr, code = await asyncio.wait_for(asyncio.gather(*tasks), self.limits.wall_seconds)
                if code:
                    raise PluginError("process_failed", f"Plugin native exit {code};stderr={stderr[:1000].decode('utf-8', errors='replace')}")
                data = _object(stdout)
                return {"data": data, "execution": {"backend": "bubblewrap", "returncode": code,
                        "duration_seconds": time.monotonic() - started, "network": False,
                        "max_processes": 1, "memory_bytes": self.limits.memory_bytes,
                        "cpu_seconds": self.limits.cpu_seconds, "workspace_access": workspace_access if location else None}}
            except asyncio.TimeoutError as exc:
                raise PluginError("timeout", "Plugin exceeded wall_seconds; terminated without automatic replay") from exc
            finally:
                if process.returncode is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await process.wait()
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
