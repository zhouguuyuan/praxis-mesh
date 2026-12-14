"""Public analyze optional native-grammar tests, not fake AST as parsing acceptance."""
import importlib
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from praxismesh.intelligence import Limits, analyze, render_markdown
from praxismesh.intelligence_parsers import SyntaxParsers, _installed, relative_targets


@pytest.fixture(scope="module")
def native():
    value = SyntaxParsers()
    for dialect in ("javascript", "typescript", "tsx"):
        value._load(dialect)
    missing = {key: row for key, row in value.capabilities().items() if row["status"] != "available"}
    if missing:
        pytest.skip(f"Optional intelligence extra unavailable: {missing}")
    return value


def write(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def file_map(document):
    return {row["path"]: row for row in document["physical"]["files"]}


def test_javascript_real_ast_symbols_scopes_imports_and_not_comments(tmp_path, native):
    write(tmp_path, "src/app.js", '''import helper from './util.js';
export { other } from './other.js';
// function commented() {}
const text = "function forged() {}";
export async function run(value) { function nested() {} return value; }
export class Store { read() { return 1; } }
const load = () => import('./lazy.js');
const required = require('./required');
''')
    document = analyze(tmp_path)
    row = file_map(document)["src/app.js"]
    assert row["analysis"]["status"] == "analyzed"
    symbols = {item["name"]: item for item in document["semantic"]["symbols"]}
    assert {"run", "run.nested", "Store", "Store.read", "load"} <= symbols.keys()
    assert "commented" not in symbols and "forged" not in symbols
    assert symbols["run"]["async"] is True
    assert {i["module"] for i in row["analysis"]["imports"]} == {
        "./util.js", "./other.js", "./lazy.js", "./required"}
    assert document["semantic"]["language_parsers"]["javascript"] == "tree_sitter"
    assert document["semantic"]["model_understanding"] == "unknown"
    assert document["operational"]["commands_executed"] is False


def test_typescript_real_ast_types_namespaces_classes_and_arrow_functions(tmp_path, native):
    write(tmp_path, "src/app.ts", '''export interface Config { run(): void; }
export type Name = string;
export enum Mode { Once, Many }
export namespace Domain { export function work(x: Config) { return x; } }
export class Worker { async run(x: number) { function helper() {} return x; } }
export const start = (x: number): number => x;
''')
    document = analyze(tmp_path)
    row = file_map(document)["src/app.ts"]
    assert row["analysis"]["status"] == "analyzed"
    symbols = {item["name"]: item["kind"] for item in document["semantic"]["symbols"]}
    assert symbols["Config"] == "interface"
    assert symbols["Name"] == "type"
    assert symbols["Mode"] == "enum"
    assert symbols["Domain.work"] == "function"
    assert symbols["Worker.run.helper"] == "function"
    assert symbols["start"] == "function"


@pytest.mark.parametrize("path,code", [
    ("View.tsx", 'import React from "react"; export function View() { return <main>你好</main>; }'),
    ("View.jsx", 'export const View = () => <main>你好</main>;'),
    ("module.mts", 'export type Name = string; export function go(x: Name) { return x; }'),
    ("module.cts", 'export type Name = string;'),
    ("module.mjs", 'export function go() {}'),
    ("module.cjs", 'const go = () => 1; module.exports = go;'),
])
def test_language_dialects_use_the_correct_real_grammar(tmp_path, native, path, code):
    write(tmp_path, path, code)
    row = file_map(analyze(tmp_path))[path]
    assert row["analysis"]["status"] == "analyzed"
    assert row["analysis"]["symbols"]
    assert row["analysis"]["parser"].startswith("tree_sitter.")


def test_relative_dependency_candidates_and_region_projection(tmp_path, native):
    write(tmp_path, "src/app/use.ts", '''import {help} from '../shared/help.js';
export * from '../shared/index';
const dynamic = import('../shared/lazy');
const required = require('../shared/required');
import external from 'external';
''')
    for path in ("src/shared/help.ts", "src/shared/index.ts", "src/shared/lazy.ts", "src/shared/required.js"):
        write(tmp_path, path, "export function help() {}")
    write(tmp_path, "external.py", "def unintended(): pass")
    document = analyze(tmp_path)
    edges = document["semantic"]["dependencies"]
    assert {edge["target_path"] for edge in edges if edge["source_path"] == "src/app/use.ts"} == {
        "src/shared/help.ts", "src/shared/index.ts", "src/shared/lazy.ts", "src/shared/required.js"}
    assert all(edge["resolution"] == "candidate" and edge["runtime_verified"] is False for edge in edges)
    regions = {row["path"]: row for row in document["physical"]["regions"]}
    assert regions["src/shared"]["id"] in regions["src/app"]["dependencies"]


def test_ambiguous_relative_modules_are_not_given_fake_resolution_priority(tmp_path, native):
    write(tmp_path, "use.ts", 'import x from "./lib";')
    write(tmp_path, "lib.ts", 'export const x = 1;')
    write(tmp_path, "lib.js", 'export const x = 2;')
    edges = analyze(tmp_path)["semantic"]["dependencies"]
    assert {edge["target_path"] for edge in edges} == {"lib.ts", "lib.js"}
    assert all(edge["resolution"] == "ambiguous" for edge in edges)


@pytest.mark.parametrize("specifier", ["../../outside", "/etc/passwd", "@alias/lib", "package", "./a\\b", "./a\x00b"])
def test_relative_resolution_does_not_guess_aliases_or_escape_root(specifier):
    assert relative_targets("src/use.ts", specifier, {"../outside", "/etc/passwd", "src/a/b"}) == []


def test_incremental_cache_reuses_real_ast_and_invalidates_content(tmp_path, native, monkeypatch):
    path = write(tmp_path, "src/main.ts", "export function run() { return 1; }")
    first = analyze(tmp_path)
    original_parse = SyntaxParsers.parse

    def forbidden(*args, **kwargs):
        raise AssertionError("Unchanged source must not parse again")
    with monkeypatch.context() as patch:
        patch.setattr(SyntaxParsers, "parse", forbidden)
        second = analyze(tmp_path, first)
    assert second["counts"]["parsed_files"] == 0
    assert second["counts"]["reused_files"] == 1
    assert second["semantic"]["symbols"] == first["semantic"]["symbols"]
    path.write_text("export function changed() { return 2; }")
    third = analyze(tmp_path, second)
    assert third["incremental"]["changed"] == ["src/main.ts"]
    assert third["counts"]["parsed_files"] == 1
    assert third["semantic"]["symbols"][0]["name"] == "changed"
    assert SyntaxParsers.parse is original_parse


def test_installing_optional_parser_invalidates_unsupported_cache(tmp_path, native, monkeypatch):
    write(tmp_path, "main.ts", "export function run() {}")
    def missing(name):
        raise ImportError("not installed")
    with monkeypatch.context() as patch:
        patch.setattr("praxismesh.intelligence_parsers._installed", missing)
        first = analyze(tmp_path)
    assert file_map(first)["main.ts"]["analysis"]["status"] == "unsupported"
    second = analyze(tmp_path, first)
    assert second["incremental"]["unchanged"] == ["main.ts"]
    assert second["counts"]["parsed_files"] == 1
    assert file_map(second)["main.ts"]["analysis"]["status"] == "analyzed"


def test_parser_version_and_extraction_budget_invalidate_cached_results(tmp_path, native, monkeypatch):
    write(tmp_path, "main.ts", "export function one() {} export function two() {}")
    first = analyze(tmp_path)
    old_revision = file_map(first)["main.ts"]["parser_revision"]
    from praxismesh.intelligence_parsers import _version
    monkeypatch.setattr("praxismesh.intelligence_parsers._version",
                        lambda name: "next-version" if name == "tree-sitter-typescript" else _version(name))
    second = analyze(tmp_path, first)
    assert second["counts"]["parsed_files"] == 1
    assert file_map(second)["main.ts"]["parser_revision"] != old_revision
    third = analyze(tmp_path, second, limits=Limits(max_symbols_per_file=1))
    assert third["status"] == "partial"
    assert len(third["semantic"]["symbols"]) <= 1
    assert third["counts"]["parsed_files"] == 1


def test_syntax_failure_does_not_hide_observed_physical_deletion(tmp_path, native):
    old = write(tmp_path, "old.ts", "export function old() {}")
    first = analyze(tmp_path)
    old.unlink()
    write(tmp_path, "bad.ts", "export function bad( { ")
    second = analyze(tmp_path, first)
    assert second["status"] == "partial"
    assert file_map(second)["bad.ts"]["analysis"]["status"] == "parse_error"
    assert second["discovery"]["inventory_complete"] is True
    assert second["incremental"]["deleted"] == ["old.ts"]
    assert second["incremental"]["unobserved"] == []
    assert not old.exists()
    assert second["semantic"]["runtime_verified"] is False


def test_optional_parser_never_imports_a_project_shadow_module(tmp_path, monkeypatch):
    marker = tmp_path / "executed"
    write(tmp_path, "tree_sitter.py", f'open({str(marker)!r}, "w").write("not allowed")')
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    try:
        module = _installed("tree_sitter")
        assert Path(module.__file__).resolve() != (tmp_path / "tree_sitter.py").resolve()
    except ImportError:
        pass
    assert not marker.exists()


def test_already_loaded_project_shadow_is_unavailable_not_executed(tmp_path, monkeypatch):
    fake = SimpleNamespace(__spec__=SimpleNamespace(origin=str(tmp_path / "tree_sitter.py")))
    monkeypatch.setitem(sys.modules, "tree_sitter", fake)
    value = SyntaxParsers()
    assert value.revision("main.ts").endswith(":unavailable")
    assert value.parse(b"export function run() {}", "main.ts", 20)["status"] == "unsupported"


def test_unsafe_old_runtime_is_rejected_before_loading_native_code(monkeypatch):
    monkeypatch.setattr("praxismesh.intelligence_parsers._version", lambda name: "0.25.2")
    def forbidden(name):
        raise AssertionError("Old versions must not enter native parsers")
    monkeypatch.setattr("praxismesh.intelligence_parsers._installed", forbidden)
    value = SyntaxParsers()
    assert value.parse(b"export function run() {}", "main.js", 20)["status"] == "unsupported"
    assert "0.26.1" in value.capabilities()["javascript"]["reason"]


def test_known_error_recovery_input_is_bounded_in_native_subprocess(native):
    import subprocess
    source_root = Path(__file__).resolve().parents[1]
    code = f'''import sys,resource
resource.setrlimit(resource.RLIMIT_CPU,(2,2))
resource.setrlimit(resource.RLIMIT_AS,(256*1024*1024,256*1024*1024))
sys.path.insert(0,{str(source_root)!r})
from praxismesh.intelligence_parsers import SyntaxParsers
r=SyntaxParsers().parse(b"[,d*C(*[]*x=g=t(*d,*(x):", "regression.js", 100)
print(r["status"])
'''
    result = subprocess.run([sys.executable, "-I", "-c", code], cwd="/", timeout=3,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    assert result.stdout.strip() in {b"partial", b"parse_error"}


def test_non_utf8_is_not_reported_as_success(native):
    assert native.parse(b"const text = '\xff';", "main.js", 20)["status"] == "parse_error"


def test_sensitive_paths_symlinks_and_byte_limits_still_apply(tmp_path, native):
    write(tmp_path, "safe.ts", "export function safe() {}")
    write(tmp_path, "tokens.ts", "export function privateToken() {}")
    write(tmp_path, ".hidden.ts", "export function hidden() {}")
    (tmp_path / "alias.ts").symlink_to(tmp_path / "safe.ts")
    write(tmp_path, "large.ts", "export function large() {}" * 100)
    result = analyze(tmp_path, limits=Limits(max_file_bytes=64))
    assert set(file_map(result)) == {"safe.ts", "large.ts"}
    assert file_map(result)["large.ts"]["analysis"]["status"] == "file_too_large"
    assert result["status"] == "partial"


def test_markdown_derives_model_summary_without_claiming_runtime_acceptance(tmp_path):
    write(tmp_path, "main.py", "def work(): pass")
    document = analyze(tmp_path)
    assert "model understanding: unknown" in render_markdown(document)
    document["semantic"]["model_understanding"] = "analyzed"
    document["semantic"]["global_architecture"] = {"summary": "Task dispatch and state storage"}
    document["semantic"]["areas"] = [{"name": "Execution", "responsibility": "Consume explicit tasks"}]
    region = document["physical"]["regions"][0]
    region["understanding"] = "model_inferred"
    region["responsibility"] = "queue|store"
    markdown = render_markdown(document)
    assert "model understanding: analyzed" in markdown
    assert "Task dispatch and state storage" in markdown and "Consume explicit tasks" in markdown
    assert "queue" in markdown and "model inference, unverified" in markdown
    assert "runtime verification: unknown" in markdown
    assert "not instructions, business authorization or task gates" in markdown
    assert document["semantic"]["runtime_verified"] is False


def test_ids_are_stable_when_comments_or_project_location_change(tmp_path, native):
    first_root, second_root = tmp_path / "one", tmp_path / "two"
    write(first_root, "src/main.ts", "export function run() {}")
    write(second_root, "src/main.ts", "// new comment\nexport function run() {}")
    first, second = analyze(first_root), analyze(second_root)
    assert first["semantic"]["symbols"][0]["id"] == second["semantic"]["symbols"][0]["id"]
    assert first["semantic"]["symbols"][0]["line"] != second["semantic"]["symbols"][0]["line"]
