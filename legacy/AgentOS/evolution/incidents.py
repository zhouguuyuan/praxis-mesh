"""Persistent incident tracking for AgentOS evolution governance."""
from __future__ import annotations

import fcntl
import os
import re
from contextlib import contextmanager

from AgentOS.core import events, identity, persistence
from AgentOS.core.errors import AgentOSError

STATUSES = ("OPEN", "OWNED", "IMPROVING", "REGRESSION", "CLOSED")
_TRANSITIONS = {
    "OPEN": ("OWNED",),
    "OWNED": ("IMPROVING",),
    "IMPROVING": ("REGRESSION",),
    "REGRESSION": ("CLOSED",),
    "CLOSED": (),
}


def _directory(root: str) -> str:
    return os.path.join(persistence.store_root(root), "incidents")


def _path(root: str, incident_id: str) -> str:
    return os.path.join(_directory(root), f"{identity.check_id('INC', incident_id)}.json")


def _load(root: str, incident_id: str) -> dict:
    return persistence.read_json(_path(root, incident_id))


def _save(root: str, record: dict) -> None:
    persistence.atomic_write_json(_path(root, record["incident_id"]), record)


@contextmanager
def _lock(path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def create(title: str, description: str, root: str = "", by: str = "") -> dict:
    title = identity.require_text(title, "title")
    description = identity.require_text(description, "description")
    directory = _directory(root)
    os.makedirs(directory, exist_ok=True)
    with _lock(os.path.join(directory, ".ids")):
        serials = []
        for name in os.listdir(directory):
            match = re.fullmatch(r"AGOS-INC-(\d{4})\.json", name)
            if match:
                serials.append(int(match.group(1)))
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-INC 编号已用尽；需登记新的 ID 命名空间容量")
        persistence.set_id_highwater(directory, serial)
        incident_id = identity.make_id("INC", serial)
        record = {"incident_id": incident_id, "title": title, "description": description,
                  "status": "OPEN", "owner": "", "root_cause": "", "improvement": "",
                  "regression": None, "history": []}
        events.append(record, "created", by)
        _save(root, record)
    return record


def get(incident_id: str, root: str = "") -> dict:
    return _load(root, incident_id)


def list_incidents(root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.isdir(directory):
        return []
    return [persistence.read_json(os.path.join(directory, name))
            for name in sorted(os.listdir(directory))
            if name.endswith(".json") and not name.startswith(".")]


def assign(incident_id: str, owner: str, root: str = "", by: str = "") -> dict:
    path = _path(root, incident_id)
    with _lock(path):
        record = _load(root, incident_id)
        owner = identity.require_text(owner, "owner")
        if record["status"] == "CLOSED":
            raise AgentOSError("事故已关闭；更换 owner 需先重开，⛔ 不静默改历史归属")
        if record["status"] == "OPEN":
            record["status"] = "OWNED"
        previous = record["owner"]
        record["owner"] = owner
        # ⛔ 行动者只记 `by`：把人/会话从 owner 推断出来就是「按推断归属」。
        events.append(record, f"owner: {previous or '(none)'} -> {owner}", by)
        _save(root, record)
        return record


def advance(incident_id: str, target: str, root: str = "", *, by: str = "",
            root_cause: str = "", improvement: str = "", regression: dict | None = None) -> dict:
    path = _path(root, incident_id)
    with _lock(path):
        record = _load(root, incident_id)
        current = record["status"]
        if target not in _TRANSITIONS.get(current, ()):
            raise AgentOSError(f"incident 状态推进不允许：{current} -> {target}")
        if not record["owner"]:
            raise AgentOSError("incident 必须先有唯一 owner")
        if target == "IMPROVING":
            record["root_cause"] = identity.require_text(root_cause, "root_cause")
        elif target == "REGRESSION":
            record["improvement"] = identity.require_text(improvement, "improvement")
        elif target == "CLOSED":
            if not isinstance(regression, dict):
                raise AgentOSError("关闭必须引用 regression={path,criterion}")
            regression_path = identity.require_text(regression.get("path"), "regression.path")
            criterion = identity.require_text(regression.get("criterion"), "regression.criterion")
            full_path = os.path.abspath(regression_path)
            if not os.path.isfile(full_path):
                raise AgentOSError(f"regression 文件不存在：{regression_path}")
            # ⭐ 关闭与登记必须用同一个权威判据：只在 criterion 的最后一段取测试名，
            # ⛔ 不从路径/说明文字里猜第一个 test_*（那会既误拒合法关闭、又放过字符串字面量）。
            test = criterion.rsplit("::", 1)[-1].strip()
            if not re.fullmatch(r"test_[A-Za-z0-9_]+", test):
                raise AgentOSError(
                    "regression criterion 必须写成 `test_*` 或 `path::test_*`；"
                    f"收到 {criterion!r}")
            from AgentOS.evolution.regression_cases import regression_cases

            with open(full_path, encoding="utf-8") as handle:
                state, why = regression_cases._falsifiable(handle.read(), test)
            if state != "OK":
                raise AgentOSError(f"regression 判据不可用（{state}）：{why}")
            record["regression"] = {"path": full_path, "criterion": criterion}
        record["status"] = target
        events.append(record, f"status: {current} -> {target}", by or record["owner"])
        _save(root, record)
        return record
