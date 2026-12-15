"""Public-source checks use temporary Git repositories, without network, real-project commits or secret contents."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("public_source_check", ROOT / "tools/check_public_source.py")
public_source = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(public_source)


def git(root, *arguments):
    return subprocess.run(["git", "-C", str(root), *arguments], check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Test Contributor")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "README.md").write_text("# Public example\n")
    git(root, "add", "README.md")
    git(root, "commit", "-qm", "Add public example")
    return root


def test_safe_source_and_entire_history_pass(repository):
    result = public_source.check(repository, history=True)
    assert result["status"] == "passed" and result["history_checked"]
    assert result["history_commits"] == result["history_blobs"] == 1
    assert result["findings"] == []


@pytest.mark.parametrize("name", [".env", "credentials.json", "llm_gateway/config/providers.live.yaml", ".deployment/state.txt", "private.pem", ".agentos/state.txt", ".praxismesh/state.txt"])
def test_untracked_private_material_blocks_publication(repository, name):
    path = repository / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("private local state")
    result = public_source.check(repository)
    assert result["status"] == "blocked"
    assert any(item["path"] == name and item["rule"] == "private_path" for item in result["findings"])


def test_ignored_local_material_is_not_a_source_candidate(repository):
    (repository / ".gitignore").write_text(".env\n")
    (repository / ".env").write_text("not a source candidate")
    (repository / ".env.example").write_text("EXAMPLE=value\n")
    result = public_source.check(repository)
    assert result["status"] == "passed"
    assert result["worktree_files"] == 3


@pytest.mark.parametrize("relative", ["module.py", "tests/test_example.py"])
def test_secret_shapes_are_reported_by_location_not_value(repository, relative):
    secret = "ghp_" + "A" * 36
    path = repository / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# example\nTOKEN = " + repr(secret))
    result = public_source.check(repository)
    assert result["status"] == "blocked"
    assert result["findings"] == [{"path": relative, "origin": "worktree", "line": 2, "rule": "github_token"}]
    assert secret not in json.dumps(result)


def test_sanitizing_worktree_does_not_hide_history_or_ignored_tracked_files(repository):
    secret = "sk-" + "A" * 40
    path = repository / ".env"
    path.write_text("TOKEN=" + secret)
    git(repository, "add", ".env")
    git(repository, "commit", "-qm", "Add synthetic private test record")
    path.unlink()
    git(repository, "add", "-u")
    git(repository, "commit", "-qm", "Remove synthetic private record")
    assert public_source.check(repository)["status"] == "passed"
    result = public_source.check(repository, history=True)
    assert result["status"] == "blocked" and result["history_commits"] == 3
    assert any(item["rule"] == "private_path" and item["origin"] == "history" for item in result["findings"])
    assert any(item["rule"] == "provider_key" and item["origin"] == "history" for item in result["findings"])
    assert secret not in json.dumps(result)


def test_symlink_is_not_followed_into_installation(repository, tmp_path):
    private = tmp_path / "installation"
    private.mkdir()
    (private / "state.txt").write_text("private installation contents")
    (repository / "linked").symlink_to(private, target_is_directory=True)
    result = public_source.check(repository)
    assert result["status"] == "blocked"
    assert any(item["rule"] == "symlink" for item in result["findings"])
    assert "private installation contents" not in json.dumps(result)


def test_large_source_is_explicitly_unscanned_not_passed(repository, monkeypatch):
    monkeypatch.setattr(public_source, "MAX_FILE_BYTES", 8)
    result = public_source.check(repository)
    assert result["status"] == "blocked"
    assert any(item["rule"] == "file_exceeds_scan_budget" for item in result["findings"])


def test_shallow_history_is_rejected(repository, tmp_path):
    clone = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", repository.as_uri(), str(clone)], check=True, capture_output=True)
    with pytest.raises(ValueError, match="Shallow clones"):
        public_source.check(clone, history=True)


def test_only_exact_synthetic_urls_in_tests_are_exempted(repository):
    fixture = repository / "tests/test_urls.py"
    fixture.parent.mkdir()
    synthetic = "http://" + "user:pass@localhost"
    fixture.write_text(synthetic)
    assert public_source.check(repository)["status"] == "passed"
    fixture.write_text("http://" + "real-user:non-example-value@localhost")
    assert public_source.check(repository)["status"] == "blocked"
    fixture.unlink()
    (repository / "configuration.txt").write_text(synthetic)
    assert public_source.check(repository)["status"] == "blocked"


def test_cli_returns_nonzero_and_redacts_findings(repository):
    secret = "ghp_" + "B" * 36
    (repository / "unsafe.txt").write_text(secret)
    process = subprocess.run([sys.executable, "-I", str(ROOT / "tools/check_public_source.py"), "--root", str(repository)], capture_output=True, text=True)
    assert process.returncode == 1
    assert json.loads(process.stdout)["status"] == "blocked"
    assert secret not in process.stdout + process.stderr


def test_cli_uses_canonical_public_package_and_brand():
    from praxismesh.cli import parser

    command = parser()
    assert command.prog == "praxismesh"
    assert "PraxisMesh" in command.format_help()
    assert command.parse_args(["status"]).command == "status"


def test_workbench_brand_and_generated_lockfile_agree():
    web = ROOT / "apps/web"
    assert "<title>Praxis Workspace</title>" in (web / "index.html").read_text()
    app = (web / "src/App.tsx").read_text()
    assert 'aria-label="PraxisMesh overview"' in app
    assert '<svg className="type-art"' in app
    package = json.loads((web / "package.json").read_text())
    lock = json.loads((web / "package-lock.json").read_text())
    assert package["private"] is True
    assert package["name"] == lock["name"] == lock["packages"][""]["name"] == "praxismesh-workspace"


def test_public_branding_uses_new_distribution_and_keeps_mit():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == "MIT"
    assert project["name"] == "praxismesh"
    assert project["scripts"] == {"praxismesh": "praxismesh.cli:main"}
    assert project["urls"]["Source"].endswith("/praxis-mesh")
    license_text = (ROOT / "LICENSE").read_text()
    assert "PraxisMesh contributors (formerly AgentOS)" in license_text
    assert "Permission is hereby granted, free of charge" in license_text
