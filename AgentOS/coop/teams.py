"""协作编组与协同团队（Teams）管理模块。

实现参考内容 §3.5 teams：
管理面向特定 Mission 或综合攻坚任务的 Agent 协作团队，记录组建、成员角色分配、
团队生命周期（FORMING, ACTIVE, DISBANDED）及协调者（coordinator）。
"""
from __future__ import annotations

import fcntl
import os
import re

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.team/1"
STATUSES = ("FORMING", "ACTIVE", "DISBANDED")
_ID = re.compile(r"^AGOS-TEM-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "coop", "teams")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, team_id: str) -> str:
    if not isinstance(team_id, str) or not _ID.fullmatch(team_id):
        raise AgentOSError(f"Team id 形如 AGOS-TEM-0001，收到 {team_id!r}")
    return os.path.join(_directory(root), f"{team_id}.json")


def _lock(directory: str):
    handle = open(os.path.join(directory, ".lock"), "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def create_team(*, name: str, mission_id: str, coordinator: str,
                members: list[dict] | None = None, root: str = "") -> dict:
    """组建一个面向使命/工程攻坚的协作团队。"""
    name = identity.require_text(name, "team_name")
    mission_id = identity.check_id("MIS", mission_id)
    coordinator = identity.require_text(coordinator, "coordinator")

    directory = _directory(root)
    with _lock(directory):
        serials = [int(n[-9:-5]) for n in os.listdir(directory)
                   if re.fullmatch(r"AGOS-TEM-[0-9]{4}\.json", n)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-TEM 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        tem_id = identity.make_id("TEM", serial)

        cleaned_members = []
        for m in (members or []):
            if isinstance(m, dict) and "agent_id" in m:
                cleaned_members.append({
                    "agent_id": str(m["agent_id"]).strip(),
                    "role": str(m.get("role", "DOMAIN_ENGINEER")).strip(),
                    "joined_at": m.get("joined_at", identity.now())
                })

        row = {
            "schema": SCHEMA,
            "team_id": tem_id,
            "name": name,
            "mission_id": mission_id,
            "coordinator": coordinator,
            "status": "ACTIVE",
            "members": cleaned_members,
            "created_at": identity.now(),
            "updated_at": identity.now(),
            "disbanded_at": None,
            "disband_reason": None,
        }
        persistence.atomic_write_json(_path(root, tem_id), row)
        return row


def get_team(team_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, team_id))


def list_teams(*, mission_id: str = "", status: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-TEM-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if mission_id and rec.get("mission_id") != mission_id:
                continue
            if status and rec.get("status") != status:
                continue
            records.append(rec)
    return records


def update_roster(team_id: str, *, members: list[dict], root: str = "") -> dict:
    directory = _directory(root)
    with _lock(directory):
        team = get_team(team_id, root=root)
        if team.get("status") == "DISBANDED":
            raise AgentOSError(f"团队 {team_id} 已解散，不可更新成员")
        cleaned_members = []
        for m in members:
            if isinstance(m, dict) and "agent_id" in m:
                cleaned_members.append({
                    "agent_id": str(m["agent_id"]).strip(),
                    "role": str(m.get("role", "DOMAIN_ENGINEER")).strip(),
                    "joined_at": m.get("joined_at", identity.now())
                })
        team["members"] = cleaned_members
        team["updated_at"] = identity.now()
        persistence.atomic_write_json(_path(root, team_id), team)
        return team


def disband_team(team_id: str, *, reason: str = "", root: str = "") -> dict:
    directory = _directory(root)
    with _lock(directory):
        team = get_team(team_id, root=root)
        if team.get("status") == "DISBANDED":
            return team
        team["status"] = "DISBANDED"
        team["disband_reason"] = str(reason or "").strip()
        team["disbanded_at"] = identity.now()
        team["updated_at"] = identity.now()
        persistence.atomic_write_json(_path(root, team_id), team)
        return team
