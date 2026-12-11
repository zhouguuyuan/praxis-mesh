"""对 Mission 显式声明的端到端路径做静态结构核验。"""
from __future__ import annotations

import re

from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import require_text
from AgentOS.reality.code_analysis.anchors import ABSENT, UNRESOLVED, anchor_state
from AgentOS.verification.contracts import contracts

_PATH_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def add_required_path(mission, *, path_id: str, nodes, owner: str, contract: str,
                      why: str, exit_condition: str, root: str = "") -> dict:
    """登记预期节点序列；缺失连接归属到该路径的 owner。

    路径声明的契约必须与 Edge 同一个登记处（`contracts.resolve`）：⛔ 不接受
    「必填但无人解析」的自由文本 —— 那会让路径契约与各跳 Edge 契约各说各话。
    """
    mission.require_mutable()
    path_id = require_text(path_id, "path id")
    if not _PATH_ID.fullmatch(path_id):
        raise AgentOSError(f"path id 仅允许字母、数字、点、下划线和连字符：{path_id!r}")
    nodes = [require_text(node, "path node") for node in nodes]
    if len(nodes) < 2:
        raise AgentOSError("required path 至少需要两个 `path::symbol` 节点")
    if len(set(nodes)) != len(nodes):
        raise AgentOSError("required path 不允许重复节点")
    for node in nodes:
        if "::" not in node:
            raise AgentOSError(f"路径节点必须是 `path::symbol`：{node!r}")
    contract_ref = require_text(contract, "path contract")
    resolved = contracts.resolve(contract_ref, root)
    if not resolved.get("registered"):
        raise AgentOSError(
            f"路径 {path_id} 的契约 {contract_ref} 未登记：{resolved.get('reason', '')}；"
            "先用 `api contract-define` 登记该版本（或改指向已登记版本）再声明路径")
    row = {
        "path_id": path_id,
        "nodes": nodes,
        "owner": require_text(owner, "path owner"),
        "contract": contract_ref,
        "why": require_text(why, "path why"),
        "exit_condition": require_text(exit_condition, "path exit_condition"),
    }
    paths = mission.data.setdefault("required_paths", [])
    if any(existing.get("path_id") == path_id for existing in paths):
        raise AgentOSError(f"required path 已存在：{path_id}")
    paths.append(row)
    mission.log(f"required path {path_id} declared", row["owner"])
    return row


def audit_required_paths(mission, repo_root: str, runtime_root: str = "") -> list[dict]:
    """比较显式节点序列与登记 Edge；静态不确定性不推断为不存在。"""
    gaps = []
    edges = mission.data.get("edges") or []
    for path in mission.data.get("required_paths") or []:
        path_id = path.get("path_id", "")
        nodes = path.get("nodes") or []
        path_contract = str(path.get("contract") or "")
        if path_contract:
            resolved = contracts.resolve(path_contract, runtime_root)
            if not resolved.get("registered"):
                gaps.append({
                    "kind": "required-path-contract-unregistered",
                    "path": path_id,
                    "owner": path.get("owner", ""),
                    "contract": path_contract,
                    "gap_key": "|".join((path_id, "required-path-contract-unregistered",
                                         path_contract)),
                    "detail": (f"路径 {path_id} 声明的契约 {path_contract} 未登记："
                               f"{resolved.get('reason', '')}；先登记该版本或改指向已登记版本"),
                })
        for node in nodes:
            state, detail = anchor_state(node, repo_root)
            if state in (ABSENT, UNRESOLVED):
                kind = "required-path-anchor-absent" if state == ABSENT \
                    else "required-path-anchor-unresolved"
                gap_key = "|".join((path_id, kind, node))
                task = next((row for row in mission.data.get("tasks") or ()
                             if row.get("gap_key") == gap_key
                             and row.get("status") != "DONE"), None)
                gap = {
                    "kind": kind,
                    "path": path_id,
                    "owner": path.get("owner", ""),
                    "node": node,
                    "gap_key": gap_key,
                    "detail": detail,
                }
                if task:
                    gap["task_id"] = task["task_id"]
                    gap["detail"] += f"；修复任务 {task['task_id']} 已关联"
                gaps.append(gap)
        for producer, consumer in zip(nodes, nodes[1:]):
            hop = next((edge for edge in edges
                        if edge.get("producer") == producer
                        and edge.get("consumer") == consumer), None)
            if hop is not None:
                edge_contract = str(hop.get("contract") or "")
                if path_contract and edge_contract != path_contract:
                    gaps.append({
                        "kind": "required-path-contract-mismatch",
                        "path": path_id,
                        "owner": path.get("owner", ""),
                        "producer": producer,
                        "consumer": consumer,
                        "contract": path_contract,
                        "edge": hop.get("edge_id", ""),
                        "gap_key": "|".join((path_id, producer, consumer,
                                             "required-path-contract-mismatch")),
                        "detail": (f"路径 {path_id} 声明契约 {path_contract}，"
                                   f"但连接 {producer} → {consumer}（Edge {hop.get('edge_id', '')}）"
                                   f"登记的是 {edge_contract or '空'}；两者必须同一契约版本"),
                    })
                continue
            gap_key = "|".join((path_id, producer, consumer))
            task = next((row for row in mission.data.get("tasks") or ()
                         if row.get("gap_key") == gap_key
                         and row.get("status") != "DONE"), None)
            gap = {
                "kind": "required-path-edge-missing",
                "path": path_id,
                "owner": path.get("owner", ""),
                "producer": producer,
                "consumer": consumer,
                "contract": path.get("contract", ""),
                "gap_key": gap_key,
                "detail": (f"路径 {path_id} 缺少连接 {producer} → {consumer}；"
                           f"由 {path.get('owner', '未指定')} 负责补齐并登记 Edge"),
            }
            if task:
                gap["task_id"] = task["task_id"]
                gap["detail"] += f"；修复任务 {task['task_id']} 已关联"
            gaps.append(gap)
    return gaps
