"""Codex exec JSON adapter using the native sandbox without automatically bypassing approvals."""
from __future__ import annotations

from .process import ProcessRuntime, RuntimeEvent, RuntimeRequest


class CodexRuntime(ProcessRuntime):
    name = "codex"
    executable = "codex"
    supports_resume = True
    supports_terminal = True
    supports_read_only = True

    def command(self, request: RuntimeRequest) -> list[str]:
        # sandbox is a global option; explicitly retain this access policy when resuming too.
        command = [self.executable, "--sandbox",
                   "read-only" if request.access == "read-only" else "workspace-write", "exec"]
        if request.session_id:
            command += ["resume"]
        command += ["--json"]
        if request.model:
            command += ["--model", request.model]
        if request.session_id:
            command += [request.session_id]
        command += ["-"]
        return command

    def session(self, record: dict) -> str | None:
        value = record.get("thread_id") if record.get("type") == "thread.started" else None
        return value if isinstance(value, str) and value else None

    def normalize(self, record: dict) -> list[RuntimeEvent]:
        kind = record.get("type")
        item = record.get("item")
        item = item if isinstance(item, dict) else {}
        if kind == "item.completed" and item.get("type") == "agent_message":
            return [RuntimeEvent("agent.message", {"text": item.get("text", "")})]
        if kind in {"item.started", "item.completed"} and item.get("type") in {
            "command_execution", "mcp_tool_call", "file_change", "web_search",
        }:
            return [RuntimeEvent("tool.started" if kind == "item.started" else "tool.finished", item)]
        if kind in {"turn.completed", "turn.failed"}:
            events = [RuntimeEvent("agent.turn_ended", record)]
            if "usage" in record:
                events.append(RuntimeEvent("usage.updated", {"usage": record["usage"]}))
            return events
        return []
