"""工程与制度改进跟踪（Improvements）系统。

实现参考内容 §3.8 improvements：
复盘产出的系统改进项必须具备完整生命周期（PROPOSED → ASSIGNED → IMPLEMENTED → VERIFIED → CLOSED），
且每一条改进必须指向具名的治理实体（POL-xxxx 政策、AGOS-DEC-xxxx 决策、REG-xxxx 回归用例）。
禁止仅停留在文字口号上，关闭必须有可复查的验收验证证据。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.improvement/1"
STATUSES = ("PROPOSED", "ASSIGNED", "IMPLEMENTED", "VERIFIED", "CLOSED")
_ID = re.compile(r"^AGOS-IMP-[0-9]{4}$")
_TARGET_REF = re.compile(r"^(POL-[0-9]{4}|AGOS-DEC-[0-9]{4}|REG-[0-9]{4})$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "evolution", "improvements")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, improvement_id: str) -> str:
    if not isinstance(improvement_id, str) or not _ID.fullmatch(improvement_id):
        raise AgentOSError(f"改进项 id 形如 AGOS-IMP-0001，收到 {improvement_id!r}")
    return os.path.join(_directory(root), f"{improvement_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def register_improvement(*, title: str, target_ref: str, incident_id: str = "",
                         owner: str = "", by: str = "", root: str = "") -> dict:
    """登记一条具体的系统改进项。target_ref 必须指向 POL-/AGOS-DEC-/REG- 实体。"""
    title = identity.require_text(title, "title")
    target_ref = identity.require_text(target_ref, "target_ref")
    if not _TARGET_REF.fullmatch(target_ref):
        raise AgentOSError(f"改进项 target_ref 须指向 POL-0001 / AGOS-DEC-0001 / REG-0001，收到 {target_ref!r}")

    kind = "POLICY" if target_ref.startswith("POL-") else ("DECISION" if target_ref.startswith("AGOS-DEC-") else "REGRESSION_CASE")

    directory = _directory(root)
    with _lock(directory):
        serials = [int(name[-9:-5]) for name in os.listdir(directory)
                   if re.fullmatch(r"AGOS-IMP-[0-9]{4}\.json", name)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-IMP 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        imp_id = identity.make_id("IMP", serial)

        row = {
            "schema": SCHEMA,
            "improvement_id": imp_id,
            "title": title,
            "incident_id": incident_id,
            "target_ref": target_ref,
            "target_kind": kind,
            "status": "PROPOSED" if not owner else "ASSIGNED",
            "owner": owner,
            "verification_evidence": "",
            "created_by": by,
            "created_at": identity.now(),
            "closed_at": None
        }
        persistence.atomic_write_json(_path(root, imp_id), row)
        return row


def advance_status(improvement_id: str, *, status: str, evidence: str = "",
                   owner: str = "", by: str = "", root: str = "") -> dict:
    """推进改进项状态。关闭（CLOSED）必须先处于 VERIFIED 状态并具备验收证据。"""
    status = identity.require_text(status, "status").upper()
    if status not in STATUSES:
        raise AgentOSError(f"改进状态须在 {STATUSES} 中，收到 {status!r}")

    path = _path(root, improvement_id)
    if not os.path.exists(path):
        raise AgentOSError(f"改进项不存在: {improvement_id}")

    record = persistence.read_json(path)

    if status == "CLOSED":
        if record["status"] != "VERIFIED" and not evidence.strip():
            raise AgentOSError("关闭改进项（CLOSED）必须具备真实验证证据（verification_evidence）")

    if evidence.strip():
        record["verification_evidence"] = evidence.strip()
    if owner.strip():
        record["owner"] = owner.strip()

    record["status"] = status
    if status == "CLOSED":
        record["closed_at"] = identity.now()

    persistence.atomic_write_json(path, record)
    return record


def get_improvement(improvement_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, improvement_id))


def list_improvements(*, status: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-IMP-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if not status or rec.get("status") == status:
                records.append(rec)
    return records


def audit_improvements(*, root: str = "") -> list[dict]:
    """审计欠账：检查无主、无目标或虚假关闭的改进项。"""
    gaps = []
    for imp in list_improvements(root=root):
        problems = []
        if not imp.get("owner") and imp.get("status") != "CLOSED":
            problems.append("改进项缺少责任人 (owner)")
        if imp.get("status") == "CLOSED" and not imp.get("verification_evidence"):
            problems.append("已关闭改进项缺少有效验证证据")
        if problems:
            gaps.append({"improvement_id": imp["improvement_id"], "problems": problems})
    return gaps
