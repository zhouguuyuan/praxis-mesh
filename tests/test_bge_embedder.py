"""Offline model-loading contract, without downloading/running real BGE weights or claiming semantic quality."""
import json
import sys
from types import SimpleNamespace

import pytest

from praxismesh.vectors import BGEM3Embedder


def model_directory(tmp_path):
    path = tmp_path / "local-bge"
    path.mkdir()
    (path / "modules.json").write_text(json.dumps([
        {"idx": 0, "name": "0", "path": "", "type": "sentence_transformers.models.Transformer"},
        {"idx": 1, "name": "1", "path": "1_Pooling", "type": "sentence_transformers.models.Pooling"},
    ]))
    return path


def test_loader_is_cpu_offline_no_custom_code_or_pickle(tmp_path, monkeypatch):
    path = model_directory(tmp_path)
    calls = []

    def loader(model_path, **options):
        calls.append((model_path, options))

        def encode(texts, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(tolist=lambda: [[1.0] + [0.0] * 1023 for _ in texts])

        return SimpleNamespace(encode=encode)

    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=loader))
    embedder = BGEM3Embedder(path)
    vectors = embedder.encode(["Explicit local knowledge"])
    assert len(vectors[0]) == 1024
    assert calls[0] == (str(path), {"device": "cpu", "local_files_only": True, "trust_remote_code": False,
                                  "model_kwargs": {"use_safetensors": True}})
    assert calls[1] == {"batch_size": 2, "show_progress_bar": False, "normalize_embeddings": True, "convert_to_numpy": True}


@pytest.mark.parametrize("declaration", [
    [{"type": "downloaded_module.RunCode", "path": ""}],
    [{"type": "sentence_transformers.models.Transformer", "path": "../../escape"}],
    {"not": "modules list"},
])
def test_untrusted_module_declaration_rejected_before_loading(tmp_path, monkeypatch, declaration):
    path = model_directory(tmp_path)
    (path / "modules.json").write_text(json.dumps(declaration))
    calls = []
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=lambda *a, **kw: calls.append(1)))
    with pytest.raises(ValueError):
        BGEM3Embedder(path)
    assert calls == []


@pytest.mark.parametrize("texts", [[], [""], ["x" * 64001], [None], "string-not-list"])
def test_embedding_input_budget(tmp_path, monkeypatch, texts):
    path = model_directory(tmp_path)
    monkeypatch.setitem(sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=lambda *a, **kw: None))
    embedder = BGEM3Embedder(path)
    with pytest.raises(ValueError):
        embedder.encode(texts)
