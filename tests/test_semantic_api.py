"""HTTP → actual semantic_service/SDK/SQLite with explicitly synthetic Runtime, without models."""
import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app
from test_intelligence_service import FixtureFactory


@pytest.fixture
def connected(tmp_path, monkeypatch):
    home = tmp_path / "state"
    source = tmp_path / "source"
    for name in ("alpha", "beta"):
        (source / name).mkdir(parents=True)
        (source / name / "main.py").write_text("def example():\n    return 1\n")
    factory = FixtureFactory()
    monkeypatch.setattr("praxismesh.sdk.Platform", lambda home=None, **options: Platform(home, runtime_factory=factory, **options))
    with TestClient(create_app(home, token="semantic-http-fixture"), base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer semantic-http-fixture"}) as client:
        workspace = client.post("/api/workspaces", json={"path": str(source)}).json()["id"]
        yield client, factory, home, source, workspace


def body(**changes):
    return {"sub_runtime": "fixture-sub", "super_runtime": "fixture-super", **changes}


def test_no_execution_or_disclosure_without_explicit_confirmation(connected):
    client, factory, home, _, workspace = connected
    response = client.post(f"/api/workspaces/{workspace}/map/understand", json=body())
    assert response.status_code == 403
    assert "external model" in response.json()["detail"]
    assert factory.constructed == []
    with Platform(home) as api:
        assert api.project_map(workspace) is None and api.tasks.list(workspace) == []


def test_http_analysis_consumes_sub_super_tasks_and_cache_without_fake_acceptance(connected):
    client, factory, home, _, workspace = connected
    response = client.post(f"/api/workspaces/{workspace}/map/understand", json=body(execute=True))
    assert response.status_code == 200, response.text
    document = response.json()
    assert document["semantic"]["model_understanding"] == "analyzed"
    assert document["semantic"]["runtime_verified"] is False
    assert [runtime.semantic_request["tier"] for runtime in factory.started] == ["sub", "sub", "super"]
    assert {runtime.request.access for runtime in factory.started} == {"read-only"}
    assert {runtime.request.timeout for runtime in factory.started} == {60}
    references = document["semantic"]["analysis"]["runtime_runs"]
    with Platform(home) as api:
        assert api.project_map(workspace) == document
        assert len(api.tasks.list(workspace)) == 3
        for reference in references:
            run = api.tasks.get_run(reference["run_id"])
            assert run.status == "succeeded" and api.tasks.get(run.task_id).status == "awaiting_acceptance"
            assert reference["served_model"] is None
    cached = client.post(f"/api/workspaces/{workspace}/map/understand", json=body(execute=True)).json()
    assert len(factory.started) == 3
    assert all(reference["cache_reused"] for reference in cached["semantic"]["analysis"]["runtime_runs"])


def test_sub_budget_is_consumed_and_does_not_claim_complete_understanding(connected):
    client, factory, _, _, workspace = connected
    response = client.post(f"/api/workspaces/{workspace}/map/understand", json=body(execute=True, max_sub_calls=1))
    assert response.status_code == 200
    assert response.json()["semantic"]["model_understanding"] != "analyzed"
    assert sum(runtime.semantic_request["tier"] == "sub" for runtime in factory.started) == 1
    assert len(factory.started) <= 2


def test_permission_denial_stops_analysis_and_is_not_automatic_retry(connected):
    client, factory, home, _, workspace = connected
    def deny(runtime):
        runtime.native.update(is_error=True, subtype="error", permission_denials=[{"tool_name": "fixture"}])
    factory.transform = deny
    response = client.post(f"/api/workspaces/{workspace}/map/understand", json=body(execute=True))
    assert response.status_code == 200
    assert response.json()["semantic"]["analysis"]["status"] == "blocked"
    assert len(factory.started) == 1
    with Platform(home) as api:
        assert api.tasks.runs(api.tasks.list(workspace)[0].id)[0].status == "blocked"


def test_concurrent_map_update_returns_409_and_preserves_new_map_and_run_records(connected):
    client, factory, home, source, workspace = connected
    def update(runtime):
        if len(factory.started) == 1:
            (source / "newer.py").write_text("newer = True\n")
            with Platform(home) as api:
                api.scan(workspace)
    factory.transform = update
    response = client.post(f"/api/workspaces/{workspace}/map/understand", json=body(execute=True))
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "semantic_conflict" and response.json()["automatic_retry"] is False
    assert response.json()["document"]["semantic"]["analysis"]["persistence"] == "conflict_not_overwritten"
    assert len(factory.started) == 3
    current = client.get(f"/api/workspaces/{workspace}/map").json()
    assert "newer.py" in {file["path"] for file in current["physical"]["files"]}
    with Platform(home) as api:
        assert len(api.tasks.list(workspace)) == 3


@pytest.mark.parametrize("changes", [
    {"execute": "true"}, {"max_sub_calls": True}, {"max_sub_calls": 9}, {"timeout": 301},
    {"source_snippets": {"private.py": "secret"}}, {"sub_options": {"executable": "/bin/sh"}},
    {"session_id": "another-task"}, {"access": "unrestricted"},
])
def test_analysis_does_not_accept_ambiguous_confirmation_or_unbounded_runtime_options(connected, changes):
    client, factory, _, _, workspace = connected
    response = client.post(f"/api/workspaces/{workspace}/map/understand", json=body(**{"execute": True, **changes}))
    assert response.status_code == 422
    assert factory.constructed == []
