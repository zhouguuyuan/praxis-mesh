"""全局协调者的最小依赖适配；复用 Mission 依赖账本，不建立片间会话。"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from AgentOS.coop.task_slices import SliceRegistry
from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.missions.dependencies import dependencies
from AgentOS.missions.lifecycle.lifecycle import Mission


def _coordinator(registry, coordinator):
    if not registry.resolve(coordinator)["coordinator"]:
        raise AgentOSError("dependency resolution requires the global coordinator")


def _contract(public_root, contract):
    root = Path(public_root).resolve()
    path = Path(contract)
    path = (root / path).resolve() if not path.is_absolute() else path.resolve()
    if path == root or root not in path.parents:
        raise AgentOSError("dependency contract must be inside the published interface root")
    return path


def request(*, root, requester, coordinator, mission_id, on, required_version,
            contract, public_root, blocker, owner):
    """由受信调度层传入身份；请求者不能用消息中的片 ID 自授身份。"""
    registry = SliceRegistry(Path(persistence.store_root(root)) / "coop" / "task_slices.json")
    _coordinator(registry, coordinator)
    source = registry.resolve(requester)
    if not isinstance(required_version, str) or not re.fullmatch(r"[0-9a-f]{64}", required_version):
        raise AgentOSError("required_version must be the exact SHA-256 of the published contract")
    path = _contract(public_root, contract)
    mission = Mission.load(root, mission_id)
    mission_owner = (mission.data.get("owner") or {}).get("agent", "")
    mission_owner = mission_owner.removeprefix("claude-code:")
    if registry.resolve(mission_owner)["task_slice_id"] != source["task_slice_id"]:
        raise AgentOSError("requesting mission is not owned by the requesting task slice")
    existing = next((row for row in dependencies.rows(mission) if row.get("on") == on), None)
    fields = {"requester_task_slice_id": source["task_slice_id"],
              "required_version": required_version, "public_contract": str(path)}
    if existing is not None:
        if any(existing.get(key) != value for key, value in fields.items()):
            raise AgentOSError("existing dependency has a different version or task-slice binding")
    else:
        existing = dependencies.add(mission, on=on, why=blocker, owner=owner, by=coordinator)
        existing.update(fields)
        mission.save(root)
    return resolve(root=root, requester=requester, coordinator=coordinator,
                   mission_id=mission_id, on=on, public_root=public_root)


def resolve(*, root, requester, coordinator, mission_id, on, public_root):
    """只返回该请求的必要公共契约；不广播、不返回另一个任务片的内部进度。"""
    registry = SliceRegistry(Path(persistence.store_root(root)) / "coop" / "task_slices.json")
    _coordinator(registry, coordinator)
    source = registry.resolve(requester)
    mission = Mission.load(root, mission_id)
    row = next((item for item in dependencies.rows(mission) if item.get("on") == on), None)
    if row is None or row.get("requester_task_slice_id") != source["task_slice_id"]:
        raise AgentOSError("dependency request has no matching task-slice binding")
    output = {"requester_task_slice_id": source["task_slice_id"],
              "dependency": on, "required_version": row["required_version"], "state": "pending"}
    # 依赖的科学/业务门禁保持不变，只有既有 Mission DONE 才可能满足。
    if any(gap.get("on") == on for gap in dependencies.gaps(mission, root)):
        return output
    path = _contract(public_root, row["public_contract"])
    if not path.is_file():
        return output
    if hashlib.sha256(path.read_bytes()).hexdigest() != row["required_version"]:
        return output
    return {**output, "state": "satisfied", "public_contract": str(path)}
