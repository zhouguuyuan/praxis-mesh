"""Synthetic callbacks verify triggers -> actual SQLite Task/Run without models or background services."""
import hashlib
import hmac
import json
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from praxismesh.automation import AutomationService, DispatchResult, MAX_PAYLOAD_BYTES
from praxismesh.core.store import Store, new_id


class Clock:
    def __init__(self, now=100):
        self.now = now
    def __call__(self):
        return self.now


class FixturePlatform:
    """Fixture creates actual Core records without Agent execution; it does not claim SDK integration."""
    def __init__(self, store):
        self.store = store
        self.calls = []

    def dispatch(self, event):
        self.calls.append(event)
        task_id, run_id = new_id("task"), new_id("run")
        with self.store.transaction() as db:
            db.execute("INSERT INTO tasks(id,workspace_id,slice_id,goal,context,constraints_json,"
                       "acceptance_json,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (task_id, event.workspace_id, new_id("slice"), "synthetic task", "", "[]", "[]", "queued", 100, 100))
            db.execute("INSERT INTO runs(id,task_id,runtime,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                       (run_id, task_id, "synthetic-no-model", "pending", 100, 100))
        return DispatchResult(task_id, run_id)


def platform_callback(api, event):
    return api.dispatch(event)


@pytest.fixture
def fixture(tmp_path):
    store = Store(tmp_path / "state")
    project = tmp_path / "project"
    project.mkdir()
    (project / "source.txt").write_text("user source")
    workspace_id = new_id("workspace")
    with store.transaction() as db:
        db.execute("INSERT INTO workspaces(id,root,kind,status,created_at,touched_at) VALUES(?,?,?,?,?,?)",
                   (workspace_id, str(project), "ephemeral", "active", 100, 100))
    api, clock = FixturePlatform(store), Clock()
    service = AutomationService(store, api, clock=clock)
    service.register("platform-task", platform_callback)
    yield store, service, api, clock, workspace_id, project
    store.close()


def create(service, workspace_id, job_id="job", **options):
    return service.create_job(job_id, workspace_id=workspace_id, callback="platform-task", **options)


def test_disable_workspace_jobs_without_schema_is_noop_in_callers_transaction(tmp_path):
    store = Store(tmp_path / "state")
    try:
        before = store.connection.execute("SELECT name FROM sqlite_master ORDER BY name").fetchall()
        with store.transaction() as db:
            assert AutomationService.disable_workspace_jobs(db, "not-initialized", now=123) == []
            assert db.in_transaction
        after = store.connection.execute("SELECT name FROM sqlite_master ORDER BY name").fetchall()
        assert [tuple(row) for row in before] == [tuple(row) for row in after]
    finally:
        store.close()


def test_disable_workspace_jobs_is_scoped_atomic_and_retains_queued_work(fixture):
    store, service, api, _, workspace, project = fixture
    other = new_id("workspace")
    with store.transaction() as db:
        db.execute("INSERT INTO workspaces(id,root,kind,status,created_at,touched_at) VALUES(?,?,?,?,?,?)",
                   (other, str(project / "other"), "ephemeral", "active", 100, 100))
    create(service, workspace, "enabled")
    create(service, workspace, "already-disabled")
    create(service, other, "other-workspace")
    service.set_enabled("enabled", True)
    service.set_enabled("other-workspace", True)
    trigger_id = service.manual("enabled", request_id="queued-before-recycle")["id"]
    baseline = len(store.events(workspace, limit=1000))
    with pytest.raises(RuntimeError, match="rollback"):
        with store.transaction() as db:
            assert AutomationService.disable_workspace_jobs(db, workspace, now=123) == ["enabled"]
            raise RuntimeError("rollback")
    assert service.job("enabled")["enabled"] is True
    assert len(store.events(workspace, limit=1000)) == baseline
    with store.transaction() as db:
        assert AutomationService.disable_workspace_jobs(db, workspace, now=123) == ["enabled"]
        assert db.in_transaction
    assert service.job("enabled")["enabled"] is False
    assert service.job("enabled")["updated_at"] == 123
    assert service.job("other-workspace")["enabled"] is True
    assert service.trigger(trigger_id)["state"] == "queued"
    assert service.run_pending() == [] and not api.calls
    assert {job["id"] for job in service.jobs(workspace)} == {"enabled", "already-disabled"}
    events = store.events(workspace, limit=1000)
    disabled = [event for event in events if event["kind"] == "automation.job_disabled"]
    assert len(disabled) == 1 and disabled[0]["payload"]["job_id"] == "enabled"
    with store.transaction() as db:
        assert AutomationService.disable_workspace_jobs(db, workspace, now=124) == []
    assert len(store.events(workspace, limit=1000)) == len(events)
    with pytest.raises(ValueError, match="existing reclamation transaction"):
        AutomationService.disable_workspace_jobs(store.connection, workspace, now=125)


def test_default_disabled_and_no_shell_evaluation(fixture):
    store, service, api, _, workspace, project = fixture
    job = create(service, workspace, config={"shell":"touch MUST_NOT_EXIST"})
    assert job["enabled"] is False
    assert service.tick() == [] and api.calls == []
    with pytest.raises(ValueError, match="disabled by default"):
        service.manual("job", request_id="manual-1")
    with pytest.raises(ValueError, match="unregistered"):
        service.create_job("shell-job", workspace_id=workspace, callback="sh -c something")
    assert not (project / "MUST_NOT_EXIST").exists()
    assert (project / "source.txt").read_text() == "user source"
    assert store.connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


def test_jobs_are_public_ordered_and_workspace_scoped(fixture):
    store, service, _, clock, workspace, project = fixture
    create(service, workspace, job_id="b")
    create(service, workspace, job_id="a")
    clock.now = 110
    create(service, workspace, job_id="later")
    other = new_id("workspace")
    with store.transaction() as db:
        db.execute("INSERT INTO workspaces(id,root,kind,status,created_at,touched_at) VALUES(?,?,?,?,?,?)",
                   (other, str(project / "other"), "ephemeral", "active", 100, 100))
    create(service, other, job_id="private-other-workspace")
    assert [job["id"] for job in service.jobs(workspace)] == ["a", "b", "later"]
    assert all(job["enabled"] is False and job["config"] == {} for job in service.jobs(workspace))
    assert [job["id"] for job in service.jobs(other)] == ["private-other-workspace"]
    with pytest.raises(ValueError, match="Workspace"):
        service.jobs("not-registered")


def test_manual_idempotency_dispatches_only_once_and_does_not_complete_task(fixture):
    store, service, api, _, workspace, _ = fixture
    create(service, workspace)
    service.set_enabled("job", True)
    first = service.manual("job", request_id="request-1", payload={"data":1})
    assert first["state"] == "queued"
    assert service.manual("job", request_id="request-1", payload={"data":1})["id"] == first["id"]
    result = service.tick()
    assert len(result) == 1 and result[0]["state"] == "dispatched"
    assert len(api.calls) == 1 and service.tick() == []
    task = store.connection.execute("SELECT status FROM tasks WHERE id=?", (result[0]["task_id"],)).fetchone()
    assert task[0] == "queued"
    run = store.connection.execute("SELECT status FROM runs WHERE id=?", (result[0]["run_id"],)).fetchone()
    assert run[0] == "pending"
    with pytest.raises(ValueError, match="different data"):
        service.manual("job", request_id="request-1", payload={"data":2})
    service.set_enabled("job", False)
    # The same event already accepted by authentication/business layers may return its prior acknowledgment after disablement, without replay.
    assert service.manual("job", request_id="request-1", payload={"data":1})["state"] == "dispatched"
    assert len(api.calls) == 1


def test_interval_coalesces_missed_runs_and_advances_atomically(fixture):
    _, service, api, clock, workspace, _ = fixture
    create(service, workspace, trigger="interval", interval_seconds=10, next_due_at=90)
    service.set_enabled("job", True)
    first = service.tick()
    assert len(first) == 1
    assert first[0]["payload"] == {"scheduled_for":100.0,"coalesced_missed":1}
    assert service.job("job")["next_due_at"] == 110
    assert service.tick() == []
    clock.now = 135
    second = service.tick()
    assert len(second) == 1 and second[0]["payload"]["scheduled_for"] == 130
    assert second[0]["payload"]["coalesced_missed"] == 2
    assert service.job("job")["next_due_at"] == 140
    assert len(api.calls) == 2


def test_persistent_queue_survives_a_new_service_and_store(fixture):
    store, service, _, clock, workspace, _ = fixture
    create(service, workspace)
    service.set_enabled("job", True)
    trigger = service.manual("job", request_id="persisted")
    with Store(store.home) as reopened:
        api = FixturePlatform(reopened)
        new_service = AutomationService(reopened, api, clock=clock)
        new_service.register("platform-task", platform_callback)
        result = new_service.tick()
        assert result[0]["id"] == trigger["id"] and result[0]["state"] == "dispatched"
        assert len(api.calls) == 1
        assert new_service.tick() == []
        with pytest.raises(ValueError, match="already exists"):
            create(new_service, workspace)


def test_failure_is_persistent_and_is_not_retried(fixture):
    _, service, api, _, workspace, _ = fixture
    def broken(api, event):
        raise RuntimeError("real callback failure")
    service.register("broken", broken)
    service.create_job("job", workspace_id=workspace, callback="broken")
    service.set_enabled("job", True)
    event = service.manual("job", request_id="failed")
    result = service.tick()[0]
    assert result["state"] == "failed"
    assert result["error"] == {"type":"RuntimeError","message":"real callback failure"}
    assert result["task_id"] is None and result["run_id"] is None
    assert service.tick() == []
    assert service.manual("job", request_id="failed")["id"] == event["id"]
    assert api.calls == []


@pytest.mark.parametrize("bad_result", [None, True, DispatchResult("missing-task","missing-run")])
def test_callback_cannot_fake_dispatch_success(fixture, bad_result):
    _, service, _, _, workspace, _ = fixture
    service.register("bad-result", lambda api, event: bad_result)
    service.create_job("job", workspace_id=workspace, callback="bad-result")
    service.set_enabled("job", True)
    service.manual("job", request_id="bad")
    result = service.tick()[0]
    assert result["state"] == "failed"
    assert result["error"]["type"] == "ValueError"
    assert result["task_id"] is None


def test_crash_after_side_effect_is_unknown_and_never_replayed(fixture):
    store, service, api, clock, workspace, _ = fixture
    class Crash(BaseException):
        pass
    def interrupted(api, event):
        api.dispatch(event)
        raise Crash("Simulated owner exit")
    service.register("crash", interrupted)
    service.create_job("job", workspace_id=workspace, callback="crash")
    service.set_enabled("job", True)
    event = service.manual("job", request_id="crash")
    with pytest.raises(Crash):
        service.tick()
    assert service.trigger(event["id"])["state"] == "dispatching"
    restarted = AutomationService(store, api, clock=clock)
    restarted.register("crash", interrupted)
    assert restarted.tick() == []
    assert len(api.calls) == 1
    unknown = restarted.mark_interrupted(event["id"], reason="Original owner stopped in this test")
    assert unknown["state"] == "unknown"
    assert restarted.tick() == [] and len(api.calls) == 1
    assert store.connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1


def test_changed_inflight_state_does_not_emit_false_dispatched(fixture):
    store, service, _, _, workspace, _ = fixture
    def callback(api, event):
        result = api.dispatch(event)
        service.mark_interrupted(event.id, reason="Simulate interleaving of administrative annotation and callback completion")
        return result
    service.register("interleaved", callback)
    service.create_job("job", workspace_id=workspace, callback="interleaved")
    service.set_enabled("job", True)
    service.manual("job", request_id="interleaved")
    assert service.tick()[0]["state"] == "unknown"
    kinds = [row[0] for row in store.connection.execute("SELECT kind FROM events")]
    assert "automation.dispatch_outcome_unattached" in kinds
    assert "automation.dispatched" not in kinds


def test_actual_platform_callback_consumes_runtime_without_a_model(tmp_path):
    from praxismesh.runtime import ProcessRuntime
    from praxismesh.sdk import Platform
    script = tmp_path / "synthetic-runtime.py"
    script.write_text('import sys\nfrom pathlib import Path\nsys.stdin.read()\nPath("artifact.txt").write_text("synthetic delivered file")\nprint(\'{"type":"result","subtype":"success","is_error":false}\')\n')
    class SyntheticRuntime(ProcessRuntime):
        name = "synthetic-no-model"
        def command(self, request):
            return [sys.executable, "-I", str(script)]
    def factory(name, home, **options):
        return SyntheticRuntime(home, executable=sys.executable)
    project = tmp_path / "source"
    project.mkdir()
    (project / "source.txt").write_text("preserve source")
    with Platform(tmp_path / "platform-state", runtime_factory=factory) as api:
        workspace = api.workspaces.attach(project)
        service = AutomationService(api.store, api, clock=lambda:100)
        def submit(platform, event):
            task = platform.tasks.create(event.workspace_id, "produce synthetic artifact", acceptance=["file exists"])
            run = platform.run(task.id, "synthetic-no-model")
            return DispatchResult(task.id, run.id)
        service.register("native-platform", submit)
        service.create_job("job", workspace_id=workspace.id, callback="native-platform")
        service.set_enabled("job", True)
        service.manual("job", request_id="documented-native-path")
        dispatched = service.tick()[0]
        assert dispatched["state"] == "dispatched"
        assert api.tasks.get_run(dispatched["run_id"]).task_id == dispatched["task_id"]
        assert api.tasks.get(dispatched["task_id"]).status != "succeeded"
    assert (project / "artifact.txt").read_text() == "synthetic delivered file"
    assert (project / "source.txt").read_text() == "preserve source"


def test_disabled_job_pauses_queued_work_without_losing_it(fixture):
    _, service, api, _, workspace, _ = fixture
    create(service, workspace)
    service.set_enabled("job", True)
    event = service.manual("job", request_id="paused")
    service.set_enabled("job", False)
    assert service.tick() == [] and api.calls == []
    assert service.trigger(event["id"])["state"] == "queued"
    service.set_enabled("job", True)
    assert service.tick()[0]["state"] == "dispatched"


def test_high_risk_does_not_gain_business_authority_by_enabling(fixture):
    _, service, api, _, workspace, _ = fixture
    create(service, workspace, risk="high")
    service.set_enabled("job", True)
    service.manual("job", request_id="needs-real-domain-authority")
    result = service.tick()[0]
    assert result["state"] == "blocked"
    assert result["error"]["type"] == "business_authorization_required"
    assert api.calls == []
    checked = []
    service.authorize_high_risk = lambda event: checked.append(event.id) or True
    service.manual("job", request_id="authorized-new-request")
    assert service.tick()[0]["state"] == "dispatched"
    assert len(checked) == len(api.calls) == 1


def test_git_change_producer_has_real_content_ids_and_dedupes(fixture):
    _, service, api, _, workspace, project = fixture
    create(service, workspace, trigger="git")
    service.set_enabled("job", True)
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    source = project / "source.txt"
    def change_id():
        return subprocess.run(["git", "hash-object", str(source)], check=True,
                              text=True, capture_output=True).stdout.strip()
    first_id = change_id()
    first = service.git_changed("job", change_id=first_id, paths=["source.txt"])
    assert service.git_changed("job", change_id=first_id, paths=["source.txt"])["id"] == first["id"]
    assert len(service.tick()) == 1
    source.write_text("new user-authored fixture contents")
    second_id = change_id()
    assert second_id != first_id
    service.git_changed("job", change_id=second_id, paths=["source.txt"])
    assert len(service.tick()) == 1 and len(api.calls) == 2
    assert source.read_text() == "new user-authored fixture contents"


def sign(secret, delivery_id, timestamp, body):
    message = delivery_id.encode() + b"." + timestamp.encode() + b"." + body
    return "sha256=" + hmac.new(secret, message, hashlib.sha256).hexdigest()


def test_webhook_hmac_timestamp_delivery_dedupe_and_no_secret_storage(fixture):
    store, service, api, _, workspace, _ = fixture
    secret = b"synthetic-key-not-real-credential-32"
    service.secret_provider = lambda job: secret
    create(service, workspace, trigger="webhook")
    service.set_enabled("job", True)
    body, timestamp, delivery = b'{"change":"example"}', "100", "delivery-1"
    signature = sign(secret, delivery, timestamp, body)
    first = service.webhook("job", delivery_id=delivery, timestamp=timestamp, body=body, signature=signature)
    assert service.webhook("job", delivery_id=delivery, timestamp=timestamp, body=body, signature=signature)["id"] == first["id"]
    assert service.tick()[0]["state"] == "dispatched" and len(api.calls) == 1
    with pytest.raises(ValueError, match="verification failed"):
        service.webhook("job", delivery_id="changed-id", timestamp=timestamp, body=body, signature=signature)
    with pytest.raises(ValueError, match="verification failed"):
        service.webhook("job", delivery_id=delivery, timestamp="1000", body=body,
                        signature=sign(secret, delivery, "1000", body))
    assert secret.decode() not in "\n".join(store.connection.iterdump())


@pytest.mark.parametrize("signature", ["bad", "sha256="+"0"*64, "Invalid signature", None])
def test_webhook_bad_signature_never_enqueues(fixture, signature):
    _, service, _, _, workspace, _ = fixture
    create(service, workspace, trigger="webhook")
    service.set_enabled("job", True)
    service.secret_provider = lambda job: b"x"*32
    with pytest.raises(ValueError, match="verification failed"):
        service.webhook("job", delivery_id="d", timestamp="100", body=b"{}", signature=signature)
    assert service.triggers("job") == []


def test_callback_must_be_reregistered_after_restart(fixture):
    store, service, _, clock, workspace, _ = fixture
    create(service, workspace)
    service.set_enabled("job", True)
    service.manual("job", request_id="unloaded")
    restarted = AutomationService(store, object(), clock=clock)
    result = restarted.tick()[0]
    assert result["state"] == "failed" and "not loaded" in result["error"]["message"]


def test_two_consumers_claim_one_event_once(fixture):
    store, service, _, _, workspace, _ = fixture
    create(service, workspace)
    service.set_enabled("job", True)
    event = service.manual("job", request_id="concurrent")
    errors, results = [], []
    barrier = threading.Barrier(2)
    def worker():
        try:
            with Store(store.home) as owned:
                local = AutomationService(owned, FixturePlatform(owned), clock=lambda:100)
                local.register("platform-task", platform_callback)
                barrier.wait(timeout=5)
                results.extend(local.tick())
        except BaseException as exc:
            errors.append(exc)
    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not errors and all(not thread.is_alive() for thread in threads)
    assert len(results) == 1 and results[0]["id"] == event["id"]
    assert store.connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1


@pytest.mark.parametrize("options", [
    {"trigger":"shell"}, {"risk":"production"},
    {"trigger":"interval","interval_seconds":0},
    {"trigger":"interval","interval_seconds":float("nan")},
    {"interval_seconds":10}, {"config":{"not-json":object()}},
])
def test_invalid_job_configuration_does_not_create_jobs(fixture, options):
    _, service, _, _, workspace, _ = fixture
    with pytest.raises(ValueError):
        create(service, workspace, **options)
    assert service.tick() == []


def test_payload_limits_trigger_type_and_public_event_privacy(fixture):
    store, service, _, _, workspace, _ = fixture
    create(service, workspace)
    service.set_enabled("job", True)
    with pytest.raises(ValueError, match="1 MiB"):
        service.manual("job", request_id="huge", payload={"x":"a"*MAX_PAYLOAD_BYTES})
    with pytest.raises(ValueError, match="type mismatched"):
        service.git_changed("job", change_id="not-a-git-job")
    service.manual("job", request_id="private-data", payload={"private":"never-broadcast"})
    public = store.events(workspace)
    assert "never-broadcast" not in json.dumps(public)
    with pytest.raises(ValueError):
        service.tick(limit=1000)
    with pytest.raises(ValueError):
        service.set_enabled("job", "yes")


def test_trigger_history_returns_the_latest_records_first(fixture):
    _, service, _, clock, workspace_id, _ = fixture
    service.create_job("busy", workspace_id=workspace_id, callback="platform-task")
    service.set_enabled("busy", True)
    for number in range(105):
        clock.now += number % 2  # Some records share a timestamp; insertion order breaks the tie.
        service.manual("busy", request_id=f"request-{number}")
    keys = [row["event_key"] for row in service.triggers("busy")]
    assert keys == [f"manual:request-{number}" for number in range(104, 4, -1)]
    assert [row["event_key"] for row in service.triggers("busy", limit=1)] == ["manual:request-104"]


def test_reclaimed_workspace_rejects_new_jobs_and_enablement(fixture):
    store, service, _, _, workspace_id, _ = fixture
    service.create_job("before", workspace_id=workspace_id, callback="platform-task")
    with store.transaction() as db:
        db.execute("UPDATE workspaces SET status='recycled' WHERE id=?", (workspace_id,))
    with pytest.raises(ValueError, match="reclaimed"):
        service.create_job("after", workspace_id=workspace_id, callback="platform-task")
    with pytest.raises(ValueError, match="reclaimed"):
        service.set_enabled("before", True)
    assert service.job("before")["enabled"] is False
    assert store.connection.execute(
        "SELECT COUNT(*) FROM automation_jobs WHERE workspace_id=?", (workspace_id,)
    ).fetchone()[0] == 1
