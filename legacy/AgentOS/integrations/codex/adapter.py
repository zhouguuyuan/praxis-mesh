"""Codex 适配：**能力声明 + 配置编译**，不假设它和 Claude Code 等价。

⭐ 用户设计 §5（DEE）「能力协商」：某个能力在目标客户端不支持时，
必须显式产出 `UNSUPPORTED`（附替代路径），⛔ 不静默丢弃关键能力。

这一层只做两件事：
1. 声明 Codex 侧支持哪些机制（`SUPPORTS`，可被真实探测替换）；
2. 把 canonical 能力清单编译成 `AGENTS.md` 追加段（纯文本，无 Hook/Skill 运行时）。
"""
from __future__ import annotations

TARGET = "codex"

#: ⚠️ 这是**声明**不是探测结果：本仓没有 Codex 运行时，故一律标注 `DECLARED`。
#: 真实可用性必须由使用该客户端的会话取证后改写（⛔ 不得由本模块自证）。
SUPPORTS = {
    "agents_md": True,
    "claude_md": False,
    "hooks": False,
    "skills": False,
    "subagents": False,
    "instruction_import": False,
    "mcp": True,
}
CAPABILITY_STATE = "DECLARED"


def negotiate(required) -> dict:
    """`required` = 能力名序列；返回 supported / unsupported（含替代建议）。"""
    supported, unsupported = [], []
    for feature in required or ():
        feature = str(feature).strip()
        if not feature:
            continue
        if SUPPORTS.get(feature):
            supported.append(feature)
        else:
            unsupported.append({
                "feature": feature,
                "reason": f"codex 适配层声明不支持 {feature}",
                "alternative": _alternative(feature)})
    return {"target": TARGET, "state": CAPABILITY_STATE,
            "supported": supported, "unsupported": unsupported}


def _alternative(feature: str) -> str:
    return {
        "hooks": "改用 AgentOS CLI 的显式校验命令（agentos verify/finalize），由 CI 触发",
        "skills": "把流程写入 AGENTS.md 的可检索章节，或由 AgentOS CLI 提供等价子命令",
        "subagents": "由会话自行串行执行，或改用支持独立上下文的客户端",
        "claude_md": "使用 AGENTS.md 作为唯一入口（本仓已如此）",
        "instruction_import": "在 AGENTS.md 内直接给出权威文件路径清单",
    }.get(feature, "在目标客户端手工确认等价机制后再启用")


def compile_addendum(capabilities) -> str:
    """canonical 能力 → `AGENTS.md` 追加段；⛔ 不覆盖既有正文（调用方决定落点）。"""
    lines = ["", "## AgentOS 能力清单（由 environment compiler 生成）", ""]
    for row in capabilities or ():
        name = row.get("name") or row.get("skill_id") or "?"
        purpose = (row.get("purpose") or row.get("description") or "").strip()
        requires = row.get("requires") or ()
        verdict = negotiate(requires)
        status = "SUPPORTED" if not verdict["unsupported"] else "UNSUPPORTED"
        lines.append(f"- `{name}`（{status}）：{purpose}")
        for item in verdict["unsupported"]:
            lines.append(f"  - ⛔ {item['feature']}：{item['alternative']}")
    lines.append("")
    lines.append("> 本段由 AgentOS 编译生成；改动请改 canonical 能力登记后重编译。")
    return "\n".join(lines)
