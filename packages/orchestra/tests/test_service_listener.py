"""显式本机集成测试：只有空白临时实例，无模型、无账号，不操作登记的 unit。"""
import concurrent.futures
import http.client
import os
import socket
import subprocess
import sys
import time
import uuid

import pytest

from orchestra import service, service_runner


def test_socket_store_exports_only_the_registered_loopback_listener(tmp_path, monkeypatch):
    path = str(tmp_path / "notify")
    monkeypatch.delenv("LISTEN_PID", raising=False)
    monkeypatch.setenv("NOTIFY_SOCKET", path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify:
        notify.bind(path)
        notify.settimeout(1)
        with service_runner._service_listener("127.0.0.1", 0) as sock:
            payload, fds, _, _ = socket.recv_fds(notify, 128, 1)
            address = sock.getsockname()
        with socket.socket(fileno=fds[0]) as stored:
            assert payload == b"FDSTORE=1\nFDNAME=orchestra-http"
            assert stored.getsockname() == address
            assert stored.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)


@pytest.mark.skipif(os.getenv("ORCHESTRA_TEST_SYSTEMD") != "1", reason="需显式选择临时用户级 systemd 测试")
def test_restart_queues_new_connections_without_replay(tmp_path):
    name = "orchestra-test-" + uuid.uuid4().hex + ".service"
    ctl = ["systemctl", "--user"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()
    config = tmp_path / "empty.yaml"
    config.write_text("settings:\n  env_file: ''\nproviders: {}\nmodel_aliases: {}\n")

    def request():
        conn = http.client.HTTPConnection(host, port, timeout=8)
        try:
            conn.request("POST", "/v1/messages/count_tokens", body=b'{"messages":[]}',
                         headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            assert response.status == 200 and b'"input_tokens"' in response.read()
        finally:
            conn.close()

    def wait_property(key, value):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if subprocess.check_output([*ctl, "show", name, "-p", key, "--value"], text=True, timeout=2).strip() == value:
                return
            time.sleep(0.05)
        pytest.fail(f"{key} did not reach {value}")

    properties = ["--property=" + line for line in service._LISTENER_STORE.splitlines()]
    subprocess.run(["systemd-run", "--user", "--collect", "--unit=" + name, *properties,
                    "--working-directory=" + str(tmp_path), "--property=ExecStartPre=/usr/bin/sleep 0.8",
                    sys.executable, "-I", "-m", "orchestra.service_runner", "--setup-mode", "--config", str(config),
                    "--ledger", str(tmp_path / "ledger.db"), "--port", str(port)], check=True, timeout=8)
    try:
        wait_property("NFileDescriptorStore", "1")
        request()
        subprocess.run([*ctl, "restart", "--no-block", name], check=True, timeout=3)
        wait_property("SubState", "start-pre")  # 旧进程已退出，新进程尚未启动。
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: request(), range(6)))
        wait_property("NFileDescriptorStore", "1")
        request()
        logs = subprocess.check_output(["journalctl", "--user", "-u", name, "-o", "cat", "--no-pager"],
                                       text=True, timeout=3)
        assert logs.count("POST /v1/messages/count_tokens HTTP/1.1") == 8
    finally:
        subprocess.run([*ctl, "stop", name], check=True, timeout=10)
    with socket.socket() as sock:
        assert sock.connect_ex((host, port)) != 0
