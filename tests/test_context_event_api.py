"""Actual memory mutations through authenticated API/SSE, temporary state without models."""
import json

import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.mark.parametrize("target", ["workspace", "task", "session"])
def test_context_mutations_reach_only_their_http_and_sse_event_stream(tmp_path, target):
    source = tmp_path / "source"
    source.mkdir()
    home = tmp_path / "state"
    with Platform(home) as service:
        workspace = service.workspaces.attach(source)
        task = service.tasks.create(workspace.id, "Verify event consumption", acceptance=["Private event isolation"])
        other = service.tasks.create(workspace.id, "Other task slice", acceptance=["Never read another slice’s events"])
        run = service.tasks.create_run(task.id, "fixture-no-execution")
        engine = service.context(run_id=run.id)
        scope = engine.scope_for_run(run.id)
        cursor = max(event["seq"] for owner in (None, task.id, other.id)
                     for event in service.events(workspace.id, task_id=owner))
        row = engine.write(scope, "private original sentinel", source="private source sentinel", target=target)
        engine.update(scope, row["id"], content="private updated sentinel")
        engine.invalidate(scope, row["id"])

    token = "context-event-fixture-only"
    app = create_app(home, token=token)
    with TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer " + token}) as client:
        public_query = {"workspace_id": workspace.id, "after": cursor}
        selected = public_query if target == "workspace" else {**public_query, "task_id": task.id}
        response = client.get("/api/events", params=selected)
        assert response.status_code == 200, response.text
        events = response.json()["events"]
        assert [event["kind"] for event in events] == ["memory.written", "memory.updated", "memory.invalidated"]
        assert all(event["payload"]["id"] == row["id"] for event in events)

        streamed = client.get("/api/events/stream", params={**selected, "once": "true"})
        assert streamed.status_code == 200, streamed.text
        frames = [json.loads(line.removeprefix("data: ")) for line in streamed.text.splitlines() if line.startswith("data: ")]
        assert frames == events
        assert [int(line.removeprefix("id: ")) for line in streamed.text.splitlines() if line.startswith("id: ")] == [event["seq"] for event in events]
        for sentinel in ("private original sentinel", "private updated sentinel", "private source sentinel"):
            assert sentinel not in response.text
            assert sentinel not in streamed.text

        replayed = client.get("/api/events/stream", params={**selected, "after": events[0]["seq"], "once": "true"})
        assert replayed.status_code == 200, replayed.text
        replay = [json.loads(line.removeprefix("data: ")) for line in replayed.text.splitlines() if line.startswith("data: ")]
        assert replay == events[1:]
        if target != "workspace":
            for query in (public_query, {**public_query, "task_id": other.id}):
                assert client.get("/api/events", params=query).json() == {"events": []}
                hidden = client.get("/api/events/stream", params={**query, "once": "true"})
                assert hidden.status_code == 200
                assert "data:" not in hidden.text
