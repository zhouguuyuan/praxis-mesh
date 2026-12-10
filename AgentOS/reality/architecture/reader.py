"""期望 ↔ 实现比较：**登记说的和代码实际有的，差在哪**。

⭐ 用户设计 §3.3：`ExpectedGraph ↔ ImplementedGraph ↔ ObservedGraph`。
本模块做前两段的比较（Observed 由 `runtime_tracing/` 与证据提供，⛔ 不在这里推断）。

三态口径（沿用 `code_analysis/anchors.py`）：
- `PRESENT`：登记的锚点在盘上解析得到；
- `ABSENT`：锚点文件或符号明确不存在；
- `UNRESOLVED`：静态不可判定（⛔ 不得读成不存在）。

⛔ 本模块不修改 `architecture/`：发现的漂移只出报告，修复走正式决策。
"""
from __future__ import annotations

import os
from collections import Counter

from AgentOS.integrations.start import registry_reader
from AgentOS.reality.code_analysis.anchors import ABSENT, RESOLVED, UNRESOLVED, anchor_state

SCHEMA = "agentos.architecture-compare/1"
_MAP = {RESOLVED: "PRESENT", ABSENT: "ABSENT", UNRESOLVED: "UNRESOLVED"}


def _anchor_rows(anchors, repo_root: str) -> list[dict]:
    """架构登记允许**只写文件**（不指定符号）；那种锚点只核存在性。

    ⚠️ 不能直接套 `anchor_state`：它要求 `path::symbol`（Edge 锚点口径），
    把文件锚点判成 `UNRESOLVED` 会让整张 ExpectedGraph 看起来不可判定。
    """
    rows = []
    for anchor in anchors or ():
        if "::" not in anchor:
            full = anchor if os.path.isabs(anchor) else os.path.join(repo_root, anchor)
            state = "PRESENT" if (os.path.isfile(full) or os.path.isdir(full)) else "ABSENT"
            rows.append({"anchor": anchor, "state": state, "detail": "仅核文件或目录存在性"})
            continue
        state, detail = anchor_state(anchor, repo_root)
        rows.append({"anchor": anchor, "state": _MAP[state], "detail": detail})
    return rows


def compare(repo_root: str) -> dict:
    expected = registry_reader.expected(repo_root)
    blocks = []
    for row in expected["blocks"]:
        anchors = _anchor_rows(row["anchors"], repo_root)
        states = [anchor["state"] for anchor in anchors]
        if not anchors:
            verdict = "NO_ANCHOR"
        elif all(state == "ABSENT" for state in states):
            verdict = "ABSENT"
        elif any(state == "UNRESOLVED" for state in states):
            verdict = "UNRESOLVED"
        elif "ABSENT" in states:
            verdict = "PARTIAL"
        else:
            verdict = "PRESENT"
        declared = str(row.get("status") or "")
        drift = (declared == "landed" and verdict in ("ABSENT", "PARTIAL", "NO_ANCHOR"))
        blocks.append({**row, "anchors": anchors, "verdict": verdict,
                       "drift": "REGISTRY_AHEAD_OF_CODE" if drift else ""})
    contracts = []
    for row in expected["contracts"]:
        anchors = _anchor_rows([row["anchor"]] if row.get("anchor") else [], repo_root)
        verdict = anchors[0]["state"] if anchors else "NO_ANCHOR"
        drift = (str(row.get("status") or "") == "landed"
                 and verdict in ("ABSENT", "NO_ANCHOR"))
        contracts.append({**row, "anchors": anchors, "verdict": verdict,
                          "drift": "REGISTRY_AHEAD_OF_CODE" if drift else ""})
    gaps = [
        {"kind": "declared-landed-but-absent", "block": row["id"],
         "anchors": [anchor["anchor"] for anchor in row["anchors"]
                     if anchor["state"] != "PRESENT"],
         "owner": str(row.get("domain") or ""),
         "detail": f"{row['id']} 登记为 {row.get('status')}，但落点解析不到"}
        for row in blocks if row["drift"]
    ] + [
        {"kind": "contract-declared-landed-but-absent", "contract": row["id"],
         "owner": str(row.get("owner") or ""),
         "detail": f"契约 {row['id']} 登记为 landed，但锚点解析不到"}
        for row in contracts if row["drift"]
    ]
    counts = Counter(row["verdict"] for row in blocks)
    # ⭐ 空分母不得印绿：登记读不出任何块与契约时，`CONSISTENT` 是恒真子句，
    #    真实含义是「没有可比对的声明」（或键名写错）⇒ UNREADABLE，由 CLI `--check` 判非零。
    status = ("UNREADABLE" if not blocks and not contracts
              else "DRIFT" if gaps else "CONSISTENT")
    return {
        "schema": SCHEMA,
        "repo_root": expected["registry_dir"],
        "blocks": blocks,
        "contracts": contracts,
        "block_verdicts": dict(sorted(counts.items())),
        "gaps": gaps,
        "status": status,
        "boundary": ("只比较登记锚点与静态代码；`UNRESOLVED` 不等于不存在，"
                     "运行期是否真的走通仍需运行证据。"),
    }
