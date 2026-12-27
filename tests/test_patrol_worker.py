"""Callback-scoped patrol worker tests; callbacks only create real Task/Run rows."""
import pytest

from praxismesh.automation import AutomationService, DispatchResult
from praxismesh.commands import CommandConflict
from praxismesh.core.store import Store, new_id


class Clock:
    def __init__(self, now=100):
        self.now = now

    def __call__(self):
        return self.now


class Platform:
    def __init__(self, store):
        self.store = store
        self.calls = []

    def dispatch(self, event):
        self.calls.append(event)
        task_id, run_id = new_id("task"), new_id("run")
        with self.store.transaction() as db:
            db.execute(
                "INSERT INTO tasks(id,workspace_id,slice_id,goal,context,constraints_json,"
                "acceptance_json,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (task_id, event.workspace_id, new_id("slice"), event.job_id, "", "[]", "[]", "queued", 100, 100),
            )
            db.execute(
                "INSERT INTO runs(id,task_id,runtime,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (run_id, task_id, "synthetic", "pending", 100, 100),
            )
        return DispatchResult(task_id, run_id)


def callback(api, event):
    return api.dispatch(event)


@pytest.fixture
def patrol(tmp_path):
    store = Store(tmp_path / "state")
    project = tmp_path / "project"
    project.mkdir()
    workspace_id = new_id("workspace")
    with store.transaction() as db:
        db.execute(
            "INSERT INTO workspaces(id,root,kind,status,created_at,touched_at) VALUES(?,?,?,?,?,?)",
            (workspace_id, str(project), "ephemeral", "active", 100, 100),
        )
    api, clock = Platform(store), Clock()
    service = AutomationService(store, api, clock=clock)
    service.register("patrol", callback)
    service.register("business", callback)
    yield store, service, api, clock, workspace_id
    store.close()


def create(service, workspace_id, job_id, callback_name, **options):
    return service.create_job(job_id, workspace_id=workspace_id, callback=callback_name, **options)


def test_callback_filter_leaves_earlier_other_job_and_existing_queue(patrol):
    store, service, api, _, workspace = patrol
    create(service, workspace, "business-early", "business")
    create(service, workspace, "patrol", "patrol")
    service.set_enabled("business-early", True)
    service.set_enabled("patrol", True)
    other = service.manual("business-early", request_id="already-queued")
    wanted = service.manual("patrol", request_id="patrol-queued")

    result = service.tick(callback="patrol")
    assert [row["id"] for row in result] == [wanted["id"]]
    assert [event.job_id for event in api.calls] == ["patrol"]
    assert service.trigger(other["id"])["state"] == "queued"
    assert service.tick()[0]["id"] == other["id"]
    assert [event.job_id for event in api.calls] == ["patrol", "business-early"]
    with pytest.raises(ValueError, match="未注册"):
        service.tick(callback="missing")


def test_callback_filter_limits_due_jobs_before_limit(patrol):
    _, service, api, clock, workspace = patrol
    create(service, workspace, "business-due", "business", trigger="interval", interval_seconds=10, next_due_at=90)
    create(service, workspace, "patrol-due", "patrol", trigger="interval", interval_seconds=10, next_due_at=90)
    service.set_enabled("business-due", True)
    service.set_enabled("patrol-due", True)

    queued = service.queue_due(limit=1, callback="patrol")
    assert [row["job_id"] for row in queued] == ["patrol-due"]
    assert service.job("business-due")["next_due_at"] == 90
    assert service.job("patrol-due")["next_due_at"] == 110
    assert service.tick(callback="patrol")[0]["job_id"] == "patrol-due"
    assert [event.job_id for event in api.calls] == ["patrol-due"]
    assert clock.now == 100


def test_filtered_idempotency_is_scoped_and_default_payload_is_unchanged(patrol):
    store, service, _, _, workspace = patrol
    create(service, workspace, "patrol", "patrol")
    create(service, workspace, "business", "business")
    service.set_enabled("patrol", True)
    service.set_enabled("business", True)
    service.manual("patrol", request_id="patrol-request")
    service.manual("business", request_id="business-request")

    service.tick(callback="patrol", idempotency_key="scoped-tick")
    with pytest.raises(CommandConflict):
        service.tick(callback="business", idempotency_key="scoped-tick")
    assert service.trigger(service.triggers("business")[0]["id"])["state"] == "queued"

    service.tick(idempotency_key="default-tick", limit=1)
    command = store.connection.execute(
        "SELECT payload_json FROM protocol_commands WHERE idempotency_key=?", ("default-tick",)
    ).fetchone()
    assert command[0] == '{"limit":1}'


def test_create_and_enable_use_outer_transaction_savepoints(patrol):
    store, service, _, _, workspace = patrol
    with pytest.raises(RuntimeError, match="rollback"):
        with store.transaction():
            service.create_job("rolled-back", workspace_id=workspace, callback="patrol")
            raise RuntimeError("rollback")
    with pytest.raises(ValueError, match="不存在"):
        service.job("rolled-back")
    assert store.events(workspace) == []

    create(service, workspace, "enable-rolled-back", "patrol")
    with pytest.raises(RuntimeError, match="rollback"):
        with store.transaction():
            service.set_enabled("enable-rolled-back", True)
            raise RuntimeError("rollback")
    assert service.job("enable-rolled-back")["enabled"] is False
    assert store.events(workspace)[-1]["kind"] == "automation.job_created"
