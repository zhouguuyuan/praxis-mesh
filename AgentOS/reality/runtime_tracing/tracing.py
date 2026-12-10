"""在 Consumer 实际处理 Producer 制品后写入可复核的 Edge 运行事件。"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import uuid
from datetime import datetime, timezone

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.reality import workspace
from AgentOS.reality.code_analysis.anchors import RESOLVED, anchor_state

SCHEMA = "agentos.edge-consumption/1"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _source_file(anchor: str, repo_root: str) -> str:
    rel, sep, _symbol = anchor.partition("::")
    if not sep:
        raise AgentOSError(f"Edge 锚点格式无效：{anchor!r}")
    return rel if os.path.isabs(rel) else os.path.join(repo_root, rel)


def _revision(repo_root: str) -> str:
    return workspace.revision(repo_root)


def _event_path(root: str, mission_id: str) -> str:
    return os.path.join(root, "evidence", "runtime", f"{mission_id}.jsonl")


def _artifact_bytes(artifact) -> bytes:
    if isinstance(artifact, bytes):
        return artifact
    if isinstance(artifact, os.PathLike):
        with open(artifact, "rb") as handle:
            return handle.read()
    return json.dumps(artifact, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=repr).encode("utf-8")


def _contract_validation(edge: dict, artifact, artifact_bytes: bytes, root: str) -> dict:
    from AgentOS.verification.contracts import contracts

    reference = str(edge.get("contract") or "")
    resolved = contracts.resolve(reference, root)
    if not resolved.get("registered"):
        return {"contract_definition_sha256": "", "contract_validated": False}
    payload = artifact
    if isinstance(artifact, (bytes, os.PathLike)):
        try:
            payload = json.loads(artifact_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AgentOSError(f"契约 {reference} 需要 JSON 对象制品") from exc
    checked = contracts.check(payload, name=resolved["name"],
                              version=resolved["version"], root=root)
    if not checked["ok"]:
        raise AgentOSError(f"契约 {reference} 校验失败：{checked['gaps']}")
    return {"contract_definition_sha256": resolved["definition_sha256"],
            "contract_validated": True}


def record_consumption(mission_id: str, edge_id: str, artifact, *,
                       root: str = "", repo_root: str = "", run_id: str = "") -> dict:
    """由 Edge 的实际 Consumer 在成功处理 artifact 后调用；哈希、锚点和版本自动采集。"""
    root = persistence.store_root(root)
    repo_root = os.path.abspath(repo_root or persistence.REPO_ROOT)
    mission = Mission.load(root, mission_id)
    edge = mission.edge(edge_id)
    for side in ("producer", "consumer"):
        state, detail = anchor_state(edge.get(side, ""), repo_root)
        if state != RESOLVED:
            raise AgentOSError(f"Edge {edge_id} 的 {side} 锚点未解析：{state}: {detail}")
    producer_path = _source_file(edge["producer"], repo_root)
    consumer_path = _source_file(edge["consumer"], repo_root)
    with open(producer_path, "rb") as handle:
        producer_sha = _sha256(handle.read())
    with open(consumer_path, "rb") as handle:
        consumer_sha = _sha256(handle.read())
    artifact_bytes = _artifact_bytes(artifact)
    contract_evidence = _contract_validation(edge, artifact, artifact_bytes, root)
    event = {
        "schema": SCHEMA,
        "event_id": str(uuid.uuid4()),
        "mission_id": mission_id,
        "edge_id": edge_id,
        "producer": edge["producer"],
        "consumer": edge["consumer"],
        "contract": edge["contract"],
        "artifact_sha256": _sha256(artifact_bytes),
        **contract_evidence,
        "producer_sha256": producer_sha,
        "consumer_sha256": consumer_sha,
        "source_revision": _revision(repo_root),
        "run_id": run_id.strip() or f"run-{uuid.uuid4().hex}",
        "consumed": True,
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path = _event_path(root, mission_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    payload = (json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    return event


def record_consumption_for(producer: str, consumer: str, artifact, *, root: str = "",
                           repo_root: str = "", run_id: str = "") -> list[dict]:
    """按 **producer/consumer 锚点对**登记消费；「哪个 Mission 的哪条 Edge 满足」由本层判定。

    ⭐ 为什么需要（阶段 2 的剩余切片：实际业务入口与运行消费接线）：业务代码只知道自己引用了谁、
      谁引用了自己（锚点），⛔ 不该知道 Mission/Edge 编号——把编号写进生产代码等于让业务给治理打工。
      于是由消费方调用本函数，本层扫描已登记的 Edge，命中的才落事件。

    ⛔ 没有 Mission 声明该连接 ⇒ 返回 `[]`，**不报错、不伪造一条边**（缺 Edge 是治理侧的问题，
      要由 `finalize` 指名 owner 去补，不是让消费方自己造一条）。
    ⛔ 调用方必须自己保证「确实消费成功」后才调用；本函数只记录，不判定消费是否发生。
    """
    root = persistence.store_root(root)
    recorded: list[dict] = []
    for mission_id in persistence.list_missions(root):
        mission = Mission.load(root, mission_id)
        for edge in mission.data.get("edges") or []:
            if edge.get("producer") == producer and edge.get("consumer") == consumer:
                recorded.append(record_consumption(
                    mission_id, edge["edge_id"], artifact,
                    root=root, repo_root=repo_root, run_id=run_id))
    return recorded


def latest_consumption_state(root: str, mission_id: str, edge_id: str) -> tuple[str, dict | None, str]:
    """Return the latest event and `MISSING`/`UNREADABLE`/`NO_MATCH`/`FOUND` state."""
    path = _event_path(root, mission_id)
    if not os.path.isfile(path):
        return "MISSING", None, "没有运行期消费事件；需在 Consumer 成功处理制品后调用 record_consumption()"
    events = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    events.append(json.loads(line))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return "UNREADABLE", None, f"运行事件日志不可读：{type(exc).__name__}"
    matches = [row for row in events if row.get("schema") == SCHEMA
               and row.get("mission_id") == mission_id
               and row.get("edge_id") == edge_id]
    if not matches:
        return "NO_MATCH", None, "没有匹配该 Mission/Edge 的运行期消费事件"
    return "FOUND", matches[-1], ""


def latest_consumption(root: str, mission_id: str, edge_id: str) -> tuple[dict | None, str]:
    """最近一条匹配事件，**不校验时效**，保留既有二元返回契约。"""
    _state, event, problem = latest_consumption_state(root, mission_id, edge_id)
    return event, problem


def latest_valid_consumption(root: str, mission, edge: dict, repo_root: str) -> tuple[dict | None, str]:
    """验证最新匹配事件仍对应当前 Edge 锚点与源码；缺失/过期均不算运行证据。"""
    event, problem = latest_consumption(root, mission.mission_id, edge.get("edge_id", ""))
    if event is None:
        return None, problem
    for key in ("producer", "consumer", "contract"):
        if event.get(key) != edge.get(key):
            return None, f"运行事件 {key} 与当前 Edge 不一致"
    if not event.get("consumed") or not event.get("run_id") or not event.get("artifact_sha256"):
        return None, "运行事件缺少消费状态、run_id 或 artifact hash"
    from AgentOS.verification.contracts import contracts

    resolved = contracts.resolve(edge.get("contract", ""), root)
    if (resolved.get("registered")
            and (event.get("contract_validated") is not True
                 or event.get("contract_definition_sha256") != resolved["definition_sha256"])):
        return None, "运行事件未按当前已登记契约版本校验"
    for side, digest_key in (("producer", "producer_sha256"), ("consumer", "consumer_sha256")):
        state, detail = anchor_state(edge.get(side, ""), repo_root)
        if state != RESOLVED:
            return None, f"当前 {side} 锚点未解析：{state}: {detail}"
        source_path = _source_file(edge[side], repo_root)
        try:
            with open(source_path, "rb") as handle:
                actual = _sha256(handle.read())
        except OSError:
            return None, f"当前 {side} 源文件不可读"
        if event.get(digest_key) != actual:
            return None, f"运行事件对应的 {side} 源码已变化，需重新运行消费验证"
    return event, ""
