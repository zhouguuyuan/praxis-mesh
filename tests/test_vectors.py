"""Actual local Qdrant persistence/retrieval; synthetic vectors verify integration, not BGE retrieval quality."""
import json
from pathlib import Path
import sys

import pytest

pytest.importorskip("qdrant_client")

from praxismesh.context import ContextEngine
from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.sdk import Platform
from praxismesh.vectors import QdrantMemoryIndex


class Encoder:
    dimension = 3
    model_id = "synthetic-geometry-v1"

    def encode(self, texts):
        return [[1.0, 0.0, 0.0] if "other" not in text else [0.0, 1.0, 0.0] for text in texts]


@pytest.fixture
def scope(tmp_path):
    source = tmp_path / "project"
    source.mkdir()
    api = Platform(tmp_path / "state")
    workspace = api.workspaces.attach(source)
    engine = ContextEngine(api.store)
    visible = engine.workspace_scope(workspace.id)
    with QdrantMemoryIndex(api.store.home / "vectors", Encoder()) as index:
        yield api, workspace, engine, visible, index
    api.close()


def test_real_local_retrieval_and_stale_invalidation(scope):
    api, _, engine, visible, index = scope
    record = engine.write(visible, "lexically distinct knowledge", source="synthetic geometry")
    assert engine.search(visible, "semanticquery") == []
    assert index.index(api.store, visible, [record["id"]])["indexed"] == 1
    engine.vector = index.for_scope(api.store, visible)
    assert engine.search(visible, "semanticquery")[0]["id"] == record["id"]
    assert engine.vector_status["status"] == "available"
    payloads, _ = index.client.scroll(index.collection, limit=10, with_payload=True)
    assert "content" not in payloads[0].payload
    engine.update(visible, record["id"], content="updated knowledge")
    assert engine.search(visible, "semanticquery") == []  # Stale vectors must not endorse updated content.
    assert engine.search(visible, "updated")[0]["content"] == "updated knowledge"
    index.index(api.store, visible, [record["id"]])
    assert engine.search(visible, "semanticquery")
    engine.invalidate(visible, record["id"])
    assert engine.search(visible, "semanticquery") == []


def test_query_vector_reused_but_hits_and_visibility_are_always_live(scope, monkeypatch):
    api, workspace, engine, visible, index = scope
    record = engine.write(visible, 'unrelated content', source='fixture')
    index.index(api.store, visible, [record['id']])
    calls = []
    original = index.embedder.encode

    def encode(texts):
        calls.append(texts)
        return original(texts)

    monkeypatch.setattr(index.embedder, 'encode', encode)
    for _ in range(3):
        search = index.for_scope(api.store, visible)
        assert search.search('semanticquery', 5) == [record['id']]
    engine.invalidate(visible, record['id'])
    assert search.search('semanticquery', 5) == []
    assert calls == [['semanticquery']]
    for n in range(16):
        search.search(f'distinct{n}', 1)
    search.search('semanticquery', 5)
    assert len(calls) == 18


def test_failed_query_encoding_is_not_cached(scope, monkeypatch):
    api, _, _, visible, index = scope
    search = index.for_scope(api.store, visible)
    with monkeypatch.context() as m:
        m.setattr(index.embedder, 'encode', lambda texts: [[0, 0, 0]])
        with pytest.raises(ValueError, match='Zero vectors cannot support cosine retrieval'):
            search.search('retry', 1)
    assert search.search('retry', 1) == []


def test_nearest_private_points_cannot_leak_or_starve_scope(scope):
    api, workspace, engine, visible, index = scope
    public = engine.write(visible, "other public", source="visible")
    index.index(api.store, visible, [public["id"]])
    task = api.tasks.create(workspace.id, "private", acceptance=["pass"])
    run = api.tasks.create_run(task.id, "synthetic")
    private_scope = engine.scope_for_run(run.id)
    private = [engine.write(private_scope, f"perfect private {n}", source="private", target="task") for n in range(12)]
    session = engine.write(private_scope, "session secret", source="private", target="session")
    index.index(api.store, private_scope, [row["id"] for row in private] + [session["id"]])
    assert index.for_scope(api.store, visible).search("semanticquery", 1) == [public["id"]]
    with pytest.raises(ValueError, match="outside"):
        index.index(api.store, visible, [private[0]["id"]])
    peer = api.tasks.create(workspace.id, "peer", acceptance=["pass"], slice_id=task.slice_id)
    peer_run = api.tasks.create_run(peer.id, "synthetic")
    found = index.for_scope(api.store, engine.scope_for_run(peer_run.id)).search("semanticquery", 100)
    assert private[0]["id"] in found and session["id"] not in found


def test_model_identity_and_persistence(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with Platform(tmp_path / "state") as api:
        ws = api.workspaces.attach(source)
        engine = ContextEngine(api.store)
        scope = engine.workspace_scope(ws.id)
        row = engine.write(scope, "knowledge", source="fixture")
        path = api.store.home / "vectors"
        with QdrantMemoryIndex(path, Encoder()) as index:
            index.index(api.store, scope, [row["id"]])
        with QdrantMemoryIndex(path, Encoder()) as reopened:
            assert reopened.for_scope(api.store, scope).search("semanticquery", 1) == [row["id"]]
        changed = Encoder()
        changed.model_id = "different-model-same-dimension"
        with QdrantMemoryIndex(path, changed) as isolated:
            assert isolated.for_scope(api.store, scope).search("semanticquery", 1) == []
        changed.dimension = 4
        with pytest.raises(ValueError, match="dimensions"):
            QdrantMemoryIndex(path, changed)


@pytest.mark.parametrize("output", [[[0, 0, 0]], [[float("nan"), 1, 0]], [[1, 0]], [[True, 0, 0]], []])
def test_invalid_encoder_data_not_persisted(scope, output):
    api, _, engine, visible, index = scope
    record = engine.write(visible, "valid memory", source="fixture")
    index.embedder.encode = lambda texts: output
    with pytest.raises(ValueError):
        index.index(api.store, visible, [record["id"]])
    assert index.client.count(index.collection).count == 0


def test_platform_run_consumes_real_local_vector_candidates(scope, tmp_path):
    api, workspace, engine, visible, index = scope
    memory = engine.write(visible, "vector-only sentinel", source="synthetic local embedding")
    index.index(api.store, visible, [memory["id"]])
    executable = tmp_path / "native"
    artifact = tmp_path / "received-prompt.txt"
    executable.write_text("#!" + sys.executable + "\nimport sys,json\nfrom pathlib import Path\n"
                          + f"Path({str(artifact)!r}).write_text(sys.stdin.read())\n"
                          + 'print(json.dumps({"type":"result","subtype":"success","is_error":False}))\n')
    executable.chmod(0o700)
    with Platform(api.store.home, context_index=index,
                  runtime_factory=lambda name, home, **kw: ClaudeCodeRuntime(home, executable=str(executable))) as consumer:
        task = consumer.tasks.create(workspace.id, "semanticquery", acceptance=["explicit output checked"])
        run = consumer.run(task.id, "claude-code")
        assert run.status == "succeeded"
        assert consumer.tasks.get(task.id).status == "awaiting_acceptance"
    prompt = artifact.read_text()
    assert "vector-only sentinel" in prompt and memory["id"] in prompt
    assert "data_only" in prompt


def test_vector_failure_degrades_explicitly_without_leaking_error(scope):
    api, workspace, engine, visible, _ = scope
    engine.write(visible, "fallback knowledge", source="fixture")

    class Broken:
        def search(self, query, limit):
            raise RuntimeError("private path/token must not enter prompt")

    engine.vector = Broken()
    assert engine.search(visible, "fallback")
    assert engine.vector_status == {"status": "degraded", "error_type": "RuntimeError", "fallback": "sqlite_fts5"}
    task = api.tasks.create(workspace.id, "fallback", acceptance=["checked"])
    run = api.tasks.create_run(task.id, "synthetic")
    document = engine.build(run.id)
    assert document["retrieval"]["vector"]["status"] == "degraded"
    assert "private path/token" not in json.dumps(document)


def test_packed_cache_is_lossless_and_independent(scope, monkeypatch):
    index = scope[-1]
    expected = [0.123456789012345, -0.0, 1e-300]
    monkeypatch.setattr(index.embedder, 'encode', lambda texts: [expected])
    with index._lock:
        first = index._query_vector('precision')
        first.clear()
        assert index._query_vector('precision') == expected
        assert next(iter(index._query_vectors.values())).itemsize == 8
