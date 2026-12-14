"""OpenCode native JSON CLI; prompt over stdin without automatic approval flags."""
from __future__ import annotations

from .process import ProcessRuntime, RuntimeEvent, RuntimeRequest


class OpenCodeRuntime(ProcessRuntime):
    name = "opencode"
    executable = "opencode"
    supports_resume = True
    supports_terminal = True

    def command(self, request: RuntimeRequest) -> list[str]:
        command = [self.executable, "run", "--format", "json"]
        if request.session_id:
            command.append(f"--session={request.session_id}")
        if request.model:
            command.append(f"--model={request.model}")
        return command

    def session(self, record: dict) -> str | None:
        value = record.get("sessionID")
        return value if isinstance(value, str) and value else None

    def normalize(self, record: dict) -> list[RuntimeEvent]:
        kind = record.get("type")
        part = record.get("part")
        part = part if isinstance(part, dict) else {}
        if kind == "text":
            return [RuntimeEvent("agent.message", {"text": part.get("text", "")})]
        if kind == "tool_use":
            # CLI reports tools only on completion; never fabricate an earlier tool.started.
            return [RuntimeEvent("tool.finished", part)]
        if kind == "step_finish":
            events = []
            if "tokens" in part:
                events.append(RuntimeEvent("usage.updated", {"usage": part["tokens"]}))
            if part.get("reason") == "stop":
                events.append(RuntimeEvent("agent.turn_ended", record))
            return events
        if kind == "error":
            return [RuntimeEvent("agent.error", record)]
        return []
