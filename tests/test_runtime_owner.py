"""Real Linux process checks without models, historical PID cleanup or OS-sandbox claims."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time

import pytest

from praxismesh.runtime.owner_worker import close_owned, read_owned, spawn_owned

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"),
    reason="requires Linux pidfd",
)


def _wait(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("Actual process/persisted facts not observed before the deadline")


def _confirmed(path):
    if not path.exists():
        return None
    value = json.loads(path.read_text())
    return value if value.get("cleanup") == "confirmed" else None


def _live(pid):
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return text[text.rindex(")") + 2:].split()[0] not in {"Z", "X", "x"}


def _finish(process):
    close_owned(process)
    try:
        process.communicate(timeout=8)
    except subprocess.TimeoutExpired:
        # Only this Popen’s unreaped child; never infer ownership or kill historical groups from persisted PIDs.
        process.kill()
        process.communicate(timeout=3)
        raise


def test_owned_preserves_real_exit_seven_and_stdio(tmp_path):
    directory = tmp_path / "exit-seven"
    with tempfile.TemporaryFile() as stdin:
        stdin.write(b"actual native stdin")
        stdin.seek(0)
        process = spawn_owned(
            [sys.executable, "-I", "-c",
             "import sys; print(sys.stdin.read()); print('native stderr',file=sys.stderr); sys.exit(7)"],
            tmp_path, stdin, directory=directory, run_id="exit-seven",
        )
    try:
        out, err = process.communicate(timeout=8)
        facts = read_owned(process)
        assert process.returncode == 7
        assert facts["native_exit_code"] == 7
        assert facts["cleanup"] == "confirmed" and facts["owner_lost"] is False
        assert facts["scope"] == "process_tree"
        assert facts["schema"] == "agentos.owner/1" and facts["run_id"] == "exit-seven"
        assert facts["supervisor_pid"] == process.pid
        assert facts["native_pid"] != process.pid
        assert out == b"actual native stdin\n" and err == b"native stderr\n"
        assert stat.S_IMODE((directory / "owner.json").stat().st_mode) == 0o600
        # Bind reads to this Run, not arbitrary JSON/exit codes in the same directory.
        process._praxismesh_owner_run_id = "different-run"
        with pytest.raises(ValueError, match="run_id"):
            read_owned(process)
        process._praxismesh_owner_run_id = "exit-seven"
        raw = (directory / "owner.json").read_text()
        (directory / "owner.json").write_text(json.dumps({**facts, "scope": "process_group"}))
        with pytest.raises(ValueError, match="cleanup confirmation"):
            read_owned(process)
        (directory / "owner.json").write_text(json.dumps({**facts, "cleanup": []}))
        with pytest.raises(ValueError, match="cleanup facts"):
            read_owned(process)
        (directory / "owner.json").write_text(" " * (16 * 1024 + 1))
        with pytest.raises(ValueError, match="16 KiB"):
            read_owned(process)
        (directory / "owner.json").write_text(raw)
    finally:
        _finish(process)
        close_owned(process)  # Idempotent; must not close a different FD that later reuses the number.


def test_owner_host_sigkill_cleans_native_and_stubborn_grandchild(tmp_path):
    marker = tmp_path / "native-ready.json"
    grand_ready = tmp_path / "grand-ready"
    host_ready = tmp_path / "host-ready.json"
    directory = tmp_path / "host-crash"
    grand_code = (
        "import os,signal,sys,time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
        "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
    )
    native = tmp_path / "native.py"
    native.write_text(
        "import json,os,signal,subprocess,sys,time\n"
        "from pathlib import Path\n"
        "signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
        f"child=subprocess.Popen([sys.executable,'-I','-c',{grand_code!r},sys.argv[2]])\n"
        "deadline=time.monotonic()+5\n"
        "while not Path(sys.argv[2]).exists():\n"
        "    if time.monotonic()>deadline: raise RuntimeError('grandchild not ready')\n"
        "    time.sleep(0.01)\n"
        "Path(sys.argv[1]).write_text(json.dumps({'native':os.getpid(),'grandchild':child.pid}))\n"
        "time.sleep(60)\n"
    )
    host = tmp_path / "host.py"
    host.write_text(
        "import json,os,sys,time\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0,{str(Path(__file__).resolve().parents[1])!r})\n"
        "from praxismesh.runtime.owner_worker import spawn_owned\n"
        "with open(os.devnull,'rb') as stdin:\n"
        "    process=spawn_owned([sys.executable,'-I',sys.argv[1],sys.argv[2],sys.argv[3]],\n"
        "                        Path(sys.argv[1]).parent,stdin,directory=sys.argv[4],run_id='host-crash')\n"
        "Path(sys.argv[5]).write_text(json.dumps({'supervisor':process.pid}))\n"
        "time.sleep(60)\n"
    )
    owner = subprocess.Popen(
        [sys.executable, "-I", str(host), str(native), str(marker), str(grand_ready), str(directory), str(host_ready)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
    )
    pidfds = []
    try:
        _wait(lambda: marker.exists() and host_ready.exists())
        native_pids = json.loads(marker.read_text())
        supervisor_pid = json.loads(host_ready.read_text())["supervisor"]
        for pid in [supervisor_pid, *native_pids.values()]:
            assert _live(pid)
            pidfds.append(os.pidfd_open(pid))
        owner.kill()  # Actual host SIGKILL, without prior close_owned or cancellation.
        owner.communicate(timeout=5)
        assert owner.returncode == -signal.SIGKILL
        facts = _wait(lambda: _confirmed(directory / "owner.json"))
        assert facts["owner_lost"] is True
        assert facts["native_exit_code"] == -signal.SIGKILL  # native explicitly ignores TERM.
        assert facts["native_pid"] == native_pids["native"]
        assert facts["supervisor_pid"] == supervisor_pid
        assert facts["run_id"] == "host-crash"
        assert not _live(native_pids["native"])
        assert not _live(native_pids["grandchild"])
        _wait(lambda: not _live(supervisor_pid))
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.communicate(timeout=5)
        # Failure cleanup uses only still-open pidfds, never log PIDs to kill processes/groups.
        for fd in reversed(pidfds):
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                os.close(fd)


def test_owned_term_preserves_native_negative_signal(tmp_path):
    marker = tmp_path / "native-ready"
    with open(os.devnull, "rb") as stdin:
        process = spawn_owned(
            [sys.executable, "-I", "-c",
             "import sys,time; from pathlib import Path; Path(sys.argv[1]).write_text('ready'); time.sleep(60)",
             str(marker)], tmp_path, stdin, directory=tmp_path / "term", run_id="term",
        )
    try:
        _wait(marker.exists)
        os.killpg(process.pid, signal.SIGTERM)
        process.communicate(timeout=8)
        facts = read_owned(process)
        assert process.returncode == -signal.SIGTERM
        assert facts["native_exit_code"] == -signal.SIGTERM
        assert facts["cleanup"] == "confirmed"
        assert facts["owner_lost"] is False
    finally:
        _finish(process)


def test_owner_host_sigkill_cleans_nested_sessions_and_double_fork(tmp_path):
    """Synthetic normal SeatMux-like CLI: new-SID native, async finally and double-fork helper."""
    native_ready = tmp_path / "nested-ready.json"
    daemon_ready = tmp_path / "daemon-ready"
    host_ready = tmp_path / "nested-host.json"
    finally_started = tmp_path / "finally-started"
    directory = tmp_path / "nested-owner"
    # Publish the ready file atomically after writing; exists() alone does not prove complete PID/JSON.
    native = tmp_path / "nested-native.py"
    native.write_text(
        "import json,os,signal,sys,time\n"
        "from pathlib import Path\n"
        "signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
        "first=os.fork()\n"
        "if first==0:\n"
        "    if os.fork()!=0: os._exit(0)\n"
        "    os.setsid()\n"
        "    pending=Path(sys.argv[2]+'.tmp')\n"
        "    pending.write_text(str(os.getpid()))\n"
        "    pending.replace(sys.argv[2])\n"
        "    time.sleep(60)\n"
        "    os._exit(0)\n"
        "os.waitpid(first,0)\n"
        "deadline=time.monotonic()+5\n"
        "while not Path(sys.argv[2]).exists():\n"
        "    if time.monotonic()>deadline: raise RuntimeError('daemon not ready')\n"
        "    time.sleep(0.01)\n"
        "pending=Path(sys.argv[1]+'.tmp')\n"
        "pending.write_text(json.dumps({'native':os.getpid(),\n"
        "    'daemon':int(Path(sys.argv[2]).read_text())}))\n"
        "pending.replace(sys.argv[1])\n"
        "time.sleep(60)\n"
    )
    outer = tmp_path / "nested-cli.py"
    outer.write_text(
        "import asyncio,os,signal,sys\n"
        "from pathlib import Path\n"
        "async def main():\n"
        "    stopped=asyncio.Event()\n"
        "    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM,stopped.set)\n"
        "    child=await asyncio.create_subprocess_exec(sys.executable,'-I',sys.argv[1],\n"
        "        sys.argv[2],sys.argv[3],start_new_session=True)\n"
        "    try:\n"
        "        await stopped.wait()\n"
        "    finally:\n"
        "        Path(sys.argv[4]).write_text('async finally entered')\n"
        "        await asyncio.sleep(0.5)\n"
        "        child.kill()\n"
        "        await child.wait()\n"
        "asyncio.run(main())\n"
    )
    host = tmp_path / "nested-host.py"
    host.write_text(
        "import json,os,sys,time\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0,{str(Path(__file__).resolve().parents[1])!r})\n"
        "from praxismesh.runtime.owner_worker import spawn_owned\n"
        "with open(os.devnull,'rb') as stdin:\n"
        "    process=spawn_owned([sys.executable,'-I',*sys.argv[1:6]],Path(sys.argv[1]).parent,\n"
        "        stdin,directory=sys.argv[6],run_id='nested-owner')\n"
        "pending=Path(sys.argv[7]+'.tmp')\n"
        "pending.write_text(json.dumps({'supervisor':process.pid}))\n"
        "pending.replace(sys.argv[7])\n"
        "time.sleep(60)\n"
    )
    owner = subprocess.Popen(
        [sys.executable, "-I", str(host), str(outer), str(native), str(native_ready),
         str(daemon_ready), str(finally_started), str(directory), str(host_ready)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
    )
    unrelated = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"],
                                 start_new_session=True)
    pidfds = []
    try:
        _wait(lambda: native_ready.exists() and native_ready.stat().st_size and host_ready.exists())
        pids = json.loads(native_ready.read_text())
        supervisor = json.loads(host_ready.read_text())["supervisor"]
        for pid in [supervisor, *pids.values()]:
            assert _live(pid)
            pidfds.append(os.pidfd_open(pid))
        assert os.getsid(pids["native"]) != supervisor
        assert os.getsid(pids["daemon"]) != os.getsid(pids["native"])
        owner.kill()
        owner.communicate(timeout=5)
        assert owner.returncode == -signal.SIGKILL
        facts = _wait(lambda: _confirmed(directory / "owner.json"))
        assert finally_started.read_text() == "async finally entered"
        survivors = [name for name, pid in pids.items() if _live(pid)]
        assert not survivors, {"survivors": survivors, "facts": facts}
        assert facts["scope"] == "process_tree" and facts["owner_lost"] is True
        assert facts["native_exit_code"] == -signal.SIGKILL
        assert unrelated.poll() is None  # Leave process trees outside this supervisor untouched.
        _wait(lambda: not _live(supervisor))
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.communicate(timeout=5)
        for fd in reversed(pidfds):
            try:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                os.close(fd)
        if unrelated.poll() is None:
            unrelated.kill()
        unrelated.wait(timeout=5)
