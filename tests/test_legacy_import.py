"""Synthetic legacy records verify migration truth, without old framework/native clients."""
import json
from pathlib import Path

import pytest

from praxismesh.legacy_import import import_project, main, read_project
from praxismesh.sdk import Platform


@pytest.fixture
def old_project(tmp_path):
    project = tmp_path / 'project'
    state = tmp_path / 'old-state'
    project.mkdir()
    (state / 'missions').mkdir(parents=True)
    mission = {'schema': 'agentos.mission/1', 'mission_id': 'M-1', 'goal': 'Existing project artifacts',
               'status': 'DONE', 'acceptance': ['Check actual artifacts'], 'constraints': ['Do not replay external operations'],
               'tasks': [
                   {'task_id': 'T-1', 'goal': 'Existing child artifacts', 'status': 'DONE',
                    'owner': {'role': 'Research'}, 'depends_on': [], 'evidence': ['fixture:result']},
                   {'task_id': 'T-2', 'goal': 'Unfinished work', 'status': 'RUNNING',
                    'owner': {'role': 'Execution'}, 'depends_on': ['T-1'],
                    'execution': {'generation': 3, 'fencing_token': 'old-secret-fence',
                                  'session_id': 'old-native-session', 'checkpoint': {'next': 'Verify first'}}},
               ]}
    mission_file = state / 'missions/M-1.json'
    mission_file.write_text(json.dumps(mission), encoding='utf-8')
    registration = tmp_path / 'project.json'
    registration.write_text(json.dumps({'schema': 'agentos.project/1', 'name': 'Imported project', 'enabled': True,
                            'project_root': str(project), 'state_root': str(state), 'config_dir': str(tmp_path / 'configs')}))
    return registration, mission_file, mission


def test_plan_does_not_create_platform_state(old_project, tmp_path, capsys):
    registration, *_ = old_project
    target = tmp_path / 'new-state'
    assert main([str(registration), '--data-home', str(target)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['target_states'] == {'awaiting_acceptance': 2, 'blocked': 1}
    assert not target.exists()


def test_import_preserves_records_dependencies_and_requires_real_acceptance(old_project, tmp_path):
    registration, _, mission = old_project
    with Platform(tmp_path / 'new-state') as platform:
        result = import_project(platform, registration)
        assert result['tasks'] == 3
        assert result['runtime_started'] is False
        tasks = {row['legacy_task_id']: platform.tasks.get(row['task_id']) for row in result['mapping']}
        assert tasks[None].status == 'awaiting_acceptance'
        assert tasks['T-1'].status == 'awaiting_acceptance'
        assert tasks['T-2'].status == 'blocked'
        dependencies = platform.tasks.dependencies(tasks['T-2'].id)
        assert any(row['source_task_id'] == tasks['T-1'].id for row in dependencies)
        serialized = tasks['T-2'].context
        assert 'old-secret-fence' not in serialized and 'old-native-session' not in serialized
        assert json.loads(serialized)['legacy_import']['record']['execution']['checkpoint'] == {'next': 'Verify first'}
        snapshot = Path(result['snapshot'])
        assert json.loads(snapshot.read_text())['missions'] == [mission]
        assert snapshot.stat().st_mode & 0o777 == 0o600
        assert platform.organization.agents(result['organization_id']) == []
        assert platform.store.connection.execute('SELECT COUNT(*) FROM runs').fetchone()[0] == 0
        assert platform.store.connection.execute('SELECT COUNT(*) FROM executions').fetchone()[0] == 0


def test_structured_acceptance_preserves_ids_statements_and_original_record(old_project, tmp_path):
    registration, mission_file, mission = old_project
    mission['acceptance'] = [{'id': 'AC-1', 'statement': 'Check actual artifacts'},
                             {'id': 'AC-2', 'statement': 'Check actual artifacts'}]
    mission['tasks'][0]['acceptance'] = [{'id': 'TASK-1', 'statement': 'Verify child artifacts'}]
    mission_file.write_text(json.dumps(mission))
    plan = read_project(registration)
    assert plan['nodes'][0]['acceptance'] == ('AC-1: Check actual artifacts', 'AC-2: Check actual artifacts')
    assert plan['nodes'][1]['acceptance'] == ('TASK-1: Verify child artifacts',)
    assert plan['nodes'][2]['acceptance'] == plan['nodes'][0]['acceptance']
    with Platform(tmp_path / 'new-state') as platform:
        result = import_project(platform, registration)
        root = platform.tasks.get(result['mapping'][0]['task_id'])
        assert tuple(root.acceptance) == plan['nodes'][0]['acceptance']
        assert json.loads(Path(result['snapshot']).read_text())['missions'] == [mission]
        assert json.loads(root.context)['legacy_import']['record']['acceptance'] == mission['acceptance']


@pytest.mark.parametrize('criteria', [
    [{'id': '', 'statement': 'body'}], [{'id': 'A', 'statement': ''}],
    [{'id': 'A', 'description': 'Do not guess fields'}],
    [{'id': 'A', 'statement': 'One'}, {'id': 'A', 'statement': 'Two'}],
])
def test_malformed_structured_acceptance_is_rejected(old_project, criteria):
    registration, mission_file, mission = old_project
    mission['acceptance'] = criteria
    mission_file.write_text(json.dumps(mission))
    with pytest.raises(ValueError):
        read_project(registration)


def test_restart_and_repeat_reuse_ids_without_resetting_new_progress(old_project, tmp_path):
    registration, *_ = old_project
    home = tmp_path / 'new-state'
    with Platform(home) as platform:
        result = import_project(platform, registration)
        task_id = next(row['task_id'] for row in result['mapping'] if row['legacy_task_id'] == 'T-2')
        platform.organization.requeue(task_id, reason='Human verified old results and explicitly took over, without automatic replay')
    with Platform(home) as platform:
        before = platform.tasks.get(task_id).status
        repeat = import_project(platform, registration)
        assert repeat['status'] == 'already_imported'
        assert repeat['mapping'] == result['mapping']
        assert platform.tasks.get(task_id).status == before
        assert len(platform.organization.list()) == 1


def test_changed_source_cannot_overwrite_imported_work(old_project, tmp_path):
    registration, mission_file, mission = old_project
    with Platform(tmp_path / 'new-state') as platform:
        result = import_project(platform, registration)
        mission['goal'] = 'Changed by another legacy writer'
        mission_file.write_text(json.dumps(mission))
        with pytest.raises(ValueError, match='source changed'):
            import_project(platform, registration)
        assert len(platform.tasks.list(result['workspace_id'])) == 3


@pytest.mark.parametrize('defect', ['missing_dependency', 'cycle', 'duplicate_task', 'missing_acceptance'])
def test_invalid_source_is_rejected_before_any_organization_write(old_project, tmp_path, defect):
    registration, mission_file, mission = old_project
    if defect == 'missing_dependency':
        mission['tasks'][1]['depends_on'] = ['absent']
    elif defect == 'cycle':
        mission['tasks'][0]['depends_on'] = ['T-2']
    elif defect == 'duplicate_task':
        mission['tasks'][1]['task_id'] = 'T-1'
    else:
        mission['acceptance'] = []
    mission_file.write_text(json.dumps(mission))
    with Platform(tmp_path / 'new-state') as platform:
        with pytest.raises(ValueError):
            import_project(platform, registration)
        assert platform.organization.list() == []
        assert platform.store.connection.execute('SELECT COUNT(*) FROM tasks').fetchone()[0] == 0


def test_partial_database_failure_rolls_back_whole_project(old_project, tmp_path, monkeypatch):
    registration, *_ = old_project
    with Platform(tmp_path / 'new-state') as platform:
        original = platform.organization._create_task
        calls = []
        def interrupted(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError('Synthetic interruption')
            return original(*args, **kwargs)
        monkeypatch.setattr(platform.organization, '_create_task', interrupted)
        with pytest.raises(RuntimeError, match='Synthetic interruption'):
            import_project(platform, registration)
        assert platform.organization.list() == []
        assert platform.store.connection.execute('SELECT COUNT(*) FROM tasks').fetchone()[0] == 0
        monkeypatch.setattr(platform.organization, '_create_task', original)
        assert import_project(platform, registration)['tasks'] == 3


def test_disabled_registration_does_not_reactivate_old_fixture(tmp_path):
    source = tmp_path / 'disabled.json'
    source.write_text(json.dumps({'schema': 'agentos.project/1', 'name': 'Legacy fixture', 'enabled': False,
                                  'project_root': '/absent', 'state_root': '/absent'}))
    assert read_project(source)['enabled'] is False
    with Platform(tmp_path / 'new-state') as platform:
        assert import_project(platform, source)['status'] == 'disabled_preserved'
        assert platform.organization.list() == []
