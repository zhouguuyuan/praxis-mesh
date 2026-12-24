"""本地 embedding 的可失败契约；单测使用替身，不联网或下载模型。"""
import asyncio
import base64
import struct
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from orchestra.app import create_app
from orchestra.config import ConfigError, GatewayConfig
from orchestra.embeddings import (
    DIMENSIONS,
    MAX_BODY_BYTES,
    MODEL_ID,
    EmbeddingConfig,
    EmbeddingError,
    LocalEmbeddings,
    parse_embeddings,
)


class FakeTokenizer:
    def encode_batch(self, texts):
        return [SimpleNamespace(ids=list(range(513 if text == "too-long" else 5))) for text in texts]


class FakeModel:
    def embed(self, texts, batch_size, parallel):
        assert batch_size == 4
        assert parallel is None
        return [[float(index + 1)] * DIMENSIONS for index, _ in enumerate(texts)]


@pytest.fixture
def backend(tmp_path):
    result = LocalEmbeddings(EmbeddingConfig(tmp_path))
    result._load_model = lambda: (FakeModel(), FakeTokenizer())
    return result


@pytest.mark.parametrize("raw", [[], "yes", {"enabled": "yes"}, {"enabled": True},
    {"enabled": True, "cache_dir": "relative"}, {"enabled": True, "cache_dir": "/tmp", "typo": 1}])
def test_config_rejects_ambiguous_or_unbounded_configuration(raw):
    with pytest.raises(ValueError):
        parse_embeddings(raw)


def test_config_is_optional_and_loaded_by_real_loader(tmp_path):
    assert parse_embeddings(None) is None
    assert parse_embeddings({"enabled": False}) is None
    path = tmp_path / "providers.yaml"
    path.write_text(f"settings:\n  embeddings:\n    enabled: true\n    cache_dir: {tmp_path}\n")
    assert GatewayConfig.load(path).embeddings.cache_dir == tmp_path
    path.write_text("settings:\n  embeddings:\n    enabled: not-a-bool\n")
    with pytest.raises(ConfigError):
        GatewayConfig.load(path)


def test_float_and_base64_are_openai_compatible(backend):
    async def scenario():
        body = {"model": MODEL_ID, "input": ["first", "second"]}
        floats = await backend.embed(body)
        encoded = await backend.embed(body | {"encoding_format": "base64"})
        assert floats["object"] == "list"
        assert floats["model"] == MODEL_ID
        assert [row["index"] for row in floats["data"]] == [0, 1]
        assert len(floats["data"][0]["embedding"]) == DIMENSIONS
        assert struct.unpack("<384f", base64.b64decode(encoded["data"][1]["embedding"])) == (2.0,) * DIMENSIONS
        assert floats["usage"] == {"prompt_tokens": 10, "total_tokens": 10}
    asyncio.run(scenario())


@pytest.mark.parametrize("patch", [
    {"model": "text-embedding-3-small"}, {"input": []}, {"input": ["ok"] * 51},
    {"input": ""}, {"input": "x" * 8193}, {"input": [1, 2]},
    {"encoding_format": "raw"}, {"dimensions": 8}, {"dimensions": True},
])
def test_invalid_inputs_fail_without_loading_model(backend, patch):
    def must_not_load():
        raise AssertionError("invalid input must not invoke the model")
    backend._load_model = must_not_load
    with pytest.raises(EmbeddingError) as error:
        asyncio.run(backend.embed({"model": MODEL_ID, "input": "ok"} | patch))
    assert error.value.status == 400


def test_long_inputs_are_rejected_not_silently_truncated(backend):
    with pytest.raises(EmbeddingError, match="512") as error:
        asyncio.run(backend.embed({"model": MODEL_ID, "input": "too-long"}))
    assert error.value.code == "embedding_input_too_long"


def test_failed_model_does_not_fallback_or_leak_input(backend, caplog):
    def broken():
        raise RuntimeError("private-input-must-not-leak")
    backend._load_model = broken
    with pytest.raises(EmbeddingError) as error:
        asyncio.run(backend.embed({"model": MODEL_ID, "input": "private-input-must-not-leak"}))
    assert error.value.status == 503
    assert "private-input-must-not-leak" not in caplog.text
    assert "private-input-must-not-leak" not in str(error.value)


def test_busy_requests_do_not_form_an_unbounded_queue(backend):
    entered, release = threading.Event(), threading.Event()
    original = backend._encode

    def slow(*args):
        entered.set()
        assert release.wait(timeout=3)
        return original(*args)
    backend._encode = slow

    async def scenario():
        first = asyncio.create_task(backend.embed({"model": MODEL_ID, "input": "first"}))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            with pytest.raises(EmbeddingError) as error:
                await backend.embed({"model": MODEL_ID, "input": "second"})
            assert error.value.status == 429
        finally:
            release.set()
            await first
    asyncio.run(scenario())


@pytest.mark.parametrize("vector", [[0.0] * DIMENSIONS, [1.0], [float("nan")] * DIMENSIONS])
def test_invalid_model_outputs_are_not_served(backend, vector):
    backend._load_model = lambda: (SimpleNamespace(embed=lambda *a, **k: [vector]), FakeTokenizer())
    with pytest.raises(EmbeddingError) as error:
        asyncio.run(backend.embed({"model": MODEL_ID, "input": "test"}))
    assert error.value.code == "embedding_output_invalid"


def test_http_route_model_discovery_body_limit_and_errors(tmp_path, backend):
    config = GatewayConfig(embeddings=EmbeddingConfig(tmp_path))
    app = create_app(config, tmp_path / "ledger.sqlite3")
    app.state.embeddings = backend
    with TestClient(app) as client:
        assert MODEL_ID in {item["id"] for item in client.get("/v1/models").json()["data"]}
        response = client.post("/v1/embeddings", json={"model": MODEL_ID, "input": "hello"})
        assert response.status_code == 200
        assert len(response.json()["data"][0]["embedding"]) == DIMENSIONS
        assert response.headers["x-gateway-request-id"]
        invalid = client.post("/v1/embeddings", content=b"not-json")
        assert invalid.status_code == 400
        assert invalid.json()["error"]["code"] == "invalid_json"
        too_large = client.post("/v1/embeddings", content=b"x" * (MAX_BODY_BYTES + 1))
        assert too_large.status_code == 413
        unknown = client.post("/v1/embeddings", json={"model": "unknown", "input": "hello"})
        assert unknown.status_code == 400


def test_disabled_instance_never_advertises_an_embedding_model(tmp_path):
    app = create_app(GatewayConfig(), tmp_path / "ledger.sqlite3")
    with TestClient(app) as client:
        assert MODEL_ID not in {item["id"] for item in client.get("/v1/models").json()["data"]}
        response = client.post("/v1/embeddings", json={"model": MODEL_ID, "input": "hello"})
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "embedding_not_configured"
