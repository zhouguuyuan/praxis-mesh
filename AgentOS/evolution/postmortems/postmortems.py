"""复盘：**事故 → 根因链 → 制度/工程改进 → 可执行回归**。

⭐ 用户设计 §9.1：只记录经过的复盘价值很低，因为它没有改变系统行为。
所以本模块的门禁是：
1. 根因链至少一段（「多个 Agent 只完成局部」不是根因，是表象）；
2. 至少一条改进，且**必须指向已存在的治理对象**（政策 / 决策 / 回归案例）——
   ⛔ 不接受的改进是「以后更注意」这类无法验证的句子；
3. 经验（lessons）单独记录，⛔ 不把经验当成「已解决」。

`audit` 对照 `incidents`：已 CLOSED 的事故必须有复盘，每个改进指向的对象必须仍在。
"""
from __future__ import annotations

import os
import re

from AgentOS.core import persistence, transactions
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now, require_text

SCHEMA = "agentos.postmortem/1"
_IMP = re.compile(r"^(POL-[0-9]{4}|AGOS-DEC-[0-9]{4}|REG-[0-9]{4})$")


def _path(root: str, incident_id: str) -> str:
    from AgentOS.core import identity

    incident_id = identity.check_id("INC", incident_id)
    directory = os.path.join(persistence.store_root(root), "evolution", "postmortems")
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, f"{incident_id}.json")


def _resolve_improvement(ref: str, root: str) -> str:
    """改进项必须落到一个真实存在的对象；返回其类型，解析不到则具名拒。"""
    if ref.startswith("POL-"):
        from AgentOS.governance.policies import policies

        policies.get(ref, root)
        return "POLICY"
    if ref.startswith("AGOS-DEC-"):
        from AgentOS.deliberation.decisions import decisions

        decisions.get(ref, root)
        return "DECISION"
    from AgentOS.evolution.regression_cases import regression_cases

    regression_cases.get(ref, root)
    return "REGRESSION_CASE"


def record(*, incident_id: str, timeline, root_cause_chain, improvements, lessons,
           systemic_defects=(), root: str = "", by: str = "") -> dict:
    from AgentOS.evolution import incidents as incident_mod

    incident = incident_mod.get(incident_id, root)
    causes = [require_text(item, "root_cause_chain") for item in root_cause_chain or ()]
    if not causes:
        raise AgentOSError("复盘必须写出根因链（至少一段）；⛔ 表象不得当根因")
    steps = [require_text(item, "timeline") for item in timeline or ()]
    if not steps:
        raise AgentOSError("复盘必须记录时间线（发生了什么，按顺序）")
    refs = [require_text(item, "improvement") for item in improvements or ()]
    if not refs:
        raise AgentOSError("复盘至少要有一条改进，并指向 POL-/AGOS-DEC-/REG- 实体")
    resolved = []
    for ref in refs:
        if not _IMP.fullmatch(ref):
            raise AgentOSError(f"改进项须指向 POL-0001 / AGOS-DEC-0001 / REG-0001，收到 {ref!r}")
        resolved.append({"ref": ref, "kind": _resolve_improvement(ref, root)})
    notes = [require_text(item, "lesson") for item in lessons or ()]
    if not notes:
        raise AgentOSError("复盘必须留下可复用的经验（lessons）")

    row = {"schema": SCHEMA, "incident_id": incident["incident_id"],
           "title": incident.get("title", ""), "timeline": steps,
           "root_cause_chain": causes,
           "systemic_defects": [str(item) for item in systemic_defects or ()],
           "improvements": resolved, "lessons": notes,
           "recorded_at": now(), "recorded_by": by,
           "boundary": "复盘只有配上可失败回归才算完成；lessons 本身不是解决。"}

    def mutate(current: dict):
        if current.get("incident_id") not in (None, incident["incident_id"]):
            raise AgentOSError("复盘文件与事故 id 不符 ⇒ 拒绝覆盖")
        if current.get("timeline"):
            # ⛔ 复盘不得被静默改写：旧版本整体留在 history，按时间线可回溯。
            current.setdefault("history", []).append(
                {key: value for key, value in current.items() if key != "history"})
        current.update(row)
        return current

    persisted, _ = transactions.update(_path(root, incident["incident_id"]), mutate,
                                       default={"schema": SCHEMA})
    return persisted


def get(incident_id: str, root: str = "") -> dict:
    return persistence.read_json(_path(root, incident_id))


def list_postmortems(root: str = "") -> list[dict]:
    directory = os.path.join(persistence.store_root(root), "evolution", "postmortems")
    if not os.path.isdir(directory):
        return []
    return [persistence.read_json(os.path.join(directory, name))
            for name in sorted(os.listdir(directory)) if name.endswith(".json")]


def audit(root: str = "") -> list[dict]:
    """已关闭事故必须有完整复盘；复盘里的改进指向必须仍然可解析。"""
    from AgentOS.evolution import incidents as incident_mod

    gaps = []
    have = {row["incident_id"]: row for row in list_postmortems(root)}
    for incident in incident_mod.list_incidents(root):
        if incident.get("status") != "CLOSED":
            continue
        row = have.get(incident["incident_id"])
        if row is None:
            gaps.append({"kind": "closed-incident-without-postmortem",
                         "incident": incident["incident_id"],
                         "detail": "事故已关闭但没有复盘 ⇒ 经验无法复用"})
            continue
        for item in row.get("improvements") or []:
            try:
                _resolve_improvement(item["ref"], root)
            except (AgentOSError, KeyError) as exc:
                gaps.append({"kind": "improvement-unresolved",
                             "incident": incident["incident_id"], "ref": item.get("ref", ""),
                             "detail": f"改进指向的对象已不可解析：{exc}"})
                continue
            gaps.extend(_regression_improvement_gaps(item, incident, root))
    return gaps


def _regression_improvement_gaps(item: dict, incident: dict, root: str) -> list[dict]:
    """`REG-` 改进必须属于本事故且判据仍然存活；存在性不等于绑定正确。"""
    ref = item.get("ref", "")
    if not ref.startswith("REG-"):
        return []
    from AgentOS.evolution.regression_cases import regression_cases

    gaps = []
    try:
        case = regression_cases.get(ref, root)
        state = regression_cases.status(ref, root)
    except (AgentOSError, KeyError, OSError) as exc:
        return [{"kind": "improvement-unresolved", "incident": incident["incident_id"],
                 "ref": ref, "detail": f"回归案例不可读取：{exc}"}]
    if case.get("incident_id") != incident["incident_id"]:
        gaps.append({"kind": "improvement-wrong-incident",
                     "incident": incident["incident_id"], "ref": ref,
                     "case_incident": case.get("incident_id", ""),
                     "detail": "复盘引用的回归案例属于另一事故"})
    if state.get("status") != "ALIVE":
        gaps.append({"kind": "improvement-not-alive",
                     "incident": incident["incident_id"], "ref": ref,
                     "status": state.get("status", ""),
                     "detail": f"改进依赖的回归判据已失效：{state.get('detail', '')}"})
    return gaps
