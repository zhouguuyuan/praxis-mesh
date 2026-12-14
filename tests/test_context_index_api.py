"""Actual Qdrant + API threadpool; deterministic 2D encoding is not BGE/model acceptance."""
from concurrent.futures import ThreadPoolExecutor
import threading
import time

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("qdrant_client")

from praxismesh.sdk import Platform
from praxismesh.server import create_app
from praxismesh.vectors import QdrantMemoryIndex


class Encoder:
    dimension = 2
    model_id = "api-synthetic-2d"

    def __init__(self):
        self.calls = []
        self.active = 0
        self.maximum = 0

    def encode(self, texts):
        self.active += 1
        self.maximum = max(self.maximum, self.active)
        try:
            time.sleep(0.005)  # Release GIL so overlapping requests reveal missing model locks.
            self.calls.append((threading.get_ident(), list(texts)))
            return [[1.0, 0.0] for _ in texts]
        finally:
            self.active -= 1


@pytest.fixture
def connected(tmp_path):
    home = tmp_path / "state"
    with Platform(home) as service:
        workspaces = []
        for name in ("source", "foreign"):
            root = tmp_path / name
            root.mkdir()
            workspaces.append(service.workspaces.attach(root))
    encoder = Encoder()
    with QdrantMemoryIndex(tmp_path / "vectors", encoder) as index:
        app = create_app(home, token="vector-fixture", context_index=index)
        with TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer vector-fixture"}) as client:
            yield client, home, workspaces, index, encoder
        # create_app borrows the shared index without closing it.
        assert index.client.count(index.collection).count >= 0


def write(client, workspace, content="English-only durable policy"):
    result = client.post(f"/api/workspaces/{workspace.id}/memory", json={"content": content, "source": "fixture:verified"})
    assert result.status_code == 201, result.text
    return result.json()


def search(client, workspace, query="中文无词面交集"):
    response = client.get("/api/memory/search", params={"workspace_id": workspace.id, "q": query})
    assert response.status_code == 200, response.text
    return response.json()


def test_explicit_producer_api_thread_consumption_and_stale_versions(connected):
    client, _, (workspace, _), index, encoder = connected
    record = write(client, workspace)
    assert encoder.calls == []  # SQLite writes never automatically start models.
    assert search(client, workspace)["records"] == []
    route = f"/api/workspaces/{workspace.id}/memory"
    indexed = client.post(route + "/index", json={"record_ids": [record["id"]]})
    assert indexed.status_code == 200, indexed.text
    assert indexed.json()["indexed"] == 1
    response = search(client, workspace)
    assert response["retrieval"] == {"vector": {"status": "available"}}
    assert [row["id"] for row in response["records"]] == [record["id"]]
    assert response["records"][0]["instruction_priority"] == "data_only"
    assert all(thread != threading.get_ident() for thread, _ in encoder.calls)
    # Content updates never secretly reindex; old vectors cannot endorse new versions.
    assert client.patch(route + "/" + record["id"], json={"content": "replacement policy"}).status_code == 200
    assert search(client, workspace)["records"] == []
    assert search(client, workspace, "replacement")["records"]
    assert client.post(route + "/index", json={"record_ids": [record["id"]]}).status_code == 200
    assert search(client, workspace)["records"]
    assert client.post(route + "/" + record["id"] + "/invalidate").status_code == 200
    assert search(client, workspace)["records"] == []
    assert client.post(route + "/index", json={"record_ids": [record["id"]]}).status_code == 404
    points, _ = index.client.scroll(index.collection, with_payload=True)
    assert "content" not in points[0].payload


def test_mixed_scope_batch_is_rejected_before_encoding(connected):
    client, home, (workspace, foreign), index, encoder = connected
    public = write(client, workspace)
    other = write(client, foreign)
    with Platform(home) as service:
        task = service.tasks.create(workspace.id, "private", acceptance=["not executed"])
        run = service.tasks.create_run(task.id, "fixture")
        engine = service.context(run_id=run.id)
        scope = engine.scope_for_run(run.id)
        hidden = [engine.write(scope, "private", source="fixture", target=target) for target in ("task", "session", "global")]
        index.index(service.store, scope, [row["id"] for row in hidden])
    before = len(encoder.calls)
    route = f"/api/workspaces/{workspace.id}/memory/index"
    for record in [other, *hidden]:
        assert client.post(route, json={"record_ids": [public["id"], record["id"]]}).status_code == 404
    assert len(encoder.calls) == before
    assert search(client, workspace)["records"][0]["scope"] == "global"
    assert all(row["scope"] not in {"task", "session"} for row in search(client, workspace)["records"])


@pytest.mark.parametrize("body", [
    {"record_ids": []}, {"record_ids": ["x"] * 101},
    {"record_ids": ["x"], "model_path": "/private/model"},
    {"record_ids": ["x"], "index_path": "/private/index"},
])
def test_http_cannot_select_host_paths_or_unbounded_batches(connected, body):
    client, _, (workspace, _), _, encoder = connected
    assert client.post(f"/api/workspaces/{workspace.id}/memory/index", json=body).status_code == 422
    assert not encoder.calls


def test_index_retains_authentication_and_duplicate_validation(connected):
    client, _, (workspace, _), _, encoder = connected
    record = write(client, workspace)
    route = f"/api/workspaces/{workspace.id}/memory/index"
    body = {"record_ids": [record["id"]]}
    assert client.post(route, json=body, headers={"Authorization": ""}).status_code == 401
    assert client.post(route, json=body, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert client.post(route, json={"record_ids": body["record_ids"] * 2}).status_code == 400
    assert not encoder.calls


def test_concurrent_index_and_queries_serialize_shared_model_and_client(connected):
    client, _, (workspace, _), _, encoder = connected
    record = write(client, workspace)
    route = f"/api/workspaces/{workspace.id}/memory/index"
    def operation(number):
        if number % 2:
            result = client.post(route, json={"record_ids": [record["id"]]})
            assert result.status_code == 200, result.text
        else:
            assert search(client, workspace)["retrieval"]["vector"]["status"] == "available"
    with ThreadPoolExecutor(max_workers=3) as workers:
        list(workers.map(operation, range(12)))
    assert encoder.maximum == 1
    assert search(client, workspace)["records"][0]["id"] == record["id"]


def test_model_failure_keeps_fts_and_does_not_leak_private_errors(connected):
    client, _, (workspace, _), index, _ = connected
    record = write(client, workspace, "fallback policy")
    def broken(_):
        raise RuntimeError("/private/path secret-token")
    index.embedder.encode = broken
    result = search(client, workspace, "fallback")
    assert result["records"][0]["id"] == record["id"]
    assert result["retrieval"]["vector"] == {"status": "degraded", "error_type": "RuntimeError", "fallback": "sqlite_fts5"}
    response = client.post(f"/api/workspaces/{workspace.id}/memory/index", json={"record_ids": [record["id"]]})
    assert response.status_code == 503 and "secret-token" not in response.text and "/private/path" not in response.text


def test_default_app_uses_fts_and_refuses_indexing_without_host_config(tmp_path):
    home = tmp_path / "state"
    root = tmp_path / "source"
    root.mkdir()
    with Platform(home) as service:
        workspace = service.workspaces.attach(root)
    with TestClient(create_app(home, token="default"), base_url="http://127.0.0.1", headers={"Authorization": "Bearer default"}) as client:
        record = write(client, workspace, "FTS default policy")
        assert search(client, workspace, "default")["retrieval"] == {"vector": {"status": "not_configured"}}
        assert client.post(f"/api/workspaces/{workspace.id}/memory/index", json={"record_ids": [record["id"]]}).status_code == 409
