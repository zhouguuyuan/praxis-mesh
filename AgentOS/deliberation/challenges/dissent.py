"""质疑与争议：**为什么应该这样做**。

⭐ 三者分开（`AgentOS/README.md::§4`）：
- `coop/` 管「怎么一起干活」；
- `deliberation/` 管「该不该这样干、有没有更好的办法」；
- `verification/` 管「最终是不是真的对了」。

一条异议必须给：被质疑对象、现状哪里有问题、证据、以及（最好）可执行替代方案。
`blocking` 级异议未处置 ⇒ 完成门禁拒绝。这条是「不许含糊其辞」的机器化。
"""
from __future__ import annotations

from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now, require_text

SEVERITIES = ("advisory", "blocking")


def add(mission, *, dissent_id: str, target: str, claim: str, evidence: str,
        alternative: str = "", severity: str = "advisory", by: str = "") -> dict:
    mission.require_mutable()
    dissent_id = require_text(dissent_id, "--id")
    if any(row["dissent_id"] == dissent_id for row in mission.dissents):
        raise AgentOSError(f"异议 id {dissent_id} 已存在（⛔ 不静默覆盖）")
    if severity not in SEVERITIES:
        raise AgentOSError(f"异议级别 {severity!r} 不在闭集 {SEVERITIES}")
    row = {"dissent_id": dissent_id, "target": require_text(target, "--target"),
           "claim": require_text(claim, "--claim"),
           "evidence": require_text(evidence, "--evidence"),
           "alternative": str(alternative or ""),
           "severity": severity, "status": "OPEN", "by": str(by or ""),
           "at": now(), "resolution": ""}
    mission.dissents.append(row)
    mission.log(f"dissent {dissent_id} ({severity}) opened", by)
    return row


def resolve(mission, *, dissent_id: str, resolution: str, by: str = "") -> dict:
    mission.require_mutable()
    row = next((d for d in mission.dissents if d["dissent_id"] == dissent_id), None)
    if row is None:
        raise AgentOSError(f"异议 {dissent_id!r} 不存在")
    if row["status"] != "OPEN":
        raise AgentOSError(f"异议 {dissent_id} 已是 {row['status']}（⛔ 不重复处置）")
    row["status"] = "RESOLVED"
    row["resolution"] = require_text(resolution, "--resolution")
    row["resolved_at"] = now()
    row["resolved_by"] = str(by or "")
    mission.log(f"dissent {dissent_id} resolved: {row['resolution']}", by)
    return row
