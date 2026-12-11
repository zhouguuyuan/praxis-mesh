"""公开 Runtime 契约、可信宿主注册与内置适配器。"""
from .acp import ACPRuntime
from .api import AgentRuntime, RuntimeRegistry
from .claude_code import ClaudeCodeRuntime
from .environments import ContainerEnvironment, LocalEnvironment, SSHEnvironment, WorktreeEnvironment
from .opencode import OpenCodeRuntime
from .codex import CodexRuntime
from .process import ProcessResult, ProcessRuntime, RunHandle, RuntimeEvent, RuntimeRequest

__all__ = [
    "AgentRuntime", "RuntimeRegistry", "register_runtime", "unregister_runtime", "runtime_names",
    "ClaudeCodeRuntime", "CodexRuntime", "ProcessResult", "ProcessRuntime",
    "RunHandle", "RuntimeEvent", "RuntimeRequest", "runtime_for", "discover_runtimes",
    "ACPRuntime", "OpenCodeRuntime", "ContainerEnvironment", "LocalEnvironment",
    "SSHEnvironment", "WorktreeEnvironment",
]


def _native_factory(name, implementation):
    def factory(home, *, terminal=False, **options):
        if type(terminal) is not bool:
            raise ValueError("terminal 必须是显式 bool")
        if terminal:
            if name not in {"claude-code", "codex", "opencode"}:
                raise NotImplementedError(f"Runtime {name} 不支持 PTY 交互")
            from .terminal import TerminalRuntime
            return TerminalRuntime(home, native_runtime=name, **options)
        return implementation(home, **options)
    return factory


def _gateway(home, **options):
    from ..integrations import GatewayRuntime
    return GatewayRuntime(home, **options)


def _seatmux(home, **options):
    from ..integrations import SeatMuxRuntime
    return SeatMuxRuntime(home, **options)


_DEFAULT_REGISTRY = RuntimeRegistry()
for _name, _implementation in (("claude-code", ClaudeCodeRuntime), ("codex", CodexRuntime),
                              ("opencode", OpenCodeRuntime), ("acp", ACPRuntime)):
    _DEFAULT_REGISTRY.register(_name, _native_factory(_name, _implementation), builtin=True)
_DEFAULT_REGISTRY.register("llm-gateway", _gateway, requires_configuration=True, builtin=True)
_DEFAULT_REGISTRY.register("seatmux", _seatmux, requires_configuration=True, builtin=True)


def register_runtime(name, factory, *, requires_configuration=False):
    """供可信 SDK 宿主注册第三方实现；不读取项目中的导入路径。"""
    _DEFAULT_REGISTRY.register(name, factory, requires_configuration=requires_configuration)


def unregister_runtime(name):
    _DEFAULT_REGISTRY.unregister(name)


def runtime_names():
    return _DEFAULT_REGISTRY.names()


def runtime_for(name, home, **options):
    return _DEFAULT_REGISTRY.create(name, home, **options)


def discover_runtimes(home):
    """只检查本机可执行程序，不登录、不发模型请求、不改配置。"""
    return _DEFAULT_REGISTRY.discover(home, include_unconfigured=False)
