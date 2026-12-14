"""Reuse public external Gateway/SeatMux CLIs without built-in model pools, authentication or retries."""
from __future__ import annotations

from pathlib import Path

from .runtime.process import ProcessRuntime, RuntimeEvent, RuntimeRequest


SEATMUX_AGENTS = ("antigravity", "agy", "claude", "cc", "claude-code", "codex")


def _argument(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or value.startswith("-") or any(ord(c) < 32 for c in value):
        raise ValueError(f"{label} must be explicit, without command options or control characters")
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
                "detail": "External executors own account/auth/quota selection; no permission escalation, pool replay, Session resume or read-only guarantee"}


class SeatMuxRuntime(_ReceiptRuntime):
    name = "seatmux"
    executable = "seatmux"

    def __init__(self, home, *, agent: str, account: str = "auto", executable=None):
        super().__init__(home, executable=executable)
        if not isinstance(agent, str) or agent not in SEATMUX_AGENTS:
            raise ValueError("SeatMux agent must be an official harness name/alias from the public schema")
        self.agent = agent
        self.account = _argument(account, "account")

    def command(self, request: RuntimeRequest):
        # Check public CLI required inputs only; no account scans, quota refreshes, model guesses or native tool grants.
        if self.agent in {"agy", "antigravity"}:
            if self.account == "auto" and not request.model:
                raise ValueError("SeatMux agy auto requires an explicit model; supply model without guessing availability")
        elif self.account == "auto":
            raise ValueError("SeatMux native CC/Codex run requires an explicit host-provided account ID")
        command = [self.executable, "run", "--agent", self.agent, "--account", self.account,
                   "--cwd", str(Path(request.cwd).resolve()), "--timeout", str(request.timeout)]
        if request.model:
            command += ["--model", _argument(request.model, "model")]
        return command
