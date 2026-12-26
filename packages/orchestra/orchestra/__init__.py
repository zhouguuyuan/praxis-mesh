"""Orchestra —— 原生 Harness 的执行策略、协作派工与资源调度层。

Gateway、原生会话、SeatMux 可选后端与 PraxisMesh 集成各有独立边界。

转发路径不修改 Agent 的 settings.json；部署命令在服务就绪后合并客户端接线，
不修改原生登录、权限、hooks 或接管其他网关。
"""
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import GatewayConfig
    from .engine import Gateway, GatewayError
    from .types import Decision, GatewayRequest, ModelSpec, ProviderSpec, QuotaSnapshot, Usage, WindowSpec

__version__ = "0.1.28"

__all__ = [
    "GatewayConfig",
    "Gateway",
    "GatewayError",
    "ProviderSpec",
    "ModelSpec",
    "WindowSpec",
    "Usage",
    "QuotaSnapshot",
    "GatewayRequest",
    "Decision",
]


def __getattr__(name: str):
    # 每次发现服务都启动独立的 status 进程；查询本身不需要模型引擎或配置解析器。
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    if name == "GatewayConfig":
        from . import config as source
    elif name in ("Gateway", "GatewayError"):
        from . import engine as source
    else:
        from . import types as source
    value = getattr(source, name)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()).union(__all__))
