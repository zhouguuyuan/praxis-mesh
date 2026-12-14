"""Temporary local HTTP gateway → read-only projection → authenticated API, not production."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
from urllib.parse import urlunsplit

from fastapi.testclient import TestClient
import pytest

from praxismesh import gateway_view
from praxismesh.server import create_app


SECRET = "private-upstream-value-never-return"


def payloads():
    return {
        "/admin/health": {"stats": {
            "active": [{"alias": "sub", "provider": "provider-a", "model": "model-a", "phase": "stream",
                        "elapsed_s": 2, "account": SECRET, "session": SECRET}],
            "recent": [{"ts": 10, "alias": "sub", "provider": "provider-a", "model": "model-a", "status": 429,
                        "error_class": "quota", "latency_s": 1, "reason": SECRET, "account": SECRET}],
            "by_provider": {"provider-a": {"requests": 1, "errors": 1, "input_tokens": 0, "output_tokens": 0,
                                           "cache_read_tokens": 0, "usage_known_requests": 0,
                                           "usage_unknown_requests": 1, "usage_complete": False}}},
                          "sessions": {"private": SECRET}},
        "/admin/model-config": {"running": {
            "providers": [{"id": "provider-a", "models": ["model-a"], "api_key": SECRET}],
            "execution_targets": [{"id": "target-a", "model": "model-a", "provider": "provider-a", "account": SECRET}],
            "model_pools": {"agentos-subordinate": ["target-a"]}},
            "candidate": {"providers": [{"id": "candidate-not-live"}]}, "raw_config": SECRET},
        "/admin/quota": {"providers": {"provider-a": {"billing": "plan", "metered": True, "headroom": 1,
            "windows": [{"window": "5h", "source": "official_unavailable", "stale": True,
                         "official_percent": 0, "used": 0, "remaining": 100, "limit": 100}]}},
            "official": {"per_account": SECRET}, "account_pools": {"private": SECRET}},
    }


@contextmanager
def upstream(data, failures=None):
    calls = []
    failures = failures or {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append((self.path, dict(self.headers)))
            if self.path in failures:
                status = failures[self.path]
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/must-not-follow")
                self.end_headers()
                self.wfile.write(SECRET.encode())
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data.get(self.path, {})).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


@pytest.mark.parametrize("value", ["https://example.com", "http://127.0.0.1@evil.test",
                                  "file:///tmp/config", "http://localhost:8000/admin", "http://localhost?token=secret",
                                  "http://localhost#fragment", "http://localhost:99999", "http://localhost\n", ""])
def test_gateway_url_requires_explicit_local_root(value):
    with pytest.raises(ValueError):
        gateway_view.validate_gateway_url(value)


def test_gateway_url_refuses_generated_test_credentials():
    # Credentials generate within the test process, still covering user/password URL rejection.
    value = urlunsplit(("http", f"fixture:{secrets.token_urlsafe(12)}@localhost:8000", "", "", ""))
    with pytest.raises(ValueError):
        gateway_view.validate_gateway_url(value)


def test_unconfigured_gateway_does_not_make_requests(monkeypatch):
    monkeypatch.setattr(gateway_view, "_get", lambda *_: pytest.fail("disabled gateway must not make HTTP requests"))
    result = gateway_view.snapshot(None)
    assert result["status"] == "disabled" and result["configured"] is False


def test_gateway_snapshot_reads_existing_contracts_without_secrets_or_false_quota():
    with upstream(payloads()) as (url, calls):
        result = gateway_view.snapshot(url)
    assert result["status"] == "online"
    assert sorted(path for path, _ in calls) == ["/admin/health", "/admin/model-config", "/admin/quota"]
    assert all("Authorization" not in headers and "Cookie" not in headers for _, headers in calls)
    encoded = json.dumps(result)
    assert SECRET not in encoded and "candidate-not-live" not in encoded
    assert result["models"]["pools"][0]["targets"][0]["model"] == "model-a"
    window = result["quota"]["providers"][0]["windows"][0]
    assert window["source"] == "official_unavailable" and window["stale"]
    assert window["official_percent"] is None and window["remaining"] is None and window["used"] is None
    assert result["health"]["usage"][0]["input_tokens"] is None
    assert result["health"]["usage"][0]["usage_complete"] is False


@pytest.mark.parametrize("status", [503, 302])
def test_failed_section_does_not_erase_other_sources_or_follow_redirects(status):
    with upstream(payloads(), {"/admin/quota": status}) as (url, calls):
        result = gateway_view.snapshot(url)
    assert result["status"] == "partial"
    assert result["health"]["status"] == result["models"]["status"] == "ok"
    assert result["quota"]["status"] == "error"
    assert SECRET not in json.dumps(result)
    assert all(path != "/must-not-follow" for path, _ in calls)


def test_malformed_health_is_unknown_not_idle():
    data = payloads()
    data["/admin/health"]["stats"]["active"] = ["invalid-entry"]
    with upstream(data) as (url, _):
        result = gateway_view.snapshot(url)
    assert result["health"]["status"] == "error"
    assert result["status"] == "partial"


def test_gateway_api_retains_platform_auth_and_read_only_boundary(tmp_path):
    with upstream(payloads()) as (url, calls):
        app = create_app(tmp_path / "state", token="fixture-platform-token", gateway_url=url)
        with TestClient(app, base_url="http://127.0.0.1:8766") as client:
            assert client.get("/api/gateway").status_code == 401
            assert calls == []
            response = client.get("/api/gateway", headers={"Authorization": "Bearer fixture-platform-token"})
            assert response.status_code == 200 and response.json()["status"] == "online"
            assert "fixture-platform-token" not in response.text and SECRET not in response.text
            # Router/catch-all versions may reject differently; no write method may reach upstream.
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                denied = client.request(method, "/api/gateway", headers={"Authorization": "Bearer fixture-platform-token"})
                assert denied.status_code in {404, 405}
                assert len(calls) == 3


def test_recent_projection_keeps_latest_attempts_not_oldest(monkeypatch):
    data = payloads()
    data["/admin/health"]["stats"]["recent"] = [{"ts": i, "status": 200} for i in range(250)]
    monkeypatch.setattr(gateway_view, "_get", lambda _base, path: data[path])
    result = gateway_view.snapshot("http://127.0.0.1:8000")
    assert [row["ts"] for row in result["health"]["recent"]] == list(range(240, 250))
