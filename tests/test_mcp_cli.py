"""Root CLI forwards host MCP configuration; route bindings grant no execution authority."""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from praxismesh.cli import main


@pytest.mark.parametrize("options", [
    [],
    ["--routing-bindings", "host bindings.json"],
    ["--routing-profiles", "host profiles.json"],
    ["--context-model", "trusted model", "--context-index", "local index"],
    ["--task-id", "task-fixed", "--enable-execution",
     "--routing-bindings", "host bindings.json", "--routing-profiles", "host profiles.json"],
])
def test_root_mcp_passes_host_configuration_without_authorizing_it(tmp_path, monkeypatch, options):
    received = []

    def mcp_main(arguments):
        received.append(arguments)
        return 7

    monkeypatch.setitem(sys.modules, "praxismesh.mcp_server", SimpleNamespace(main=mcp_main))
    home = tmp_path / "not-initialized"
    common = ["--workspace-id", "workspace-fixed"]
    assert main(["--data-home", str(home), "mcp", *common, *options]) == 7
    assert received == [[*common, "--data-home", str(home), *options]]
    assert not home.exists()
    assert ("--enable-execution" in received[0]) == ("--enable-execution" in options)


def test_root_mcp_help_needs_no_optional_dependencies_or_model(tmp_path):
    entry = Path(__file__).resolve().parents[1] / "scripts" / "praxismesh"
    result = subprocess.run([sys.executable, "-I", "-S", str(entry), "mcp", "--help"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "--routing-bindings" in result.stdout
    assert "--routing-profiles" in result.stdout
    assert "--enable-execution" in result.stdout
    assert "--context-model" in result.stdout and "--context-index" in result.stdout


@pytest.mark.parametrize("failure", [None, "create", "run"])
def test_mcp_module_host_lifecycle_covers_stdio_and_errors(tmp_path, monkeypatch, capsys, failure):
    from contextlib import contextmanager
    from praxismesh import context_host, mcp_server
    events = []
    sentinel = object()

    @contextmanager
    def configured(**options):
        assert options == {"model_path": tmp_path / "trusted model", "index_path": tmp_path / "local index"}
        events.append("open")
        try:
            yield sentinel
        finally:
            events.append("close")

    class Server:
        def run(self, *, transport):
            assert transport == "stdio"
            assert events == ["open", "create"]
            events.append("run")
            if failure == "run":
                raise OSError("fixture stdio failure")

    def create(home, **options):
        assert home == str(tmp_path / "state")
        assert options["context_index"] is sentinel
        assert options["workspace_id"] == "workspace-fixed"
        assert options["enable_execution"] is False
        events.append("create")
        if failure == "create":
            raise ValueError("fixture create failure")
        return Server()

    monkeypatch.setattr(context_host, "open_context_index", configured)
    monkeypatch.setattr(mcp_server, "create_server", create)
    result = main(["--data-home", str(tmp_path / "state"), "mcp", "--workspace-id", "workspace-fixed",
                   "--context-model", str(tmp_path / "trusted model"), "--context-index", str(tmp_path / "local index")])
    assert result == (2 if failure else 0)
    assert events == (["open", "create", "close"] if failure == "create" else ["open", "create", "run", "close"])
    captured = capsys.readouterr()
    assert captured.out == ""  # stdout belongs to actual MCP protocol, without host-log contamination.
    assert ("fixture" in captured.err) == bool(failure)


@pytest.mark.parametrize("options", [
    ["--context-model", "missing model"],
    ["--context-index", "index"],
    ["--context-model", "missing model", "--context-index", "index"],
])
def test_mcp_invalid_host_config_fails_before_creating_platform(tmp_path, monkeypatch, capsys, options):
    from praxismesh import mcp_server
    def forbidden(*args, **kwargs):
        pytest.fail("Invalid host configuration must not construct MCP/Platform or start stdio")
    monkeypatch.setattr(mcp_server, "create_server", forbidden)
    home = tmp_path / "not-created"
    resolved = [value if value.startswith("--") else str(tmp_path / value) for value in options]
    assert mcp_server.main(["--data-home", str(home), "--workspace-id", "fixed", *resolved]) == 2
    assert not home.exists()
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.strip()


def test_mcp_default_main_borrows_no_index_without_loading_optional_backend(monkeypatch):
    from praxismesh import mcp_server
    calls = []
    class Server:
        def run(self, *, transport):
            calls.append(transport)
    def create(home, **options):
        assert options["context_index"] is None and options["enable_execution"] is False
        return Server()
    monkeypatch.setattr(mcp_server, "create_server", create)
    assert mcp_server.main(["--workspace-id", "fixed"]) == 0
    assert calls == ["stdio"]
