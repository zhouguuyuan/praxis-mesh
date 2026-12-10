"""Mission Edge 的声明、责任转移与证据验证。"""
from __future__ import annotations

from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import require_text
from AgentOS.reality.runtime_tracing import latest_valid_consumption


def declare(mission, *, edge_id: str, producer: str, consumer: str, contract: str,
            owner: str, why: str, exit_condition: str, by: str = "") -> dict:
    mission.require_mutable()
    edge_id = require_text(edge_id, "--edge")
    if any(row["edge_id"] == edge_id for row in mission.edges):
        raise AgentOSError(f"Edge {edge_id} 已存在")
    edge = {"edge_id": edge_id, "producer": require_text(producer, "--producer"),
            "consumer": require_text(consumer, "--consumer"),
            "contract": require_text(contract, "--contract"),
            "owner": require_text(owner, "--owner"), "why": require_text(why, "--why"),
            "exit_condition": require_text(exit_condition, "--exit"),
            "status": "DECLARED", "runtime_verified": False, "evidence": []}
    mission.edges.append(edge)
    mission.log(f"edge {edge_id} declared", by or owner)
    return edge


def assign_owner(mission, *, edge_id: str, owner: str, reason: str, by: str = "") -> dict:
    mission.require_mutable()
    edge = mission.edge(edge_id)
    owner = require_text(owner, "--to")
    reason = require_text(reason, "--reason")
    previous = edge.get("owner") or "UNOWNED"
    if previous == owner:
        raise AgentOSError(f"Edge {edge_id} 已由 {owner} 负责")
    edge["owner"] = owner
    mission.log(f"edge {edge_id} owner {previous} -> {owner}: {reason}", by)
    return edge


def revise_contract(mission, *, edge_id: str, contract: str, reason: str,
                    root: str, by: str = "") -> dict:
    mission.require_mutable()
    edge = mission.edge(edge_id)
    contract = require_text(contract, "--contract")
    reason = require_text(reason, "--reason")
    previous = require_text(edge.get("contract"), "existing Edge contract")
    if previous == contract:
        raise AgentOSError(f"Edge {edge_id} 已使用契约 {contract}")
    from AgentOS.verification.contracts import contracts

    resolved = contracts.resolve(contract, root)
    if not resolved.get("registered"):
        raise AgentOSError(f"新 Edge 契约未登记：{resolved.get('reason', contract)}")
    edge["contract"] = contract
    edge["status"] = "DECLARED"
    edge["runtime_verified"] = False
    edge.pop("runtime_event_id", None)
    edge["evidence"] = []
    mission.log(f"edge {edge_id} contract {previous} -> {contract}; runtime evidence reset: {reason}",
                by)
    return edge


def verify(mission, *, edge_id: str, evidence_id: str, root: str,
           repo_root: str, runtime: bool = False, by: str = "") -> dict:
    # ⚠️ 这里**不**调 `require_mutable()`：重新测量运行期消费不是改写承诺，
    # 而是修复「证据随源码变化过期」的唯一合法动作；结构定义（declare/owner/contract）
    # 仍然受终态约束。
    edge = mission.edge(edge_id)
    if not any(row.get("id") == evidence_id for row in mission.evidence):
        raise AgentOSError(f"证据 {evidence_id!r} 未登记 ⇒ 先 evidence add")
    event = None
    if runtime:
        event, problem = latest_valid_consumption(root, mission, edge, repo_root)
        if event is None:
            raise AgentOSError(f"Edge {edge_id} 缺少有效运行期消费证据：{problem}")
    edge["status"] = "VERIFIED"
    edge["runtime_verified"] = bool(runtime)
    if event is not None:
        edge["runtime_event_id"] = event["event_id"]
    else:
        edge.pop("runtime_event_id", None)
    if evidence_id not in edge["evidence"]:
        edge["evidence"].append(evidence_id)
    mission.log(f"edge {edge_id} verified (runtime={bool(runtime)})", by)
    return edge
