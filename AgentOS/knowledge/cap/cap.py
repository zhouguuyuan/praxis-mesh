"""CAP 适配：**只读**现有历史对话来源登记，不复制、不重建第二套 CAP。

⭐ CAP（历史对话 → 原子要求）的权威在 `requirements/cap/`，本仓已有完整实现。
`knowledge/cap/` 只回答「某个 source_id 有哪些 chunk、原文是哪一段、哈希对不对」，
供上下文装配与检索引用；⛔ 不判断语义审阅、不产出 requirement、不改 CAP 台账。

三态口径沿用 CAP 自己的登记：来源状态未知就报 `UNKNOWN`，⛔ 不按「文件存在」推断可用。
"""
from __future__ import annotations

import hashlib
import json
import os

from AgentOS.core.errors import AgentOSError
from AgentOS.core.persistence import read_jsonl

SCHEMA = "agentos.knowledge-cap/1"
DEFAULT_CAP_ROOT = os.path.join("requirements", "cap", "sources")
MAX_CHUNK_BYTES = 256 * 1024


def _cap_root(repo_root: str) -> str:
    return os.path.join(os.path.abspath(repo_root), DEFAULT_CAP_ROOT)


def registry(repo_root: str) -> dict:
    """读 CAP 来源登记；缺件/坏行如实报，⛔ 不编一份空登记。"""
    path = os.path.join(_cap_root(repo_root), "REGISTRY.jsonl")
    if not os.path.isfile(path):
        return {"schema": SCHEMA, "available": False,
                "reason": f"CAP 注册表不存在：{path}", "sources": [], "conversations": []}
    rows = read_jsonl(path)
    sources = [row for row in rows if row.get("row") == "SOURCE"]
    conversations = [row for row in rows if row.get("row") == "CONVERSATION"]
    return {"schema": SCHEMA, "available": True, "reason": "",
            "path": path, "sources": sources, "conversations": conversations,
            "boundary": "登记存在 ≠ 语义审阅通过；权威判词在 CAP 自己的台账。"}


def source_meta(repo_root: str, source_id: str) -> dict:
    """读某个来源的 source.json（chunk 数、原文大小等）；缺失 ⇒ 具名拒。"""
    directory = os.path.join(_cap_root(repo_root), source_id)
    meta_path = os.path.join(directory, "source.json")
    if not os.path.isfile(meta_path):
        raise AgentOSError(f"CAP 来源归档不存在：{directory}")
    with open(meta_path, encoding="utf-8") as handle:
        meta = json.load(handle)
    if not isinstance(meta, dict):
        raise AgentOSError(f"CAP source.json 不是对象：{source_id}")
    return meta


def chunks(repo_root: str, source_id: str) -> list[dict]:
    path = os.path.join(_cap_root(repo_root), source_id, "chunks.jsonl")
    if not os.path.isfile(path):
        raise AgentOSError(f"CAP chunk 索引不存在：{path}")
    return read_jsonl(path)


def read_chunk(repo_root: str, source_id: str, chunk_id: str) -> dict:
    """读回一段原文并**现算哈希**：与索引不符 ⇒ `sha_verified=False`（⛔ 不静默相信）。"""
    for row in chunks(repo_root, source_id):
        if row.get("chunk_id") != chunk_id:
            continue
        full = os.path.join(_cap_root(repo_root), source_id, str(row.get("path") or ""))
        if not os.path.isfile(full):
            raise AgentOSError(f"chunk 文件不存在：{full}")
        if os.path.getsize(full) > MAX_CHUNK_BYTES:
            raise AgentOSError(f"chunk 超过 {MAX_CHUNK_BYTES} 字节上限：{chunk_id}")
        with open(full, "rb") as handle:
            data = handle.read()
        actual = hashlib.sha256(data).hexdigest()
        return {"source_id": source_id, "chunk_id": chunk_id,
                "text": data.decode("utf-8", "replace"),
                "sha256": actual, "expected_sha256": row.get("sha256", ""),
                "sha_verified": actual == row.get("sha256", ""),
                "message_ids": row.get("message_ids") or []}
    raise AgentOSError(f"CAP 来源 {source_id} 没有 chunk {chunk_id!r}")


def search(repo_root: str, source_id: str, query: str, *, limit: int = 10) -> dict:
    """在一个来源内做词项检索；只返回原文片段与哈希校验结果，⛔ 不判相关性权威。"""
    query = (query or "").strip()
    if not query:
        raise AgentOSError("检索查询不能为空")
    if limit <= 0:
        raise AgentOSError("limit 必须是正整数")
    terms = {term for term in query.lower().split() if term}
    index = chunks(repo_root, source_id)
    hits = []
    for row in index:
        chunk = read_chunk(repo_root, source_id, row["chunk_id"])
        text = chunk["text"].lower()
        score = sum(text.count(term) for term in terms)
        if score:
            hits.append({"chunk_id": chunk["chunk_id"], "score": score,
                         "sha_verified": chunk["sha_verified"],
                         "excerpt": chunk["text"][:400]})
    hits.sort(key=lambda hit: (-hit["score"], hit["chunk_id"]))
    return {"source_id": source_id, "query": query, "hits": hits[:limit],
            "scanned_chunks": len(index)}
