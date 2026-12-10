"""可选本地语义检索后端（FastEmbed / sentence-transformers）与单持有者本地 Qdrant 上下文。

约束：
- 严禁以 TF-IDF 冒充语义向量；依赖、模型或本地缓存不可用时显式返回 `status="UNAVAILABLE"`。
- 禁止自动联网下载：强制离线环境变量与 `local_files_only=True`，未命中本地缓存直接拒绝。
- 严禁修改命中上的 `authoritative` / `authority_owner` 权威标记；仅读取命中的 `snippet`/`text` 字段，不读取任意文件路径。
"""
from __future__ import annotations

import fcntl
import gc
import hashlib
import importlib
import math
import os
import threading
from collections import OrderedDict
from collections.abc import Iterable
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any

FASTEMBED_MODELS = frozenset({"Qwen/Qwen3-Embedding-0.6B-Q"})
SENTENCE_TRANSFORMERS_MODELS = frozenset({"BAAI/bge-m3"})

_MODEL_LOCK = threading.Lock()
_INFERENCE_LOCK = threading.RLock()
_VECTOR_CACHE: OrderedDict[tuple[int, str], list[float]] = OrderedDict()
_LOADED_MODELS: dict[tuple, Any] = {}
_MODEL_OWNER_FD: int | None = None
_MODEL_OWNER_CACHE = ""


def _release_model_owner() -> None:
    global _MODEL_OWNER_FD, _MODEL_OWNER_CACHE
    if _MODEL_OWNER_FD is not None:
        os.close(_MODEL_OWNER_FD)
    _MODEL_OWNER_FD, _MODEL_OWNER_CACHE = None, ""


def _claim_model_owner(model_cache: str) -> bool:
    """同一缓存跨进程只允许一个模型持有者；这不是共享查询服务或RAM预算器。"""
    global _MODEL_OWNER_FD, _MODEL_OWNER_CACHE
    cache = str(Path(model_cache).resolve())
    if _MODEL_OWNER_FD is not None and _MODEL_OWNER_CACHE == cache:
        return True
    _release_model_owner()
    fd = os.open(Path(cache) / ".agentos-model-owner.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return False
    _MODEL_OWNER_FD, _MODEL_OWNER_CACHE = fd, cache
    return True


def clear_model_cache() -> None:
    """释放已加载的本地向量模型实例并触发 gc，供串行实验切换模型时调用。"""
    with _INFERENCE_LOCK, _MODEL_LOCK:
        _VECTOR_CACHE.clear()
        if _LOADED_MODELS:
            _LOADED_MODELS.clear()
            gc.collect()
        _release_model_owner()


def _resolve_backend(model_name: str) -> str | None:
    if model_name in FASTEMBED_MODELS:
        return "fastembed"
    if model_name in SENTENCE_TRANSFORMERS_MODELS:
        return "sentence_transformers"
    return None


def _hit_text(hit: dict) -> str:
    for key in ("text", "_text", "snippet", "title"):
        val = hit.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _filter_hits(
    hits: Iterable[dict],
    *,
    allowed_origins: Iterable[str] | None = None,
    allowed_ids: Iterable[str] | None = None,
    scope: str | None = None,
) -> list[dict]:
    origins_set = set(allowed_origins) if allowed_origins is not None else None
    ids_set = set(allowed_ids) if allowed_ids is not None else None
    out: list[dict] = []
    for hit in hits:
        if origins_set is not None and hit.get("origin") not in origins_set:
            continue
        if ids_set is not None and hit.get("id") not in ids_set:
            continue
        if scope is not None and hit.get("scope") != scope:
            continue
        out.append(hit)
    return out


@contextmanager
def _offline_env():
    keys = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")
    prev = {k: os.environ.get(k) for k in keys}
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    try:
        yield
    finally:
        for k, val in prev.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val


def _has_cached_files(model_cache: str) -> bool:
    if not model_cache or not isinstance(model_cache, str):
        return False
    root = Path(model_cache)
    if not root.is_dir():
        return False
    return any(p.is_file() for p in root.rglob("*"))


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError(f"embedding dimension mismatch: {len(a)} != {len(b)}")
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _load_embedder(backend: str, model_name: str, model_cache: str, *,
                   max_length: int = 512, threads: int = 1) -> tuple[Any | None, str | None]:
    if not _has_cached_files(model_cache):
        return None, f"model_cache_missing_or_empty: {model_cache}"

    cache_key = (backend, model_name, os.path.abspath(model_cache), max_length, threads)
    with _MODEL_LOCK:
        cached = _LOADED_MODELS.get(cache_key)
        if cached is not None:
            return cached, None

        if _LOADED_MODELS:
            _LOADED_MODELS.clear()
            _VECTOR_CACHE.clear()
            gc.collect()

        try:
            if not _claim_model_owner(model_cache):
                return None, "model_cache_owner_busy"
            if backend == "fastembed":
                mod = importlib.import_module("fastembed")
                cls = mod.TextEmbedding
                with _offline_env():
                    embedder = cls(
                        model_name=model_name,
                        cache_dir=model_cache,
                        local_files_only=True,
                        threads=threads,
                        max_length=max_length,
                    )
            elif backend == "sentence_transformers":
                mod = importlib.import_module("sentence_transformers")
                cls = mod.SentenceTransformer
                with _offline_env():
                    embedder = cls(
                        model_name,
                        cache_folder=model_cache,
                        local_files_only=True,
                    )
                    embedder.max_seq_length = max_length
            else:
                return None, f"unsupported_backend: {backend}"
        except ImportError as exc:
            _release_model_owner()
            return None, f"dependency_unavailable: {exc.name or backend}"
        except TypeError as exc:
            _release_model_owner()
            return None, f"local_files_only_unsupported: {exc}"
        except Exception as exc:  # noqa: BLE001 — 保留明确不可用原因
            _release_model_owner()
            return None, f"model_load_failed: {type(exc).__name__}: {exc}"

        _LOADED_MODELS[cache_key] = embedder
        return embedder, None


def _encode(backend: str, embedder: Any, texts: list[str], *,
            batch_size: int = 2, threads: int = 1) -> list[list[float]]:
    raw = []
    if backend == "fastembed":
        for offset in range(0, len(texts), batch_size):
            raw.extend(embedder.embed(texts[offset:offset + batch_size], batch_size=batch_size))
    elif backend == "sentence_transformers":
        torch = importlib.import_module("torch")
        previous_threads = torch.get_num_threads()
        try:
            torch.set_num_threads(threads)
            for offset in range(0, len(texts), batch_size):
                raw.extend(embedder.encode(texts[offset:offset + batch_size],
                    normalize_embeddings=True, batch_size=batch_size))
        finally:
            torch.set_num_threads(previous_threads)
    else:
        raise RuntimeError(f"unsupported backend: {backend}")

    if len(raw) != len(texts):
        raise ValueError(f"embedding count mismatch: expected {len(texts)}, got {len(raw)}")

    vectors: list[list[float]] = []
    expected_dim: int | None = None
    for idx, vec in enumerate(raw):
        floats = [float(x) for x in vec]
        if not floats:
            raise ValueError(f"empty embedding vector at index {idx}")
        if expected_dim is None:
            expected_dim = len(floats)
        elif len(floats) != expected_dim:
            raise ValueError(
                f"embedding dimension mismatch at index {idx}: expected {expected_dim}, got {len(floats)}"
            )
        if not all(math.isfinite(x) for x in floats):
            raise ValueError(f"non-finite embedding value at index {idx}")
        vectors.append(floats)
    return vectors


def _encode_cached(backend, embedder, texts, *, batch_size, threads):
    """缓存至多256个文档向量；查询实时编码，模型实例切换时失效。"""
    keys = [(id(embedder), hashlib.sha256(text.encode("utf-8")).hexdigest()) for text in texts[1:]]
    resolved, pending = {}, {}
    cache_hits = 0
    for key, text in zip(keys, texts[1:], strict=True):
        if key in _VECTOR_CACHE:
            resolved[key] = _VECTOR_CACHE[key]
            _VECTOR_CACHE.move_to_end(key)
            cache_hits += 1
        else:
            pending.setdefault(key, text)
    encoded = _encode(backend, embedder, [texts[0], *pending.values()],
                      batch_size=batch_size, threads=threads)
    for key, vector in zip(pending, encoded[1:], strict=True):
        resolved[key] = vector
        _VECTOR_CACHE[key] = vector
        if len(_VECTOR_CACHE) > 256:
            _VECTOR_CACHE.popitem(last=False)
    return [encoded[0], *[resolved[key] for key in keys]], {
        "document_hits": cache_hits, "new_documents": len(pending),
        "stored_documents": len(_VECTOR_CACHE), "limit": 256}


def _attention_lengths(features, expected):
    masks = features["attention_mask"]
    if hasattr(masks, "tolist"):
        masks = masks.tolist()
    if not isinstance(masks, (list, tuple)) or len(masks) != expected:
        raise ValueError("token审计attention_mask行数不匹配")
    lengths = []
    for row in masks:
        if not isinstance(row, (list, tuple)) or not row or any(value not in (0, 1) for value in row):
            raise ValueError("token审计attention_mask必须为非空二值序列")
        lengths.append(int(sum(row)))
    return lengths


def _audit_token_lengths(embedder, originals, texts, *, batch_size):
    """仅观测已加载BGE的实际分词；不输出正文，不改变编码输入。"""
    full_lengths, actual_lengths = [], []
    for offset in range(0, len(texts), batch_size):
        original_batch = originals[offset:offset + batch_size]
        actual_batch = texts[offset:offset + batch_size]
        full = embedder.tokenizer(
            [text.strip() for text in original_batch], padding=False, truncation=False,
            add_special_tokens=True, return_attention_mask=True)
        actual = embedder.tokenize(actual_batch)
        full_lengths.extend(_attention_lengths(full, len(original_batch)))
        actual_lengths.extend(_attention_lengths(actual, len(actual_batch)))
    if any(actual > full for full, actual in zip(full_lengths, actual_lengths, strict=True)):
        raise ValueError("实际token长度超过未截断长度，无法确认输入变换")
    clipped = [actual < full for full, actual in zip(full_lengths, actual_lengths, strict=True)]
    return {"status": "MEASURED", "input_count": len(texts),
            "untruncated_max_tokens": max(full_lengths, default=0),
            "actual_max_tokens": max(actual_lengths, default=0),
            "truncated_inputs": sum(clipped), "query_truncated": clipped[0],
            "document_truncated_count": sum(clipped[1:]),
            "includes_special_tokens": True,
            "basis": "loaded_tokenizer_vs_tokenize_attention_mask"}


def _serial_inference(function):
    @wraps(function)
    def call(*args, **kwargs):
        if not _INFERENCE_LOCK.acquire(timeout=5):
            return {"status": "UNAVAILABLE", "reason": "model_inference_busy", "hits": []}
        try:
            return function(*args, **kwargs)
        finally:
            _INFERENCE_LOCK.release()
    return call


def _unavailable(
    *,
    reason: str,
    backend: str | None,
    model_name: str,
    model_cache: str,
    query: str,
    filtered_count: int,
) -> dict:
    return {
        "status": "UNAVAILABLE",
        "reason": reason,
        "backend": backend,
        "model_name": model_name,
        "model_cache": model_cache,
        "query": query,
        "hits": [],
        "filtered_count": filtered_count,
        "authoritative_modified": False,
        "execution_mode": "single_owner_local_not_shared_service",
        "resource_admission": "NOT_ENFORCED_BY_BACKEND",
    }


@_serial_inference
def rerank(
    query: str,
    hits: Iterable[dict],
    *,
    model_name: str = "Qwen/Qwen3-Embedding-0.6B-Q",
    model_cache: str,
    limit: int = 10,
    allowed_origins: Iterable[str] | None = None,
    allowed_ids: Iterable[str] | None = None,
    scope: str | None = None,
    batch_size: int = 2,
    max_length: int = 512,
    threads: int = 1,
    audit_tokens: bool = False,
) -> dict:
    """本地有界语义排序；可显式审计BGE实际token截断，不改变默认路径。"""
    query = (query or "").strip()
    if not query:
        raise ValueError("query 不能为空")
    if not isinstance(audit_tokens, bool):
        raise TypeError("audit_tokens 必须是bool")
    backend = _resolve_backend(model_name)
    length_limit = 4096 if backend == "sentence_transformers" else 2048
    for name, value, maximum in (("limit", limit, 512), ("batch_size", batch_size, 8),
                                  ("max_length", max_length, length_limit), ("threads", threads, 4)):
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
            raise ValueError(f"{name} 必须是1..{maximum}的正整数")

    filtered = _filter_hits(
        hits,
        allowed_origins=allowed_origins,
        allowed_ids=allowed_ids,
        scope=scope,
    )

    if backend is None:
        return _unavailable(
            reason=f"unsupported_model: {model_name}",
            backend=None,
            model_name=model_name,
            model_cache=model_cache,
            query=query,
            filtered_count=len(filtered),
        )

    if len(filtered) > 512:
        return _unavailable(reason="candidate_limit_exceeded: 512", backend=backend,
            model_name=model_name, model_cache=model_cache, query=query, filtered_count=len(filtered))
    embedder, err = _load_embedder(backend, model_name, model_cache,
                                  max_length=max_length, threads=threads)
    if err is not None or embedder is None:
        return _unavailable(
            reason=err or "model_unavailable",
            backend=backend,
            model_name=model_name,
            model_cache=model_cache,
            query=query,
            filtered_count=len(filtered),
        )

    if not filtered and not audit_tokens:
        return {
            "status": "OK",
            "backend": backend,
            "model_name": model_name,
            "model_cache": model_cache,
            "query": query,
            "hits": [],
            "filtered_count": 0,
            "authoritative_modified": False,
        "execution_mode": "single_owner_local_not_shared_service",
        "resource_admission": "NOT_ENFORCED_BY_BACKEND",
        }

    originals = [query, *[_hit_text(hit) for hit in filtered]]
    texts = [text[:max_length * 4] for text in originals]
    truncated = any(len(text) > max_length * 4 for text in originals)
    token_audit = None
    if audit_tokens:
        try:
            if backend != "sentence_transformers":
                raise ValueError("token审计仅支持已加载的BGE后端")
            token_audit = _audit_token_lengths(embedder, originals, texts, batch_size=batch_size)
        except Exception as exc:  # noqa: BLE001 — 未观测不能冒充未截断
            return {**_unavailable(reason=f"token_audit_failed: {type(exc).__name__}: {exc}",
                    backend=backend, model_name=model_name, model_cache=model_cache,
                    query=query, filtered_count=len(filtered)),
                    "token_audit": {"status": "UNAVAILABLE"}}
    try:
        vectors, cache_stats = _encode_cached(backend, embedder, texts,
                                              batch_size=batch_size, threads=threads)
    except Exception as exc:  # noqa: BLE001
        return _unavailable(
            reason=f"encode_failed: {type(exc).__name__}: {exc}",
            backend=backend,
            model_name=model_name,
            model_cache=model_cache,
            query=query,
            filtered_count=len(filtered),
        )

    query_vec = vectors[0]
    doc_vecs = vectors[1:]
    scored: list[dict] = []
    for hit, vec in zip(filtered, doc_vecs):
        item = {k: v for k, v in hit.items() if not k.startswith("_")}
        item["semantic_score"] = _cosine(query_vec, vec) if _hit_text(hit) else 0.0
        scored.append(item)

    ranked = sorted(
        scored,
        key=lambda row: (-row["semantic_score"], str(row.get("origin", "")), str(row.get("id", ""))),
    )
    return {
        "status": "PARTIAL" if truncated or (token_audit and token_audit["truncated_inputs"]) else "OK",
        "batch_size": batch_size, "max_length": max_length, "threads": threads,
        "input_text_truncated": truncated,
        **({"token_audit": token_audit} if audit_tokens else {}),
        "embedding_cache": cache_stats,
        "backend": backend,
        "model_name": model_name,
        "model_cache": model_cache,
        "query": query,
        "hits": ranked[:limit],
        "filtered_count": len(filtered),
        "authoritative_modified": False,
        "execution_mode": "single_owner_local_not_shared_service",
        "resource_admission": "NOT_ENFORCED_BY_BACKEND",
    }


class QdrantLocalStore:
    """Single-owner local Qdrant context manager; acquires exclusive flock and closes on exit."""

    def __init__(self, path: str) -> None:
        if not path or not isinstance(path, str):
            raise ValueError("Qdrant path 必须是非空字符串")
        self.path = path
        self.client: Any = None
        self.available: bool = False
        self.reason: str | None = None
        self._lock_fh: Any = None

    def __enter__(self):
        os.makedirs(self.path, exist_ok=True)
        lock_path = os.path.join(self.path, ".qdrant.lock")
        fh = open(lock_path, "a+", encoding="utf-8")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            raise RuntimeError(f"Qdrant 本地目录已被其他进程持有：{self.path}") from exc
        self._lock_fh = fh

        try:
            mod = importlib.import_module("qdrant_client")
            client_cls = mod.QdrantClient
            self.client = client_cls(path=self.path)
            self.available = True
            self.reason = None
        except ImportError:
            self.client = None
            self.available = False
            self.reason = "dependency_unavailable: qdrant_client"
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            if self.client is not None:
                self.client.close()
        finally:
            self.client = None
            self.available = False
            if self._lock_fh is not None:
                try:
                    fcntl.flock(self._lock_fh.fileno(), fcntl.LOCK_UN)
                finally:
                    self._lock_fh.close()
                    self._lock_fh = None
