"""Actual local subprocesses verify organization-state consumption, without model services."""
from pathlib import Path
import sys
import time

import pytest

from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.sdk import Platform


def setup(tmp_path, body):
    root = tmp_path / 'project'
    root.mkdir()
    executable = tmp_path / 'native-agent'
    executable.write_text('#!' + sys.executable + '\nimport sys,json,time\nfrom pathlib import Path\nprompt=sys.stdin.read()\n' + body)
    executable.chmod(0o700)
    factory = lambda name, home, **options: ClaudeCodeRuntime(home, executable=str(executable))
    platform = Platform(tmp_path / 'state', runtime_factory=factory)
    workspace = platform.workspaces.attach(root)
    service = platform.organization
    org = service.create('Actual subprocess flow', workspace_id=workspace.id)
    role = service.create_role(org.id, 'Development')
    agent = service.register(org.id, workspace.id, 'claude-code')
    return platform, service, workspace, org, role, agent


_SUCCESS = 'print(json.dumps({"type":"result","subtype":"success","is_error":False,"result":"Actual artifact written","session_id":"native-session"}))\n'


def test_runtime_consumes_context_checkpoint_and_actual_artifact(tmp_path):
    p, s, w, o, r, a = setup(tmp_path, 'Path("prompt.txt").write_text(prompt)\nPath("artifact.txt").write_text("delivered")\n' + _SUCCESS)
    with p:
        lease = s.acquire(a.id, r.id)
        task = s.create_task(r.id, w.id, 'Write an actual deliverable', ('Artifact exists',), constraints=('Never delete user source',))
        s.remember(o.id, 'role', r.id, 'Must retain actual artifacts', 'human', kind='instruction')
        s.intake(o.id, 'Do not publish externally', 'human-1', intent='directive', role_id=r.id)
        execution = s.claim(lease.id, lease.token)
        run = p.run_execution(execution.id, lease.token)
        assert run.status == 'succeeded'
        assert run.session_id == 'native-session'
        prompt = (Path(w.root) / 'prompt.txt').read_text()
        assert 'Must retain actual artifacts' in prompt and 'Do not publish externally' in prompt and 'Never delete user source' in prompt
        assert (Path(w.root) / 'artifact.txt').read_text() == 'delivered'
        execution = s.get_execution(execution.id)
        assert execution.run_id == run.id and execution.cleanup == 'confirmed'
        assert execution.checkpoint['runtime_result']['classification']['status'] == 'succeeded'
        assert p.tasks.get(task.id).status == 'running'
        s.finish(execution.id, lease.token, 'done', {'Artifact exists': 'Read artifact.txt: delivered'})
        assert p.tasks.get(task.id).status == 'done'


def test_canonical_host_run_creates_real_agent_and_human_completion(tmp_path):
    p, s, w, o, r, a = setup(tmp_path, 'Path("canonical.txt").write_text("done")\n' + _SUCCESS)
    with p:
        task = p.create_task(w.id, 'Complete ordinary-user flow', acceptance=('Actual artifact',))
        run = p.run(task.id, 'claude-code')
        assert run.status == 'succeeded'
        execution = s.executions(task_id=task.id)[0]
        actual_agent = s.get_agent(execution.agent_id)
        assert actual_agent.id != a.id and actual_agent.runtime == 'claude-code'
        assert s.get_appointment(execution.appointment_id).role_id == task.owner_role_id
        assert actual_agent.lifecycle == 'closed' and actual_agent.work_status == 'idle'
        assert p.tasks.get(task.id).status == 'awaiting_acceptance'
        assert (Path(w.root) / 'canonical.txt').read_text() == 'done'
        assert p.complete_task(task.id, {'Actual artifact': 'Read canonical.txt: done'}).status == 'done'
        assert s.get_execution(execution.id).status == 'done'


def test_human_completion_cannot_skip_a_more_recent_execution(tmp_path):
    p, s, w, o, r, a = setup(tmp_path, _SUCCESS)
    with p:
        task = s.create_task(r.id, w.id, 'Old success cannot overwrite new execution', ('Delivery',))
        appointment = s.acquire(a.id, r.id)
        old = s.claim(appointment.id, appointment.token)
        assert p.run_execution(old.id, appointment.token).status == 'succeeded'
        s.release(appointment.id, appointment.token)
        replacement = s.register(o.id, w.id, 'claude-code')
        new_lease = s.acquire(replacement.id, task.owner_role_id)
        current = s.claim(new_lease.id, new_lease.token)
        with pytest.raises(ValueError, match='trusted native success receipts'):
            p.complete_task(task.id, {'Delivery': 'Old Run success cannot accept current task'})
        assert s.get_execution(current.id).status == 'running'


def test_runtime_failure_preserves_role_and_explicit_model_replacement(tmp_path):
    p, s, w, o, r, a = setup(tmp_path, 'print(json.dumps({"type":"error","error":{"message":"model_unavailable"}}))\nsys.exit(7)\n')
    with p:
        lease = s.acquire(a.id, r.id)
        task = s.create_task(r.id, w.id, 'Work with model failure', ('Delivery',))
        execution = s.claim(lease.id, lease.token)
        run = p.run_execution(execution.id, lease.token)
        assert run.status == 'failed' and run.process_exit_code == 7
        assert p.tasks.get(task.id).status == 'failed'
        assert s.get_execution(execution.id).status == 'failed'
        s.replace_model(a.id, 'explicit-new-model')
        assert s.get_agent(a.id).model == 'explicit-new-model'
        assert p.tasks.get(task.id).owner_role_id == r.id
        s.requeue(task.id, reason='Prior process exit verified; explicitly replace model/recover')
        assert s.claim(lease.id, lease.token).task_id == task.id
        assert len(p.tasks.runs(task.id)) == 1


def test_role_switch_cancels_real_process_and_rejects_old_submission(tmp_path):
    p, s, w, o, r, a = setup(tmp_path, 'import subprocess\nchild=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"])\nPath("child-pid").write_text(str(child.pid))\nPath("started").write_text("yes")\ntime.sleep(5)\nPath("late-write").write_text("bad")\n' + _SUCCESS)
    with p:
        lease = s.acquire(a.id, r.id)
        task = s.create_task(r.id, w.id, 'Cancelable run', ('Delivery',))
        execution = s.claim(lease.id, lease.token)
        target = s.create_role(o.id, 'New responsibility')
        selected = []

        child_ids = []
        def switch(run_id):
            deadline = time.monotonic() + 2
            while not (Path(w.root) / 'started').exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert (Path(w.root) / 'started').exists()
            child_ids.append(int((Path(w.root) / 'child-pid').read_text()))
            with Platform(p.store.home) as control:
                control.organization.internal(execution.id, lease.token, str(child_ids[0]), kind='process')
                selected.append(control.organization.switch(a.id, target.id))
        with pytest.raises(PermissionError):
            p.run_execution(execution.id, lease.token, on_started=switch)
        assert selected and selected[0].role_id == target.id
        assert s.get_execution(execution.id).status == 'interrupted'
        assert s.get_execution(execution.id).cleanup == 'confirmed'
        assert not (Path(w.root) / 'late-write').exists()
        child_state = Path('/proc') / str(child_ids[0]) / 'stat'
        assert not child_state.exists() or child_state.read_text().split()[2] == 'Z'
        assert p.store.connection.execute('SELECT status FROM internal_executors WHERE execution_id=?', (execution.id,)).fetchone()[0] == 'terminated'
        assert p.tasks.get(task.id).status == 'interrupted'
        with pytest.raises(PermissionError):
            s.checkpoint(execution.id, lease.token, {'stale': True})


def test_native_session_resume_preserves_task_and_execution_history(tmp_path):
    body = ('if not any(arg.startswith("--resume=") for arg in sys.argv):\n'
            ' print(json.dumps({"type":"result","subtype":"error_during_execution","is_error":True,"session_id":"native-session","errors":["model failure"]}))\n'
            ' sys.exit(7)\n'
            'Path("resumed.txt").write_text("preserved session")\n' + _SUCCESS)
    p, s, w, o, r, a = setup(tmp_path, body)
    with p:
        lease = s.acquire(a.id, r.id)
        task = s.create_task(r.id, w.id, 'Resume native session', ('Recovery artifacts',))
        first = s.claim(lease.id, lease.token)
        first_run = p.run_execution(first.id, lease.token)
        assert first_run.status == 'failed' and first_run.session_id == 'native-session'
        s.requeue(task.id, reason='Local process exit verified; explicitly resume original session')
        second = s.claim(lease.id, lease.token)
        assert second.checkpoint['run_id'] == first_run.id
        with pytest.raises(PermissionError):
            p.run_execution(second.id, lease.token, session_id='unrelated-session')
        second_run = p.run_execution(second.id, lease.token, session_id=first_run.session_id)
        assert second_run.status == 'succeeded' and second_run.id != first_run.id
        assert (Path(w.root) / 'resumed.txt').read_text() == 'preserved session'
        assert p.tasks.get(task.id).owner_role_id == r.id
        assert len(s.executions(task_id=task.id)) == 2


def test_runtime_heartbeat_keeps_short_lease_alive(tmp_path):
    p, s, w, o, r, a = setup(tmp_path, 'time.sleep(0.9)\n' + _SUCCESS)
    with p:
        lease = s.acquire(a.id, r.id, ttl=0.3)
        s.create_task(r.id, w.id, 'Execution longer than lease', ('Delivery',))
        execution = s.claim(lease.id, lease.token)
        assert p.run_execution(execution.id, lease.token).status == 'succeeded'
        renewed = s.get_appointment(lease.id)
        assert renewed.expires_at > lease.expires_at
        assert renewed.expires_at > time.time()
        assert s.get_agent(a.id).lifecycle == 'alive'


@pytest.mark.parametrize('new_session', [False, True], ids=['same-session', 'native-new-session'])
def test_killed_platform_owner_cleans_native_group_and_recovers_artifacts(tmp_path, new_session):
    import json
    import os
    import signal
    import subprocess

    project = tmp_path / 'project'
    project.mkdir()
    executable = tmp_path / 'long-native'
    executable.write_text('#!' + sys.executable + '\nimport os,sys,time,json,subprocess\nfrom pathlib import Path\n'
                          'sys.stdin.read()\n'
                          f'child=subprocess.Popen([sys.executable,"-c","import time;time.sleep(30)"],start_new_session={new_session!r})\n'
                          'Path("partial.txt").write_text("recover me")\n'
                          'Path("pids.json").write_text(json.dumps([os.getpid(),child.pid]))\n'
                          'time.sleep(30)\n')
    executable.chmod(0o700)
    home, identity = tmp_path / 'state', tmp_path / 'identity.json'
    source = '''
import json,sys
from pathlib import Path
from praxismesh.sdk import Platform
from praxismesh.runtime import ClaudeCodeRuntime
factory=lambda name,home,**options:ClaudeCodeRuntime(home,executable=sys.argv[2])
with Platform(sys.argv[1],runtime_factory=factory) as p:
 w=p.workspaces.attach(sys.argv[3])
 s=p.organization
 o=s.create('SIGKILL recovery',workspace_id=w.id)
 r=s.create_role(o.id,'executor')
 a=s.register(o.id,w.id,'claude-code')
 lease=s.acquire(a.id,r.id,ttl=0.4)
 task=s.create_task(r.id,w.id,'preserve partial artifact',('artifact verified',))
 execution=s.claim(lease.id,lease.token)
 s.checkpoint(execution.id,lease.token,{'artifacts':['partial.txt']})
 Path(sys.argv[4]).write_text(json.dumps({'org':o.id,'role':r.id,'agent':a.id,'workspace':w.id,'task':task.id,'execution':execution.id,'appointment':lease.id}))
 p.run_execution(execution.id,lease.token)
'''
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    host = subprocess.Popen([sys.executable, '-c', source, str(home), str(executable), str(project), str(identity)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    child_handles = []
    try:
        deadline = time.monotonic() + 10
        while not (project / 'pids.json').exists() and time.monotonic() < deadline and host.poll() is None:
            time.sleep(0.01)
        assert (project / 'pids.json').exists(), host.communicate(timeout=1)
        pids = json.loads((project / 'pids.json').read_text())
        child_handles = [os.pidfd_open(pid) for pid in pids]
        identities = json.loads(identity.read_text())
        with Platform(home) as p:
            old = p.organization.get_execution(identities['execution'])
            run_id = old.run_id
        fact_path = home / 'runs' / run_id / 'owner.json'
        host.kill()
        assert host.wait(timeout=3) == -signal.SIGKILL
        deadline = time.monotonic() + 8
        fact = {}
        while time.monotonic() < deadline:
            if fact_path.exists():
                fact = json.loads(fact_path.read_text())
                if fact.get('cleanup') == 'confirmed':
                    break
            time.sleep(0.01)
        assert fact.get('cleanup') == 'confirmed' and fact.get('owner_lost') is True
        assert fact.get('scope') == 'process_tree'
        assert type(fact.get('native_exit_code')) is int
        for pid in pids:
            state = Path('/proc') / str(pid) / 'stat'
            assert not state.exists() or state.read_text().split()[2] == 'Z'
        with Platform(home) as p:
            service = p.organization
            expiry = service.get_appointment(identities['appointment']).expires_at
            deadline = time.monotonic() + 3
            while time.time() <= expiry and time.monotonic() < deadline:
                time.sleep(0.01)
            assert time.time() > expiry
            service.reap()
            recovered = service.get_execution(identities['execution'])
            assert recovered.status == 'interrupted' and recovered.cleanup == 'confirmed'
            assert p.tasks.get_run(run_id).status == 'unknown'
            assert p.tasks.get_run(run_id).process_exit_code == fact['native_exit_code']
            assert (project / 'partial.txt').read_text() == 'recover me'
            successor = service.register(identities['org'], identities['workspace'], 'claude-code')
            lease = service.acquire(successor.id, identities['role'])
            claimed = service.claim(lease.id, lease.token, identities['task'])
            assert claimed.checkpoint['artifacts'] == ['partial.txt']
            assert claimed.checkpoint['prior_run_ids'] == [run_id]
            assert len(p.tasks.runs(identities['task'])) == 1
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=3)
        for handle in child_handles:
            try:
                signal.pidfd_send_signal(handle, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(handle)
        if host.stdout:
            host.stdout.close()
        if host.stderr:
            host.stderr.close()


@pytest.mark.parametrize('legacy_group_facts', [False, True], ids=['no-facts', 'old-group-not-tree'])
def test_restarting_platform_does_not_claim_unknown_process_cleanup(tmp_path, legacy_group_facts):
    p, s, w, o, r, a = setup(tmp_path, _SUCCESS)
    now = [time.time()]
    s.clock = lambda: now[0]
    lease = s.acquire(a.id, r.id, ttl=1)
    task = s.create_task(r.id, w.id, 'Orphan run', ('Delivery',))
    execution = s.claim(lease.id, lease.token)
    run = p.tasks.create_run(task.id, 'claude-code', execution_id=execution.id, token=lease.token)
    home = p.store.home
    if legacy_group_facts:
        # Original PGID/SID absence alone cannot confirm cleanup of descendants in new sessions.
        import json
        fact = {'schema': 'agentos.owner/1', 'run_id': run.id, 'scope': 'process_group',
                'cleanup': 'confirmed', 'native_exit_code': 0}
        path = home / 'runs' / run.id / 'owner.json'
        path.parent.mkdir(parents=True, mode=0o700)
        path.write_text(json.dumps(fact))
        path.chmod(0o600)
        with p.store.transaction() as db:
            db.execute("UPDATE runs SET status='unknown',process_exit_code=0,result_json=? WHERE id=?",
                       (json.dumps({'organization_cleanup': 'confirmed', 'owner_watchdog': fact}), run.id))
    p.close()
    now[0] += 2
    with Platform(home) as recovered:
        service = recovered.organization
        service.clock = lambda: now[0]
        service.reap()
        assert service.get_execution(execution.id).cleanup == 'unknown'
        assert recovered.tasks.get_run(run.id).status == ('unknown' if legacy_group_facts else 'pending')
        successor = service.register(o.id, w.id, 'claude-code')
        new_lease = service.acquire(successor.id, r.id)
        with pytest.raises(ValueError, match='old resources remain uncleaned'):
            service.claim(new_lease.id, new_lease.token, task.id)
        service.confirm_cleanup(execution.id, owner_stopped=True, evidence={'host': 'Original execution host stopped, no in-flight descendants verified'})
        assert recovered.tasks.get_run(run.id).status == 'unknown'
        assert service.claim(new_lease.id, new_lease.token, task.id).task_id == task.id
