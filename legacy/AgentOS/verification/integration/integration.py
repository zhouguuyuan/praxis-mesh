"""集成验收：**模块齐全 ≠ 连接成立**。

⭐ 用户设计 §3.7 的 `Required Result` 闭集，逐条落到机器判据：

| 判词 | 机器依据 |
|---|---|
| `NOT_IMPLEMENTED` | producer/consumer 锚点 `ABSENT` |
| `INSUFFICIENT_EVIDENCE` | 锚点或 import 关系静态不可见（`UNRESOLVED`）、或运行事件与当前版本不符 |
| `NOT_CONNECTED` | 锚点都在，但静态 import 图上 consumer 到不了 producer，且无动态派发证据 |
| `NOT_EXECUTED` | 静态连接成立，但没有运行期消费事件 |
| `VERIFIED` | 锚点在位 + 连接可见 + 运行期消费事件通过校验 + Edge 状态 `VERIFIED` |

⛔ 三条禁止：不把函数定义当连接；不把单元测试当运行消费；不把「静态找不到」
读成「一定不存在」（那种情况只能是 `INSUFFICIENT_EVIDENCE`）。

本模块**只读**：它不改 Edge 状态、不登记证据——那些走 `edge verify` / `evidence`。
"""
from __future__ import annotations

from collections import Counter

from AgentOS.core import persistence
from AgentOS.reality.code_analysis.anchors import ABSENT, UNRESOLVED, anchor_state
from AgentOS.reality.dependency_graph.graph import build as build_graph
from AgentOS.reality.dependency_graph.graph import dispatch_evidence, path_evidence
from AgentOS.reality.runtime_tracing import latest_consumption, latest_valid_consumption
from AgentOS.verification.contracts import contracts

VERIFIED = "VERIFIED"
NOT_IMPLEMENTED = "NOT_IMPLEMENTED"
NOT_CONNECTED = "NOT_CONNECTED"
NOT_EXECUTED = "NOT_EXECUTED"
INSUFFICIENT = "INSUFFICIENT_EVIDENCE"
NOT_APPLICABLE = "NOT_APPLICABLE"

# `_connected` 的结构化结果（⛔ 判词不得由说明文字反推）
CONNECTED = "CONNECTED"
DYNAMIC_ONLY = "DYNAMIC_ONLY"
DISCONNECTED = "DISCONNECTED"
UNKNOWN_GRAPH = "UNKNOWN_GRAPH"

STATES = (VERIFIED, NOT_IMPLEMENTED, NOT_CONNECTED, NOT_EXECUTED, INSUFFICIENT,
          NOT_APPLICABLE)


def _module_of(anchor: str, graph: dict) -> str:
    """`path::symbol` → 图中的模块名（走图的 path 索引，⛔ 不复刻它的命名算法）。"""
    path = (anchor or "").split("::", 1)[0]
    for module, info in (graph.get("modules") or {}).items():
        if info.get("path") == path:
            return module
    return ""


def _connected(producer: str, consumer: str, graph: dict) -> tuple[str, str]:
    """consumer 所在模块能否（静态地）到达 producer 模块；动态派发单独作证。

    返回 `(状态码, 说明)`：⭐ 判词只能看**状态码**，⛔ 不得从说明文字里找关键词——
    曾有一版用 `"动态派发" in why` 选判词，改一句措辞就会静默改变验收结论。
    """
    prod = _module_of(producer, graph)
    cons = _module_of(consumer, graph)
    if not prod or not cons:
        return UNKNOWN_GRAPH, "锚点所在文件不在静态图中（非 Python 或未纳入扫描）"
    if cons == prod:
        return CONNECTED, "同一模块"
    direct = (graph.get("modules") or {}).get(cons, {}).get("imports") or ()
    if prod in direct:
        return CONNECTED, f"{cons} 直接 import {prod}"
    if _reachable_modules(cons, prod, graph):
        return CONNECTED, f"静态路径：{cons} → {prod}"
    dispatch = dispatch_evidence(graph, prod) or ""
    if dispatch:
        return DYNAMIC_ONLY, f"仅见动态派发线索，静态连接不可判定：{dispatch[:160]}"
    edge = path_evidence(graph, cons) or ""
    return DISCONNECTED, (f"静态 import 图上 {cons} 到不了 {prod}"
                          + (f"（{edge[:120]}）" if edge else ""))


def _reachable_modules(source: str, target: str, graph: dict) -> bool:
    from AgentOS.reality.dependency_graph.graph import reachable

    found, _ = reachable(graph, source, target)
    return found


def _edge_verdict(mission, edge: dict, *, root: str, repo_root: str,
                  graph: dict) -> dict:
    eid = edge.get("edge_id", "")
    owner = str(edge.get("owner") or "")
    reasons: list[str] = []
    states: list[str] = []
    for side in ("producer", "consumer"):
        state, detail = anchor_state(edge.get(side, ""), repo_root)
        if state == ABSENT:
            states.append(NOT_IMPLEMENTED)
            reasons.append(f"{side} 锚点不存在：{detail}")
        elif state == UNRESOLVED:
            states.append(INSUFFICIENT)
            reasons.append(f"{side} 锚点静态不可判定：{detail}")
        else:
            states.append(VERIFIED)
    if NOT_IMPLEMENTED in states:
        verdict = NOT_IMPLEMENTED
    elif INSUFFICIENT in states:
        verdict = INSUFFICIENT
    else:
        event, problem = latest_valid_consumption(root, mission, edge, repo_root)
        if event is not None:
            # 运行期消费是**更强**的证据：静态 import 图看不见文件 / CLI / HTTP 连接，
            # ⛔ 不得用「图上没有边」去否证一条已经真实发生过的消费。
            if not edge.get("runtime_verified"):
                verdict = NOT_EXECUTED
                reasons.append("有运行事件但 Edge 未标记 runtime_verified")
            elif edge.get("status") != "VERIFIED":
                verdict = INSUFFICIENT
                reasons.append(f"Edge 状态 {edge.get('status')!r} ≠ VERIFIED")
            else:
                verdict = VERIFIED
                reasons.append("运行期消费事件通过校验（静态 import 不是必要条件）")
        else:
            connected, why = _connected(edge.get("producer", ""),
                                        edge.get("consumer", ""), graph)
            reasons.append(why)
            if connected == DISCONNECTED:
                ran_before, _ = latest_consumption(root, mission.mission_id,
                                                   edge.get("edge_id", ""))
                if ran_before is not None:
                    verdict = INSUFFICIENT
                    reasons.append(f"运行事件存在但与当前版本不符：{problem}")
                else:
                    verdict = NOT_CONNECTED
            elif connected == CONNECTED:
                verdict = NOT_EXECUTED
                reasons.append(f"无有效运行期消费证据：{problem}")
            else:                                     # DYNAMIC_ONLY / UNKNOWN_GRAPH
                verdict = INSUFFICIENT
    contract = contracts.resolve(edge.get("contract", ""), root)
    if not contract.get("registered"):
        reasons.append(f"契约未登记：{contract.get('reason', '')}")
    return {"edge_id": eid, "owner": owner, "contract": contract,
            "verdict": verdict, "reasons": reasons}


def verify(mission, *, root: str = "", repo_root: str = "",
           require_contract: bool = False) -> dict:
    repo_root = repo_root or persistence.REPO_ROOT
    graph = build_graph(repo_root)
    rows = []
    for edge in mission.data.get("edges") or []:
        row = _edge_verdict(mission, edge, root=persistence.store_root(root),
                            repo_root=repo_root, graph=graph)
        if require_contract and not row["contract"].get("registered"):
            row["verdict"] = INSUFFICIENT
            row["reasons"].append("--require-contract：未登记契约不得判 VERIFIED")
        rows.append(row)
    counts = Counter(row["verdict"] for row in rows)
    failed = [row for row in rows if row["verdict"] != VERIFIED]
    return {
        "schema": "agentos.integration-verification/1",
        "mission_id": mission.mission_id,
        "edges": rows,
        "counts": dict(sorted(counts.items())),
        "status": "ALL_VERIFIED" if rows and not failed else (
            "NO_EDGES" if not rows else "GAPS"),
        "blocking_owners": sorted({row["owner"] for row in failed if row["owner"]}),
        "boundary": ("静态可见只是必要条件；VERIFIED 需要运行期消费证据。"
                     "静态不可见只能记 INSUFFICIENT_EVIDENCE，⛔ 不得推断为不存在。"),
    }
