"""公开 Runtime 契约、可信宿主注册与内置适配器。"""
import os
from pathlib import Path
import shutil

from .acp import ACPRuntime
from .api import AgentRuntime, RuntimeRegistry
from .claude_code import ClaudeCodeRuntime
from .environments import ContainerEnvironment, LocalEnvironment, SSHEnvironment, WorktreeEnvironment
from .opencode import OpenCodeRuntime
from .codex import CodexRuntime
from .dsh import DshRuntime
from .process import ProcessResult, ProcessRuntime, RunHandle, RuntimeEvent, RuntimeRequest

__all__ = [
    "AgentRuntime", "RuntimeRegistry", "register_runtime", "unregister_runtime", "runtime_names",
    "ClaudeCodeRuntime", "CodexRuntime", "DshRuntime", "ProcessResult", "ProcessRuntime",
    "RunHandle", "RuntimeEvent", "RuntimeRequest", "runtime_for", "discover_runtimes",
    "ACPRuntime", "OpenCodeRuntime", "ContainerEnvironment", "LocalEnvironment",
    "SSHEnvironment", "WorktreeEnvironment",
]


def _local_executable(name):
    # 桌面启动的服务可能未加载登录 Shell 的用户安装路径。只查已知入口，不递归扫描。
    home = Path.home()
    directories = [p for p in os.get_exec_path() if os.path.isabs(p)]
    directories.extend(str(home / path) for path in (".local/bin", ".npm-global/bin", ".bun/bin", ".opencode/bin"))
    return shutil.which(name, path=os.pathsep.join(directories))


def _native_factory(name, implementation):
    def factory(home, *, terminal=False, **options):
        if type(terminal) is not bool:
            raise ValueError("terminal 必须是显式 bool")
        environment = options.get("environment")
        if (implementation.executable and not options.get("executable")
                and getattr(environment, "name", "local") in ("local", "worktree")):
            options["executable"] = _local_executable(implementation.executable)
        if terminal:
            if name not in {"claude-code", "codex", "opencode"}:
                raise NotImplementedError(f"Runtime {name} 不支持 PTY 交互")
            from .terminal import TerminalRuntime
            return TerminalRuntime(home, native_runtime=name, **options)
        return implementation(home, **options)
    return factory


def _seatmux(home, **options):
    from ..integrations import SeatMuxRuntime
    return SeatMuxRuntime(home, **options)


_DEFAULT_REGISTRY = RuntimeRegistry()
for _name, _implementation in (("claude-code", ClaudeCodeRuntime), ("codex", CodexRuntime),
                              ("opencode", OpenCodeRuntime), ("acp", ACPRuntime),
                              ("dsh", DshRuntime)):
    _DEFAULT_REGISTRY.register(_name, _native_factory(_name, _implementation), builtin=True)
_DEFAULT_REGISTRY.register("seatmux", _seatmux, requires_configuration=True, builtin=True)


def register_runtime(name, factory, *, requires_configuration=False):
    """供可信 SDK 宿主注册第三方实现；不读取项目中的导入路径。"""
    _DEFAULT_REGISTRY.register(name, factory, requires_configuration=requires_configuration)


def unregister_runtime(name):
    _DEFAULT_REGISTRY.unregister(name)


def runtime_names(home=None):
    names = _DEFAULT_REGISTRY.names()
    if home is not None:
        from ..plugins.deployment import deployed
        names += tuple(row["id"] for row in deployed(home) if row["id"] not in names)
    return names


def runtime_for(name, home, **options):
    if name not in _DEFAULT_REGISTRY.names():
        from ..plugins.deployment import deployed, runtime_for as deployed_runtime
        if any(row["id"] == name for row in deployed(home)):
            return deployed_runtime(name, home, **options)
    return _DEFAULT_REGISTRY.create(name, home, **options)


def discover_runtimes(home):
    """只检查本机可执行程序和显式部署登记，不登录、不发模型请求、不改配置。"""
    result = _DEFAULT_REGISTRY.discover(home, include_unconfigured=False)
    from ..plugins.deployment import deployed, runtime_for as deployed_runtime
    for plugin in deployed(home):
        if plugin["id"] in _DEFAULT_REGISTRY.names():
            continue
        adapter = deployed_runtime(plugin["id"], home)
        try:
            result.append(adapter.capabilities() | {"configured": True, "provider_status": "unverified"})
        finally:
            adapter.close()
    return result
