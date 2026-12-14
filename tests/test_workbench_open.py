"""Actual HTTP/private-file local opener tests, without opening personal browsers."""
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from praxismesh.serve_credentials import load_or_create_token
from praxismesh.workbench_open import local_url, open_workbench, record_workbench


@contextmanager
def endpoint(*, code=200, body=None, location=None):
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            requests.append((self.path, self.headers.get("Authorization")))
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.send_response(code)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(body or {"path": "/#praxismesh-login=" + "t" * 43}).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.05), daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_open_reads_same_instance_descriptor_and_never_exposes_bearer(tmp_path, capsys):
    token_file = tmp_path / "outside-data-token"
    token = load_or_create_token(token_file)
    home = tmp_path / "data"
    home.mkdir()
    opened = []
    with endpoint() as (url, calls):
        record_workbench(home, url, token_file)
        result = open_workbench(home, browser=lambda value, **kw: opened.append(value) or True)
        assert calls == [("/api/auth/launch", "Bearer " + token)]
        assert opened == [url + "/#praxismesh-login=" + "t" * 43]
        assert result["opened"] and result["url"] == url
    assert token not in str(result) + str(opened) + capsys.readouterr().out
    assert (home / "workbench.json").stat().st_mode & 0o777 == 0o600
    assert not list(home.glob("*.sqlite3"))


@pytest.mark.parametrize("url", ["https://attacker.invalid", "http://127.0.0.1@attacker.invalid", "http://user@localhost:8766",
                                  "http://localhost:8766/path", "http://localhost:8766?token=x", "file:///tmp/foo"])
def test_nonlocal_or_credential_urls_refused_before_reading_secret(url, tmp_path):
    with pytest.raises(ValueError, match="local"):
        open_workbench(tmp_path, url=url, token_file=tmp_path / "missing")
    assert list(tmp_path.iterdir()) == []


def test_missing_token_is_not_created(tmp_path):
    with pytest.raises(ValueError, match="authentication file not found"):
        open_workbench(tmp_path, url="http://127.0.0.1:8766")
    assert not (tmp_path / "api-token").exists()


def test_redirect_cannot_forward_private_bearer(tmp_path):
    path = tmp_path / "token"
    load_or_create_token(path)
    with endpoint(code=302, location="http://127.0.0.1:9/stolen") as (url, calls):
        with pytest.raises(ValueError, match="rejects redirects"):
            open_workbench(tmp_path, url=url, token_file=path)
        assert len(calls) == 1


@pytest.mark.parametrize("path", ["https://attacker.invalid/#praxismesh-login=foo", "/?token=long", "/#praxismesh-login=x\n"])
def test_invalid_handoff_response_never_opens_browser(tmp_path, path):
    token = tmp_path / "token"
    load_or_create_token(token)
    opened = []
    with endpoint(body={"path": path}) as (url, _), pytest.raises(ValueError, match="one-time local login"):
        open_workbench(tmp_path, url=url, token_file=token, browser=lambda value, **kw: opened.append(value))
    assert not opened


def test_unsafe_descriptor_is_not_repaired(tmp_path):
    token = tmp_path / "token"
    load_or_create_token(token)
    target = tmp_path / "workbench.json"
    target.write_text("user content")
    target.chmod(0o600)
    with pytest.raises(ValueError):
        record_workbench(tmp_path, "http://localhost:8766", token)
    assert target.read_text() == "user content"


def test_open_cli_has_no_database_side_effect(monkeypatch, tmp_path, capsys):
    import praxismesh.workbench_open as module
    from praxismesh.cli import main
    calls = []
    monkeypatch.setattr(module, "open_workbench", lambda home, **kw: calls.append((home, kw)) or {"opened": True})
    state = tmp_path / "not-created"
    assert main(["--data-home", str(state), "open", "--url", "http://localhost:8766"]) == 0
    assert json.loads(capsys.readouterr().out) == {"opened": True}
    assert calls[0][0] == state and not state.exists()
    assert local_url("http://localhost:8766/") == "http://localhost:8766"
