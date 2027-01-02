"""Pi 官方 CLI 无头执行 Sub；复用 CliWeave 的进程组清理，只解析 Pi 的 JSON 事件流。"""
from __future__ import annotations

import json
import math
import os
import shutil
import time
from collections import Counter

from .sub_executor import NativeAgentExecutor, SubResult, SubTask, _failure
from .targets import ExecutionTarget
from .pi_read_metrics import Activity

PROVIDER = "orchestra"
# Pi 默认把 AGENTS.md 中的宿主身份注入子进程；这里明确叶子身份，扩展在 worker 模式也不注册派工工具。
WORKER_PROMPT = ("你是 Orchestra 派发的叶子 Sub，不是 Super。只完成本任务与其明确的文件范围；"
                 "不得再派发 Sub。无法完成时如实报告阻塞和已做工作，不声称未验证的成功。")
_REMAINED = "Pi 退出后其进程组仍有残留；已按本调用拥有的进程组清理，不能确认任务完成"


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("字段不是字符串")
    value.encode()  # JSON 转义可携带孤立代理项，无法写入 UTF-8 收据。
    return value


def _summary(messages, completed: Counter) -> tuple[dict, str, dict, int]:
    if not isinstance(messages, list) or not messages:
        raise ValueError("缺少消息列表")
    usage: dict = {}
    turns = 0
    for message in messages:
        if not isinstance(message, dict):
            raise TypeError("消息格式错误")
        if message.get("role") == "toolResult":
            # 并行工具的结束顺序不一定与消息顺序一致，按调用 ID 和结果核对，不重复计数。
            key = (_string(message.get("toolCallId")), message.get("isError"))
            if not isinstance(key[1], bool) or not completed[key]:
                raise ValueError("工具消息与结束事件不符")
            completed[key] -= 1
        if message.get("role") != "assistant":
            continue
        turns += 1
        stats = message.get("usage", {})
        if not isinstance(stats, dict):
            raise TypeError("用量格式错误")
        for key, value in stats.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                total = usage.get(key, 0) + value
                if isinstance(total, float) and not math.isfinite(total):
                    raise ValueError("用量不是有限数")
                usage[_string(key)] = total
    last = messages[-1]
    if last.get("role") != "assistant" or not isinstance(last.get("content"), list):
        raise ValueError("末条消息不是有效的 assistant 回复")
    for field in ("stopReason", "provider", "model", "errorMessage"):
        if last.get(field) is not None:
            _string(last[field])
    parts = []
    for block in last["content"]:
        if not isinstance(block, dict):
            raise TypeError("内容块格式错误")
        if block.get("type") == "text":
            parts.append(_string(block.get("text")))
    return last, "".join(parts).strip(), usage, turns


def parse_pi_events(stdout: bytes, diagnostic: str, returncode: int, descendants_at_exit: bool,
                    channel: str, started: float) -> tuple[dict, int, str]:
    """成功须同时满足：退出 0、无残留进程、agent_end 最后一条 assistant stopReason=stop、
    provider 为 orchestra、文本非空。退出码 0 本身不证明成功（Pi 只对 error/aborted 返回 1）。"""
    elapsed = time.monotonic() - started
    base = {"channel": channel, "native_cli": "pi", "native_protocol": "pi-json",
            "native_started_ms": round((time.time() - elapsed) * 1000),
            "execution_method": "headless_cli", "native_exit_code": returncode, "exit_code": returncode,
            "served_model": None, "selected_account": None, "descendants_at_exit": descendants_at_exit,
            "duration_seconds": round(elapsed, 4)}
    session_id, end, tool_errors = None, None, 0
    pending: set[str] = set()
    completed: Counter = Counter()
    activity = Activity()
    incomplete = False
    try:
        # Pi 仅用 LF 分隔事件；splitlines() 会切开 JSON 字符串内的合法 Unicode 字符。
        lines = stdout.decode().split("\n")
    except UnicodeDecodeError:
        lines = []
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            # 允许普通日志，但损坏的 JSON 对象可能是已启动的新运行或丢失的工具错误。
            incomplete |= line.lstrip().startswith("{")
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        activity.observe(event)
        if kind == "session":
            try:
                session_id = _string(event.get("id"))
            except (TypeError, ValueError):
                incomplete = True
        elif kind == "tool_execution_start":
            call = event.get("toolCallId")
            if not isinstance(call, str) or not call or call in pending:
                incomplete = True
            else:
                pending.add(call)
        elif kind == "tool_execution_end":
            failed = event.get("isError")
            call = event.get("toolCallId")
            if not isinstance(failed, bool):
                incomplete = True
                continue
            tool_errors += int(failed)
            if isinstance(call, str):
                pending.discard(call)
                completed[call, failed] += 1
        elif kind == "agent_start":
            end = None  # 新运行尚未结束时不能沿用上次回答。
            incomplete |= bool(pending)
            completed.clear()
        elif kind == "agent_end":
            incomplete |= bool(pending)
            end = event
    try:
        if incomplete or pending:
            raise ValueError("事件不完整")
        last, response, usage, turns = _summary((end or {}).get("messages"), completed)
    except (TypeError, ValueError, OverflowError):
        code = "process_group_remained" if descendants_at_exit else "invalid_result"
        message = _REMAINED if descendants_at_exit else "Pi 事件不完整或终态格式无效；执行状态未知"
        return {**base, "status": "error", "session_id": session_id, "tool_errors": tool_errors,
                "error": {"code": code, "message": message}}, 1, diagnostic
    base['activity'] = activity.summary()
    stop = last.get("stopReason")
    valid = (returncode == 0 and not descendants_at_exit and stop == "stop"
             and last.get("provider") == PROVIDER and bool(response))
    result = {**base, "status": "success" if valid else "error", "stop_reason": stop,
              "provider": last.get("provider"), "requested_alias": last.get("model"),
              "response": response or None, "session_id": session_id, "usage": usage or None,
              "turns": turns, "tool_errors": tool_errors}
    if not valid:
        if descendants_at_exit:
            code, message = "process_group_remained", _REMAINED
        elif last.get("provider") != PROVIDER:
            code, message = "provider_mismatch", "Pi 未使用 Orchestra 提供方；结果不计为该目标的执行"
        elif stop == "aborted":
            code, message = "cancelled", last.get("errorMessage") or "Pi 请求被中止"
        elif stop == "error":
            code, message = "native_agent_failed", last.get("errorMessage") or "Pi 请求失败"
        else:
            code, message = "native_agent_failed", "Pi 退出状态或终态不满足成功契约"
        result["error"] = {"code": code, "message": message}
    return result, 0 if valid else 1, diagnostic


class PiExecutor(NativeAgentExecutor):
    """仅执行网关 HTTP alias 目标；Pi 没有原生账号，费用和账号仍由网关目标决定。"""

    def status(self, target: ExecutionTarget) -> dict:
        return {"target": target.to_dict(), "cli_available": shutil.which("pi") is not None,
                "generation_verified": False}

    def _command(self, cli: str, model: str) -> tuple[list[str], dict]:
        no_proxy = ",".join(x for x in (os.environ.get("NO_PROXY", ""), "127.0.0.1,localhost,::1") if x)
        env = {**os.environ, "ORCHESTRA_PI_SUB": "1", "ORCHESTRA_PI_MODEL": model,
               "ORCHESTRA_URL": self.gateway_url, "PI_OFFLINE": "1", "NO_PROXY": no_proxy, "no_proxy": no_proxy}
        argv = [cli, "--mode", "json", "-p", "--no-session", "--provider", PROVIDER,
                "--model", model, "--append-system-prompt", WORKER_PROMPT]
        if env.get("ORCHESTRA_PI_NO_CONTEXT_FILES") == "1":
            argv.append("--no-context-files")
        return argv, env

    def execute(self, task: SubTask, target: ExecutionTarget) -> SubResult:
        if not target.alias:
            return _failure(target, "alias_missing", "目标缺少派生 HTTP alias", 2)
        return SubResult(target, *self.run_model(task, target.alias))

    def run_model(self, task: SubTask, model: str) -> tuple[dict, int, str]:
        """请求网关模型名（如池别名）；不绑定具体目标，因此收据不含目标字段。"""
        from .native_plugin import module

        def error(code, message, exit_code):
            return {"status": "error", "error": {"code": code, "message": message}}, exit_code, ""

        cli = shutil.which("pi")
        if not cli:
            return error("cli_unavailable", "未找到 Pi CLI；未启动任务", 1)
        try:
            backend = module("process")
        except ValueError as exc:
            return error("native_plugin_unavailable", str(exc), 2)
        argv, env = self._command(cli, model)
        payload, code, diagnostic = backend.run_cli(task.prompt, task.cwd, task.timeout, argv, env, "gateway",
                                                     result_parser=parse_pi_events)
        if code == 0 and payload.get("requested_alias") != model:
            return {**payload, "status": "error", "error": {"code": "model_mismatch",
                    "message": "Pi 返回的模型别名与派工请求不一致；不重放"}}, 1, diagnostic
        return payload, code, diagnostic
