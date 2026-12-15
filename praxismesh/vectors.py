"""可选本地 dense 检索；SQLite 始终拥有记忆内容、可见性与失效事实。"""
from __future__ import annotations

from array import array
from collections import OrderedDict
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import uuid

from .context import ContextEngine, ContextScope

_NAMESPACE = uuid.UUID("8d0a5082-5f3b-4e8d-919a-2be5b44f150d")


def _python_vectors(value, count, dimension):
    if not isinstance(value, list) or len(value) != count:
        raise ValueError("Embedding 返回条数与输入不一致")
    output = []
    for row in value:
        if not isinstance(row, list) or len(row) != dimension:
            raise ValueError("Embedding 维度不匹配")
        if any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) for item in row):
            raise ValueError("Embedding 必须是有限数值")
        if not any(row):
            raise ValueError("零向量无法用于 cosine 检索")
        output.append([float(item) for item in row])
    return output


try:
    from praxismesh_context_kernel import vectors as _vectors
except ModuleNotFoundError as exc:
    if exc.name != "praxismesh_context_kernel":
        raise
    _vectors = _python_vectors


class BGEM3Embedder:
    """显式加载已有本地 BGE-M3 dense 权重；不下载、不执行模型目录里的自定义代码。"""
    dimension = 1024
    model_id = "BAAI/bge-m3:dense"

    def __init__(self, model_path, *, batch_size=2):
        path = Path(model_path).expanduser().resolve(strict=True)
        if not path.is_dir() or type(batch_size) is not int or not 1 <= batch_size <= 8:
            raise ValueError("须提供已有本地模型目录，batch_size 为 1–8")
        modules_path = path / "modules.json"
        if not modules_path.is_file() or modules_path.stat().st_size > 65536:
            raise ValueError("需要有界的 SentenceTransformers modules.json，不自动下载或转换模型")
        modules = json.loads(modules_path.read_text(encoding="utf-8"))
        allowed = {"sentence_transformers.models.Transformer", "sentence_transformers.models.Pooling",
                   "sentence_transformers.models.Normalize"}
        if (not isinstance(modules, list) or not 1 <= len(modules) <= 3
                or any(not isinstance(item, dict) or item.get("type") not in allowed for item in modules)):
            raise ValueError("仅支持标准 Transformer/Pooling/Normalize，不导入模型声明的自定义模块")
        for item in modules:
            relative = item.get("path", "")
            if not isinstance(relative, str) or not (path / relative).resolve().is_relative_to(path):
                raise ValueError("模型模块路径不得逃逸所选目录")
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise ImportError("BGE-M3 需要可选 embeddings 依赖；Core 不安装 torch 或下载模型") from exc
        self.batch_size = batch_size
        self.model = SentenceTransformer(str(path), device="cpu", local_files_only=True,
                                         trust_remote_code=False, model_kwargs={"use_safetensors": True})

    def encode(self, texts):
        if (not isinstance(texts, list) or not 1 <= len(texts) <= 100
                or any(not isinstance(text, str) or not text.strip() or len(text) > 64000 for text in texts)):
            raise ValueError("Embedding 输入须为 1–100 段、每段 1–64000 字符的显式记忆")
        value = self.model.encode(texts, batch_size=self.batch_size, show_progress_bar=False,
                                  normalize_embeddings=True, convert_to_numpy=True).tolist()
        return _vectors(value, len(texts), self.dimension)


_ONNX_REGISTRATION_LOCK = threading.Lock()


class BGEM3ONNXEmbedder:
    """官方 BGE-M3 ONNX dense；复用 FastEmbed 的 tokenizer／CLS／归一化，永不自动下载。"""
    dimension = 1024
    model_id = "BAAI/bge-m3:onnx:dense"
    _registered_name = "praxismesh/bge-m3-dense-local"

    def __init__(self, model_path, *, batch_size=1, threads=2):
        path = Path(model_path).expanduser().resolve(strict=True)
        if (not path.is_dir() or type(batch_size) is not int or not 1 <= batch_size <= 8
                or type(threads) is not int or not 1 <= threads <= 8):
            raise ValueError("须提供已有本地 ONNX 模型目录，batch_size／threads 为 1–8")
        required = {
            "config.json": 65536, "tokenizer_config.json": 65536,
            "special_tokens_map.json": 65536, "tokenizer.json": 32 * 1024 * 1024,
            "onnx/model.onnx": 4 * 1024 * 1024, "onnx/model.onnx_data": 3 * 1024 ** 3,
        }
        for relative, maximum in required.items():
            selected = (path / relative).resolve(strict=True)
            if not selected.is_relative_to(path) or not selected.is_file() or not 0 < selected.stat().st_size <= maximum:
                raise ValueError(f"ONNX 模型文件必须位于所选目录且满足大小预算：{relative}")
        try:
            import onnx
            from fastembed import TextEmbedding
            from fastembed.common.model_description import ModelSource, PoolingType
        except ImportError as exc:
            raise ImportError("BGE-M3 ONNX 需要可选 embeddings-onnx 依赖；不安装 torch、不下载模型") from exc
        model = onnx.load(path / "onnx/model.onnx", load_external_data=False)
        if model.functions or model.training_info or "token_embeddings" not in {value.name for value in model.graph.output}:
            raise ValueError("需要官方 BGE-M3 的标准 ONNX 推理图与 token_embeddings 输出")
        self._check_external_data(model.graph)
        with _ONNX_REGISTRATION_LOCK:
            if not any(item["model"].lower() == self._registered_name for item in TextEmbedding.list_supported_models()):
                TextEmbedding.add_custom_model(
                    model=self._registered_name, pooling=PoolingType.CLS, normalization=True,
                    sources=ModelSource(hf="BAAI/bge-m3"), dim=self.dimension,
                    model_file="onnx/model.onnx", additional_files=["onnx/model.onnx_data"],
                    output_name="token_embeddings", license="MIT",
                    description="Explicit local official BGE-M3 dense ONNX; no automatic download",
                )
        self.batch_size = batch_size
        self.model = TextEmbedding(model_name=self._registered_name, specific_model_path=str(path),
                                   cache_dir=str(path), local_files_only=True, threads=threads,
                                   providers=["CPUExecutionProvider"])

    @classmethod
    def _check_external_data(cls, graph, depth=0):
        if depth > 32:
            raise ValueError("ONNX 图嵌套超过预算")
        tensors = list(graph.initializer)
        sparse = list(graph.sparse_initializer)
        for node in graph.node:
            for attribute in node.attribute:
                if attribute.HasField("t"):
                    tensors.append(attribute.t)
                tensors.extend(attribute.tensors)
                if attribute.HasField("sparse_tensor"):
                    sparse.append(attribute.sparse_tensor)
                sparse.extend(attribute.sparse_tensors)
                if attribute.HasField("g"):
                    cls._check_external_data(attribute.g, depth + 1)
                for child in attribute.graphs:
                    cls._check_external_data(child, depth + 1)
        for value in sparse:
            tensors.extend((value.values, value.indices))
        for tensor in tensors:
            if tensor.external_data:
                locations = [item.value for item in tensor.external_data if item.key == "location"]
                if locations != ["model.onnx_data"]:
                    raise ValueError("ONNX 外部权重只能引用同目录 model.onnx_data，不能逃逸或访问其他文件")

    def encode(self, texts):
        if (not isinstance(texts, list) or not 1 <= len(texts) <= 100
                or any(not isinstance(text, str) or not text.strip() or len(text) > 64000 for text in texts)):
            raise ValueError("Embedding 输入须为 1–100 段、每段 1–64000 字符的显式记忆")
        value = [vector.tolist() for vector in self.model.embed(texts, batch_size=self.batch_size, parallel=None)]
        return _vectors(value, len(texts), self.dimension)


class QdrantMemoryIndex:
    """仅 Qdrant 本地模式；不接受 URL、API key 或自动模型推理配置。"""
    def __init__(self, path, embedder, *, collection="praxismesh_context_dense"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", collection):
            raise ValueError("无效 collection 名称")
        dimension, model_id = getattr(embedder, "dimension", None), getattr(embedder, "model_id", None)
        if type(dimension) is not int or not 1 <= dimension <= 8192:
            raise ValueError("Embedding 必须声明 1–8192 的维度")
        if not isinstance(model_id, str) or not model_id.strip() or len(model_id) > 256:
            raise ValueError("Embedding 必须明确 model_id，不能从向量维度猜模型")
        try:
            from qdrant_client import QdrantClient, models
        except ImportError as exc:
            raise ImportError("本地向量索引需要可选 vectors 依赖；默认仍可使用 SQLite FTS5") from exc
        directory = Path(path).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.embedder, self.dimension, self.model_id = embedder, dimension, model_id
        self.collection, self.models = collection, models
        # 宿主可跨线程借用；所有编码与 client 操作由同一锁串行保护。
        self._lock = threading.RLock()
        self._query_vectors = OrderedDict()
        self.client = QdrantClient(path=str(directory), force_disable_check_same_thread=True)
        try:
            if not self.client.collection_exists(collection):
                self.client.create_collection(collection, vectors_config=models.VectorParams(size=dimension, distance=models.Distance.COSINE))
            parameters = self.client.get_collection(collection).config.params.vectors
            if not isinstance(parameters, models.VectorParams) or parameters.size != dimension or parameters.distance != models.Distance.COSINE:
                raise ValueError("已有 collection 维度或距离不匹配；选择新 collection，不覆盖索引")
        except BaseException:
            self.close()
            raise

    def close(self):
        with self._lock:
            self._query_vectors.clear()
            self.client.close()

    def _query_vector(self, query):
        # 在索引锁内仅复用本模型的编码，不保留查询原文、命中记录或可见性判断。
        key = hashlib.blake2b(query.encode(), digest_size=16).digest()
        cached = self._query_vectors.get(key)
        if cached is None:
            cached = _vectors(self.embedder.encode([query]), 1, self.dimension)[0]
            self._query_vectors[key] = array("d", cached)
            if len(self._query_vectors) > 16:
                self._query_vectors.popitem(last=False)
            return cached
        self._query_vectors.move_to_end(key)
        return cached.tolist()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _point_id(self, record_id):
        return str(uuid.uuid5(_NAMESPACE, self.model_id + ":" + record_id))

    @staticmethod
    def _visibility_key(engine, record):
        scope, owner = record["scope"], record["owner_id"]
        if scope == "task":
            task = engine.store.connection.execute("SELECT workspace_id,slice_id FROM tasks WHERE id=?", (owner,)).fetchone()
            if task is None:
                raise ValueError("记忆的 Task 归属不存在")
            return "slice:" + task["workspace_id"] + ":" + task["slice_id"]
        return scope + ":" + owner

    def for_scope(self, store, scope: ContextScope):
        engine = ContextEngine(store)
        engine._validate_scope(scope)
        return _ScopedVectorSearch(self, engine, scope)

    def index(self, store, scope: ContextScope, record_ids):
        if (not isinstance(record_ids, list) or not 1 <= len(record_ids) <= 100
                or any(not isinstance(item, str) for item in record_ids) or len(set(record_ids)) != len(record_ids)):
            raise ValueError("每次索引须明确选择 1–100 个不同记忆 ID，不自动导入会话")
        engine = ContextEngine(store)
        records = [engine.get(scope, record_id) for record_id in record_ids]
        payloads = [{"record_id": row["id"], "updated_at": row["updated_at"],
                     "visibility": self._visibility_key(engine, row), "embedding_model": self.model_id}
                    for row in records]
        with self._lock:
            vectors = _vectors(self.embedder.encode([row["content"] for row in records]), len(records), self.dimension)
            points = [self.models.PointStruct(id=self._point_id(row["id"]), vector=vector, payload=payload)
                      for row, vector, payload in zip(records, vectors, payloads)]
            self.client.upsert(self.collection, points=points, wait=True)
        return {"indexed": len(points), "model_id": self.model_id, "dimension": self.dimension,
                "mode": "local", "content_stored_in_vector_payload": False}


class _ScopedVectorSearch:
    def __init__(self, index, engine, scope):
        self.index, self.engine, self.scope = index, engine, scope

    def search(self, query, limit):
        if not isinstance(query, str) or not query.strip() or len(query) > 400 or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("向量查询须为 1–400 字符，limit 为 1–200")
        self.engine._validate_scope(self.scope)
        keys = ["global:global", "workspace:" + self.scope.workspace_id]
        if self.scope.task_id:
            keys.append("slice:" + self.scope.workspace_id + ":" + self.scope.slice_id)
        if self.scope.session_owner:
            keys.append("session:" + self.scope.session_owner)
        index, models = self.index, self.index.models
        with index._lock:
            vector = index._query_vector(query)
            hits = index.client.query_points(index.collection, query=vector, limit=limit, with_payload=True,
                query_filter=models.Filter(must=[
                    models.FieldCondition(key="embedding_model", match=models.MatchValue(value=index.model_id)),
                    models.FieldCondition(key="visibility", match=models.MatchAny(any=keys)),
                ])).points
        output = []
        for hit in hits:
            payload = hit.payload or {}
            record_id = payload.get("record_id")
            if not isinstance(record_id, str) or str(hit.id) != index._point_id(record_id):
                continue
            try:
                current = self.engine.get(self.scope, record_id)
            except ValueError:
                continue
            # 旧索引不能以过时向量给已更新内容背书；FTS5 仍能检索当前内容。
            if current["updated_at"] == payload.get("updated_at"):
                output.append(record_id)
        return output
