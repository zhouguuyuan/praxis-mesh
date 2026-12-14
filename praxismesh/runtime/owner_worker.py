"""Ownership watchdog for local Linux descendants; not an OS sandbox and never cleans historical PIDs.

The host holds only the lifetime-pipe writer. Before native launch the worker becomes a subreaper,
then validates current PPID ancestry and pidfds to clean descendants, including normal new-session/double-fork cases.
native_exit_code comes only from direct-child Popen.wait/poll, without stealing its exit status.
Reference: man7.org/linux/man-pages/man2/pidfd_send_signal.2.html;
www.man7.org/linux/man-pages/man2/PR_SET_CHILD_SUBREAPER.2const.html。
GitHub gadievron/raptor death-pipe sibling-fd tests explain why the writer must not be inherited.
Execute independently with python -I; standard library only, without project or user configuration imports.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

_SCHEMA = "agentos.owner/1"
_MAX_FACT_BYTES = 16 * 1024
_CLOSE_LOCK = threading.Lock()


def _supported() -> None:
    if not (sys.platform == "linux" and hasattr(os, "pidfd_open")
            and hasattr(signal, "pidfd_send_signal")):
        raise NotImplementedError("owner watchdog requires Linux pidfd_open/pidfd_send_signal")
    # Python function presence alone does not establish kernel/permission support.
    fd = os.pidfd_open(os.getpid())
    try:
        signal.pidfd_send_signal(fd, 0)
    finally:
        os.close(fd)


def spawn_owned(command, cwd, stdin, *, directory, run_id) -> subprocess.Popen:
    """Start only the supervisor owned by this host, enabling no other Runtime paths."""
    _supported()
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
        raise ValueError("Invalid owner run_id")
    command = [os.fspath(item) for item in command]
    if not command:
        raise ValueError("owner command must not be empty")
    directory = Path(directory).absolute()
    if directory.is_symlink():
        raise ValueError("owner facts directory must not be a symbolic link")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_mode & 0o077:
        raise ValueError("owner facts directory must be private (0700)")
    facts = directory / "owner.json"
    initial = _facts(run_id)
    fd = os.open(facts, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(initial, stream)
    read_fd, write_fd = os.pipe()  # Python creates both ends close-on-exec.
    try:
        process = subprocess.Popen(
            [sys.executable, "-I", str(Path(__file__).resolve()),
             "--lifetime-fd", str(read_fd), "--directory", str(directory),
             "--run-id", run_id, "--", *command],
            cwd=cwd, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True, close_fds=True, pass_fds=(read_fd,),
        )
    except BaseException:
        os.close(write_fd)
        raise
    finally:
        os.close(read_fd)
    process._praxismesh_owner_fd = write_fd
    process._praxismesh_owner_facts = facts
    process._praxismesh_owner_run_id = run_id
    return process


def close_owned(process) -> None:
    """Idempotently close this host’s writer without terminating processes by PID."""
    with _CLOSE_LOCK:
        fd = getattr(process, "_praxismesh_owner_fd", None)
        if fd is not None:
            process._praxismesh_owner_fd = None
            os.close(fd)


def read_owned(process) -> dict:
    """Bounded reads of trusted facts tied to this Popen; never substitute wrapper exit for native exit."""
    path = getattr(process, "_praxismesh_owner_facts", None)
    run_id = getattr(process, "_praxismesh_owner_run_id", None)
    if path is None or run_id is None:
        raise ValueError("Popen has no bound owner facts")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("owner facts must be a private regular file owned by the current user")
        data = stream.read(_MAX_FACT_BYTES + 1)
    if len(data) > _MAX_FACT_BYTES:
        raise ValueError("owner facts exceed 16 KiB")
    value = json.loads(data)
    if not isinstance(value, dict) or value.get("schema") != _SCHEMA or value.get("run_id") != run_id:
        raise ValueError("owner facts schema/run_id mismatch")
    code = value.get("native_exit_code")
    if code is not None and type(code) is not int:
        raise ValueError("native_exit_code must be an actual integer or None")
    if value.get("cleanup") not in ("unknown", "confirmed") or type(value.get("owner_lost")) is not bool:
        raise ValueError("Invalid owner cleanup facts")
    for key in ("native_pid", "supervisor_pid"):
        item = value.get(key)
        if item is not None and (type(item) is not int or item <= 0):
            raise ValueError(f"owner {key} invalid")
    if value.get("supervisor_pid") not in (None, process.pid):
        raise ValueError("owner facts do not belong to this supervisor")
    if value["cleanup"] == "confirmed" and (
        code is None or value.get("native_pid") is None or value.get("supervisor_pid") != process.pid
        or value.get("scope") != "process_tree"
    ):
        raise ValueError("owner cleanup confirmation lacks actual native exit evidence")
    return value


def _facts(run_id: str) -> dict:
    return {"schema": _SCHEMA, "run_id": run_id, "native_exit_code": None,
            "cleanup": "unknown", "owner_lost": False, "native_pid": None,
            "supervisor_pid": None, "scope": "process_tree"}


def _save(directory: Path, value: dict) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".owner-",
                                         dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / "owner.json")
        temporary = None
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _subreaper() -> None:
    """Set only in the worker; never change the host’s child-adoption policy."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    libc.prctl.restype = ctypes.c_int
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        error = ctypes.get_errno()
        raise OSError(error, f"Cannot enable owner subreaper: {os.strerror(error)}")


def _identity(pid: int):
    """Return state/ppid/pgid/sid/starttime; comm may contain spaces and parentheses."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return None
    fields = text[text.rindex(")") + 2:].split()
    return fields[0], int(fields[1]), int(fields[2]), int(fields[3]), int(fields[19])


def _members(root: int):
    children = {}
    for path in Path("/proc").iterdir():
        if path.name.isdigit():
            pid = int(path.name)
            item = _identity(pid)
            if item is not None:
                children.setdefault(item[1], []).append((pid, item))
    result, pending, seen = [], [root], {root}
    while pending:
        for pid, item in children.get(pending.pop(), ()):
            if pid in seen:
                continue
            seen.add(pid)
            pending.append(pid)
            if item[0] not in {"Z", "X", "x"}:
                result.append((pid, item[4]))
    return result


def _belongs(pid: int, start: int, root: int) -> bool:
    """Before signaling, revalidate current PPID ancestry rather than relying on historical PIDs/group IDs."""
    current, seen = pid, set()
    while current != root:
        if current in seen or current <= 1:
            return False
        seen.add(current)
        item = _identity(current)
        if item is None or (current == pid and item[4] != start):
            return False
        current = item[1]
    return True


def _signal_member(pid: int, start: int, root: int, signum: int) -> None:
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    try:
        current = _identity(pid)
        if (current is not None and current[4] == start and current[0] not in {"Z", "X", "x"}
                and _belongs(pid, start, root)):
            try:
                signal.pidfd_send_signal(fd, signum)
            except ProcessLookupError:
                pass
    finally:
        os.close(fd)


def _children(root: int) -> list[int]:
    # Only the worker’s main thread creates/adopts native children; failed reads remain unknown.
    return [int(value) for value in Path(f"/proc/{root}/task/{root}/children").read_text().split()]


def _reap_adopted(child: subprocess.Popen, root: int) -> None:
    for pid in _children(root):
        if pid == child.pid:
            continue  # Only the direct child’s Popen may collect its real exit status.
        try:
            os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            pass


def _cleanup(child: subprocess.Popen, root: int) -> int:
    for pid, start in _members(root):
        _signal_member(pid, start, root, signal.SIGTERM)
    grace = time.monotonic() + 0.15
    deadline = grace + 5.0
    while True:
        code = child.poll()
        _reap_adopted(child, root)
        # Confirm no descendants only while the subreaper lives, the direct child is collected
        # and the kernel reports no direct children; new SID/double-fork cannot evade this ancestry.
        if code is not None and not _children(root):
            return code
        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError("owner descendant tree still contains unreaped members; cleanup unconfirmed")
        if now >= grace:
            for pid, start in _members(root):
                _signal_member(pid, start, root, signal.SIGKILL)
        time.sleep(0.02)


def _worker(directory: Path, run_id: str, lifetime_fd: int, command: list[str]) -> int:
    facts = _facts(run_id)
    facts["supervisor_pid"] = os.getpid()
    child = None
    stopped = False

    def stop(_signum, _frame):
        nonlocal stopped
        stopped = True

    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, stop)
    try:
        _supported()
        if os.getpgrp() != os.getpid() or os.getsid(0) != os.getpid():
            raise RuntimeError("owner worker must be an independent session/process-group leader")
        if not stat.S_ISFIFO(os.fstat(lifetime_fd).st_mode):
            raise ValueError("owner lifetime must be a pipe")
        os.set_blocking(lifetime_fd, False)
        _subreaper()  # Before native creation, so double-fork orphans cannot first move to another parent.
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        # Inherit stdin/stdout/stderr unchanged; never pass lifetime reader or other descriptors to native.
        child = subprocess.Popen(command, close_fds=True)
        facts["native_pid"] = child.pid
        _save(directory, facts)
        with selectors.DefaultSelector() as selector:
            selector.register(lifetime_fd, selectors.EVENT_READ)
            while child.poll() is None and not stopped:
                _reap_adopted(child, os.getpid())
                if selector.select(timeout=0.05):
                    if os.read(lifetime_fd, 4096) == b"":
                        facts["owner_lost"] = True
                        break
    except Exception as exc:
        facts["error"] = f"{type(exc).__name__}: {exc}"[:2048]
    finally:
        if child is not None:
            try:
                facts["native_exit_code"] = _cleanup(child, os.getpid())
                if "error" not in facts:
                    facts["cleanup"] = "confirmed"
            except Exception as exc:
                facts["native_exit_code"] = child.poll()
                facts["error"] = f"{type(exc).__name__}: {exc}"[:2048]
        try:
            _save(directory, facts)
        except Exception as exc:
            facts["cleanup"] = "unknown"
            facts["error"] = f"Failed to persist owner facts: {type(exc).__name__}: {exc}"[:2048]
            print(facts["error"], file=sys.stderr)
        os.close(lifetime_fd)
    code = facts["native_exit_code"]
    if code is None or (code == 0 and (facts.get("error") or facts["cleanup"] != "confirmed")):
        return 70
    if code < 0:
        signum = -code
        signal.signal(signum, signal.SIG_DFL) if signum not in (signal.SIGKILL, signal.SIGSTOP) else None
        os.kill(os.getpid(), signum)
        return 70  # If signals do not terminate this process, do not falsely report native success.
    return code


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lifetime-fd", type=int, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("native command must not be empty")
    return _worker(args.directory, args.run_id, args.lifetime_fd, command)


if __name__ == "__main__":
    raise SystemExit(main())
