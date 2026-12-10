"""追溯：把一条引用解析回它的**来源、哈希、版本与当前状态**。

⭐ 用户设计 §3.6 `provenance/`：任何进入上下文的材料都要能回答「它从哪来、还是不是当初那份」。
本模块是唯一入口——⛔ 各调用方自己 `sha256`/`stat` 一遍，会得到互相不一致的读数。

支持的引用形式（⛔ 不猜、不认识就报 UNKNOWN）：
- `SRC-<hash12>`                        → `knowledge/sources` 登记
- `<64 位十六进制>`                      → CAP 来源（`knowledge/cap`）
- `path::symbol` / `相对路径`            → 仓库文件（现读哈希 + 版本）
"""
from __future__ import annotations

import hashlib
import os
import re

from AgentOS.knowledge.cap import cap as cap_mod
from AgentOS.knowledge.sources import sources as source_mod
from AgentOS.reality import workspace
from AgentOS.reality.code_analysis.anchors import anchor_state

_SRC = re.compile(r"^SRC-[0-9a-f]{12}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")


def resolve(ref: str, *, root: str = "", repo_root: str = "") -> dict:
    ref = (ref or "").strip()
    if not ref:
        return {"ref": ref, "kind": "UNKNOWN", "resolved": False, "reason": "空引用"}
    repo_root = os.path.abspath(repo_root or os.getcwd())
    if _SRC.fullmatch(ref):
        try:
            record = source_mod.get(ref, root)
        except Exception as exc:                     # noqa: BLE001 — 解析失败要如实报，不编造
            return {"ref": ref, "kind": "KNOWLEDGE_SOURCE", "resolved": False,
                    "status": "UNREGISTERED", "reason": str(exc)}
        state = source_mod.status(root, ref)
        return {"ref": ref, "kind": "KNOWLEDGE_SOURCE", "resolved": True,
                "sha256": record.get("sha256"), "origin": record.get("origin"),
                "path": record.get("path"), "status": state["status"],
                "source_revision": record.get("source_revision"), "reason": state["detail"]}
    if _SHA.fullmatch(ref):
        registry = cap_mod.registry(repo_root)
        row = next((item for item in registry["sources"]
                    if item.get("source_id") == ref), None)
        if row is None:
            return {"ref": ref, "kind": "CAP_SOURCE", "resolved": False,
                    "status": "UNREGISTERED", "reason": registry["reason"] or "CAP 未登记该 source"}
        return {"ref": ref, "kind": "CAP_SOURCE", "resolved": True,
                "status": row.get("status", "UNKNOWN"), "role": row.get("role"),
                "archive": row.get("archive"), "bytes": row.get("bytes"),
                "reason": "登记存在 ≠ 语义审阅通过"}
    path, _, symbol = ref.partition("::")
    full = path if os.path.isabs(path) else os.path.join(repo_root, path)
    if not os.path.isfile(full):
        return {"ref": ref, "kind": "FILE", "resolved": False, "status": "ABSENT",
                "reason": f"文件不存在：{path}"}
    digest = hashlib.sha256()
    with open(full, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    payload = {"ref": ref, "kind": "FILE", "resolved": True,
               "path": os.path.abspath(full), "sha256": digest.hexdigest(),
               "source_revision": workspace.revision(repo_root)}
    if symbol:
        state, detail = anchor_state(ref, repo_root)
        payload["anchor"] = state
        payload["reason"] = detail
        payload["resolved"] = state == "RESOLVED"
    return payload
