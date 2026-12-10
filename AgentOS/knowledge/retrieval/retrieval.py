"""检索：在**已登记来源**与正式记录里找相关材料，⛔ 不决定「什么算有效要求」。

⭐ 用户设计 §3.6：检索相似度不能替代需求权威。所以每条命中都带
`authoritative` 与 `authority_owner`：知识库/历史记录一律 `false`，
正式决策与政策由它们各自所在子系统持有权威，本模块只给指针。

提供可复现的本地词项重叠、稀疏 TF-IDF cosine 与显式 provenance 图扩展；不依赖外部模型，且不改变权威边界。
"""
from __future__ import annotations

import math
import re
from collections import Counter

from AgentOS.knowledge.memory import memory
from AgentOS.knowledge.sources import sources as source_mod

MAX_DOC_BYTES = 128 * 1024
MAX_SOURCE_RECORDS = 256
_TOKEN = re.compile(r"[a-z0-9_]{2,}|[一-鿿]")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall((text or "").lower())


def _score(query_tokens: set[str], text: str) -> int:
    if not query_tokens:
        return 0
    return sum(1 for token in set(_tokens(text)) if token in query_tokens)


def _hit(*, source: str, ident: str, title: str, text: str, query_tokens: set[str],
         authority_owner: str, citation: str) -> dict:
    return {"origin": source, "id": ident, "title": title,
            "score": _score(query_tokens, text), "citation": citation,
            "authoritative": False, "authority_owner": authority_owner,
            "_text": text, "graph_edges": [], "_graph_neighbors": []}


def _vector_scores(query: str, texts: list[str]) -> list[float]:
    """Sparse TF-IDF cosine similarity; local and deterministic, not a semantic embedding."""
    documents = [Counter(_tokens(text)) for text in texts]
    query_counts = Counter(_tokens(query))
    if not query_counts or not documents:
        return [0.0] * len(texts)
    document_frequency = Counter(token for counts in documents for token in counts)
    total = len(documents)
    idf = {token: math.log((total + 1) / (frequency + 1)) + 1
           for token, frequency in document_frequency.items()}
    query_vector = {token: count * idf.get(token, 0.0)
                    for token, count in query_counts.items()}
    query_norm = math.sqrt(sum(value * value for value in query_vector.values()))
    scores = []
    for counts in documents:
        vector = {token: count * idf[token] for token, count in counts.items() if token in idf}
        norm = math.sqrt(sum(value * value for value in vector.values()))
        dot = sum(value * vector.get(token, 0.0) for token, value in query_vector.items())
        scores.append(dot / (query_norm * norm) if query_norm and norm else 0.0)
    return scores


def _link_sources(hits: list[dict]) -> None:
    sources = {hit["id"]: hit for hit in hits if hit["origin"] == "knowledge.sources"}
    for memory_hit in (hit for hit in hits if hit["origin"] == "knowledge.memory"):
        for source_id in memory_hit.get("_source_refs", ()):
            source_hit = sources.get(source_id)
            if source_hit is None:
                continue
            memory_node = f"knowledge.memory:{memory_hit['id']}"
            source_node = f"knowledge.sources:{source_id}"
            memory_hit["graph_edges"].append(source_node)
            source_hit["graph_edges"].append(memory_node)
            memory_hit["_graph_neighbors"].append(("knowledge.sources", source_id))
            source_hit["_graph_neighbors"].append(("knowledge.memory", memory_hit["id"]))


def _legacy_search(query: str, root: str = "", *, limit: int = 10, method: str = "hybrid") -> dict:
    """Full-text, TF-IDF vector, provenance-graph, or combined retrieval; never grants authority."""
    query = (query or "").strip()
    if not query:
        raise ValueError("检索查询不能为空")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("limit 必须是正整数")
    if method not in ("lexical", "vector", "graph", "hybrid"):
        raise ValueError("method 必须是 lexical/vector/graph/hybrid")
    query_tokens = set(_tokens(query))
    hits: list[dict] = []
    source_records = source_mod.list_sources(root)
    scanned_sources = source_records[:MAX_SOURCE_RECORDS]

    unreadable: list[dict] = []
    for record in scanned_sources:
        try:
            text = source_mod.read_text(record["source_id"], root, limit=MAX_DOC_BYTES)
        except Exception as exc:                         # noqa: BLE001 — 单条坏件不拖垮整次检索
            # ⭐ 读不出的来源必须**具名上报**：静默跳过会让 `COMPLETE 2/2` 掩盖被吞掉的材料。
            unreadable.append({"source_id": record.get("source_id", ""),
                               "reason": str(exc) or type(exc).__name__})
            continue
        hits.append(_hit(source="knowledge.sources", ident=record["source_id"],
                         title=record.get("origin", ""), text=text,
                         query_tokens=query_tokens,
                         authority_owner="knowledge/（原始材料，⛔ 不作要求）",
                         citation=f"{record['source_id']} sha256={record.get('sha256', '')[:12]}"))

    for fact in memory.list_memories(root):
        if fact.get("status") != "ACTIVE":
            continue
        hit = _hit(source="knowledge.memory", ident=fact["memory_id"],
                   title=fact.get("topic", ""), text=fact.get("fact", ""),
                   query_tokens=query_tokens,
                   authority_owner="knowledge/（项目经验，⛔ 不作要求）",
                   citation=f"{fact['memory_id']} sources={fact.get('sources', [])}")
        hit["_source_refs"] = [row.get("ref", "") for row in fact.get("sources", [])
                               if row.get("kind") != "USER_DECLARED"]
        hits.append(hit)

    from AgentOS.knowledge.decisions import decisions_index

    for row in decisions_index.index(root)["decisions"]:
        text = f"{row['question']} {row['target']} {row['change_level']}"
        hit = _hit(source="deliberation.decisions", ident=row["decision_id"],
                   title=row["question"], text=text, query_tokens=query_tokens,
                   authority_owner="deliberation/decisions（正式决策 = 权威）",
                   citation=f"{row['decision_id']} status={row['status']} "
                            f"authority={row['authority_path']}")
        hit["authoritative"] = hit["score"] > 0 and row["status"] == "ACCEPTED"
        hits.append(hit)

    from AgentOS.governance.policies import policies as policy_mod
    for row in policy_mod.list_policies(root):
        hit = _hit(source="governance.policies", ident=row["policy_id"],
                   title=row.get("statement", ""),
                   text=" ".join([row.get("statement", ""),
                                  row.get("failure_prevented", "")]),
                   query_tokens=query_tokens,
                   authority_owner="governance/policies（ACTIVE 规则 = 权威）",
                   citation=f"{row['policy_id']} status={row.get('status')}")
        hit["authoritative"] = hit["score"] > 0 and row.get("status") == "ACTIVE"
        hits.append(hit)

    from AgentOS.evolution import incidents as incident_mod
    for row in incident_mod.list_incidents(root):
        hits.append(_hit(source="evolution.incidents", ident=row["incident_id"],
                         title=row.get("title", ""),
                         text=" ".join([row.get("title", ""), row.get("description", ""),
                                        row.get("root_cause", "")]),
                         query_tokens=query_tokens,
                         authority_owner="evolution/incidents（历史事实，⛔ 不作当前要求）",
                         citation=f"{row['incident_id']} status={row.get('status')}"))

    _link_sources(hits)
    vector_scores = _vector_scores(query, [hit["_text"] for hit in hits])
    for hit, score in zip(hits, vector_scores):
        hit["vector_score"] = score

    seeds = {(hit["origin"], hit["id"]) for hit in hits
             if hit["score"] > 0 or hit["vector_score"] > 0}
    selected = []
    for hit in hits:
        node = (hit["origin"], hit["id"])
        linked = any(neighbor in seeds for neighbor in hit["_graph_neighbors"])
        hit["graph_score"] = 0.5 if linked and node not in seeds else (1.0 if linked else 0.0)
        if method == "lexical":
            include, rank_score = hit["score"] > 0, float(hit["score"])
        elif method == "vector":
            include, rank_score = hit["vector_score"] > 0, hit["vector_score"]
        elif method == "graph":
            direct = hit["score"] > 0 or hit["vector_score"] > 0
            include = direct or linked
            rank_score = 1.0 if direct else hit["graph_score"]
        else:
            include = hit["score"] > 0 or hit["vector_score"] > 0 or linked
            rank_score = hit["score"] + hit["vector_score"] + hit["graph_score"]
        if include:
            hit["rank_score"] = rank_score
            selected.append(hit)

    ranked = sorted(selected, key=lambda hit: (-hit["rank_score"], hit["origin"], hit["id"]))
    public_hits = [{key: value for key, value in hit.items() if not key.startswith("_")}
                   for hit in ranked[:limit]]
    source_truncated = len(source_records) > len(scanned_sources)
    partial = source_truncated or bool(unreadable)
    return {"query": query, "method": method, "hits": public_hits,
            "total_scored": len(ranked),
            "source_scan": {"status": "PARTIAL" if partial else "COMPLETE",
                            "total": len(source_records), "scanned": len(scanned_sources),
                            "read": len(scanned_sources) - len(unreadable),
                            "truncated": source_truncated,
                            "unreadable": unreadable},
            "boundary": "检索命中不等于需求/决策权威；请按 authority_owner 回原文核对。"}


def fuse(channels: list[list[dict]], *, limit: int = 10) -> list[dict]:
    """RRF 只融合排名；当前权威单独分组，不被历史相似度覆盖。"""
    rows, scores = {}, {}
    for channel in channels:
        seen = set()
        for rank, hit in enumerate(channel, 1):
            key = (hit.get("origin"), hit.get("id"))
            if key in seen:
                continue
            seen.add(key)
            rows.setdefault(key, hit)
            scores[key] = scores.get(key, 0.0) + 1 / (60 + rank)
    keys = sorted(rows, key=lambda key: (
        not (rows[key].get("authoritative") and rows[key].get("partition") == "canonical"),
        -scores[key], str(key)))
    return [{**rows[key], "rank_score": scores[key]} for key in keys[:limit]]


def search(query: str, root: str = "", *, limit: int = 10, method: str = "hybrid",
           repo_root=None, partitions=None, scope: str = "",
           model_name: str = "", model_cache: str = "") -> dict:
    """旧来源接口保持兼容；给定项目时消费同一权威派生索引。"""
    import sqlite3

    from AgentOS.core.errors import AgentOSError

    if not isinstance(query, str) or not query.strip():
        raise ValueError("检索查询不能为空")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 256:
        raise ValueError("limit 必须是1..256的正整数")
    if method not in ("lexical", "vector", "graph", "hybrid", "semantic"):
        raise ValueError("method 必须是 lexical/vector/graph/hybrid/semantic")
    if method == "semantic" and (repo_root is None or not model_name):
        raise ValueError("semantic 需要显式项目与本地 model_name/model_cache")
    if repo_root is None:
        legacy = _legacy_search(query, root, limit=limit, method=method)
        legacy["vector_backend"] = "sparse-tfidf-not-semantic"
        return legacy
    from AgentOS.knowledge.retrieval import index

    allowed = set(partitions if partitions is not None else ("canonical", "source", "work"))
    # 工程查询不先读全部来源再丢弃结果；尤其不能探入其他scope/任务片的记忆正文。
    legacy = {"query": query, "method": method, "hits": [],
              "vector_backend": "sparse-tfidf-not-semantic",
              "source_scan": {"status": "NOT_REQUESTED", "reason": "project-scoped retrieval"}}
    try:
        current = index.search(query, repo_root, root, limit=limit,
                               partitions=list(allowed), scope=scope)
    except (OSError, ValueError, sqlite3.Error, AgentOSError) as exc:
        current = {"hits": [], "index_status": "UNAVAILABLE",
                   "problems": [{"kind": "PROJECT_INDEX_UNAVAILABLE", "detail": str(exc)}]}
    channels = [] if method in ("semantic", "vector") else [current.get("hits", [])]
    if method == "vector":
        corpus = index.candidates(repo_root, root, partitions=list(allowed), scope=scope, limit=256)
        candidates = corpus.get("hits", [])
        scores = _vector_scores(query, [hit.get("text", hit.get("snippet", "")) for hit in candidates])
        channels.append(sorted(({**hit, "vector_score": score} for hit, score in zip(candidates, scores)
                                if score > 0), key=lambda hit: -hit["vector_score"]))
        current = corpus
    graph = {"status": "NOT_REQUESTED"}
    if method in ("graph", "hybrid") and "source" in allowed:
        try:
            from AgentOS.knowledge import code_graph
            graph = code_graph.related(query, repo_root, limit=min(limit, 50), scope=scope)
            graph["requested_limit"] = limit
            graph["candidate_limit"] = min(limit, 50)
        except (ImportError, OSError, sqlite3.Error, AgentOSError) as exc:
            graph = {"status": "UNAVAILABLE", "hits": [], "problems": [str(exc)]}
        channels.append(graph.get("hits", []))
    semantic = {"status": "NOT_REQUESTED"}
    if model_name:
        from AgentOS.knowledge.retrieval.semantic import rerank
        # 独立语义召回必须搜索同scope有界语料，不能只重排词法TopK。
        corpus = index.candidates(repo_root, root, partitions=list(allowed), scope=scope, limit=256)
        semantic = rerank(query, corpus.get("hits", []), model_name=model_name,
                          model_cache=model_cache, limit=limit)
        semantic["candidate_scan"] = {key: value for key, value in corpus.items() if key != "hits"}
        if semantic.get("status") in ("OK", "COMPLETE", "PARTIAL"):
            channels.append(semantic["hits"])
    return {**legacy, "hits": fuse(channels, limit=limit),
            "project_index": {key: value for key, value in current.items() if key != "hits"},
            "semantic": {key: value for key, value in semantic.items() if key != "hits"},
            "graph": {key: value for key, value in graph.items() if key != "hits"},
            "retrieval_partitions": sorted(allowed)}
