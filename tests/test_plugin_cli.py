"""CLI installation, grants and invocation without arbitrary global configuration or models."""
import json
from pathlib import Path

import pytest

from praxismesh.cli import main


def test_declarative_plugin_can_be_used_from_documented_cli(tmp_path, capsys):
    base = ["--data-home", str(tmp_path / "state"), "plugin"]
    source = Path(__file__).resolve().parents[1] / "examples/plugin"
    assert main(base + ["install", str(source)]) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is False
    assert main(base + ["enable", "example.context"]) == 0
    capsys.readouterr()
    arguments = tmp_path / "arguments.json"
    arguments.write_text(json.dumps({"workspace_name": "local fixture", "task_goal": "explicit goal"}))
    assert main(base + ["invoke", "example.context", "summary", "--arguments", str(arguments)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert "explicit goal" in result["result"]["content"]
    assert result["result"]["instruction_priority"] == "data_only"
    assert main(base + ["profile", "Minimal"]) == 0
    capsys.readouterr()
    assert main(base + ["invoke", "example.context", "summary", "--arguments", str(arguments)]) == 2
    assert "Plugin is disabled" in capsys.readouterr().err


def test_registry_cli_does_not_fetch_or_grant(tmp_path, capsys):
    index = tmp_path / "index.json"
    index.write_text(json.dumps({"schema": "agentos.plugin-index/1", "plugins": [{
        "id": "example.context", "repository": "example/plugin", "revision": "a" * 40,
        "version": "1.0.0", "description": "synthetic source, not an official listing",
    }]}))
    assert main(["--data-home", str(tmp_path / "state"), "plugin", "registry", "--index", str(index)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["plugins"][0]["revision"] == "a" * 40
    assert main(["--data-home", str(tmp_path / "state"), "plugin", "list"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_cli_pinned_subdirectory_consumes_safe_archive_installer(tmp_path, capsys, monkeypatch):
    import io
    import tarfile
    import praxismesh.plugins.manager as plugin_module

    data = io.BytesIO()
    source = Path(__file__).resolve().parents[1] / "examples/plugin"
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        archive.add(source, arcname="fixture-repository/examples/plugin")
    fetched = []

    def download(url, limit, **options):
        fetched.append(url)
        return data.getvalue()

    monkeypatch.setattr(plugin_module, "fetch_github", download)
    base = ["--data-home", str(tmp_path / "state"), "plugin", "install-github", "fixture/monorepo", "a" * 40]
    assert main(base + ["--subdirectory", "../escape"]) == 2
    assert fetched == []
    capsys.readouterr()
    assert main(base + ["--subdirectory", "examples/plugin"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["id"] == "example.context" and result["enabled"] is False
    assert len(fetched) == 1  # Synthetic download data proves CLI consumption by the actual safe archive installer only.


def test_real_process_requires_host_opt_in_as_well_as_manifest_grant(tmp_path, capsys):
    from praxismesh.plugins.sandbox import BubblewrapSandbox
    support = BubblewrapSandbox().support()
    if not support["supported"]:
        pytest.skip(support["reason"])
    source = tmp_path / "process"
    source.mkdir()
    (source / "praxismesh-plugin.toml").write_text('''schema_version=1
id="example.cli-process"
name="Actual CLI process"
description="Model-free CLI sandbox acceptance"
version="1.0.0"
requires_praxismesh=">=2.0.0a1,<3"
permissions=["process.execute"]
profiles=[]
[[extensions]]
id="echo"
point="tool"
kind="process"
command=["/usr/bin/python3","-I","/plugin/worker.py"]
''')
    (source / "worker.py").write_text('import json,sys\nr=json.load(sys.stdin)\nprint(json.dumps({"received":r["arguments"]}))\n')
    base = ["--data-home", str(tmp_path / "state"), "plugin"]
    assert main(base + ["install", str(source)]) == 0
    capsys.readouterr()
    # Manifest and --grant cannot independently enable host execution boundaries.
    assert main(base + ["enable", "example.cli-process", "--grant", "process.execute"]) == 2
    error = capsys.readouterr().err
    assert "sandbox" in error.lower() or "sandbox" in error
    opted = base + ["--process-sandbox"]
    assert main(opted + ["enable", "example.cli-process", "--grant", "process.execute"]) == 0
    capsys.readouterr()
    arguments = tmp_path / "arguments.json"
    arguments.write_text('{"goal":"actual isolated echo"}')
    assert main(base + ["invoke", "example.cli-process", "echo", "--arguments", str(arguments)]) == 2
    capsys.readouterr()
    assert main(opted + ["invoke", "example.cli-process", "echo", "--arguments", str(arguments)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["result"]["data"]["received"] == {"goal": "actual isolated echo"}
    assert result["result"]["execution"]["returncode"] == 0
