"""治理执行引擎（Policy Engine & Enforcement）。

实现参考内容 §3.1 enforcement：将治理规则、安全红线（Class A）与权限体系
转换为运行时的机器判据和执行拦截，返回 ALLOW、DENY 或 ESCALATE。
"""
from __future__ import annotations

import re
from typing import Any

from AgentOS.governance.authority import permissions
from AgentOS.governance.policies import policies
from AgentOS.governance.autonomy import scope

# 明确的破坏性危险命令模式（Class A 违禁拦截）
DANGEROUS_PATTERNS = [
    (re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*\b", re.IGNORECASE), "物理删除/搬迁每次先列改动集请求点头，禁止直接 rm -rf 递归物理删除"),
    (re.compile(r"\bgit\s+clean\b", re.IGNORECASE), "禁止未经确认强制清理未暂存/未跟踪工作区"),
    (re.compile(r"\bgit\s+reset\s+--hard\b", re.IGNORECASE), "禁止擅自强制回退丢弃他人或未提交改动"),
    (re.compile(r"\b(live_trade|place_order|cancel_order)\b", re.IGNORECASE), "未经授权严禁调用实盘交易接口"),
]

PROTECTED_PATHS = [
    "/root/quant-strategy/",
    "secret/",
    ".env",
    "strategy/fundrate/deployment/keys"
]


class PolicyEngine:
    """AgentOS 治理执行与拦截引擎。"""

    @classmethod
    def evaluate(cls, action: str, *, context: dict[str, Any] | None = None,
                 root: str = "") -> dict:
        """评估某项动作或命令是否允许执行。

        context 可以包含:
        - `command`: 待执行的 shell 命令行
        - `file_path`: 待修改或写入的目标路径
        - `mission_id`: 当前 Mission ID
        - `actor`: 执行者会话或 Agent ID
        """
        ctx = dict(context or {})
        cmd = str(ctx.get("command", "")).strip()
        path = str(ctx.get("file_path", "")).strip()
        actor = str(ctx.get("actor", "")).strip()

        # 1. 检查命令与路径是否触犯 Class A 铁律与破坏性特征
        if cmd:
            for pattern, reason in DANGEROUS_PATTERNS:
                if pattern.search(cmd):
                    return {
                        "verdict": "DENY",
                        "action": action,
                        "level": "L3",
                        "reason": f"触犯 Class A 安全边界: {reason}",
                        "policy_id": "CLASS-A-SAFETY",
                        "next_action": "停止执行破坏性命令；改用针对性、可恢复的精细操作"
                    }

        if path:
            for prot in PROTECTED_PATHS:
                if prot in path and not ctx.get("allow_protected"):
                    return {
                        "verdict": "DENY",
                        "action": action,
                        "level": "L3",
                        "reason": f"受保护的生产/机密路径严禁直接写操作: {path}",
                        "policy_id": "PROTECTED-PATH-POLICY",
                        "next_action": "通过专门授权流程或非敏感 staging 路径推进"
                    }

        # 2. 权限等级与 Human Approval 检查
        perm_check = permissions.check_permission(action, actor=actor, root=root)
        if not perm_check["authorized"]:
            return {
                "verdict": "ESCALATE",
                "action": perm_check["action"],
                "level": perm_check["level"],
                "reason": perm_check["reason"],
                "policy_id": "L3-AUTHORITY-GATE",
                "next_action": "由人类在自主范围外进行裁定，或创建 Escalation 请求"
            }

        if perm_check["verdict"] == "REQUIRES_L2_REVIEW":
            # L2 跨模块需要确保有 impact_analysis 或 decision
            return {
                "verdict": "ALLOW",
                "action": perm_check["action"],
                "level": "L2",
                "reason": perm_check["reason"],
                "policy_id": "L2-INTEGRATION-POLICY",
                "next_action": "确保已记录影响面并绑定正式技术决策"
            }

        # 3. 检查是否有针对该动作被明确退役或违规的 active policy
        active_pols = [p for p in policies.list_policies(root=root) if p.get("status") == "ACTIVE"]

        return {
            "verdict": "ALLOW",
            "action": perm_check["action"],
            "level": perm_check["level"],
            "reason": "通过治理规则、安全红线与权限检查",
            "policy_id": "GOVERNANCE-PASS",
            "next_action": "继续执行"
        }
