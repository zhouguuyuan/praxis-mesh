"""旧流式执行器的真实本地进程回归；不启动模型或读取 Provider 配置。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.coop import runner


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="进程状态正控使用 Linux /proc")


def _running(pid: int) -> bool:
    try:
        # comm 可含空格或括号；字段从最后一个右括号后开始。
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


@pytest.mark.parametrize("with_admission", [False, True])
def test_closed_stdio_descendant_is_cleaned_without_claiming_success(tmp_path, with_admission):
    pid_file = tmp_path / "child.pid"
    child_code = (
        "import os, pathlib, sys, time; "
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
    )
    # 后代关闭继承的管道，但保留本次新建的进程组。
    leader_code = """
import pathlib, subprocess, sys, time
subprocess.Popen([sys.executable, '-I', '-c', sys.argv[2], sys.argv[1]],
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL)
ready = pathlib.Path(sys.argv[1])
deadline = time.monotonic() + 3
while not ready.exists():
    if time.monotonic() >= deadline:
        raise RuntimeError('child did not start')
    time.sleep(0.005)
print('{"type":"result","subtype":"success","is_error":false,"session_id":"fixture"}', flush=True)
"""
    admission = SimpleNamespace(
        borrowed=True, pass_fds=lambda: (), resource_error=lambda: None,
    ) if with_admission else None
    token = runner._TASK_ADMISSION.set(admission)
    group = []

    def started(pid):
        group.append(pid)

    try:
        failure = None
        try:
            runner._run_streaming_cli(
                [sys.executable, "-I", "-c", leader_code, str(pid_file), child_code],
                dict(os.environ), cwd=str(tmp_path), timeout_seconds=5,
                event_log_path=str(tmp_path / "events.jsonl"),
                on_started=started,
            )
        except runner.ResourceExecutionError as exc:
            failure = exc
        child_pid = int(pid_file.read_text())
        assert not _running(child_pid), "CLI 已退出，但本次后台后代仍存活"
        assert failure is not None and "进程组后代" in str(failure)
        event = json.loads((tmp_path / "events.jsonl").read_text().strip())
        assert event["subtype"] == "success"  # 自报成功不能掩盖仍在运行的后代。
    finally:
        runner._TASK_ADMISSION.reset(token)
        # 失败正控也只回收本夹具当前仍在本次进程组中的后代。
        if pid_file.exists():
            child_pid = int(pid_file.read_text())
            if _running(child_pid) and group and os.getpgid(child_pid) == group[0]:
                os.killpg(group[0], signal.SIGKILL)


def test_normal_cli_result_without_descendants_remains_successful(tmp_path):
    token = runner._TASK_ADMISSION.set(None)
    try:
        result = runner._run_streaming_cli(
            [sys.executable, "-I", "-c", "print(" + repr(json.dumps({
                "type": "result", "subtype": "success", "is_error": False,
                "session_id": "fixture",
            })) + ")"],
            dict(os.environ), cwd=str(tmp_path), timeout_seconds=5,
            event_log_path=str(tmp_path / "events.jsonl"),
        )
    finally:
        runner._TASK_ADMISSION.reset(token)
    assert result["returncode"] == 0
    assert result["timed_out"] is False
    assert result["denial"] is None
    assert result["final_result_seen"] is True
    assert json.loads(result["stdout"])["subtype"] == "success"


def test_stream_permission_denial_still_stops_owned_process(tmp_path):
    event = {
        "type": "user", "message": {"content": [{
            "type": "tool_result", "is_error": True, "tool_use_id": "fixture",
            "content": "Permission to use Write has been denied",
        }]},
    }
    code = "import time; print(" + repr(json.dumps(event)) + ", flush=True); time.sleep(60)"
    token = runner._TASK_ADMISSION.set(None)
    group = []
    try:
        result = runner._run_streaming_cli(
            [sys.executable, "-I", "-c", code], dict(os.environ),
            cwd=str(tmp_path), timeout_seconds=5,
            event_log_path=str(tmp_path / "denied.jsonl"), on_started=group.append,
        )
        assert result["denial"]["source"] == "stream.tool_result"
        assert result["abort_reason"] == "permission_denied"
        assert result["returncode"] == -signal.SIGTERM
        assert result["final_result_seen"] is False
        assert result["timed_out"] is False
        assert group and not _running(group[0])
    finally:
        runner._TASK_ADMISSION.reset(token)
        if group and _running(group[0]) and os.getpgid(group[0]) == group[0]:
            os.killpg(group[0], signal.SIGKILL)
