"""通过官方 ACP SDK 工作进程接入 stdio Agent；SDK 是可选依赖。"""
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
        if environment is not None and getattr(environment, "name", None) != "local":
            raise NotImplementedError("ACP SDK worker 目前仅支持 Local 环境；不会把宿主路径转发给远端或容器")
        super().__init__(home, executable=python_executable or sys.executable, environment=environment)
        self.agent_command = list(agent_command or ["opencode", "acp"])
        if not self.agent_command or any(not isinstance(arg, str) or "\x00" in arg
                                         for arg in self.agent_command):
            raise ValueError("ACP Agent 命令必须是非空的参数列表")
        if not self.agent_command[0] or self.agent_command[0].startswith("-"):
            raise ValueError("ACP Agent 可执行程序无效")

    def capabilities(self):
        result = super().capabilities()
        local_interpreter = os.path.abspath(self.executable) == os.path.abspath(sys.executable)
        sdk_available = importlib.util.find_spec("acp") is not None if local_interpreter else None
        result.update({
            "installed": bool(shutil.which(self.executable) and shutil.which(self.agent_command[0]))
                         and sdk_available is not False,
            "sdk_available": sdk_available,
            "resume": "negotiated",
            "model_selection": False,
            "environments": ["local"],
            "permission_requests": "deny-only",
            "cancel_transport": "session/cancel with process-group fallback",
            "detail": "复用官方 ACP SDK；不提供文件/终端客户端工具；权限请求明确拒绝，不自动授权",
        })
        return result

    def command(self, request: RuntimeRequest):
        if request.model is not None:
            raise NotImplementedError("通用 ACP 尚未实现模型选项协商；请使用 Agent 原生配置")
        if not shutil.which(self.agent_command[0]):
            raise FileNotFoundError(f"未安装 ACP Agent：{self.agent_command[0]}")
        if os.path.abspath(self.executable) == os.path.abspath(sys.executable):
            if importlib.util.find_spec("acp") is None:
                raise ImportError("ACP 需要可选依赖：安装 agentos 的 acp extra，不会自动安装或联网")
        worker = Path(__file__).with_name("acp_worker.py")
        command = [self.executable, "-I", str(worker), "--agent-json", json.dumps(self.agent_command),
                   "--cwd", str(Path(request.cwd).expanduser().resolve())]
        if request.session_id:
            command += [f"--session={request.session_id}"]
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
                # 非终态更新不伪造成工具完成。
                if update.get("status") in {"completed", "failed"}:
                    return [RuntimeEvent("tool.finished", update)]
            if update_kind == "usage_update":
                return [RuntimeEvent("usage.updated", {"usage": update})]
        if kind == "acp.prompt_finished":
            return [RuntimeEvent("agent.turn_ended", record)]
        if kind == "acp.permission_denied":
            return [RuntimeEvent("permission.denied", record)]
        if kind == "acp.error":
            return [RuntimeEvent("agent.error", record)]
        return []
