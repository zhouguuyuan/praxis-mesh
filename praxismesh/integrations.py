"""复用外部 Gateway/SeatMux 公共 CLI；不内置模型池、认证或重试。"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

from .runtime.process import ProcessRuntime, RuntimeEvent, RuntimeRequest


SEATMUX_AGENTS = ("antigravity", "agy", "claude", "cc", "claude-code", "codex")


def _argument(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or value.startswith("-") or any(ord(c) < 32 for c in value):
        raise ValueError(f"{label} 必须是明确值，不能包含命令选项或控制字符")
    return value


class _ReceiptRuntime(ProcessRuntime):
    def session(self, record):
        value = record.get("session_id")
        return value if isinstance(value, str) and value else None

    def normalize(self, record):
        events = [RuntimeEvent("agent.turn_ended", record)]
        if isinstance(record.get("response"), str):
            events.append(RuntimeEvent("agent.message", {"text": record["response"]}))
        if record.get("usage") is not None:
            events.append(RuntimeEvent("usage.updated", {"usage": record["usage"]}))
        return events

    def capabilities(self):
        return {**super().capabilities(), "accounts": "external_owner", "model_selection": "external_owner",
                "automatic_replay": False, "permission_requests": False,
                "detail": "外部执行器拥有选号/认证/限额；平台不提升权限、不换池重放；不支持 Session 恢复或只读保证"}


class GatewayRuntime(_ReceiptRuntime):
    name = "llm-gateway"
    executable = "llm-gateway"

    def __init__(self, home, *, config: str | Path, gateway_url="http://127.0.0.1:8000", executable=None):
        super().__init__(home, executable=executable)
        self.config = Path(config).expanduser().resolve(strict=True)
        if not self.config.is_file():
            raise ValueError("必须显式提供外部网关配置文件；平台不复制或创建生产配置")
        parts = urlsplit(gateway_url)
        if (parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment):
            raise ValueError("网关只能是明确的本机 HTTP 端点，不携带凭据或路径")
        self.gateway_url = gateway_url

    def command(self, request: RuntimeRequest):
        command = [self.executable, "sub", "--config", str(self.config), "--cwd", str(Path(request.cwd).resolve()),
                   "--timeout", str(request.timeout), "--gateway-url", self.gateway_url]
        if request.model:
            # 此字段是外部 execution_target ID，不从 alias 推断实际模型。
            command += ["--model", _argument(request.model, "execution_target")]
        return command


class SeatMuxRuntime(_ReceiptRuntime):
    name = "seatmux"
    executable = "seatmux"

    def __init__(self, home, *, agent: str, account: str = "auto", executable=None):
        super().__init__(home, executable=executable)
        if not isinstance(agent, str) or agent not in SEATMUX_AGENTS:
            raise ValueError("SeatMux agent 必须是公开 schema 中的官方 harness 名称或别名")
        self.agent = agent
        self.account = _argument(account, "account")

    def command(self, request: RuntimeRequest):
        # 只核对公开 CLI 的必需输入；不查账号、刷新配额、猜模型或授予原生工具权限。
        if self.agent in {"agy", "antigravity"}:
            if self.account == "auto" and not request.model:
                raise ValueError("SeatMux agy auto 需要明确模型；请显式提供 model，不猜测可用模型")
        elif self.account == "auto":
            raise ValueError("SeatMux 原生 CC/Codex run 需要显式账号 ID；请由宿主传入 account")
        command = [self.executable, "run", "--agent", self.agent, "--account", self.account,
                   "--cwd", str(Path(request.cwd).resolve()), "--timeout", str(request.timeout)]
        if request.model:
            command += ["--model", _argument(request.model, "model")]
        return command
