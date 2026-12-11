"""变更提案：**质疑 → 可检验假设 → 替代方案 → 影响面 → 正式决策**。

⭐ 与 `challenges/dissent.py` 的分工：异议是对现有对象的反对（必须有证据与替代）；
提案是把质疑推进成**可评审的变更方案**，最终必须落到一条已接受的
`deliberation/decisions/` 记录——⛔ 提案自己不能批准自己，⛔ 也不实施变更。

⭐ 与 `knowledge/` 的分工：知识库只检索历史；这里保存「现在要改什么、还有哪些方案」。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import events, identity, persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.deliberation.decisions import decisions as decision_mod

STATUSES = ("PROPOSED", "ACCEPTED", "REJECTED", "SUPERSEDED")
IMPACT_KINDS = ("FILE", "MODULE", "CONTRACT", "PERMISSION", "DATA")
_ID = re.compile(r"^AGOS-PRP-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "proposals")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, proposal_id: str) -> str:
    if not isinstance(proposal_id, str) or not _ID.fullmatch(proposal_id):
        raise AgentOSError(f"提案 id 形如 AGOS-PRP-0001，收到 {proposal_id!r}")
    return os.path.join(_directory(root), f"{proposal_id}.json")


def _lock(path: str):
    handle = open(path + ".lock", "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def _impact(items) -> list[dict]:
    """`KIND:value`；值不得为空。⛔ 不把「影响面」记成一句空话。"""
    rows = []
    for item in items or ():
        text = identity.require_text(item, "impact")
        kind, _, value = text.partition(":")
        kind, value = kind.strip().upper(), value.strip()
        if kind not in IMPACT_KINDS or not value:
            raise AgentOSError(f"影响面须为 {'/'.join(IMPACT_KINDS)}:<取值>，收到 {text!r}")
        rows.append({"kind": kind, "value": value})
    return rows


def propose(*, problem: str, hypothesis: str, target: str, alternatives, impact,
            evidence: str, single_option_reason: str = "", mission_id: str = "",
            root: str = "", by: str = "") -> dict:
    problem = identity.require_text(problem, "problem")
    hypothesis = identity.require_text(hypothesis, "hypothesis")
    target = identity.require_text(target, "target")
    evidence = identity.require_text(evidence, "evidence")
    options = [identity.require_text(option, "alternative") for option in alternatives or ()]
    if len(options) < 2 and not single_option_reason.strip():
        raise AgentOSError("提案必须比较 ≥2 个方案，或写明 single_option_reason（为什么只有一条路）")
    impacts = _impact(impact)
    if not impacts:
        raise AgentOSError("提案必须登记影响面（文件 / 模块 / 契约 / 权限 / 数据）")
    directory = _directory(root)
    with _lock(os.path.join(directory, ".ids")):
        serials = [int(name[-9:-5]) for name in os.listdir(directory)
                   if re.fullmatch(r"AGOS-PRP-[0-9]{4}\.json", name)]
        # ⛔ ID 永不复用：删掉最后一条记录也不得让编号回退（高水位单调）。
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-PRP 编号已用尽；需登记新的 ID 命名空间容量")
        persistence.set_id_highwater(directory, serial)
        proposal_id = identity.make_id("PRP", serial)
        row = {"schema": "agentos.proposal/1", "proposal_id": proposal_id,
               "mission_id": mission_id, "problem": problem, "hypothesis": hypothesis,
               "target": target, "alternatives": options,
               "single_option_reason": single_option_reason, "impact": impacts,
               "evidence": evidence, "status": "PROPOSED", "decision_id": "",
               "outcome": "", "history": []}
        events.append(row, "created", by)
        persistence.atomic_write_json(_path(root, proposal_id), row)
        return row


def get(proposal_id: str, root: str = "") -> dict:
    return persistence.read_json(_path(root, proposal_id))


def list_proposals(root: str = "") -> list[dict]:
    directory = _directory(root)
    return [persistence.read_json(os.path.join(directory, name))
            for name in sorted(os.listdir(directory))
            if re.fullmatch(r"AGOS-PRP-[0-9]{4}\.json", name)]


def accept(proposal_id: str, *, decision_id: str, root: str = "", by: str = "") -> dict:
    """只有**已接受、且针对本提案同一目标**的正式决策能推进提案。⛔ 提案不自批，⛔ 也不蹭别的决策。"""
    decision = decision_mod.get(decision_id, root)          # 不存在则抛
    if decision.get("status") != "ACCEPTED":
        raise AgentOSError(f"决策 {decision_id} 状态 {decision.get('status')!r} ≠ ACCEPTED"
                           " ⇒ 提案不得据此接受")
    path = _path(root, proposal_id)
    with _lock(path):
        row = persistence.read_json(path)
        if row["status"] != "PROPOSED":
            raise AgentOSError(f"提案 {proposal_id} 当前 {row['status']}，只有 PROPOSED 可接受")
        # ⭐ 「存在一条 ACCEPTED 决策」不等于「这条提案被批准」：目标与 Mission 必须同一口径。
        if (decision.get("target") or "") != (row.get("target") or ""):
            raise AgentOSError(
                f"决策 {decision_id} 批准的是 target={decision.get('target')!r}，"
                f"而提案 {proposal_id} 的 target={row.get('target')!r} ⇒ ⛔ 不得跨目标绑定；"
                "先针对本提案目标走正式决策")
        if ((decision.get("mission_id") or "") and (row.get("mission_id") or "")
                and decision["mission_id"] != row["mission_id"]):
            raise AgentOSError(
                f"决策 {decision_id} 属于 Mission {decision.get('mission_id')!r}，"
                f"提案 {proposal_id} 属于 {row.get('mission_id')!r} ⇒ ⛔ 不得跨 Mission 绑定")
        row["status"] = "ACCEPTED"
        row["decision_id"] = decision_id
        events.append(row, f"ACCEPTED by decision {decision_id}", by)
        persistence.atomic_write_json(path, row)
        return row


def reject(proposal_id: str, *, reason: str, root: str = "", by: str = "") -> dict:
    reason = identity.require_text(reason, "--reason")
    path = _path(root, proposal_id)
    with _lock(path):
        row = persistence.read_json(path)
        if row["status"] != "PROPOSED":
            raise AgentOSError(f"提案 {proposal_id} 当前 {row['status']}，只有 PROPOSED 可拒绝")
        row["status"] = "REJECTED"
        row["outcome"] = reason
        events.append(row, f"REJECTED: {reason}", by)
        persistence.atomic_write_json(path, row)
        return row


def supersede(old_id: str, new_id: str, *, reason: str, root: str = "", by: str = "") -> None:
    """被取代的提案逐字保留，只改状态并记录指向（划去不删）。"""
    reason = identity.require_text(reason, "--reason")
    if old_id == new_id:
        raise AgentOSError("不能用提案取代它自己")
    get(new_id, root)
    path = _path(root, old_id)
    with _lock(path):
        row = persistence.read_json(path)
        if row["status"] in ("SUPERSEDED", "REJECTED"):
            raise AgentOSError(f"提案 {old_id} 已是 {row['status']}，不可再取代")
        row["status"] = "SUPERSEDED"
        row["superseded_by"] = new_id
        row["outcome"] = reason
        events.append(row, f"SUPERSEDED by {new_id}: {reason}", by)
        persistence.atomic_write_json(path, row)
