"""能力使用分析：**有没有人真的用它**——只看遥测，⛔ 不猜。

⭐ 用户设计 §5.3：准入要检查成本；持续演进还要检查收益。
本模块用 `observability/telemetry` 的命令记录粗略统计各能力被引用次数。

⚠️ 口径限制（必须随读数一起说）：遥测只覆盖**经过 agentos CLI 的调用**；
Skill 被模型直接执行不会留痕。因此 `usage=0` 只能说明「CLI 侧没有引用」，
⛔ 不能推断「没人用」——那种结论需要客户端会话取证。
"""
from __future__ import annotations

from AgentOS.environment.skills import skill_registry
from AgentOS.observability import telemetry

SCHEMA = "agentos.capability-usage/1"


def analyze(store_root: str = "", *, limit: int = 500) -> dict:
    rows = telemetry.tail(store_root, limit=limit)
    commands = " ".join(str(row.get("command") or "") for row in rows)
    usage = []
    for item in skill_registry.specs():
        name = str(item.get("name") or "")
        count = commands.count(name) if name else 0
        usage.append({"skill": name, "cli_mentions": count,
                      "usage_state": "UNKNOWN" if not rows else (
                          "MENTIONED" if count else "NOT_MENTIONED")})
    return {"schema": SCHEMA, "telemetry_rows": len(rows), "usage": usage,
            "status": "NO_TELEMETRY" if not rows else "SAMPLED",
            "boundary": ("只覆盖经过 agentos CLI 的调用；Skill 被直接执行不会留痕。"
                         "⛔ `NOT_MENTIONED` 不等于「没人用」。")}
