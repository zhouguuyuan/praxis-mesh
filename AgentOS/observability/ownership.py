"""Mission 的问责 owner 是否仍有活会话持有：只读观测，⛔ 不改状态、不认领、不交接。

⭐ 为什么需要：`missions/` 保证「每个 Mission 恰有一个 owner」，但记录里的 owner 名字
**可以在主人已经退出之后继续存在**。名字还在 ≠ 有人在负责。这条读数把两者分开。

⛔ 判活口径不在本模块：活会话集合由 `integrations/coop/sessions.py` 从 coop 现读。
本模块只做纯映射，拿不到集合时一律 `UNKNOWN`，⛔ 不把「不知道」印成 `ORPHAN`。
"""
from __future__ import annotations

from AgentOS.core import identity

ALIVE = "ALIVE"
ORPHAN = "ORPHAN"
UNOWNED = "UNOWNED"
UNKNOWN = "UNKNOWN"

_PREFIX = identity.AGENT_PREFIX
_MIN_PREFIX = identity.MIN_SESSION_PREFIX


def owner_liveness(mission_data, live_ids, *, available: bool = True,
                   note: str = "") -> dict:
    """`{status, agent, session, reason, next}`；`next` 是给人看的下一步，不是自动动作。"""
    owner = (mission_data or {}).get("owner") or {}
    agent = str(owner.get("agent") or "").strip()
    if not agent:
        return {"status": UNOWNED, "agent": "", "session": "",
                "reason": "Mission 没有 owner.agent ⇒ 无人负责",
                "next": "agentos claim <MISSION_ID> --agent <你的会话>"}
    if not available:
        return {"status": UNKNOWN, "agent": agent, "session": "",
                "reason": note or "拿不到 coop 会话判活能力 ⇒ 存活未知",
                "next": "在有 coop 会话池的仓库里重跑，或按下一条核对主人是否还在"}
    if not agent.startswith(_PREFIX):
        # `AGENTOS_AGENT` 可以是任意名字，映射不到 coop 会话 ⇒ 不猜
        return {"status": UNKNOWN, "agent": agent, "session": "",
                "reason": f"{agent} 不是 `{_PREFIX}<uuid>` 形式，无法映射到 coop 会话",
                "next": "按登记的方式核对主人是否还在"}
    session = agent[len(_PREFIX):].strip()
    # ⚠️ 口径实测（2026-10-27）：Mission 里记的可能是 `claude-code:679ba2f1`（8 位短号），
    # 而 coop 会话目录是完整 uuid ⇒ 直接相等比较会把活着的 owner 判成 ORPHAN（假阳性，
    # 会把人引去接手一个有人管着的 Mission）。故按**唯一前缀**匹配，且要求前缀足够长。
    if not session:
        return {"status": UNKNOWN, "agent": agent, "session": "",
                "reason": f"{agent} 的会话段为空", "next": "核对 owner.agent 的登记方式"}
    if len(session) < _MIN_PREFIX:
        return {"status": UNKNOWN, "agent": agent, "session": session,
                "reason": f"会话段 {session!r} 短于 {_MIN_PREFIX} 字符，前缀匹配会歧义",
                "next": "按完整会话 id 登记 owner.agent"}
    # 唯一解由「活会话集合 + 前缀相容」共同给出；单一实现见 `core.identity.agent_matches`。
    matches = sorted({sid for sid in live_ids
                      if identity.agent_matches(agent, f"{_PREFIX}{sid}")})
    if len(matches) == 1:
        return {"status": ALIVE, "agent": agent, "session": matches[0],
                "reason": "owner 会话名片仍在 TTL 内", "next": ""}
    if len(matches) > 1:
        return {"status": UNKNOWN, "agent": agent, "session": session,
                "reason": f"短号 {session!r} 同时匹配 {len(matches)} 个活会话 ⇒ 无法判定是谁",
                "next": "按完整会话 id 登记 owner.agent"}
    return {"status": ORPHAN, "agent": agent, "session": session,
            "reason": "owner 会话名片不存在或已超 TTL ⇒ 记录还在，人已不在",
            "next": "agentos handoff <MISSION_ID> --to <你的会话>   # 显式接手，⛔ 不静默改写 owner"}
