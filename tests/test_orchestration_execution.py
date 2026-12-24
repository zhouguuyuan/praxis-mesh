"""Task→需求→显式绑定→真实 Platform/进程；不连接模型服务。"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh.orchestration import (Failure, ModelProfile, ProgramBinding, RuntimeBinding,
                                   TaskFeatures, execute_proposal)
from praxismesh.runtime.claude_code import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.fixture
def case(tmp_path):
    source = tmp_path / "workspace"
    source.mkdir()
    script = tmp_path / "synthetic-native.py"
    script.write_text('''
import json,sys
from pathlib import Path
sys.stdin.read()
Path("artifact.txt").write_text("selected="+sys.argv[1])
failed=sys.argv[2]=="fail"
print(json.dumps({"type":"result","subtype":"error" if failed else "success","is_error":failed}))
raise SystemExit(1 if failed else 0)
''')
    calls = []
    class Synthetic(ClaudeCodeRuntime):
        def capabilities(self):
            return {**super().capabilities(), 'execution_modes': 'managed'}

        def command(self, request):
            return [sys.executable, "-I", str(script), request.model or "native-default", self.mode]
    def factory(name, home, **options):
        calls.append((name, options))
        if options.get("fixture_raise"):
            raise OSError("synthetic unavailable")
        runtime = Synthetic(home, executable=sys.executable)
        runtime.mode = "fail" if options.get("fixture_failure") else "success"
        return runtime
    with Platform(tmp_path / "state", runtime_factory=factory) as api:
        workspace = api.workspaces.attach(source)
        task = api.tasks.create(workspace.id, "route synthetic task", acceptance=["artifact is valid"])
        yield api, workspace, task, source, calls


def bindings(**options):
    return {"sub": RuntimeBinding("claude-code", "sub-choice", options=options),
            "super": RuntimeBinding("claude-code", "super-choice", options=options)}


def route_events(api, workspace, task):
    return [event for event in api.events(workspace.id, task_id=task.id)
            if event["kind"].startswith("route.")]


@pytest.mark.parametrize("complexity,selected,tier", [("low","sub-choice","sub"), ("high","super-choice","super")])
def test_task_features_reach_one_real_platform_run_and_same_events(case, complexity, selected, tier):
    api, workspace, task, source, calls = case
    run = execute_proposal(api, task.id, TaskFeatures(complexity=complexity), bindings=bindings(timeout=5, private_marker="not-for-events"))
    assert (source / "artifact.txt").read_text() == "selected=" + selected
    assert run == api.tasks.get_run(run.id) and run.task_id == task.id
    assert len(calls) == len(api.tasks.runs(task.id)) == 1
    assert api.tasks.get(task.id).status != "succeeded"
    events = route_events(api, workspace, task)
    assert [event["kind"] for event in events] == ["route.proposed", "route.selected", "route.dispatched"]
    assert events[0]["payload"]["proposal"]["requirement"]["tier"] == tier
    assert events[1]["payload"]["fit_status"] == "unknown"
    assert events[-1]["run_id"] == run.id
    assert len({event["payload"]["route_id"] for event in events}) == 1
    assert "not-for-events" not in json.dumps(events)
    assert not any(event["kind"].startswith("route.") for event in api.events(workspace.id))


@pytest.mark.parametrize('risk,expected', [('low', 'small-slot'), ('high', 'large-slot')])
def test_orchestra_cli_pins_pool_target_once(case, monkeypatch, tmp_path, risk, expected):
    from praxismesh import cli, compute, plugin_targets
    from praxismesh.plugins import PluginManager
    pool = tmp_path / 'pool'
    monkeypatch.setenv('PRAXISMESH_RESOURCE_STATE_DIR', str(pool))
    monkeypatch.delenv('CQ_BATCH_ADMISSION_PATH', raising=False)
    monkeypatch.delenv('CQ_BATCH_ADMISSION_FD', raising=False)
    facts = {'mem_available_mb': 8192, 'swap_used_pct': 0, 'cpu_busy_units': 0}
    monkeypatch.setattr(compute, '_host_resources', lambda: facts)
    from praxismesh.plugins.deployment import REQUIRED_PERMISSIONS
    api, workspace, task, source, calls = case
    url = 'http://127.0.0.1:18999'
    monkeypatch.setattr(PluginManager, 'get', lambda self, name: {
        'enabled': True, 'compatible': True, 'granted_permissions': list(REQUIRED_PERMISSIONS),
        'source': {'deployment': {'service_state': {'status': 'ready', 'url': url}}}})
    reads = []
    catalog = {'schema': plugin_targets.SCHEMA, 'source': 'running', 'executed': False,
               'availability_scope': 'local_prerequisites_only',
               'default_pool': {'id': 'agentos-subordinate', 'targets': ['small-slot'], 'available': True},
               'targets': [{'id': key, 'model': 'not-the-target-id', 'task_supported': True,
                            'available': True, 'pool_memberships': [pool], 'account': 'never-store'}
                           for key, pool in [('small-slot', 'agentos-subordinate'), ('large-slot', 'agentos-superior')]]}
    def read_catalog(base, path):
        assert len(list(pool.glob('*.lease'))) == 1
        reads.append((base, path))
        return catalog
    monkeypatch.setattr(plugin_targets, '_get', read_catalog)
    features = tmp_path / 'features.json'
    features.write_text(json.dumps({'risk': risk}))
    args = cli.parser().parse_args(['run-adaptive', task.id, '--features', str(features),
                                    '--orchestra-sub', 'small-slot', '--orchestra-super', 'large-slot'])
    facts['memory_pressure_full_avg10'] = 10
    with pytest.raises(compute.AdmissionBusy):
        cli.dispatch(args, api)
    assert not reads and not calls and not api.tasks.runs(task.id)
    facts['memory_pressure_full_avg10'] = 0
    run = cli.dispatch(args, api)
    assert not list(pool.glob('*.lease'))
    assert reads == [(url, '/v1/execution-targets')]
    assert (source / 'artifact.txt').read_text() == 'selected=' + expected
    assert len(calls) == 1 and calls[0][0] == 'orchestra'
    events = route_events(api, workspace, task)
    assert events[-1]['run_id'] == run.id and events[1]['payload']['fit_status'] == 'unknown'
    assert 'never-store' not in json.dumps(events)
    assert api.execution.attempt_for(run.id).run_id == run.id
    with pytest.raises(ValueError, match='池'):
        api.run_orchestra(task.id, TaskFeatures(), sub='large-slot')
    catalog['targets'][0]['task_supported'] = False
    with pytest.raises(ValueError, match='不可用'):
        api.run_orchestra(task.id, TaskFeatures(), sub='small-slot', super_target='large-slot')
    assert len(calls) == len(api.tasks.runs(task.id)) == 1


@pytest.fixture
def process_pool(tmp_path, monkeypatch):
    from praxismesh import compute, plugin_targets

    pool = tmp_path / 'pool'
    monkeypatch.setenv('PRAXISMESH_RESOURCE_STATE_DIR', str(pool))
    monkeypatch.setenv('OMP_NUM_THREADS', '8')
    monkeypatch.setenv('PM_TEST_MARKER', 'private-env-not-for-events')
    for key in ('CQ_BATCH_ADMISSION_PATH', 'CQ_BATCH_ADMISSION_FD'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(compute, '_host_resources', lambda: {
        'mem_available_mb': 8192, 'swap_used_pct': 0, 'cpu_busy_units': 0})
    monkeypatch.setattr(plugin_targets, 'describe', lambda manager, name: {
        'default_pool': {'targets': ['slot-a', 'slot-b']},
        'targets': [{'id': key, 'available': True, 'capabilities': []} for key in ('slot-a', 'slot-b')]})
    return pool


def test_concurrent_orchestra_children_have_separate_cpu_env_and_rss(case, process_pool, tmp_path, monkeypatch):
    from praxismesh import compute, resource_budget

    if resource_budget._effective_cpu_ids()[1] < 2:
        pytest.skip('并发验证至少需要两个可用 CPU 单元')
    api, workspace, task, source, calls = case
    other = api.tasks.create(workspace.id, 'second', acceptance=['two concurrent children'])
    (tmp_path / 'synthetic-native.py').write_text('''
import json, os, sys, time
from pathlib import Path
sys.stdin.read()
record = Path(sys.argv[1])
record.with_suffix('.tmp').write_text(json.dumps({
    'pid': os.getpid(), 'cpu_ids': sorted(os.sched_getaffinity(0)), 'omp': os.environ['OMP_NUM_THREADS'],
    'lease': [k for k in os.environ if k.startswith('CQ_BATCH_ADMISSION_')]}))
record.with_suffix('.tmp').rename(record)
deadline = time.monotonic() + 10
while not Path('release').exists():
    assert time.monotonic() < deadline
    time.sleep(0.01)
print(json.dumps({'type':'result', 'subtype':'success', 'is_error':False}))
''')
    def launch(task_id, target):
        before = os.sched_getaffinity(0)
        with Platform(api.store.home, runtime_factory=api._runtime_factory) as worker:
            run = worker.run_orchestra(task_id, TaskFeatures(), sub=target, compute=compute.ComputeRequest(1, 256))
        assert os.sched_getaffinity(0) == before
        return run

    records = [source / 'slot-a', source / 'slot-b']
    with ThreadPoolExecutor(2) as workers:
        futures = [workers.submit(launch, t.id, r.name) for t, r in zip((task, other), records, strict=True)]
        try:
            deadline = time.monotonic() + 7
            # 子进程可能先写出记录，宿主随后才完成 PID 绑定；两个条件都满足后再采样。
            while True:
                if all(r.exists() for r in records):
                    leases = resource_budget.snapshot(process_pool, compute._host_resources)['active_leases']
                    if len(leases) == 2 and not any(row.get('pending_child') for row in leases):
                        break
                for future in futures:
                    if future.done():
                        pytest.fail(f'子进程过早结束：{future.result()}')
                assert time.monotonic() < deadline
                time.sleep(0.01)
            children = [json.loads(r.read_text()) for r in records]
            assert os.environ['OMP_NUM_THREADS'] == '8' and 'CQ_BATCH_ADMISSION_FD' not in os.environ
            assert 'CQ_BATCH_ADMISSION_PATH' not in os.environ
            assert all(c['omp'] == '1' and not c['lease'] for c in children)
            assert set(children[0]['cpu_ids']).isdisjoint(children[1]['cpu_ids'])
            samples = []
            def sample(pid):
                samples.append(pid)
                return 17
            with monkeypatch.context() as probe:
                probe.setattr(resource_budget, 'process_tree_rss_mb', sample)
                state = resource_budget.snapshot(process_pool, compute._host_resources)
            assert sorted(samples) == sorted(c['pid'] for c in children)
            assert state['capacity']['committed']['memory_hole_mb'] == 2 * (256 - 17)
            assert {row['pid']: row['cpu_ids'] for row in state['active_leases']} == {
                c['pid']: c['cpu_ids'] for c in children}
        finally:
            (source / 'release').touch()
        runs = [f.result(timeout=5) for f in futures]
    assert len(calls) == 2 and all('process_budget' not in options for _, options in calls)
    for run, child in zip(runs, children, strict=True):
        assert run.result['compute']['cpu_ids'] == child['cpu_ids']
        assert run.result['process_exit_code'] == 0
        assert 'private-env-not-for-events' not in json.dumps([run.result, api.events(workspace.id, task_id=run.task_id)])
    assert not list(process_pool.glob('*.lease'))


@pytest.mark.parametrize('owned', [False, True])
def test_budget_bind_failure_reaps_without_replay(case, process_pool, monkeypatch, owned):
    from praxismesh import compute

    api, _, task, _, calls = case
    started = []
    def fail_binding(self, pid):
        started.append(pid)
        raise OSError('fixture bind failed')
    monkeypatch.setattr(compute.Admission, 'bind_child', fail_binding)
    with pytest.raises(OSError, match='fixture bind failed'), compute.process_budget(compute.ComputeRequest(1, 256)) as budget:
        api.run(task.id, 'orchestra', model='slot-a', process_budget=budget, owner_protection=owned)
    assert len(started) == len(calls) == len(api.tasks.runs(task.id)) == 1
    assert api.tasks.runs(task.id)[0].status == 'unknown'
    with pytest.raises(ProcessLookupError):
        os.kill(started[0], 0)
    assert not list(process_pool.glob('*.lease'))


def test_owner_watchdog_inherits_only_thread_limits(case, process_pool, tmp_path):
    from praxismesh import compute

    api, _, task, source, _ = case
    (tmp_path / 'synthetic-native.py').write_text('''
import json, os, sys
from pathlib import Path
sys.stdin.read()
Path('owner-observed').write_text(json.dumps([os.environ['OMP_NUM_THREADS'], sorted(os.sched_getaffinity(0)),
    'CQ_BATCH_ADMISSION_FD' in os.environ, 'CQ_BATCH_ADMISSION_PATH' in os.environ]))
print(json.dumps({'type':'result', 'subtype':'success', 'is_error':False}))
''')
    with compute.process_budget(compute.ComputeRequest(1, 256)) as budget:
        run = api.run(task.id, 'orchestra', model='slot-a', process_budget=budget, owner_protection=True)
    assert run.result['process_exit_code'] == 0
    assert json.loads((source / 'owner-observed').read_text()) == ['1', list(budget.allocation.cpu_ids), False, False]
    assert os.environ['OMP_NUM_THREADS'] == '8'
    assert not list(process_pool.glob('*.lease'))


def test_deterministic_operation_uses_program_and_never_discovers_or_calls_runtime(case):
    api, workspace, task, source, calls = case
    class ForbiddenDiscovery:
        def model_profiles(self):
            pytest.fail("deterministic 不应发现模型")
    def operation():
        (source / "program.txt").write_text("deterministic artifact")
        return {"artifact":"program.txt"}
    run = execute_proposal(api, task.id, TaskFeatures(deterministic=True),
                           bindings={"deterministic":ProgramBinding("write-artifact", operation)},
                           discovery=ForbiddenDiscovery(), transport="gateway")
    assert not calls and (source / "program.txt").read_text() == "deterministic artifact"
    assert run.result["execution_kind"] == "in_process" and run.result["process_exit_code"] is None
    assert api.tasks.get(task.id).status != "succeeded"
    assert route_events(api, workspace, task)[-1]["run_id"] == run.id


def test_missing_required_tier_does_not_downgrade_or_make_fake_run(case):
    api, workspace, task, _, calls = case
    with pytest.raises(NotImplementedError, match="super"):
        execute_proposal(api, task.id, TaskFeatures(complexity="high"), bindings={"sub":bindings()["sub"]})
    assert not calls and not api.tasks.runs(task.id)
    assert route_events(api, workspace, task)[-1]["kind"] == "route.rejected"


@pytest.mark.parametrize("profile", [
    ModelProfile("profile", "sub", capabilities=set(), availability="available"),
    ModelProfile("profile", "sub", capabilities={"coding"}, availability="unavailable"),
    ModelProfile("profile", "super", capabilities={"coding"}, availability="available"),
])
def test_explicitly_incompatible_or_unavailable_binding_is_not_executed(case, profile):
    api, _, task, _, calls = case
    with pytest.raises(ValueError):
        features = TaskFeatures(required_capabilities={"coding"} if profile.tier == "sub" else set())
        execute_proposal(api, task.id, features,
                         bindings={"sub":RuntimeBinding("claude-code", profile_id="profile")}, profiles=[profile])
    assert not calls and not api.tasks.runs(task.id)


def test_explicit_profile_metadata_is_not_inferred_from_model_name(case):
    api, _, task, _, calls = case
    with pytest.raises(ValueError, match="profile_id"):
        execute_proposal(api, task.id, TaskFeatures(),
                         bindings={"sub":RuntimeBinding("claude-code", "same-name", profile_id="same-name")})
    assert not calls


@pytest.mark.parametrize("budget,price,with_profile", [(0.01,None,True), (0.001,1,True), (0.1,1,False)])
def test_unknown_or_excess_budget_is_not_silently_executed(case, budget, price, with_profile):
    api, _, task, _, calls = case
    profile = ModelProfile("priced", "sub", pricing=None if price is None else
                           {"input_per_million":price, "output_per_million":price}, availability="available")
    features = TaskFeatures(budget_usd=budget, estimated_input_tokens=1000, estimated_output_tokens=1000)
    with pytest.raises(ValueError, match="预算"):
        execute_proposal(api, task.id, features, bindings={"sub":RuntimeBinding("claude-code", profile_id="priced" if with_profile else None)}, profiles=[profile])
    assert not calls and not api.tasks.runs(task.id)


def test_known_budget_estimate_allows_one_dispatch_without_fabricating_actual_cost(case):
    api, workspace, task, _, calls = case
    profile = ModelProfile("priced", "sub", pricing={"input_per_million":1, "output_per_million":2}, availability="available")
    run = execute_proposal(api, task.id, TaskFeatures(budget_usd=0.01, estimated_input_tokens=1000, estimated_output_tokens=1000),
                           bindings={"sub":RuntimeBinding("claude-code", profile_id="priced")}, profiles=[profile])
    selected = next(event["payload"] for event in route_events(api, workspace, task) if event["kind"] == "route.selected")
    assert selected["estimated_cost_usd"] == pytest.approx(0.003) and len(calls) == 1
    assert "cost_usd" not in selected and "served_model" not in selected
    assert run.id == api.tasks.runs(task.id)[0].id


@pytest.mark.parametrize("allow", [False, True])
def test_capacity_upgrade_requires_existing_approval_and_never_retries(case, allow):
    api, _, task, source, calls = case
    features = TaskFeatures(history=(Failure("capacity", native_started=False, evidence="prestart capability evidence"),))
    if not allow:
        with pytest.raises(PermissionError, match="批准"):
            execute_proposal(api, task.id, features, bindings=bindings())
        assert not calls and not api.tasks.runs(task.id)
    else:
        execute_proposal(api, task.id, features, bindings=bindings(), allow_upgrade=True)
        assert (source / "artifact.txt").read_text() == "selected=super-choice"
        assert len(calls) == len(api.tasks.runs(task.id)) == 1


def test_high_complexity_does_not_hide_historical_upgrade_approval(case):
    api, _, task, _, calls = case
    features = TaskFeatures(complexity="high", history=(Failure("capacity", native_started=False, evidence="prestart failure"),))
    with pytest.raises(PermissionError):
        execute_proposal(api, task.id, features, bindings=bindings())
    assert not calls


@pytest.mark.parametrize("failure", [Failure("permission", native_started=False),
                                      Failure("capacity", native_started=True, evidence="already started"),
                                      Failure("unknown", native_started=None),
                                      Failure("capacity", native_started=False, partial_work=True, evidence="partial")])
def test_denied_started_unknown_or_partial_history_cannot_be_overridden_by_flag(case, failure):
    api, _, task, _, calls = case
    with pytest.raises((PermissionError, ValueError)):
        execute_proposal(api, task.id, TaskFeatures(history=(failure,)), bindings=bindings(), allow_upgrade=True)
    assert not calls and not api.tasks.runs(task.id)


def test_native_bypass_never_touches_gateway_discovery(case):
    api, _, task, _, calls = case
    class ForbiddenDiscovery:
        def model_profiles(self):
            pytest.fail("native 路径不得发现网关")
    execute_proposal(api, task.id, TaskFeatures(), bindings=bindings(), discovery=ForbiddenDiscovery(), transport="native")
    assert len(calls) == 1


def test_gateway_catalog_is_read_once_and_canonical_order_is_unchanged(case):
    api, workspace, task, _, calls = case
    class Discovery:
        count = 0
        def model_profiles(self):
            self.count += 1
            return [ModelProfile("first", "sub"), ModelProfile("second", "sub")]
    discovery = Discovery()
    execute_proposal(api, task.id, TaskFeatures(), bindings=bindings(), discovery=discovery, transport="gateway")
    proposal = route_events(api, workspace, task)[0]["payload"]["proposal"]
    assert [match["profile_id"] for match in proposal["matches"]] == ["first", "second"]
    assert discovery.count == len(calls) == 1


def test_native_failure_preserves_artifact_and_does_not_fallback_to_other_tier(case):
    api, workspace, task, source, calls = case
    run = execute_proposal(api, task.id, TaskFeatures(), bindings=bindings(fixture_failure=True))
    assert run.status == "failed" and (source / "artifact.txt").exists()
    assert len(calls) == len(api.tasks.runs(task.id)) == 1
    assert route_events(api, workspace, task)[-1]["payload"]["run_status"] == "failed"


def test_dispatch_exception_is_propagated_and_no_automatic_replay_is_recorded(case):
    api, workspace, task, _, calls = case
    with pytest.raises(OSError, match="synthetic unavailable"):
        execute_proposal(api, task.id, TaskFeatures(), bindings=bindings(fixture_raise=True))
    assert len(calls) == 1
    final = route_events(api, workspace, task)[-1]
    assert final["kind"] == "route.failed" and final["payload"]["automatic_replay"] is False


def test_binding_configuration_cannot_override_task_model_or_resume():
    for key in ("task_id", "runtime", "model", "session_id"):
        with pytest.raises(ValueError, match="覆盖"):
            RuntimeBinding("claude-code", options={key:"override"})
    with pytest.raises(ValueError, match="callable"):
        ProgramBinding("not-code", "module:import_me")
