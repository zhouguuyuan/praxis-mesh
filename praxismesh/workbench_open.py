"""本机浏览器启动器：私有 Bearer 只用于本机请求，不交给页面或日志。"""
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
            raise ValueError("工作台地址必须是无凭据、参数和路径的明确本机 HTTP(S) 地址")
        return value.rstrip("/")
    except (TypeError, ValueError) as exc:
        raise ValueError("工作台地址必须是有效的本机 HTTP(S) 地址") from exc


def _descriptor(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid()
                or metadata.st_mode & 0o077):
            raise ValueError("工作台连接文件须为当前用户的私有普通文件")
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("工作台连接文件过大")
    value = json.loads(raw)
    if not isinstance(value, dict) or set(value) != {"schema", "url", "token_file"} or value["schema"] != SCHEMA:
        raise ValueError("工作台连接文件格式不匹配，不会接管")
    local_url(value["url"])
    return value


def record_workbench(home, url, token_file):
    """由 serve 派生连接参数，不是就绪证据；open 仍须通过真实认证请求。"""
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
            raise ValueError("工作台连接文件不能是符号链接")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("本机认证请求拒绝重定向，不会转发 Bearer")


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
        raise ValueError("找不到当前实例的私有认证文件；请先启动同一 data-home 的服务，或指定 --token-file") from exc
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    browser_url = url
    if local_port is not None:
        if not print_url or not 1 <= local_port <= 65535:
            raise ValueError("--local-port 仅与 --print-url 一起使用，且须在 1–65535")
        # 票据绑定浏览器看到的 Origin；隧道本地端口不同于服务端口时按本地端口签发。
        browser_url = f"http://127.0.0.1:{local_port}"
        headers["Host"] = f"127.0.0.1:{local_port}"
    request = Request(url + "/api/auth/launch", data=b"{}", headers=headers)
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=5) as response:
            document = json.loads(response.read(8193))
    except HTTPError as exc:
        raise ValueError(f"本机登录交接失败：HTTP {exc.code}；请确认服务版本、地址和认证文件属于同一实例") from exc
    except URLError as exc:
        raise ConnectionError("无法连接本机工作台；请先启动服务并确认 --url") from exc
    path = document.get("path") if isinstance(document, dict) else None
    if not isinstance(path, str) or not re.fullmatch(r"/#praxismesh-login=[A-Za-z0-9_-]{32,128}", path):
        raise ValueError("服务未返回有效的单次本机登录链接")
    if print_url:
        from .deployment import ssh_target
        # 用户显式要求：一次性、60 秒、绑定 Origin 的票据，不含长期 Bearer。
        server_port = urlsplit(url).port
        tunnel_port = urlsplit(browser_url).port
        return {"opened": False, "login_url": browser_url + path, "expires_in": document.get("expires_in"),
                "authentication": "one_time_browser_handoff", "model_calls": 0,
                "tunnel": f"ssh -N -L {tunnel_port}:127.0.0.1:{server_port} {ssh_target()}",
                "next": "在本地电脑先建立隧道，再在本地浏览器打开 login_url；链接只能使用一次"}
    if not (browser or webbrowser.open)(url + path, new=2):
        raise ValueError("无法打开本机浏览器；请在有桌面会话的终端运行 praxismesh open，不会输出登录票据")
    return {"opened": True, "url": url, "authentication": "one_time_browser_handoff", "model_calls": 0}


def open_after_start(home, *, url, token_file):
    """启动器等监听就绪再交接；浏览器失败不掩盖服务可用性，也不输出票据。"""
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
        print("未能自动打开浏览器；请在本机桌面终端运行 praxismesh open。服务认证没有关闭。", file=sys.stderr)
    threading.Thread(target=launch, daemon=True, name="praxismesh-browser-open").start()
