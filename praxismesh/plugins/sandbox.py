"""显式启用的 Linux 单进程插件沙箱；缺少任何边界即失败，不裸跑。

采用系统 bubblewrap、prlimit 与 libseccomp，不安装服务、包或修改宿主权限。
只支持单进程 JSON stdin/stdout 插件；线程、子进程和网络均不支持。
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
            raise PluginError("invalid_limits", "wall_seconds 必须在 (0,120] 内")
        for field, low, high in (
            ("cpu_seconds", 1, 30), ("memory_bytes", 32 * 1024 * 1024, 1024 * 1024 * 1024),
            ("output_bytes", 128, 64 * 1024), ("file_bytes", 1024, 16 * 1024 * 1024),
            ("temporary_bytes", 1024, 64 * 1024 * 1024),
        ):
            value = getattr(self, field)
            if type(value) is not int or not low <= value <= high:
                raise PluginError("invalid_limits", f"{field} 必须在 [{low},{high}] 内")


# libseccomp 根据本机 ABI 解析名称，不维护猜测的系统调用编号。
# 禁止创建线程/进程使 AS/CPU 限制覆盖整个插件，而非可被 fork 绕过的单进程配额。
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
        raise UnsupportedPlugin(f"libseccomp 不可用：{exc}") from exc
    context = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW；跨 ABI 默认由 libseccomp 拒绝。
    if not context:
        raise UnsupportedPlugin("不能创建 seccomp 过滤器")
    try:
        for name in _DENIED:
            number = lib.seccomp_syscall_resolve_name(name.encode("ascii"))
            if number == -1:
                raise UnsupportedPlugin(f"libseccomp 不能解析必要规则 {name}")
            result = lib.seccomp_rule_add(context, 0x00050000 | errno.EPERM, number, 0)
            if result < 0:
                raise UnsupportedPlugin(f"seccomp 规则 {name} 创建失败：{result}")
        with tempfile.TemporaryFile() as stream:
            result = lib.seccomp_export_bpf(context, stream.fileno())
            if result < 0:
                raise UnsupportedPlugin(f"seccomp 导出失败：{result}")
            stream.seek(0)
            yield stream.fileno()
    finally:
        lib.seccomp_release(context)


def _workspace(path, access, permissions, protected):
    if access not in {"read-only", "read-write"}:
        raise PluginError("invalid_access", "Workspace 访问模式必须为 read-only/read-write")
    if path is None:
        return None
    needed = {"workspace.read"}
    if access == "read-write":
        needed.add("workspace.write")
    if not needed <= permissions:
        raise PluginError("permission_denied", "Workspace 挂载缺少明确声明且已授予的读/写权限")
    candidate = Path(path).expanduser().absolute()
    if any(item.is_symlink() for item in (candidate, *candidate.parents)):
        raise PluginError("unsafe_workspace", "Workspace 挂载路径不能经过符号链接")
    if not candidate.is_dir():
        raise PluginError("unsafe_workspace", "Workspace 挂载必须是现有目录")
    candidate = candidate.resolve(strict=True)
    # 不能把用户 HOME、平台状态或其父目录作为 Workspace 挂进去。
    # 授权目录中的内容由调用方决定；该权限不承诺自动识别项目内全部秘密。
    home = Path.home().resolve()
    if candidate == home or candidate in home.parents:
        raise PluginError("unsafe_workspace", "不能把整个用户 HOME 或其父目录作为 Workspace 暴露")
    data_home = Path(os.environ.get("PRAXISMESH_DATA_HOME") or
                     Path(os.environ.get("XDG_DATA_HOME", home / ".local/share")) / "praxismesh")
    for private in (data_home, *protected):
        private = Path(private).expanduser().resolve()
        if candidate == private or candidate in private.parents or private in candidate.parents:
            raise PluginError("unsafe_workspace", "不能暴露平台私有状态目录或任何重叠目录")
    for system in ("/proc", "/sys", "/dev", "/run", "/etc", "/usr", "/bin", "/lib", "/lib64"):
        root = Path(system).resolve()
        if candidate == root or root in candidate.parents:
            raise PluginError("unsafe_workspace", "系统目录不能作为插件 Workspace")
    return candidate


@contextmanager
def _directory(path):
    """逐级 NOFOLLOW 打开并持有目录，校验后的路径被替换也不改变挂载对象。"""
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
        raise PluginError("unsafe_workspace", f"Workspace 目录句柄不能安全打开：{exc}") from exc
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def _object(raw):
    def pairs(items):
        result = {}
        for name, value in items:
            if name in result:
                raise ValueError("重复 JSON 字段")
            result[name] = value
        return result

    def constant(value):
        raise ValueError(f"不接受 {value}")

    try:
        value = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
        if not isinstance(value, dict):
            raise ValueError("结果须为 JSON 对象")
        return _data(value)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise PluginError("invalid_output", f"插件没有返回单个严格 JSON 对象：{exc}") from exc


class BubblewrapSandbox:
    """可信宿主显式注入 PluginManager 的受限执行器；无配置即不执行。

    不提供网络、HostServices RPC 或多进程模式；需要它们的插件明确不支持。
    状态探测仅运行系统 true，不执行插件；结果只代表当前宿主的此策略可启动。
    """

    def __init__(self, *, limits: SandboxLimits | None = None):
        self.limits = limits or SandboxLimits()
        self._status = None

    def _command(self, fd, command, *, package=None, workspace_fd=None, access="read-only"):
        bwrap = shutil.which("bwrap", path="/usr/bin:/bin")
        prlimit = shutil.which("prlimit", path="/usr/bin:/bin")
        if sys.platform != "linux" or os.geteuid() == 0 or not bwrap or not prlimit:
            raise UnsupportedPlugin("需要非 root Linux、系统 bubblewrap、prlimit 和 libseccomp；不裸跑")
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
                    raise UnsupportedPlugin(f"沙箱探测退出 {result.returncode}：{reason}")
                self._status = {"supported": True, "backend": "bubblewrap", "reason": "隔离策略真实启动通过；单进程、无网络"}
            except (PluginError, OSError, subprocess.TimeoutExpired) as exc:
                self._status = {"supported": False, "backend": "bubblewrap", "reason": str(exc)}
        return dict(self._status)

    async def invoke(self, invocation: Invocation, package: Path, *, workspace=None,
                     workspace_access="read-only", protected=()):
        if invocation.extension.kind != "process" or "process.execute" not in invocation.permissions:
            raise PluginError("permission_denied", "进程执行必须为 process 扩展并获明确授权")
        if "network" in invocation.permissions:
            raise UnsupportedPlugin("此沙箱不提供网络；不能因 network 声明/授予而共享宿主网络")
        location = _workspace(workspace, workspace_access, invocation.permissions, protected)
        command = invocation.extension.command
        if not command or command[0].startswith("-"):
            raise PluginError("invalid_command", "插件 command 必须含非选项可执行程序")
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
            raise PluginError("data_limit", "进程协议请求超过 64 KiB")
        started = time.monotonic()
        # 再次有界复制固定安装快照，防止运行期间的卸载/版本选择破坏只读包。
        with (tempfile.TemporaryDirectory(prefix="praxismesh-plugin-run-") as temporary,
              _filter() as fd, _directory(location) as workspace_fd):
            snapshot = Path(temporary) / "package"
            # 安装所有权文件属于宿主，而非分发包；复制仅是只读执行快照，不再次安装。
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
                        raise PluginError("output_limit", "插件 stdout+stderr 超过共享输出预算；已终止")
                    chunks.append(chunk)
                return b"".join(chunks)

            try:
                tasks = [asyncio.create_task(write()), asyncio.create_task(read(process.stdout)),
                         asyncio.create_task(read(process.stderr)), asyncio.create_task(process.wait())]
                _, stdout, stderr, code = await asyncio.wait_for(asyncio.gather(*tasks), self.limits.wall_seconds)
                if code:
                    raise PluginError("process_failed", f"插件原生退出 {code}；stderr={stderr[:1000].decode('utf-8', errors='replace')}")
                data = _object(stdout)
                return {"data": data, "execution": {"backend": "bubblewrap", "returncode": code,
                        "duration_seconds": time.monotonic() - started, "network": False,
                        "max_processes": 1, "memory_bytes": self.limits.memory_bytes,
                        "cpu_seconds": self.limits.cpu_seconds, "workspace_access": workspace_access if location else None}}
            except asyncio.TimeoutError as exc:
                raise PluginError("timeout", "插件超过 wall_seconds；已终止，不自动重放") from exc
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
