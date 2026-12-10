"""治理及协作协议版本演进（Protocol Evolution）系统。

实现参考内容 §3.8 protocol_evolution：
记录工程宪章、治理规则与多 Agent 协作协议的演进历史、修订动机（rationale）
与必须保留的可证伪检查（falsifiable check），确保制度演进透明可追溯。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.protocol_evolution/1"
_ID = re.compile(r"^AGOS-EVL-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "evolution", "protocol_evolution")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, evolution_id: str) -> str:
    if not isinstance(evolution_id, str) or not _ID.fullmatch(evolution_id):
        raise AgentOSError(f"协议演进 id 形如 AGOS-EVL-0001，收到 {evolution_id!r}")
    return os.path.join(_directory(root), f"{evolution_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def record_evolution(*, protocol_name: str, version_from: str, version_to: str,
                     rationale: str, changes_summary: str, falsifiable_check: str,
                     by: str = "", root: str = "") -> dict:
    """记录一次治理或协作协议的演进。"""
    protocol_name = identity.require_text(protocol_name, "protocol_name")
    version_from = identity.require_text(version_from, "version_from")
    version_to = identity.require_text(version_to, "version_to")
    rationale = identity.require_text(rationale, "rationale")
    falsifiable_check = identity.require_text(falsifiable_check, "falsifiable_check")

    directory = _directory(root)
    with _lock(directory):
        serials = [int(name[-9:-5]) for name in os.listdir(directory)
                   if re.fullmatch(r"AGOS-EVL-[0-9]{4}\.json", name)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-EVL 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        evl_id = identity.make_id("EVL", serial)

        row = {
            "schema": SCHEMA,
            "evolution_id": evl_id,
            "protocol_name": protocol_name,
            "version_from": version_from,
            "version_to": version_to,
            "rationale": rationale,
            "changes_summary": str(changes_summary or "").strip(),
            "falsifiable_check": falsifiable_check,
            "recorded_by": by,
            "recorded_at": identity.now()
        }
        persistence.atomic_write_json(_path(root, evl_id), row)
        return row


def get_evolution(evolution_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, evolution_id))


def list_evolutions(*, protocol_name: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-EVL-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if not protocol_name or rec.get("protocol_name") == protocol_name:
                records.append(rec)
    return records
