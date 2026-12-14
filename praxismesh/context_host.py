"""Trusted host explicitly enables local Context vectors; HTTP cannot choose models/paths."""
from contextlib import contextmanager


@contextmanager
def open_context_index(*, model_path=None, index_path=None):
    """One host owns model/index; default imports no optional dependencies and scans/embeds no memory."""
    if (model_path is None) != (index_path is None):
        raise ValueError("Specify both --context-model and --context-index; omit both for SQLite FTS5")
    if model_path is None:
        yield None
        return
    from .vectors import BGEM3ONNXEmbedder, QdrantMemoryIndex
    embedder = BGEM3ONNXEmbedder(model_path)
    with QdrantMemoryIndex(index_path, embedder) as index:
        yield index
