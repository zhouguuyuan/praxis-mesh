"""Actual ASGI authentication handoff, without anonymous API, real credentials or models."""
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from praxismesh.server import create_app

TOKEN = "browser-auth-test-secret-not-production"
ORIGIN = "http://127.0.0.1:8766"
AUTH = {"Authorization": "Bearer " + TOKEN}
WORKBENCH = {"Origin": ORIGIN, "X-PraxisMesh-Workbench": "1"}


def ticket(client):
    response = client.post("/api/auth/launch", headers=AUTH)
    assert response.status_code == 200, response.text
    assert TOKEN not in response.text
    return parse_qs(urlsplit(response.json()["path"]).fragment)["praxismesh-login"][0]


def login(client):
    response = client.post("/api/auth/exchange", headers=WORKBENCH, json={"ticket": ticket(client)})
    assert response.status_code == 200, response.text
    assert TOKEN not in response.text
    assert "HttpOnly" in response.headers["set-cookie"] and "SameSite=strict" in response.headers["set-cookie"]
    assert response.headers["cache-control"] == "no-store"
    return WORKBENCH | {"X-PraxisMesh-Session": response.json()["session"]}


@pytest.fixture
def connection(tmp_path):
    app = create_app(tmp_path / "state", token=TOKEN)
    with TestClient(app, base_url=ORIGIN) as client:
        yield app, client


def test_automatic_handoff_keeps_bearer_private_and_requires_both_parts(connection):
    _, client = connection
    assert client.get("/api/health").status_code == 401
    assert client.post("/api/auth/launch").status_code == 401
    headers = login(client)
    assert client.get("/api/health", headers=headers).status_code == 200
    assert client.get("/api/auth/session", headers=headers).json()["method"] == "session"
    assert client.get("/api/health", headers=WORKBENCH).status_code == 401  # Cookie alone cannot replay across ports.
    cookies = dict(client.cookies)
    client.cookies.clear()
    assert client.get("/api/health", headers=headers).status_code == 401  # Nonce alone cannot authenticate.
    client.cookies.update(cookies)
    assert client.post("/api/auth/launch", headers=headers).status_code == 403
    assert client.get("/api/health", headers=headers | {"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/health", headers=headers | {"X-PraxisMesh-Session": "x" * 43}).status_code == 401


def test_cookie_bound_to_origin_and_separate_instances_do_not_share_auth(connection, tmp_path):
    _, client = connection
    headers = login(client)
    assert client.get("/api/health", headers=headers | {"Origin": "http://127.0.0.1:9999"}).status_code == 403
    other = create_app(tmp_path / "other", token="another-instance-not-production")
    with TestClient(other, base_url=ORIGIN) as peer:
        peer.cookies.update(dict(client.cookies))
        assert peer.get("/api/health", headers=headers).status_code == 401
    with TestClient(create_app(tmp_path / "same-key", token=TOKEN), base_url="http://127.0.0.1:8767") as port:
        port.cookies.update(dict(client.cookies))
        assert port.get("/api/health", headers=headers | {"Origin": "http://127.0.0.1:8767"}).status_code == 401


def test_multiple_browser_tabs_do_not_invalidate_previous_session(connection):
    _, client = connection
    first = login(client)
    second = login(client)
    assert first != second
    assert client.get("/api/health", headers=first).status_code == 200
    assert client.get("/api/health", headers=second).status_code == 200
    assert len([name for name in client.cookies if name.startswith("praxismesh_session_")]) == 2


def test_ticket_is_single_use_expiring_and_not_an_api_token(connection):
    app, client = connection
    value = ticket(client)
    assert client.get("/api/health", headers={"Authorization": "Bearer " + value}).status_code == 401
    assert client.post("/api/auth/exchange", headers=WORKBENCH, json={"ticket": value}).status_code == 200
    response = client.post("/api/auth/exchange", headers=WORKBENCH, json={"ticket": value})
    assert response.status_code == 401 and value not in response.text
    now = app.state.browser_sessions.clock()
    another = ticket(client)
    app.state.browser_sessions.clock = lambda: now + 61
    assert client.post("/api/auth/exchange", headers=WORKBENCH, json={"ticket": another}).status_code == 401


@pytest.mark.parametrize("headers", [{}, {"Origin": "null"}, {"Origin": ORIGIN},
                                      {"Origin": "https://attacker.invalid", "X-PraxisMesh-Workbench": "1"}])
def test_foreign_or_non_browser_exchange_does_not_consume_ticket(connection, headers):
    _, client = connection
    value = ticket(client)
    assert client.post("/api/auth/exchange", headers=headers, json={"ticket": value}).status_code == 403
    assert client.post("/api/auth/exchange", headers=WORKBENCH, json={"ticket": value}).status_code == 200


def test_cookie_expiry_and_logout(connection):
    app, client = connection
    headers = login(client)
    assert client.post("/api/auth/logout", headers=headers).status_code == 200
    assert client.get("/api/health", headers=headers).status_code == 401
    headers = login(client)
    now = app.state.browser_sessions.clock()
    app.state.browser_sessions.clock = lambda: now + 8 * 3600 + 1
    assert client.get("/api/health", headers=headers).status_code == 401


def test_cookie_protects_mutations_and_ws_without_manual_bearer(connection, tmp_path):
    _, client = connection
    headers = login(client)
    project = tmp_path / "project"
    project.mkdir()
    response = client.post("/api/workspaces", headers=headers, json={"path": str(project)})
    assert response.status_code == 201
    # Actual domain validation follows authentication; unknown Tasks cannot obtain arbitrary terminals.
    with client.websocket_connect(ORIGIN.replace("http:", "ws:") + "/api/tasks/missing/runs/missing/terminal", headers={"Origin": ORIGIN}) as socket:
        socket.send_json({"type": "auth", "session": headers["X-PraxisMesh-Session"], "offset": 0})
        message = socket.receive_json()
        assert message["type"] == "error"


def test_pending_ticket_budget_is_bounded(connection):
    _, client = connection
    for _ in range(64):
        assert client.post("/api/auth/launch", headers=AUTH).status_code == 200
    assert client.post("/api/auth/launch", headers=AUTH).status_code == 429
