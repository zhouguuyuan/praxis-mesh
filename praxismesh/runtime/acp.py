"""Connect a stdio Agent through an official ACP SDK worker; SDK dependency is optional."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import sys

from .process import ProcessRuntime, RuntimeEvent, RuntimeRequest


class ACPRuntime(ProcessRuntime):
    name = "acp"
    supports_resume = True

    def __init__(self, home, *, agent_command=None, python_executable=None, environment=None):
        if environment is not None and getattr(environment, "name", None) not in {"local", "worktree"}:
            raise NotImplementedError("ACP SDK worker currently supports Local/Worktree only; host paths are never forwarded to remote hosts or containers")
        super().__init__(home, executable=python_executable or sys.executable, environment=environment)
        self.agent_command = list(agent_command or ["opencode", "acp"])
        if not self.agent_command or any(not isinstance(arg, str) or "\x00" in arg
                                         for arg in self.agent_command):
            raise ValueError("ACP Agent command must be a nonempty argument list")
        if not self.agent_command[0] or self.agent_command[0].startswith("-"):
            raise ValueError("Invalid ACP Agent executable")

    def capabilities(self):
        result = super().capabilities()
        local_interpreter = os.path.abspath(self.executable) == os.path.abspath(sys.executable)
        sdk_available = importlib.util.find_spec("acp") is not None if local_interpreter else None
        result.update({
            "installed": bool(shutil.which(self.executable) and shutil.which(self.agent_command[0]))
                         and sdk_available is not False,
            "sdk_available": sdk_available,
            "resume": True,
            "resume_requires_agent_capability": "loadSession",
            "model_selection": "negotiated",
            "environments": ["local", "worktree"],
            "permission_requests": "deny-only",
            "cancel_transport": "session/cancel with process-group fallback",
            "detail": "Reuse official ACP SDK without file/terminal client tools; explicitly reject permission requests rather than auto-approve",
        })
        return result

    def command(self, request: RuntimeRequest):
        if not shutil.which(self.agent_command[0]):
            raise FileNotFoundError(f"ACP Agent not installed:{self.agent_command[0]}")
        if os.path.abspath(self.executable) == os.path.abspath(sys.executable):
            if importlib.util.find_spec("acp") is None:
                raise ImportError("ACP requires the optional praxismesh acp extra; no automatic installation or network access")
        worker = Path(__file__).with_name("acp_worker.py")
        # Create ACP sessions from the environment-prepared worker cwd, not the original host path overriding Worktree.
        command = [self.executable, "-I", str(worker), "--agent-json", json.dumps(self.agent_command)]
        if request.session_id:
            command += [f"--session={request.session_id}"]
        if request.model is not None:
            command += [f"--model={request.model}"]
        return command

    def _request_cancel(self, handle):
        try:
            os.kill(handle.process.pid, signal.SIGUSR1)
        except ProcessLookupError:
            return 0.0
        return 1.5

    def session(self, record: dict) -> str | None:
        value = record.get("session_id")
        return value if isinstance(value, str) and value else None

    def normalize(self, record: dict):
        kind = record.get("type")
        if kind == "acp.session_update":
            update = record.get("update")
            if not isinstance(update, dict):
                return []
            update_kind = update.get("sessionUpdate")
            if update_kind == "agent_message_chunk":
                content = update.get("content")
                if isinstance(content, dict) and content.get("type") == "text":
                    return [RuntimeEvent("agent.message", {"text": content.get("text", "")})]
            if update_kind == "tool_call":
                return [RuntimeEvent("tool.started", update)]
            if update_kind == "tool_call_update":
                # Nonterminal updates are not fabricated tool completions.
                if update.get("status") in {"completed", "failed"}:
                    return [RuntimeEvent("tool.finished", update)]
            if update_kind == "usage_update":
                return [RuntimeEvent("usage.updated", {"usage": update})]
        if kind == "acp.model_selected":
            return [RuntimeEvent("runtime.configured", {
                "requested_model": record.get("requested_model"), "config_id": record.get("config_id"),
                "session_id": record.get("session_id"),
            })]
        if kind == "acp.prompt_finished":
            return [RuntimeEvent("agent.turn_ended", record)]
        if kind == "acp.permission_denied":
            return [RuntimeEvent("permission.denied", record)]
        if kind == "acp.error":
            return [RuntimeEvent("agent.error", record)]
        return []
