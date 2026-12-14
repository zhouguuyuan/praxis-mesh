"""Discover actual project structure without legacy installs/artifacts consuming scan budgets."""
import subprocess

from praxismesh.intelligence import Limits, analyze


def write(root, name, content='pass\n'):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def paths(result):
    return {row['path'] for row in result['physical']['files']}


def git(root, *args):
    subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True)


def test_deployment_tree_cannot_starve_actual_application(tmp_path):
    for marker in ['.agentos', 'core', 'governance', 'interfaces']:
        (tmp_path / 'AgentOS' / marker).mkdir(parents=True)
    for i in range(12):
        write(tmp_path, f'AgentOS/core/legacy{i}.py')
    write(tmp_path, 'apps/web/src/main.ts', 'export const app = 1;')
    write(tmp_path, 'packages/engine/main.py')
    result = analyze(tmp_path, limits=Limits(max_files=8))
    assert paths(result) == {'apps/web/src/main.ts', 'packages/engine/main.py'}
    assert result['status'] == 'complete'
    assert {r['path'] for r in result['physical']['regions']} == {'apps/web', 'packages/engine'}
    assert any(item['path'] == 'AgentOS' and item['reason'] == 'legacy_installation' for item in result['discovery']['excluded'])


def test_gitignore_respected_without_hiding_tracked_sources(tmp_path):
    git(tmp_path, 'init', '-q')
    write(tmp_path, '.gitignore', 'cache/\ntracked/\n')
    write(tmp_path, 'cache/generated.py')
    write(tmp_path, 'tracked/real.py')
    git(tmp_path, 'add', '-f', 'tracked/real.py')
    write(tmp_path, 'src/file with spaces.py')
    result = analyze(tmp_path)
    assert 'cache/generated.py' not in paths(result)
    assert {'tracked/real.py', 'src/file with spaces.py'} <= paths(result)
    assert result['discovery']['source'] == 'git'


def test_generic_name_is_not_a_legacy_installation(tmp_path):
    write(tmp_path, 'AgentOS/real_source.py')
    write(tmp_path, 'apps/backend/app.py')
    result = analyze(tmp_path)
    assert 'AgentOS/real_source.py' in paths(result)
    assert result['discovery']['source'] == 'filesystem'
    assert result['semantic']['runtime_verified'] is False


def test_nested_repository_and_virtual_environment_are_not_project_source(tmp_path):
    write(tmp_path, 'downloaded/.git/HEAD', 'ref: refs/heads/main')
    write(tmp_path, 'downloaded/other.py')
    write(tmp_path, 'infra/python314/pyvenv.cfg', 'home = /usr/bin')
    write(tmp_path, 'infra/python314/lib/installed.py')
    write(tmp_path, 'src/app.py')
    result = analyze(tmp_path)
    assert paths(result) == {'src/app.py'}
    assert {i['reason'] for i in result['discovery']['excluded']} >= {'nested_repository', 'python_environment'}


def test_local_summary_has_file_evidence_not_fake_semantics(tmp_path):
    write(tmp_path, 'apps/ui/package.json', '{"scripts":{"start":"vite","test":"vitest"}}')
    write(tmp_path, 'packages/api/pyproject.toml', '[project]\nname="api"\n[project.scripts]\napi="api:main"\n')
    result = analyze(tmp_path)
    assert result['overview']['languages'] == []  # Configuration files are not code languages.
    assert len(result['overview']['entrypoints']) == 2
    assert result['semantic']['model_understanding'] == 'unknown'
    assert result['operational']['commands_executed'] is False
    assert all(region['structure_summary'] and region['evidence_paths'] for region in result['physical']['regions'])


def test_subdirectory_git_scope_and_symlinks_remain_confined(tmp_path):
    git(tmp_path, 'init', '-q')
    write(tmp_path, 'outside.py')
    write(tmp_path, 'app/local.py')
    (tmp_path / 'app/link.py').symlink_to(tmp_path / 'outside.py')
    result = analyze(tmp_path / 'app')
    assert paths(result) == {'local.py'}
    assert result['counts']['symlinks'] == 1


def test_document_corpus_does_not_starve_business_source_or_read_budget(tmp_path):
    for i in range(8):
        write(tmp_path, f'docs/archive/{i}.md', 'reference text' * 1000)
    write(tmp_path, 'packages/engine/main.py')
    write(tmp_path, 'strategy/main.py')
    result = analyze(tmp_path, limits=Limits(max_files=4, max_total_bytes=100))
    assert {'packages/engine/main.py', 'strategy/main.py'} <= paths(result)
    assert result['counts']['bytes_read'] < 100
    assert result['status'] == 'partial'


def test_runtime_audit_records_are_not_source_modules(tmp_path):
    for name in ['docs/audit/result.json', 'docs/audit/run.log', 'docs/audit/rows.jsonl', 'docs/audit/snapshot/app.py', 'data/quotes.parquet']:
        write(tmp_path, name, 'runtime-generated-record')
    write(tmp_path, 'schemas/schema.json', '{}')
    write(tmp_path, 'docs/guide.md', '# Project guide')
    write(tmp_path, 'src/app.py')
    result = analyze(tmp_path)
    assert paths(result) == {'schemas/schema.json', 'docs/guide.md', 'src/app.py'}
    assert (tmp_path / 'docs/audit/result.json').read_text() == 'runtime-generated-record'
    assert result['counts']['bytes_read'] == len('pass\n')


def test_repeated_file_warnings_cannot_hide_inventory_limit(tmp_path):
    for index in range(140):
        write(tmp_path, f'src/file{index:03}.py')
    result = analyze(tmp_path, limits=Limits(max_files=130, max_file_bytes=4))
    assert result['discovery']['inventory_complete'] is False
    assert {'file_byte_limit', 'file_limit'} <= {item['kind'] for item in result['diagnostics']}
    assert len(result['diagnostics']) <= 128


def test_parser_failure_does_not_block_complete_inventory_or_sdk_cache(tmp_path):
    from praxismesh.sdk import Platform
    project = tmp_path / 'project'
    write(project, 'bad.py', 'def broken(:\n')
    write(project, 'good.py')
    write(project, 'removed.py')
    with Platform(tmp_path / 'state') as platform:
        workspace = platform.workspaces.attach(project)
        first = platform.scan(workspace.id)
        assert first['status'] == 'partial'
        assert first['discovery']['inventory_complete'] is True
        assert platform.store.connection.execute('SELECT COUNT(*) FROM map_baselines').fetchone()[0] == 1
        (project / 'removed.py').unlink()
        second = platform.scan(workspace.id)
        assert second['incremental']['deleted'] == ['removed.py']
        assert second['counts']['reused_files'] >= 1
        assert second['semantic']['runtime_verified'] is False


def test_new_exclusion_is_not_claimed_as_deleted_source(tmp_path):
    git(tmp_path, 'init', '-q')
    write(tmp_path, 'generated/cache.py')
    first = analyze(tmp_path)
    write(tmp_path, '.gitignore', 'generated/\n')
    second = analyze(tmp_path, first)
    assert 'generated/cache.py' not in second['incremental']['deleted']
    assert 'generated/cache.py' in second['incremental']['excluded']
    assert (tmp_path / 'generated/cache.py').is_file()
