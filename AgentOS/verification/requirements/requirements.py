"""需求追溯：每条要求必须有来源、有验收、有证据路径。

⭐ 反向也要查：**验收项同样必须有需求来源**——否则「验收了一条没人要求的东西」也能算完成。
⛔ 本模块不判断需求是否被用户批准；来源只记出处（CAP source ID / 文件锚点 / 用户原话位置），
批准与否仍走 CAP 与人工决策。
"""
from __future__ import annotations

from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now, require_text


def rows(mission) -> list[dict]:
    return mission.data.setdefault("requirements", [])


def add(mission, *, requirement_id: str, statement: str, source: str,
        acceptance_ids=(), by: str = "") -> dict:
    mission.require_mutable()
    requirement_id = require_text(requirement_id, "--id")
    if any(row["requirement_id"] == requirement_id for row in rows(mission)):
        raise AgentOSError(f"需求 {requirement_id} 已存在（⛔ 不静默覆盖）")
    known = {item["id"] for item in mission.data.get("acceptance") or ()}
    links = tuple(dict.fromkeys(str(value).strip() for value in acceptance_ids if str(value).strip()))
    unknown = sorted(set(links) - known)
    if unknown:
        raise AgentOSError(f"需求引用了不存在的验收项：{unknown}（现有 {sorted(known)}）")
    row = {"requirement_id": requirement_id,
           "statement": require_text(statement, "statement"),
           "source": require_text(source, "source"),
           "acceptance": list(links), "added_at": now(), "by": str(by or "")}
    rows(mission).append(row)
    mission.log(f"requirement {requirement_id} added", by)
    return row


def amend(mission, *, requirement_id: str, reason: str, statement: str = "",
          source: str = "", acceptance_ids=None, by: str = "") -> dict:
    """补齐/更正需求映射；⛔ 不删除旧值，原文与原因留在 `history`。

    存在的意义：`requirement-no-acceptance` 是 finalize 的阻断缺口，
    没有 amend 时漏写一次 `--acceptance` 就永远无法修复（不可满足的门 = 缺陷）。
    """
    mission.require_mutable()
    requirement_id = require_text(requirement_id, "--id")
    reason = require_text(reason, "--reason")
    row = next((item for item in rows(mission)
                if item["requirement_id"] == requirement_id), None)
    if row is None:
        raise AgentOSError(f"需求 {requirement_id} 不存在；新增请用 add")
    history = row.setdefault("history", [])
    history.append({"at": now(), "by": str(by or ""), "reason": reason,
                    **{key: row.get(key) for key in
                       ("statement", "source", "acceptance")}})
    if statement.strip():
        row["statement"] = require_text(statement, "statement")
    if source.strip():
        row["source"] = require_text(source, "source")
    if acceptance_ids is not None:
        known = {item["id"] for item in mission.data.get("acceptance") or ()}
        links = tuple(dict.fromkeys(str(value).strip() for value in acceptance_ids
                                    if str(value).strip()))
        unknown = sorted(set(links) - known)
        if unknown:
            raise AgentOSError(f"需求引用了不存在的验收项：{unknown}（现有 {sorted(known)}）")
        row["acceptance"] = list(links)
    row["amended_at"] = now()
    mission.log(f"requirement {requirement_id} amended: {reason}", by)
    return row


def gaps(mission) -> list[dict]:
    """结构化缺口：需求无来源 / 需求无验收 / 验收项无需求来源。"""
    out: list[dict] = []
    known = {item["id"] for item in mission.data.get("acceptance") or ()}
    covered_by_requirement: set[str] = set()
    for row in rows(mission):
        rid = row.get("requirement_id", "")
        if not str(row.get("source") or "").strip():
            out.append({"kind": "requirement-no-source", "requirement": rid,
                        "detail": f"需求 {rid} 没有来源锚点 ⇒ 无法判断它是不是真要求"})
        links = set(row.get("acceptance") or ())
        if not links:
            out.append({"kind": "requirement-no-acceptance", "requirement": rid,
                        "detail": f"需求 {rid} 没有映射到任何验收项"})
        missing = sorted(links - known)
        if missing:
            out.append({"kind": "requirement-unknown-acceptance", "requirement": rid,
                        "acceptance": missing,
                        "detail": f"需求 {rid} 指向不存在的验收项 {missing}"})
        covered_by_requirement.update(links)
    for item in mission.data.get("acceptance") or ():
        if item["id"] not in covered_by_requirement:
            out.append({"kind": "acceptance-unmapped-to-requirement", "acceptance": item["id"],
                        "detail": f"验收项 {item['id']} 没有需求来源 ⇒ 可能验的是没人要求的东西"})
    return out
