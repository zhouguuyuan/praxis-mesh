"""正式技术决策：质疑 → 假设 → 替代方案 → 影响 → 决策（可被后续决策取代）。

⭐ 分级（用户设计 §4.2）：
  L1 局部修复 —— 自主实施，记一笔即可
  L2 跨模块   —— 必须有影响面与替代方案
  L3 核心定义 —— 改验证哲学 / 生产权限 / 真钱行为 ⇒ **必须有人类批准记录**

⛔ 本模块不执行变更；它只保证「为什么这样改」可追溯、可反驳、可回退。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

LEVELS = ("L1", "L2", "L3")
STATUSES = ("PROPOSED", "ACCEPTED", "REJECTED", "SUPERSEDED")
_ID = re.compile(r"^AGOS-DEC-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "decisions")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, decision_id: str) -> str:
    if not isinstance(decision_id, str) or not _ID.fullmatch(decision_id):
        raise AgentOSError(f"决策 id 形如 AGOS-DEC-0001，收到 {decision_id!r}")
    return os.path.join(_directory(root), f"{decision_id}.json")


def _lock(path: str):
    handle = open(path + ".lock", "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def propose(*, question: str, target: str, change_level: str, alternatives,
            impact, evidence: str, single_option_reason: str = "",
            mission_id: str = "", root: str = "", by: str = "") -> dict:
    """登记一条决策提案；L2/L3 必须有替代方案或明确说明为何只有一条路。"""
    if change_level not in LEVELS:
        raise AgentOSError(f"变更级别 {change_level!r} 不在闭集 {LEVELS}")
    question = identity.require_text(question, "question")
    target = identity.require_text(target, "target")
    evidence = identity.require_text(evidence, "evidence")
    options = [identity.require_text(option, "alternative") for option in alternatives or ()]
    impacts = [identity.require_text(item, "impact") for item in impact or ()]
    if change_level in ("L2", "L3"):
        if len(options) < 2 and not single_option_reason.strip():
            raise AgentOSError("L2/L3 决策必须比较 ≥2 个方案，或写明 single_option_reason")
        if not impacts:
            raise AgentOSError("L2/L3 决策必须登记影响面（文件 / 契约 / 权限）")
    directory = _directory(root)
    with _lock(os.path.join(directory, ".ids")):
        serials = [int(name[-9:-5]) for name in os.listdir(directory)
                   if re.fullmatch(r"AGOS-DEC-[0-9]{4}\.json", name)]
        # ⛔ ID 永不复用：删掉最后一条记录也不得让编号回退（高水位单调）。
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-DEC 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        decision_id = identity.make_id("DEC", serial)
        row = {"decision_id": decision_id, "mission_id": mission_id,
               "question": question, "target": target, "change_level": change_level,
               "alternatives": options, "single_option_reason": single_option_reason,
               "impact": impacts, "evidence": evidence,
               "status": "PROPOSED", "decided_by": "",
               "human_approval": None, "superseded_by": "", "history": []}
        persistence.atomic_write_json(_path(root, decision_id), row)
        return row


def accept(decision_id: str, *, rationale: str, decided_by: str,
           human_approval: str = "", root: str = "", ) -> dict:
    path = _path(root, decision_id)
    with _lock(path):
        row = persistence.read_json(path)
        if row["status"] != "PROPOSED":
            raise AgentOSError(f"{decision_id} 当前 {row['status']}，只有 PROPOSED 可接受")
        rationale = identity.require_text(rationale, "rationale")
        decided_by = identity.require_text(decided_by, "decided_by")
        if row["change_level"] == "L3" and not human_approval.strip():
            raise AgentOSError(
                f"{decision_id} 是 L3（核心定义 / 真钱行为）⇒ 必须记录人类批准 --human-approval")
        row["status"] = "ACCEPTED"
        row["rationale"] = rationale
        row["decided_by"] = decided_by
        if row["change_level"] == "L3":
            row["human_approval"] = {"approved_by": human_approval.strip(),
                                     "at": identity.now()}
        row["history"].append({"event": "accepted", "rationale": rationale,
                               "by": decided_by, "at": identity.now()})
        persistence.atomic_write_json(path, row)
        return row


def reject(decision_id: str, *, reason: str, by: str = "", root: str = "") -> dict:
    path = _path(root, decision_id)
    with _lock(path):
        row = persistence.read_json(path)
        if row["status"] != "PROPOSED":
            raise AgentOSError(f"{decision_id} 当前 {row['status']}，只有 PROPOSED 可拒绝")
        row["status"] = "REJECTED"
        row["rejected_reason"] = identity.require_text(reason, "reason")
        row["history"].append({"event": "rejected", "reason": row["rejected_reason"],
                               "by": by, "at": identity.now()})
        persistence.atomic_write_json(path, row)
        return row


def supersede(old_id: str, new_id: str, *, reason: str, root: str = "") -> None:
    """新决策取代旧决策：旧记录逐字保留，只标 `SUPERSEDED`。"""
    old_path, new_path = _path(root, old_id), _path(root, new_id)
    with _lock(old_path):
        old = persistence.read_json(old_path)
        new = persistence.read_json(new_path)
        if old["status"] != "ACCEPTED":
            raise AgentOSError(f"只有 ACCEPTED 决策可被取代，{old_id} 是 {old['status']}")
        if new["status"] != "ACCEPTED":
            raise AgentOSError(f"取代者 {new_id} 必须先 ACCEPTED")
        old["status"] = "SUPERSEDED"
        old["superseded_by"] = new_id
        old["superseded_reason"] = identity.require_text(reason, "reason")
        old["history"].append({"event": f"superseded by {new_id}",
                               "reason": old["superseded_reason"], "at": identity.now()})
        persistence.atomic_write_json(old_path, old)


def get(decision_id: str, root: str = "") -> dict:
    return persistence.read_json(_path(root, decision_id))


def list_decisions(root: str = "") -> list[dict]:
    directory = os.path.join(persistence.store_root(root), "decisions")
    if not os.path.isdir(directory):
        return []
    return [persistence.read_json(os.path.join(directory, name))
            for name in sorted(os.listdir(directory))
            if re.fullmatch(r"AGOS-DEC-[0-9]{4}\.json", name)]
