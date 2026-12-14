"""Readiness is not process liveness: authentication, persistence and workbench report separately."""
from fastapi.testclient import TestClient

from praxismesh.server import create_app

TOKEN = "health-test-only-token"


def test_health_requires_auth_and_reports_actual_database(tmp_path):
    app = create_app(tmp_path / "state", token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/health").status_code == 401
        assert client.get("/api/health?token=" + TOKEN).status_code == 401
        response = client.get("/api/health", headers={"Authorization": "Bearer " + TOKEN})
        assert response.status_code == 200
        assert response.json()["status"] == "ready"
        assert response.json()["database"] == "ok"
        assert isinstance(response.json()["workbench_bundled"], bool)
        assert TOKEN not in response.text
        assert response.headers["cache-control"] == "no-store"
    assert list((tmp_path / "state").glob("*.sqlite3"))


def test_health_does_not_call_missing_workbench_ready(tmp_path, monkeypatch):
    from praxismesh import web_assets
    monkeypatch.setattr(web_assets, "install_workbench", lambda app: {"enabled": False})
    app = create_app(tmp_path / "state", token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/api/health", headers={"Authorization": "Bearer " + TOKEN})
        assert response.status_code == 200
        assert response.json()["workbench_bundled"] is False


def test_health_does_not_claim_ready_when_database_cannot_open(tmp_path):
    home = tmp_path / "not-a-directory"
    home.write_text("user data")
    app = create_app(home, token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as client:
        response = client.get("/api/health", headers={"Authorization": "Bearer " + TOKEN})
        assert response.status_code >= 400
    assert home.read_text() == "user data"
