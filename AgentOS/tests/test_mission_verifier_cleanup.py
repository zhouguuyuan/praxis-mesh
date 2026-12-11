"""旧验收回调的真实本地进程回归；使用临时 Mission，不调用模型。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.integrations.claude_code import mission_execution
from AgentOS.missions.decomposition import tasks
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.missions.specifications.spec import MissionSpec


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="进程状态正控使用 Linux /proc")


def _running(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


@pytest.mark.parametrize("background", [False, True])
def test_verifier_requires_completed_owned_process_group(tmp_path, monkeypatch, background):
    repo, state = tmp_path / "repo", tmp_path / "state"
    repo.mkdir()
    state.mkdir()
    (repo / "result.txt").write_text("existing artifact\n", encoding="utf-8")
    pid_file = tmp_path / "child.pid"
    group_file = tmp_path / "group.pid"
    code = "print('artifact checked', flush=True)"
    if background:
        code = """
import os, pathlib, subprocess, sys, time
pathlib.Path(sys.argv[2]).write_text(str(os.getpgrp()))
child_code = 'import os,pathlib,sys,time; pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)'
subprocess.Popen([sys.executable, '-I', '-c', child_code, sys.argv[1]],
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL)
ready = pathlib.Path(sys.argv[1])
deadline = time.monotonic() + 3
while not ready.exists():
    if time.monotonic() >= deadline:
        raise RuntimeError('child did not start')
    time.sleep(0.005)
print('artifact checked', flush=True)
"""
    argv = [sys.executable, "-I", "-c", code, str(pid_file), str(group_file)]
    mission = Mission.create(str(state), MissionSpec(
        mission_id="AGOS-MIS-0001", goal="核验临时已有工件",
        acceptance=(("AC-1", "验收命令完成且没有遗留后台进程"),),
    ))
    row = tasks.add(
        mission, task_id="AGOS-TSK-0001", goal="核验已有工件",
        owner_role="DOMAIN_ENGINEER", owned_files=["result.txt"],
    )
    row["execution"] = {
        "verify_argv": argv, "input_paths": ["result.txt"], "accepts": ["AC-1"],
    }
    mission.save(str(state))
    monkeypatch.setattr(
        mission_execution.runner.AutonomousRunner, "execute_task",
        lambda *args, **kwargs: pytest.fail("verify-only 不得启动模型"),
    )
    execute, verify = mission_execution.callbacks(
        root=str(state), mission_id=mission.mission_id, repo_root=str(repo),
        verify_only=True, timeout_seconds=5,
    )
    try:
        receipt = verify(row, execute(row, str(repo)), str(repo))
        assert receipt["exit_code"] == 0
        assert receipt["output_capture"]["complete"] is True
        assert receipt["timed_out"] is False
        assert receipt["status"] == ("FAIL" if background else "PASS")
        assert receipt["descendants_at_exit"] is background
        assert (repo / "result.txt").read_text() == "existing artifact\n"
        assert json.loads(Path(receipt["artifact"]).read_text()) == receipt
        assert tasks.get(Mission.load(str(state), mission.mission_id), row["task_id"])["status"] == "OPEN"
        if background:
            assert receipt["kind"] == "PROCESS_GROUP_REMAINED"
            assert not _running(int(pid_file.read_text()))
    finally:
        if pid_file.exists() and group_file.exists():
            pid, group = int(pid_file.read_text()), int(group_file.read_text())
            if _running(pid) and os.getpgid(pid) == group:
                os.killpg(group, signal.SIGKILL)
