"""llm_gateway —— 多 API 聚合网关。

Agent → 本网关（一个稳定地址） → 路由/额度/缓存亲和 → 多个上游渠道。

关键边界：**不再有任何代码去改 Agent 的 settings.json**。
"""
from .config import GatewayConfig
from .engine import Gateway, GatewayError
from .types import (
    Decision,
    GatewayRequest,
    ModelSpec,
    ProviderSpec,
    QuotaSnapshot,
    Usage,
    WindowSpec,
)

__version__ = "0.1.0"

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
