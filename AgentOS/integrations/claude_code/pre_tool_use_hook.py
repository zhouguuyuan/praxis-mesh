"""Claude Code PreToolUse 钩子适配器。

实现参考内容 §3.3 与 §7.2 运行时门禁拦截：
将 Claude Code 工具调用请求路由至 AgentOS 治理策略引擎（PolicyEngine），
严格核验 Class A 铁律、受保护路径与多级别操作权限，阻止破坏性动作。
"""
from __future__ import annotations

import json
import re
import sys

from AgentOS.governance.enforcement.policy_engine import PolicyEngine


def _infer_action(tool_name: str, tool_input: dict) -> tuple[str, dict]:
    """推断操作名称与上下文参数。"""
    cmd = str(tool_input.get("command", "")).strip()
    file_path = str(tool_input.get("file_path", "")).strip()

    context = {
        "command": cmd,
        "file_path": file_path,
        "tool_name": tool_name
    }

    if tool_name == "Bash":
        if re.search(r"\b(live_trade|place_order|order_buy|order_sell)\b", cmd):
            action = "live_trade"
        elif re.search(r"\b(spend|transfer|withdraw)\b", cmd):
            action = "spend"
        elif re.search(r"\b(deploy|release_prod)\b", cmd):
            action = "deploy"
        elif re.search(r"\bgit\s+(branch\s+-[dD]|push\s+.*--delete)\b", cmd):
            action = "delete_branch"
        elif re.search(r"\b(pytest|test|selftest)\b", cmd):
            action = "run_tests"
        else:
            action = "write_code"
    elif tool_name in ("Edit", "Write"):
        action = "write_code"
    elif tool_name in ("Read", "ToolSearch", "Monitor"):
        action = "investigate"
    else:
        action = "write_code"

    return action, context


def run_pre_tool_use_hook(input_json: str, *, root: str = "") -> int:
    try:
        data = json.loads(input_json) if input_json.strip() else {}
    except Exception:
        # 无法解析输入时放行，交由下层守卫
        return 0

    tool_name = data.get("tool_name", "")
    tool_input = data.get("tool_input", {})
    if not isinstance(tool_input, dict):
        tool_input = {}

    action_name, context = _infer_action(tool_name, tool_input)
    context["session_id"] = data.get("session_id", "")
    context["actor"] = data.get("session_id", "claude_code")

    verdict = PolicyEngine.evaluate(action_name, context=context, root=root)
    if verdict.get("verdict") in ("DENY", "ESCALATE"):
        reason = verdict.get("reason", "被 AgentOS 治理策略拦截")
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason
            },
            "decision": "block",
            "reason": reason
        }
        sys.stdout.write(json.dumps(output, ensure_ascii=False))
        return 2

    return 0


def main():
    raw_input = sys.stdin.read()
    code = run_pre_tool_use_hook(raw_input)
    sys.exit(code)


if __name__ == "__main__":
    main()
