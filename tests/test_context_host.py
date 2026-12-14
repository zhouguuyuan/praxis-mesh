"""Trusted host configuration/resource lifetime without weights or listeners."""
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys

import pytest

from praxismesh.context_host import open_context_index


def test_default_is_stdlib_only_and_does_not_import_vectors():
    source = str(Path(__file__).resolve().parents[1])
    result = subprocess.run([sys.executable, "-I", "-S", "-c",
        "import sys;sys.path.insert(0,sys.argv[1]);from praxismesh.context_host import open_context_index;"
        "ctx=open_context_index();assert ctx.__enter__() is None;ctx.__exit__(None,None,None);"
        "assert 'praxismesh.vectors' not in sys.modules;assert 'fastembed' not in sys.modules", source],
        capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("options", [{"model_path": "/model"}, {"index_path": "/index"}])
def test_partial_configuration_fails_without_creating_paths(options):
    with pytest.raises(ValueError, match="Specify both"):
        with open_context_index(**options):
            pytest.fail("Incomplete configuration must not start the host")


@pytest.mark.parametrize("fail", [False, True])
def test_explicit_host_owns_and_closes_index(monkeypatch, tmp_path, fail):
    import praxismesh.vectors as vectors
    seen = []
    model, path = tmp_path / "model", tmp_path / "index"
    def embedder(selected):
        assert selected == model
        seen.append("model")
        return "local-encoder"
    @contextmanager
    def index(selected, encoder):
        assert selected == path and encoder == "local-encoder"
        seen.append("open")
        try:
            yield "borrowed-index"
        finally:
            seen.append("close")
    monkeypatch.setattr(vectors, "BGEM3ONNXEmbedder", embedder)
    monkeypatch.setattr(vectors, "QdrantMemoryIndex", index)
    def consume():
        with open_context_index(model_path=model, index_path=path) as value:
            assert value == "borrowed-index" and seen == ["model", "open"]
            if fail:
                raise RuntimeError("server failed")
    if fail:
        with pytest.raises(RuntimeError, match="server failed"):
            consume()
    else:
        consume()
    assert seen == ["model", "open", "close"]


def test_cli_serve_borrows_only_host_selected_index_and_closes_on_failure(monkeypatch, tmp_path):
    from praxismesh import cli, context_host, server
    import uvicorn
    events = []
    sentinel = object()
    @contextmanager
    def configured(**options):
        assert options == {"model_path": tmp_path / "model", "index_path": tmp_path / "index"}
        events.append("open")
        try:
            yield sentinel
        finally:
            events.append("close")
    def create(**options):
        assert options["context_index"] is sentinel
        assert options["home"] == tmp_path / "state"
        return server.FastAPI()
    def run(app, **options):
        assert options == {"host": "127.0.0.1", "port": 8766, "ws_max_size": 65536}
        events.append("serve")
        raise OSError("fixture shutdown")
    class App:
        class state:
            access_token = "fixture"
    monkeypatch.setattr(context_host, "open_context_index", configured)
    def create_with_state(**options):
        create(**options)
        return App()
    monkeypatch.setattr(server, "create_app", create_with_state)
    monkeypatch.setattr(uvicorn, "run", run)
    assert cli.main(["--data-home", str(tmp_path / "state"), "serve", "--context-model", str(tmp_path / "model"), "--context-index", str(tmp_path / "index")]) == 2
    assert events == ["open", "serve", "close"]
