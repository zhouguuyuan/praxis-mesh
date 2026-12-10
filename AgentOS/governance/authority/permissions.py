"""权限等级与越权判断系统。

实现参考内容 P0 §4.2 与 §3.1 authority：
- L1（LOCAL）：局部实现/单测/内部优化，Agent 自主实施（SOLO）；
- L2（CROSS_MODULE）：跨模块契约、Edge 修订，需影响审查并绑定 ACCEPTED 决策；
- L3（CORE_OR_LIVE）：真钱上线/资金/改红线/物理删除/部署，必须人类批准（HUMAN_APPROVAL）。
"""
from __future__ import annotations

from typing import Literal
from AgentOS.core.errors import AgentOSError
from AgentOS.governance.autonomy import scope

AUTHORITY_LEVELS = ("L1", "L2", "L3")
LEVEL_NAMES = {
    "L1": "LOCAL_AUTONOMOUS",
    "L2": "CROSS_MODULE_REVIEW",
    "L3": "HUMAN_APPROVAL_REQUIRED"
}

# 动作到权限等级的映射
ACTION_LEVEL_MAP: dict[str, str] = {
    # L1: SOLO
    "write_code": "L1",
    "run_tests": "L1",
    "choose_design": "L1",
    "write_doc": "L1",
    "open_dissent": "L1",
    "refuse_goal": "L1",
    "unblock": "L1",
    "resolve_unknown": "L1",
    "ship_incomplete": "L1",
    "investigate": "L1",
    "execute_subtask": "L1",

    # L2: CROSS_MODULE
    "revise_contract": "L2",
    "add_edge": "L2",
    "change_schema": "L2",
    "update_interface": "L2",
    "cross_module_refactor": "L2",

    # L3: HUMAN_APPROVAL
    "spend": "L3",
    "go_live": "L3",
    "deploy": "L3",
    "change_red_line": "L3",
    "commit": "L3",
    "delete_branch": "L3",
    "physical_move": "L3",
    "live_trade": "L3",
    "delete_uncommitted": "L3"
}


def classify_level(action: str) -> dict:
    """获取指定动作的权限等级。未登记的默认归入 L3（fail-closed 安全闭合）。"""
    canonical_key = scope._key(action)
    # 先查本表
    for key, lvl in ACTION_LEVEL_MAP.items():
        if scope._key(key) == canonical_key:
            return {
                "action": key,
                "level": lvl,
                "level_name": LEVEL_NAMES[lvl],
                "requires_approval": (lvl == "L3")
            }
    # 查 autonomy scope 表
    scope_verdict = scope.decide(action)
    if scope_verdict["verdict"] == "ESCALATE":
        lvl = "L3"
    elif scope_verdict["verdict"] == "SOLO":
        lvl = "L1"
    else:
        lvl = "L3"  # UNKNOWN 默认按最严格 L3 处理

    return {
        "action": str(action).strip(),
        "level": lvl,
        "level_name": LEVEL_NAMES[lvl],
        "requires_approval": (lvl == "L3"),
        "why": scope_verdict.get("why", "未知动作默认按最高安全级别限制")
    }


def check_permission(action: str, *, actor: str = "", root: str = "") -> dict:
    """检查当前操作者对该动作是否拥有权限。
    L1: 始终 ALLOW；
    L2: 检查是否有绑定的影响审查或决策；
    L3: 检查是否有有效的 Human Approval Token。
    """
    from AgentOS.governance.authority import approval

    classification = classify_level(action)
    level = classification["level"]
    action_name = classification["action"]

    if level == "L1":
        return {
            "action": action_name,
            "level": level,
            "authorized": True,
            "verdict": "ALLOW",
            "reason": "L1 动作在 Agent 自主裁量范围内（SOLO）"
        }

    if level == "L2":
        return {
            "action": action_name,
            "level": level,
            "authorized": True,
            "verdict": "REQUIRES_L2_REVIEW",
            "reason": "L2 动作需伴随影响面审查与正式决策绑定"
        }

    # L3: 必须有经过验证的 approval
    app_record = approval.verify_approval(action_name, root=root)
    if app_record.get("valid"):
        return {
            "action": action_name,
            "level": level,
            "authorized": True,
            "verdict": "ALLOW",
            "approval_id": app_record.get("approval_id"),
            "approver": app_record.get("approver"),
            "reason": f"L3 动作已获人类有效授权: {app_record.get('approval_id')}"
        }

    return {
        "action": action_name,
        "level": level,
        "authorized": False,
        "verdict": "DENY_OR_ESCALATE",
        "reason": f"L3 动作缺乏人类显式授权 Token ({app_record.get('reason', '无批准记录')})，必须上抛由人裁定"
    }
