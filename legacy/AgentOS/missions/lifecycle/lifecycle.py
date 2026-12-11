"""Mission 聚合：记录的读、写、状态推进、Edge 查找。

⛔ 本模块不判完成（那是 `verification/acceptance/` 的事），也不管认领/交接
（那是 `missions/ownership/` 的事）。单一变化原因：**记录怎么存、状态怎么走**。
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os

from AgentOS.core import events, persistence, schema, state
from AgentOS.core.errors import AgentOSError
from AgentOS.missions.specifications.spec import SCHEMA, MissionSpec, build


class Mission:
    #: 参考内容 §3.2：`MissionSpec` 与可变状态分开。规格字段在创建后 ⛔ 不可改写——
    #: 否则「验收不过就改验收标准」会让所有证据链失去意义。状态、任务、证据、Edge 仍可变。
    SPEC_FIELDS = ("mission_id", "goal", "acceptance", "scope", "constraints")

    def __init__(self, record: dict, digest: bytes | None = None):
        self.data = record
        self._digest = digest
        self._spec = self._spec_snapshot(record)

    @classmethod
    def _spec_snapshot(cls, record: dict) -> str:
        # JSON 往返做深拷贝：规格里全是可序列化值，顺带保证比较口径与落盘一致。
        return json.dumps({field: record.get(field) for field in cls.SPEC_FIELDS},
                          ensure_ascii=False, sort_keys=True)

    def _check_spec_unchanged(self) -> None:
        if self._spec_snapshot(self.data) != self._spec:
            raise AgentOSError(
                f"Mission {self.mission_id} 的规格字段（{'/'.join(self.SPEC_FIELDS)}）"
                "在创建后不可改写；要换目标或验收标准请开新 Mission，并在新记录里引用旧 ID")

    # ── 读写 ────────────────────────────────────────────────────────────
    @classmethod
    def load(cls, root: str, mission_id: str) -> "Mission":
        path = persistence.mission_path(root, mission_id)
        if not os.path.isfile(path):
            raise AgentOSError(f"Mission 不存在：{mission_id}（{path}）")
        with open(path, "rb") as handle:
            raw = handle.read()
        data = json.loads(raw)
        if data.get("schema") != SCHEMA:
            raise AgentOSError(f"{path} 的 schema 不是 {SCHEMA}（收到 {data.get('schema')!r}）")
        return cls(data, hashlib.sha256(raw).digest())

    @classmethod
    def create(cls, root: str, spec: MissionSpec, *, by: str = "") -> "Mission":
        path = persistence.mission_path(root, spec.mission_id)
        if os.path.exists(path):
            raise AgentOSError(f"Mission 已存在：{spec.mission_id}（⛔ 不静默覆盖）")
        mission = cls(build(spec, by=by))
        mission.save(root)
        return mission

    def save(self, root: str) -> None:
        self._check_spec_unchanged()
        problems = schema.validate_named(self.data, "mission")
        if problems:
            raise AgentOSError("Mission 记录不符合 mission schema：" + "；".join(problems[:5]))
        path = persistence.mission_path(root, self.mission_id)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path + ".lock", "a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                if os.path.isfile(path):
                    with open(path, "rb") as current:
                        raw = current.read()
                    if self._digest is None or hashlib.sha256(raw).digest() != self._digest:
                        raise AgentOSError(
                            f"Mission {self.mission_id} 已被并发修改；重新读取后再应用本次变更")
                elif self._digest is not None:
                    raise AgentOSError(f"Mission {self.mission_id} 在读取后被移除；拒绝重建覆盖")
                persistence.atomic_write_json(path, self.data)
                with open(path, "rb") as current:
                    self._digest = hashlib.sha256(current.read()).digest()
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    # ── 只读视图 ────────────────────────────────────────────────────────
    @property
    def mission_id(self) -> str:
        return self.data["mission_id"]

    @property
    def status(self) -> str:
        return self.data["status"]

    @property
    def edges(self) -> list[dict]:
        return self.data.setdefault("edges", [])

    @property
    def evidence(self) -> list[dict]:
        return self.data.setdefault("evidence", [])

    @property
    def dissents(self) -> list[dict]:
        return self.data.setdefault("dissents", [])

    def edge(self, edge_id: str) -> dict:
        for row in self.edges:
            if row["edge_id"] == edge_id:
                return row
        raise AgentOSError(f"Mission {self.mission_id} 没有 Edge {edge_id!r}")

    # ── 变更 ────────────────────────────────────────────────────────────
    def log(self, event: str, by: str = "") -> None:
        events.append(self.data, event, by)

    def set_status(self, target: str, by: str = "") -> None:
        state.check(self.status, target)
        self.data["status"] = target
        self.log(f"status -> {target}", by)

    def require_mutable(self) -> None:
        """终态记录 ⛔ 不再接受结构写入；修正必须开新 Mission（`state.TERMINAL`）。"""
        if self.status in state.TERMINAL:
            raise AgentOSError(
                f"Mission {self.mission_id} 已是终态 {self.status}；⛔ 不得再写入，需开新 Mission")
