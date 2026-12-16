"""Local browser launcher; private Bearer is used for local requests only, never passed to pages/logs."""
from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .serve_credentials import read_token

SCHEMA = "praxismesh.workbench/1"


def local_url(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.username or parsed.password or parsed.path not in {"", "/"}
                or parsed.query or parsed.fragment or not 1 <= (parsed.port or (443 if parsed.scheme == "https" else 80)) <= 65535):
            raise ValueError("Workbench address must be explicit local HTTP(S) without credentials, parameters or paths")
        return value.rstrip("/")
    except (TypeError, ValueError) as exc:
        raise ValueError("Workbench address must be valid local HTTP(S)") from exc


def _descriptor(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077):
            raise ValueError("Workbench connection file must be a private regular file owned by the current user")
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("Workbench connection file is too large")
    value = json.loads(raw)
    if not isinstance(value, dict) or set(value) != {"schema", "url", "token_file"} or value["schema"] != SCHEMA:
        raise ValueError("Workbench connection file schema mismatched; no takeover")
    local_url(value["url"])
    return value


def record_workbench(home, url, token_file):
    """Derive connection parameters from serve, not readiness evidence; open still requires a real authenticated request."""
    home = Path(home)
    path = home / "workbench.json"
    value = {"schema": SCHEMA, "url": local_url(url), "token_file": str(Path(token_file).absolute())}
    if (path.exists() or path.is_symlink()) and _descriptor(path) == value:
        return
    fd, temporary = tempfile.mkstemp(prefix=".workbench-", dir=home)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream)
            stream.flush()
            os.fsync(stream.fileno())
        if path.is_symlink():
            raise ValueError("Workbench connection file must not be a symbolic link")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Local authentication rejects redirects and never forwards Bearer")


def open_workbench(home, *, url=None, token_file=None, browser=None, print_url=False, local_port=None):
    home = Path(home)
    if url is None or token_file is None:
        try:
            descriptor = _descriptor(home / "workbench.json")
        except FileNotFoundError:
            descriptor = {}
        url = url or descriptor.get("url", "http://127.0.0.1:8766")
        token_file = token_file or descriptor.get("token_file", home / "api-token")
    url = local_url(url)
    try:
        token = read_token(Path(token_file).expanduser())
    except FileNotFoundError as exc:
        raise ValueError("Current instance authentication file not found; start the same data-home service or specify --token-file") from exc
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    browser_url = url
    if local_port is not None:
        if not print_url or not 1 <= local_port <= 65535:
            raise ValueError("--local-port requires --print-url and must be in 1–65535")
        # 票据绑定浏览器看到的 Origin；隧道本地端口不同于服务端口时按本地端口签发.
        browser_url = f"http://127.0.0.1:{local_port}"
        headers["Host"] = f"127.0.0.1:{local_port}"
    request = Request(url + "/api/auth/launch", data=b"{}", headers=headers)
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=5) as response:
            document = json.loads(response.read(8193))
    except HTTPError as exc:
        raise ValueError(f"Local login handoff failed: HTTP {exc.code}; verify service version, address and authentication file belong to the same instance") from exc
    except URLError as exc:
        raise ConnectionError("Cannot connect to local workbench; start the service and verify --url") from exc
    path = document.get("path") if isinstance(document, dict) else None
    if not isinstance(path, str) or not re.fullmatch(r"/#praxismesh-login=[A-Za-z0-9_-]{32,128}", path):
        raise ValueError("Service returned no valid one-time local login link")
    if print_url:
        from .deployment import ssh_target
        # 用户显式要求：一次性、60 秒、绑定 Origin 的票据，不含长期 Bearer.
        server_port = urlsplit(url).port
        tunnel_port = urlsplit(browser_url).port
        return {"opened": False, "login_url": browser_url + path, "expires_in": document.get("expires_in"),
                "authentication": "one_time_browser_handoff", "model_calls": 0,
                "tunnel": f"ssh -N -L {tunnel_port}:127.0.0.1:{server_port} {ssh_target()}",
                "next": "Establish the tunnel locally, then open login_url in the local browser. The link works once"}
    if not (browser or webbrowser.open)(url + path, new=2):
        raise ValueError("Cannot open local browser; run praxismesh open in a desktop terminal. Login tickets will not be printed")
    return {"opened": True, "url": url, "authentication": "one_time_browser_handoff", "model_calls": 0}


def open_after_start(home, *, url, token_file):
    """Wait for listener readiness before browser handoff; browser failures neither hide service availability nor print tickets."""
    def launch():
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                open_workbench(home, url=url, token_file=token_file)
                return
            except ConnectionError:
                time.sleep(0.1)
            except (OSError, ValueError):
                break
        print("Cannot open browser automatically; run praxismesh open in a local desktop terminal. Service authentication remains enabled.", file=sys.stderr)
    threading.Thread(target=launch, daemon=True, name="praxismesh-browser-open").start()
