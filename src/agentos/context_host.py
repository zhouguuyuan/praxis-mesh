"""可信宿主显式启用本地 Context 向量索引；HTTP 不选择模型或路径。"""
from contextlib import contextmanager


@contextmanager
def open_context_index(*, model_path=None, index_path=None):
    """单一宿主持有模型和索引；默认不导入可选依赖，不扫描或嵌入记忆。"""
    if (model_path is None) != (index_path is None):
        raise ValueError("须同时指定 --context-model 和 --context-index；省略两者使用 SQLite FTS5")
    if model_path is None:
        yield None
        return
    from .vectors import BGEM3ONNXEmbedder, QdrantMemoryIndex
    embedder = BGEM3ONNXEmbedder(model_path)
    with QdrantMemoryIndex(index_path, embedder) as index:
        yield index
