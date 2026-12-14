"""Project Intelligence acceptance: determinism, incremental updates and read-only boundaries."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from praxismesh.intelligence import Limits, SCHEMA, analyze, render_markdown


def write(root: Path, path: str, text: str = "") -> Path:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    return target


def by_path(project_map):
    return {row["path"]: row for row in project_map["physical"]["files"]}


def test_initial_map_symbols_regions_entries_and_unknowns(tmp_path):
    write(tmp_path, "src/example/__init__.py")
    write(tmp_path, "src/example/service.py", "class Service:\n    async def handle(self, value):\n        return value\n")
    write(tmp_path, "src/example/__main__.py", "from .service import Service\nif __name__ == '__main__':\n    Service()\n")
    write(tmp_path, "tests/test_service.py", "def test_handle():\n    pass\n")
    write(tmp_path, "pyproject.toml", '[project]\nname="example"\ndependencies=["httpx>=0.27"]\n[project.scripts]\nexample="example.__main__:main"\n[tool.pytest.ini_options]\ntestpaths=["tests"]\n')
    result = analyze(tmp_path)
    assert result["schema"] == SCHEMA
    assert result["status"] == "complete"
    assert result["semantic"]["model_understanding"] == "unknown"
    assert result["semantic"]["runtime_verified"] is False
    assert result["operational"]["runtime_status"] == "unknown"
    symbols = {row["name"]: row for row in result["semantic"]["symbols"]}
    assert {"Service", "Service.handle", "test_handle"} <= symbols.keys()
    assert symbols["Service.handle"]["async"] is True
    assert symbols["Service.handle"]["parameters"] == ["self", "value"]
    assert {row["path"] for row in result["physical"]["regions"]} == {"src/example", "tests", "."}
    assert all(row["responsibility"] is None for row in result["physical"]["regions"])
    assert {entry.get("command") for entry in result["operational"]["entries"]} >= {"example"}
    assert result["operational"]["dependencies"] == [{"name": "httpx", "source": "pyproject.toml"}]
    edges = result["semantic"]["dependencies"]
    assert any(edge["source_path"] == "src/example/__main__.py" and edge["target_path"] == "src/example/service.py" for edge in edges)
    assert result["operational"]["test_methods"][0]["executed"] is False
    assert json.loads(json.dumps(result)) == result
    md = render_markdown(result)
    assert "unknown" in md and "src/example" in md and "not executed" in md


def test_incremental_reuses_ast_detects_same_stat_changes_and_deletions(tmp_path):
    current = write(tmp_path, "module.py", "def before(): pass\n")
    write(tmp_path, "deleted.py", "pass\n")
    first = analyze(tmp_path)
    saved_stat = current.stat()
    current.write_text("def after_(): pass\n")
    os.utime(current, ns=(saved_stat.st_atime_ns, saved_stat.st_mtime_ns))
    (tmp_path / "deleted.py").unlink()
    write(tmp_path, "new.py", "pass\n")
    second = analyze(tmp_path, first)
    assert second["incremental"]["changed"] == ["module.py"]
    assert second["incremental"]["added"] == ["new.py"]
    assert second["incremental"]["deleted"] == ["deleted.py"]
    assert by_path(second)["module.py"]["id"] == by_path(first)["module.py"]["id"]
    third = analyze(tmp_path, second)
    assert third["counts"]["parsed_files"] == 0
    assert third["counts"]["reused_files"] == 2
    assert third["incremental"]["unchanged"] == ["module.py", "new.py"]
    assert first["semantic"]["symbols"][0]["name"] == "before"


def test_excludes_secrets_generated_hidden_and_symlinks(tmp_path):
    for path in [".env", ".env.example", "credentials.json", "token.txt", "private.key",
                 "providers.live.yaml", "config/production.yaml", "secrets/other.py",
                 "node_modules/pkg/index.js", ".git/config", ".venv/lib/x.py", "build/output.py"]:
        write(tmp_path, path, "sensitive")
    write(tmp_path, "config/providers.example.yaml", "providers: []")
    write(tmp_path, ".github/workflows/test.yml", "name: test")
    write(tmp_path, ".gitignore", "node_modules")
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    write(outside, "outside.py", "raise AssertionError('must not read')")
    (tmp_path / "linked_dir").symlink_to(outside, target_is_directory=True)
    (tmp_path / "linked_file.py").symlink_to(outside / "outside.py")
    os.mkfifo(tmp_path / "pipe.py")
    result = analyze(tmp_path)
    assert set(by_path(result)) == {"config/providers.example.yaml", ".github/workflows/test.yml", ".gitignore"}
    assert result["counts"]["symlinks"] == 2
    assert result["counts"]["excluded"] > 0
    assert result["physical"]["exclusions"]["secrets"] == "filename_filter_not_secret_audit"


def test_source_and_config_are_data_not_executed_and_no_files_created(tmp_path):
    write(tmp_path, "setup.py", "raise AssertionError('must not execute')\n")
    write(tmp_path, "package.json", json.dumps({"scripts": {"start": "touch SHOULD_NOT_EXIST", "test": "exit 9"}}))
    before = {str(path.relative_to(tmp_path)): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    result = analyze(tmp_path)
    after = {str(path.relative_to(tmp_path)): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert before == after
    assert result["instruction_priority"] == "data_only"
    assert result["operational"]["commands_executed"] is False
    assert result["operational"]["entries"][0]["command"] == "npm run start"
    assert result["operational"]["test_methods"][0]["command"] == "npm run test"
    assert "touch SHOULD_NOT_EXIST" not in json.dumps(result)


def test_partial_inventory_does_not_invent_deletion(tmp_path):
    write(tmp_path, "a.py", "pass\n")
    write(tmp_path, "z.py", "pass\n")
    first = analyze(tmp_path)
    second = analyze(tmp_path, first, limits=Limits(max_files=1))
    assert second["status"] == "partial"
    assert second["incremental"]["deleted"] == []
    assert second["incremental"]["unobserved"] == ["z.py"]
    assert second["incremental"]["deletion_known"] is False
    assert any(row["kind"] == "file_limit" for row in second["diagnostics"])


def test_byte_and_depth_limits_are_explicit(tmp_path):
    write(tmp_path, "large.py", "x = '" + "x" * 100 + "'\n")
    write(tmp_path, "deep/a/b.py", "pass\n")
    write(tmp_path, "one.py", "pass\n")
    write(tmp_path, "two.py", "pass\n")
    result = analyze(tmp_path, limits=Limits(max_file_bytes=50, max_total_bytes=10, max_depth=1))
    assert result["status"] == "partial"
    kinds = {row["kind"] for row in result["diagnostics"]}
    assert {"file_byte_limit", "total_byte_limit", "depth_limit"} <= kinds
    assert result["counts"]["bytes_read"] <= 10


def test_syntax_error_is_not_empty_success(tmp_path):
    write(tmp_path, "bad.py", "def broken(:\n")
    result = analyze(tmp_path)
    assert result["status"] == "partial"
    assert by_path(result)["bad.py"]["analysis"]["status"] == "parse_error"
    assert result["semantic"]["model_understanding"] == "unknown"


def test_other_language_remains_unsupported_not_fake_semantics(tmp_path, monkeypatch):
    def unavailable(name):
        raise ImportError("Optional dependency is not installed")
    monkeypatch.setattr("praxismesh.intelligence_parsers._installed", unavailable)
    write(tmp_path, "src/app.ts", "export function start() { return 1; }")
    result = analyze(tmp_path)
    assert by_path(result)["src/app.ts"]["language"] == "typescript"
    assert by_path(result)["src/app.ts"]["analysis"]["status"] == "unsupported"
    assert result["semantic"]["symbols"] == []
    assert result["semantic"]["language_parsers"]["other"] == "unavailable"


def test_nested_relative_imports_are_static_candidates(tmp_path):
    write(tmp_path, "src/pkg/__init__.py")
    write(tmp_path, "src/pkg/util.py", "def help_(): pass\n")
    write(tmp_path, "src/pkg/sub/__init__.py")
    write(tmp_path, "src/pkg/sub/use.py", "from .. import util\nfrom ..util import help_\n")
    result = analyze(tmp_path)
    edges = result["semantic"]["dependencies"]
    assert any(row["target_path"] == "src/pkg/util.py" and row["source_path"] == "src/pkg/sub/use.py" for row in edges)
    assert all(row["runtime_verified"] is False for row in edges)


def test_unborn_git_is_observed_without_claiming_clean_worktree(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    write(tmp_path, "a.py", "pass\n")
    result = analyze(tmp_path)
    assert result["operational"]["git"]["status"] == "observed"
    assert result["operational"]["git"]["head"] is None
    assert result["operational"]["git"]["dirty"] == "unknown"
    assert result["operational"]["git"]["working_tree_checked"] is False
    assert ".git/config" not in by_path(result)


def test_malformed_config_stays_visible_and_degraded(tmp_path):
    write(tmp_path, "pyproject.toml", "[project\n")
    result = analyze(tmp_path)
    assert result["status"] == "partial"
    assert result["operational"]["configs"] == [{"path": "pyproject.toml", "status": "parse_error"}]


def test_stable_ids_ignore_traversal_order_and_project_location(tmp_path):
    left = tmp_path / "left"
    right = tmp_path / "right"
    for root, order in [(left, ["a.py", "b.py"]), (right, ["b.py", "a.py"])]:
        for path in order:
            write(root, path, "pass\n")
    first, second = analyze(left), analyze(right)
    assert [row["id"] for row in first["physical"]["files"]] == [row["id"] for row in second["physical"]["files"]]
    with pytest.raises(ValueError, match="root"):
        analyze(right, first)


@pytest.mark.parametrize("value", [0, -1, True, 0.5])
def test_invalid_limits_rejected(value):
    with pytest.raises(ValueError):
        Limits(max_files=value)


def test_file_growth_cannot_overrun_total_read_budget(tmp_path, monkeypatch):
    import praxismesh.intelligence as intelligence
    source = write(tmp_path, "growing.py", "pass\n")
    original_read = os.read
    grew = False

    def grow_then_read(fd, size):
        nonlocal grew
        if not grew and os.fstat(fd).st_ino == source.stat().st_ino:
            grew = True
            source.write_text("pass\n" * 100)
        return original_read(fd, size)

    monkeypatch.setattr(intelligence.os, "read", grow_then_read)
    result = analyze(tmp_path, limits=Limits(max_total_bytes=10))
    assert result["counts"]["bytes_read"] <= 10
    assert result["status"] == "partial"
    assert by_path(result)["growing.py"]["analysis"]["status"] == "changed_during_scan"


def test_file_growth_between_stat_and_open_never_parses_a_prefix(tmp_path, monkeypatch):
    import praxismesh.intelligence as intelligence
    source = write(tmp_path, "growing.py", "pass\n")
    original_open = os.open
    grew = False

    def grow_before_open(path, flags, *args, **kwargs):
        nonlocal grew
        if path == "growing.py" and not grew:
            grew = True
            source.write_text("pass\n" * 100)
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(intelligence.os, "open", grow_before_open)
    result = analyze(tmp_path, limits=Limits(max_total_bytes=10))
    assert result["counts"]["bytes_read"] == 0
    assert result["status"] == "partial"
    assert by_path(result)["growing.py"]["analysis"]["status"] == "changed_during_scan"


def test_smaller_symbol_budget_invalidates_cached_extraction(tmp_path):
    write(tmp_path, "many.py", "import a, b, c\n")
    first = analyze(tmp_path)
    assert len(by_path(first)["many.py"]["analysis"]["imports"]) == 3
    second = analyze(tmp_path, first, limits=Limits(max_symbols_per_file=1))
    assert len(by_path(second)["many.py"]["analysis"]["imports"]) == 1
    assert second["status"] == "partial"
    assert second["counts"]["reused_files"] == 0


def test_previous_schema_and_file_root_rejected(tmp_path):
    with pytest.raises(ValueError, match="schema"):
        analyze(tmp_path, {"schema": "wrong", "root": str(tmp_path)})
    file = write(tmp_path, "file.py")
    with pytest.raises(ValueError, match="directory"):
        analyze(file)
    with pytest.raises(ValueError, match="schema"):
        render_markdown({})
