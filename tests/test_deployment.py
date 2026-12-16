"""systemd --user 服务管理、部署快照与隧道登录；只用注入的假 systemctl，不触碰真实 user manager."""
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from praxismesh import deployment
from praxismesh.cli import main
from praxismesh.server import create_app

TOKEN = "deployment-test-only-token"
FAKE = """#!/bin/sh
echo "$@" >> "$FAKE_LOG"
case "$*" in
  *show-environment*) [ "$FAKE_MANAGER" = "down" ] && exit 1; echo PATH=/usr/bin ;;
  *" show "*) printf 'LoadState=loaded\\nActiveState=%s\\nSubState=running\\nUnitFileState=enabled\\nFragmentPath=%s\\n' "${FAKE_ACTIVE:-inactive}" "$FAKE_FRAGMENT" ;;
  *Linger*) echo no ;;
esac
exit 0
"""


@pytest.fixture
def fake_manager(tmp_path, monkeypatch):
    tool = tmp_path / "fake-systemctl"
    tool.write_text(FAKE)
    tool.chmod(0o700)
    log = tmp_path / "calls.log"
    log.touch()
    config = tmp_path / "config"
    for name in ("SYSTEMCTL", "LOGINCTL"):
        monkeypatch.setenv(f"PRAXISMESH_{name}", str(tool))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_FRAGMENT", "")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setattr(deployment, "_await_health", lambda url, token: {"status": "ready", "version": "x"})
    return config / "systemd" / "user", log


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_install_writes_marked_loopback_unit_and_enables_it(tmp_path, fake_manager):
    units, log = fake_manager
    home = tmp_path / "data home %"
    result = deployment.install(home, port=free_port(), unit="praxismesh-test.service", python="/opt/py/bin/python")
    text = (units / "praxismesh-test.service").read_text()
    assert result["status"] == "installed" and result["adopted_backup"] is None
    assert text.startswith(deployment.MARKER + str(home))
    assert '"--data-home"' not in text and f'"{str(home).replace("%", "%%")}"' in text
    assert "--host" not in text and "0.0.0.0" not in text
    calls = log.read_text()
    assert "daemon-reload" in calls and "enable praxismesh-test.service" in calls and "enable-linger" not in calls
    assert json.loads((home / "service.json").read_text())["unit"] == "praxismesh-test.service"


def test_foreign_unit_is_refused_then_adopted_with_backup(tmp_path, fake_manager):
    units, _ = fake_manager
    units.mkdir(parents=True)
    foreign = units / "praxismesh.service"
    foreign.write_text("[Service]\nExecStart=/hand/written\n")
    with pytest.raises(deployment.ServiceError, match="not managed by PraxisMesh"):
        deployment.install(tmp_path / "home", port=free_port())
    assert foreign.read_text() == "[Service]\nExecStart=/hand/written\n"
    result = deployment.install(tmp_path / "home", port=free_port(), adopt=True)
    assert Path(result["adopted_backup"]).read_text() == "[Service]\nExecStart=/hand/written\n"
    assert deployment.MARKER in foreign.read_text()


def test_other_instance_unit_is_not_taken_over(tmp_path, fake_manager):
    deployment.install(tmp_path / "a", port=free_port(), unit="pm.service")
    with pytest.raises(deployment.ServiceError, match="another instance"):
        deployment.install(tmp_path / "b", port=free_port(), unit="pm.service")
    with pytest.raises(deployment.ServiceError, match="does not belong to the current data-home"):
        deployment.uninstall(tmp_path / "b", unit="pm.service")


def test_occupied_port_and_missing_manager_fail_with_actionable_error(tmp_path, fake_manager, monkeypatch):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        with pytest.raises(deployment.ServiceError, match="is occupied by another process"):
            deployment.install(tmp_path / "home", port=busy.getsockname()[1])
    monkeypatch.setenv("FAKE_MANAGER", "down")
    assert main(["--data-home", str(tmp_path / "home"), "service", "install", "--port", str(free_port())]) == 2


def test_linger_only_runs_when_explicit(tmp_path, fake_manager):
    _, log = fake_manager
    result = deployment.install(tmp_path / "home", port=free_port(), enable_linger=True)
    assert result["linger"] == {"requested": True, "result": "enabled"}
    assert "enable-linger" in log.read_text()


def test_uninstall_removes_only_own_unit_and_keeps_data(tmp_path, fake_manager):
    units, log = fake_manager
    home = tmp_path / "home"
    deployment.install(home, port=free_port())
    (home / "keep.sqlite3").write_text("data")
    result = deployment.uninstall(home)
    assert result["data_preserved"] and not (units / "praxismesh.service").exists()
    assert (home / "keep.sqlite3").read_text() == "data"
    assert "disable --now praxismesh.service" in log.read_text()


def test_report_flags_version_mismatch_and_linger_for_remote(tmp_path, fake_manager, monkeypatch):
    monkeypatch.setenv("SSH_CONNECTION", "10.0.0.2 5555 10.0.0.9 22")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    home = tmp_path / "home"
    deployment.install(home, port=18766)
    result = deployment.report(home, probe=False, running_version="0.0.1")
    codes = {item["code"] for item in result["problems"]}
    assert result["scenario"] == "remote-ssh" and result["listen"]["exposure"] == "loopback-only"
    assert {"version_mismatch", "linger_disabled"} <= codes and result["service"]["managed"] is True
    assert result["commands"]["tunnel"].endswith("18766:127.0.0.1:18766 " + os.environ.get("USER", "") + "@10.0.0.9") \
        or "@10.0.0.9" in result["commands"]["tunnel"]


def test_doctor_without_systemd_reports_unreachable_with_exit_2(tmp_path, fake_manager, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MANAGER", "down")
    assert main(["--data-home", str(tmp_path / "home"), "doctor"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["scenario"] == "no-systemd" and result["service"]["manager"] == "unavailable"
    assert result["problems"][0]["code"] == "service_unreachable"


def test_deployment_api_is_authenticated_and_has_no_token(tmp_path, fake_manager):
    app = create_app(tmp_path / "home", token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/system/deployment").status_code == 401
        response = client.get("/api/system/deployment", headers={"Authorization": "Bearer " + TOKEN})
    body = response.json()
    assert response.status_code == 200 and body["schema"] == deployment.SCHEMA
    assert body["health"]["status"] == "ready" and TOKEN not in response.text and "api-token" not in response.text


def test_tunnel_ticket_is_bound_to_local_port_origin(tmp_path):
    app = create_app(tmp_path / "home", token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8766") as client:
        launch = client.post("/api/auth/launch", json={},
                             headers={"Authorization": "Bearer " + TOKEN, "Host": "127.0.0.1:18080"})
        ticket = launch.json()["path"].split("=", 1)[1]
        wrong = client.post("/api/auth/exchange", json={"ticket": ticket},
                            headers={"Origin": "http://127.0.0.1:8766", "X-PraxisMesh-Workbench": "1"})
        assert wrong.status_code in {401, 403}
        launch = client.post("/api/auth/launch", json={},
                             headers={"Authorization": "Bearer " + TOKEN, "Host": "127.0.0.1:18080"})
        ticket = launch.json()["path"].split("=", 1)[1]
        ok = client.post("/api/auth/exchange", json={"ticket": ticket},
                         headers={"Origin": "http://127.0.0.1:18080", "Host": "127.0.0.1:18080",
                                  "X-PraxisMesh-Workbench": "1"})
        assert ok.status_code == 200 and ok.json()["authenticated"] is True


def test_real_serve_doctor_and_print_url_then_sigterm(tmp_path, monkeypatch):
    home, port = tmp_path / "home", free_port()
    monkeypatch.setenv("PRAXISMESH_SYSTEMCTL", "/nonexistent/systemctl")
    environment = {**os.environ, "NO_PROXY": "127.0.0.1", "PRAXISMESH_SYSTEMCTL": "/nonexistent/systemctl"}
    server = subprocess.Popen([sys.executable, "-m", "praxismesh", "--data-home", str(home), "serve",
                               "--port", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                              env=environment)
    try:
        deadline = time.monotonic() + 30
        while deployment.report(home)["health"]["status"] != "ready":
            assert server.poll() is None and time.monotonic() < deadline
            time.sleep(0.3)
        result = deployment.report(home)
        assert result["ok"] and result["versions"]["running"] == result["versions"]["code"]
        printed = subprocess.run([sys.executable, "-m", "praxismesh", "--data-home", str(home), "open",
                                  "--print-url", "--local-port", "18081"], env=environment,
                                 capture_output=True, text=True, timeout=20)
        value = json.loads(printed.stdout)
        assert printed.returncode == 0 and value["opened"] is False
        assert value["login_url"].startswith("http://127.0.0.1:18081/#praxismesh-login=")
        assert f"-L 18081:127.0.0.1:{port} " in value["tunnel"]
        assert (home / "api-token").read_text().strip() not in printed.stdout
    finally:
        server.terminate()
        _, errors = server.communicate(timeout=20)
    # uvicorn 先优雅关闭再按 SIGTERM 退出（shell 中为 143）；systemd 视 SIGTERM 为正常停止.
    assert server.returncode in {0, -15} and "Finished server process" in errors
