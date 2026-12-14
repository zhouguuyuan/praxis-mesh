"""Native headless Claude Code adapter; no permission bypass or model-service rewrite."""
from __future__ import annotations

from .process import ProcessRuntime, RuntimeEvent, RuntimeRequest


class ClaudeCodeRuntime(ProcessRuntime):
    name = "claude-code"
    executable = "claude"
    supports_resume = True
    supports_terminal = True

    def command(self, request: RuntimeRequest) -> list[str]:
        command = [self.executable, "--print", "--verbose", "--output-format", "stream-json"]
        if request.session_id:
            command += [f"--resume={request.session_id}"]
        if request.model:
            command += [f"--model={request.model}"]
        return command

    def session(self, record: dict) -> str | None:
        value = record.get("session_id")
        return value if isinstance(value, str) and value else None

    def normalize(self, record: dict) -> list[RuntimeEvent]:
        kind = record.get("type")
        events = []
        if kind == "assistant":
            message = record.get("message")
            content = message.get("content", []) if isinstance(message, dict) else []
            if not isinstance(content, list):
                return events
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    events.append(RuntimeEvent("agent.message", {"text": block.get("text", "")}))
                elif block.get("type") == "tool_use":
                    events.append(RuntimeEvent("tool.started", {
                        "id": block.get("id"), "name": block.get("name"),
                        "input": block.get("input"),
                    }))
        elif kind == "user":
            message = record.get("message")
            content = message.get("content", []) if isinstance(message, dict) else []
            if not isinstance(content, list):
                return events
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    events.append(RuntimeEvent("tool.finished", {
                        "id": block.get("tool_use_id"), "is_error": block.get("is_error"),
                        "content": block.get("content"),
                    }))
        elif kind == "result":
            # Pass native turn terminal states through unchanged; never mark a Task succeeded here.
            events.append(RuntimeEvent("agent.turn_ended", record))
            if "usage" in record:
                events.append(RuntimeEvent("usage.updated", {"usage": record["usage"]}))
        return events
