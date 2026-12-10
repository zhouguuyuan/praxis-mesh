"""可替换的 Agent Runtime，具体实现不反向进入 core。"""
from .acp import ACPRuntime
from .claude_code import ClaudeCodeRuntime
from .environments import ContainerEnvironment, LocalEnvironment, SSHEnvironment, WorktreeEnvironment
from .opencode import OpenCodeRuntime
from .codex import CodexRuntime
from .process import ProcessResult, ProcessRuntime, RunHandle, RuntimeEvent, RuntimeRequest

__all__ = [
    "ClaudeCodeRuntime", "CodexRuntime", "ProcessResult", "ProcessRuntime",
    "RunHandle", "RuntimeEvent", "RuntimeRequest", "runtime_for", "discover_runtimes",
    "ACPRuntime", "OpenCodeRuntime", "ContainerEnvironment", "LocalEnvironment",
    "SSHEnvironment", "WorktreeEnvironment",
]


def runtime_for(name, home, **options):
    """仅返回已实现的 Runtime；不把命令存在误报成适配成功。"""
    if name == "llm-gateway":
        from ..integrations import GatewayRuntime
        return GatewayRuntime(home, **options)
    if name == "seatmux":
        from ..integrations import SeatMuxRuntime
        return SeatMuxRuntime(home, **options)
    implementations = {"claude-code": ClaudeCodeRuntime, "codex": CodexRuntime,
                       "opencode": OpenCodeRuntime, "acp": ACPRuntime}
    if name not in implementations:
        raise ValueError(f"尚未实现 Runtime {name}；可用：{', '.join(implementations)}")
    return implementations[name](home, **options)


def discover_runtimes(home):
    """只检查本机可执行程序，不登录、不发模型请求、不改配置。"""
    return [runtime_for(name, home).capabilities() for name in ("claude-code", "codex", "opencode", "acp")]
