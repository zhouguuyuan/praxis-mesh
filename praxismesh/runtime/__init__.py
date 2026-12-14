"""Public Runtime contracts, trusted host registration and built-in adapters."""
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
            raise ValueError("terminal must be an explicit bool")
        if terminal:
            if name not in {"claude-code", "codex", "opencode"}:
                raise NotImplementedError(f"Runtime {name} PTY interaction unsupported")
            from .terminal import TerminalRuntime
            return TerminalRuntime(home, native_runtime=name, **options)
        return implementation(home, **options)
    return factory


def _seatmux(home, **options):
    from ..integrations import SeatMuxRuntime
    return SeatMuxRuntime(home, **options)


_DEFAULT_REGISTRY = RuntimeRegistry()
for _name, _implementation in (("claude-code", ClaudeCodeRuntime), ("codex", CodexRuntime),
                              ("opencode", OpenCodeRuntime), ("acp", ACPRuntime)):
    _DEFAULT_REGISTRY.register(_name, _native_factory(_name, _implementation), builtin=True)
_DEFAULT_REGISTRY.register("seatmux", _seatmux, requires_configuration=True, builtin=True)


def register_runtime(name, factory, *, requires_configuration=False):
    """Trusted SDK hosts may register third-party implementations; project import paths are never loaded."""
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
    """Inspect local executables and explicit deployment records only; no login, model requests or configuration changes."""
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
