"""Official CLI process lifecycle; preserve actual output without deciding user-task success."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import math
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from typing import Iterator

MAX_RECORD_BYTES = 1024 * 1024


@dataclass(frozen=True)
class RuntimeRequest:
    run_id: str
    prompt: str
    cwd: str | Path
    session_id: str | None = None
    model: str | None = None
    timeout: float = 600.0
    access: str = "read-write"
    max_stdout_bytes: int = 64 * 1024 * 1024
    max_stderr_bytes: int = 16 * 1024 * 1024


@dataclass(frozen=True)
class RuntimeEvent:
    kind: str
    payload: dict = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


@dataclass(frozen=True)
class ProcessResult:
    """Process facts; exit_code=0 and native result are not Task succeeded."""
    run_id: str
    process_exit_code: int | None
    session_id: str | None
    stdout_path: str
    stderr_path: str
    events_path: str
    cancelled: bool = False
    timed_out: bool = False
    error: str | None = None
    environment: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RunHandle:
    request: RuntimeRequest
    process: subprocess.Popen
    directory: Path
    stop: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    result: ProcessResult | None = None
    thread: threading.Thread | None = None
    environment_plan: object | None = None
    io_lock: threading.Lock = field(default_factory=threading.Lock)


class ProcessRuntime:
    """Manage only children started here by run_id; never kill from persisted PIDs."""
    name = "process"
    executable = ""
    supports_resume = False
    supports_read_only = False
    supports_terminal = False
    stdout_filename = "stdout.jsonl"
    owner_watchdog = False

    def __init__(self, home: str | Path, *, executable: str | None = None, environment=None):
        self.home = Path(home).expanduser().resolve()
        self.environment = environment
        if executable:
            self.executable = executable
        self._runs: dict[str, RunHandle] = {}
        self._lock = threading.Lock()

    def capabilities(self) -> dict:
        return {
            "runtime": self.name,
            "installed": bool(shutil.which(self.executable)),
            "start": True,
            "events": True,
            "cancel": True,
            "resume": self.supports_resume,
            "send": False,
            "terminal_opt_in": bool(self.supports_terminal and os.name == "posix" and (
                self.environment is None or getattr(self.environment, "name", None) in {"local", "worktree"}
            )),
            "read_only": self.supports_read_only or bool(getattr(self.environment, "supports_read_only", False)),
            "permission_requests": False,
            "detail": "Native permissions remain authoritative; this adapter neither approves interactive requests nor provides OS isolation",
        }

    def command(self, request: RuntimeRequest) -> list[str]:
        raise NotImplementedError

    def normalize(self, record: dict) -> list[RuntimeEvent]:
        return []

    def session(self, record: dict) -> str | None:
        return None

    def _spawn(self, command, cwd, request):
        with tempfile.TemporaryFile() as stdin:
            stdin.write(request.prompt.encode("utf-8"))
            stdin.seek(0)
            if self.owner_watchdog:
                from .owner_worker import spawn_owned
                return spawn_owned(command, cwd, stdin, directory=self.home / 'runs' / request.run_id,
                                   run_id=request.run_id)
            return subprocess.Popen(
                command, cwd=cwd, stdin=stdin, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, start_new_session=True,
            )

    def _read_stream(self, stream):
        return os.read(stream.fileno(), 65536)

    def _output_events(self, chunk):
        """None retains JSONL; optional terminal adapters return real byte events."""
        return None

    def start(self, request: RuntimeRequest) -> RunHandle:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request.run_id):
            raise ValueError("run_id may contain letters, digits, underscores and hyphens only, at most 128 characters")
        if not request.prompt.strip():
            raise ValueError("Task input must not be empty")
        if request.session_id is not None and (
            not isinstance(request.session_id, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}", request.session_id)
        ):
            raise ValueError("session_id must be an explicit native session identifier, not a CLI option")
        if request.model is not None and (
            not isinstance(request.model, str) or not request.model.strip()
            or request.model.startswith("-") or any(ord(char) < 32 for char in request.model)
        ):
            raise ValueError("model must be a valid name without CLI options or control characters")
        if not math.isfinite(request.timeout) or request.timeout <= 0:
            raise ValueError("timeout must be finite and positive")
        if type(request.max_stdout_bytes) is not int or request.max_stdout_bytes < MAX_RECORD_BYTES:
            raise ValueError("stdout budget must be an integer at least the 1 MiB single-record limit")
        if type(request.max_stderr_bytes) is not int or request.max_stderr_bytes <= 0:
            raise ValueError("stderr budget must be a positive integer")
        if request.access not in {"read-only", "read-write"}:
            raise ValueError("Unknown workspace access policy")
        if request.access == "read-only" and not (
            self.supports_read_only or getattr(self.environment, "supports_read_only", False)
        ):
            raise ValueError(f"{self.name} Adapter cannot guarantee read-only execution; select a Runtime with a native read-only sandbox")
        if request.session_id and not self.supports_resume:
            raise NotImplementedError(f"{self.name} Resume unsupported")
        cwd = Path(request.cwd).expanduser().resolve(strict=True)
        if not cwd.is_dir():
            raise ValueError("Working directory must exist")
        command = self.command(request)
        if not command or (self.environment is None and not shutil.which(command[0])):
            raise FileNotFoundError(f"Runtime executable not installed:{self.executable}")
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        root = self.home / "runs"
        if root.is_symlink():
            raise ValueError("Run log directory must not be a symbolic link")
        root.mkdir(exist_ok=True, mode=0o700)
        directory = root / request.run_id
        with self._lock:
            if request.run_id in self._runs:
                raise ValueError("run_id already started; duplicate execution forbidden")
            directory.mkdir(mode=0o700)
            # Create every log file privately regardless of user umask.
            for name in (self.stdout_filename, "stderr.log", "events.jsonl"):
                fd = os.open(directory / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            plan = None
            try:
                if self.environment is not None:
                    plan = self.environment.prepare(command, cwd, request.access)
                    command, cwd = plan.argv, plan.cwd
                    if not command or not shutil.which(command[0]):
                        raise FileNotFoundError("Execution environment entry point not installed")
                process = self._spawn(command, cwd, request)
                if plan is not None:
                    plan.started = True
            except BaseException as exc:
                if plan is not None:
                    plan.close()
                with (directory / "events.jsonl").open("a", encoding="utf-8") as events:
                    self._emit(events, RuntimeEvent("runtime.launch_failed", {"error": str(exc)}))
                raise
            handle = RunHandle(request, process, directory, environment_plan=plan)
            self._runs[request.run_id] = handle
            handle.thread = threading.Thread(
                target=self._collect, args=(handle,), name=f"praxismesh-{request.run_id}", daemon=True,
            )
            try:
                handle.thread.start()
            except BaseException:
                self._terminate_group(process)
                raise
        return handle

    def resume(self, request: RuntimeRequest) -> RunHandle:
        if not request.session_id:
            raise ValueError("Resume requires explicit session_id; implicit most-recent-session resume forbidden")
        return self.start(request)

    def send(self, run_id: str, message: str):
        self._get(run_id)
        raise NotImplementedError("One-shot CLI adapters do not support live send; resume after exit with explicit session_id")

    def _get(self, run_id: str) -> RunHandle:
        with self._lock:
            try:
                return self._runs[run_id]
            except KeyError as exc:
                raise ValueError(f"Current Runtime has not started the Run {run_id}") from exc

    def cancel(self, run_id: str) -> bool:
        handle = self._get(run_id)
        if handle.done.is_set() or handle.process.poll() is not None:
            return False
        handle.stop.set()
        return True

    def events(self, run_id: str) -> Iterator[RuntimeEvent]:
        """Consume persisted events; slow readers do not grow an unbounded memory queue."""
        handle = self._get(run_id)
        with (handle.directory / "events.jsonl").open("rb") as events:
            while True:
                position = events.tell()
                line = events.readline(4 * MAX_RECORD_BYTES + 1)
                if line.endswith(b"\n"):
                    data = json.loads(line)
                    yield RuntimeEvent(**data)
                    continue
                # An incomplete trailing line is neither complete JSON nor permanently skippable.
                events.seek(position)
                if handle.done.is_set():
                    # Completion may arrive between the last EOF and this check; read once more.
                    final = events.readline()
                    if final:
                        data = json.loads(final)
                        yield RuntimeEvent(**data)
                        continue
                    break
                handle.done.wait(0.03)

    def wait(self, run_id: str, timeout: float | None = None) -> ProcessResult:
        handle = self._get(run_id)
        if not handle.done.wait(timeout):
            raise TimeoutError(f"Run {run_id} Still running; not automatically cancelled")
        assert handle.result is not None
        return handle.result

    def _request_cancel(self, handle: RunHandle) -> float:
        """Optional protocol cancellation returns grace seconds before hard termination; default terminates the private process group."""
        return 0.0

    def close(self):
        with self._lock:
            handles = list(self._runs.values())
        for handle in handles:
            if not handle.done.is_set():
                handle.stop.set()
        for handle in handles:
            if handle.thread:
                handle.thread.join(timeout=6)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @staticmethod
    def _emit(stream, event: RuntimeEvent):
        stream.write(json.dumps(asdict(event), ensure_ascii=False, separators=(",", ":")) + "\n")
        stream.flush()

    @staticmethod
    def _terminate_group(process):
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        # Clean pipe-holding descendants even after direct-child exit; affect only this newly created process group.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)

    def _collect(self, handle: RunHandle):
        request, process = handle.request, handle.process
        cancelled = timed_out = False
        error = None
        session_id = request.session_id
        total = stderr_total = 0
        buffer = b""
        discarding = False
        deadline = time.monotonic() + request.timeout
        cancel_deadline = None

        def stop_if_requested():
            nonlocal cancelled, timed_out, cancel_deadline
            if handle.stop.is_set():
                cancelled = True
                if cancel_deadline is None:
                    cancel_deadline = time.monotonic() + self._request_cancel(handle)
                if time.monotonic() >= cancel_deadline:
                    self._terminate_group(process)
                    return True
            if time.monotonic() >= deadline:
                timed_out = True
                self._terminate_group(process)
                return True
            return False

        selector = selectors.DefaultSelector()
        try:
            assert process.stdout is not None
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ)
            with (handle.directory / self.stdout_filename).open("wb") as output, \
                    (handle.directory / "stderr.log").open("wb") as error_output, \
                    (handle.directory / "events.jsonl").open("a", encoding="utf-8") as events:
                self._emit(events, RuntimeEvent("runtime.process_started", {
                    "run_id": request.run_id, "pid": process.pid, "runtime": self.name,
                }))

                def consume(line):
                    nonlocal session_id
                    if not line.strip():
                        return
                    try:
                        record = json.loads(line)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        self._emit(events, RuntimeEvent("runtime.protocol_warning", {
                            "reason": "Native output is not valid JSON; original bytes retained in stdout.jsonl",
                        }))
                        return
                    if not isinstance(record, dict):
                        self._emit(events, RuntimeEvent("runtime.protocol_warning", {
                            "reason": "Native JSON event is not an object",
                        }))
                        return
                    self._emit(events, RuntimeEvent("runtime.native_event", record))
                    value = self.session(record)
                    if value:
                        session_id = value
                    for event in self.normalize(record):
                        self._emit(events, event)

                while selector.get_map():
                    if stop_if_requested():
                        break
                    ready = selector.select(timeout=0.05)
                    if not ready:
                        if process.poll() is not None:
                            # Descendants must not hold output pipes forever after direct-process exit.
                            self._terminate_group(process)
                        continue
                    stream = ready[0][0].fileobj
                    chunk = self._read_stream(stream)
                    if not chunk:
                        selector.unregister(stream)
                        continue
                    if stream is process.stderr:
                        remaining = request.max_stderr_bytes - stderr_total
                        error_output.write(chunk[:remaining])
                        error_output.flush()
                        stderr_total += len(chunk)
                        if stderr_total > request.max_stderr_bytes:
                            error = "stderr_limit_exceeded"
                            self._terminate_group(process)
                            break
                        continue
                    remaining = request.max_stdout_bytes - total
                    output.write(chunk[:remaining])
                    output.flush()
                    total += len(chunk)
                    if total > request.max_stdout_bytes:
                        # Terminal events retain the persisted in-budget prefix, including the final replayable output.
                        output_events = self._output_events(chunk[:remaining])
                        if output_events is not None:
                            for event in output_events:
                                self._emit(events, event)
                        error = "stdout_limit_exceeded"
                        self._terminate_group(process)
                        break
                    output_events = self._output_events(chunk)
                    if output_events is not None:
                        for event in output_events:
                            self._emit(events, event)
                        continue
                    buffer += chunk
                    while b"\n" in buffer:
                        line, buffer = buffer.split(b"\n", 1)
                        if not discarding and len(line) <= MAX_RECORD_BYTES:
                            consume(line)
                        elif not discarding:
                            self._emit(events, RuntimeEvent("runtime.protocol_warning", {
                                "reason": "Native event exceeds 1 MiB; raw log retained only",
                            }))
                        discarding = False
                    if len(buffer) > MAX_RECORD_BYTES:
                        buffer = b""
                        discarding = True
                        self._emit(events, RuntimeEvent("runtime.protocol_warning", {
                            "reason": "Native event exceeds 1 MiB; raw log retained only",
                        }))
                if buffer and not discarding and not (cancelled or timed_out or error):
                    consume(buffer)
                # Closed stdout does not necessarily mean process exit; keep respecting timeout/cancellation.
                while process.poll() is None:
                    if stop_if_requested():
                        break
                    handle.stop.wait(0.05)
                self._terminate_group(process)
                self._emit(events, RuntimeEvent("runtime.process_exited", {
                    "process_exit_code": process.returncode,
                    "exit_code_scope": "supervisor" if self.owner_watchdog else "native",
                    "cancelled": cancelled, "timed_out": timed_out, "error": error,
                }))
        except Exception as exc:
            error = f"runtime_collection_error: {type(exc).__name__}: {exc}"
            self._terminate_group(process)
        finally:
            selector.close()
            with handle.io_lock:
                for stream in (process.stdout, process.stderr):
                    if stream:
                        stream.close()
            environment = {"kind": "local", "cwd": str(request.cwd)}
            if handle.environment_plan is not None:
                try:
                    environment = handle.environment_plan.close()
                except Exception as exc:
                    environment = {**handle.environment_plan.metadata, "cleanup_error": str(exc)}
                    error = error or f"environment_cleanup_error: {exc}"
            native_exit_code = process.returncode
            if self.owner_watchdog and hasattr(process, '_praxismesh_owner_facts'):
                from .owner_worker import read_owned, close_owned
                try:
                    ownership = read_owned(process)
                except (OSError, ValueError) as exc:
                    ownership = {'schema': 'agentos.owner/1', 'run_id': request.run_id, 'native_exit_code': None,
                                 'cleanup': 'unknown', 'error': type(exc).__name__ + ': ' + str(exc)}
                finally:
                    close_owned(process)
                native_exit_code = ownership.get('native_exit_code')
                if type(native_exit_code) is not int:
                    native_exit_code = None
                environment = {**environment, 'owner_watchdog': ownership, 'supervisor_exit_code': process.returncode}
                if ownership.get('cleanup') != 'confirmed':
                    environment['cleanup_error'] = ownership.get('error') or 'owner_cleanup_unknown'
                    error = error or str(environment['cleanup_error'])
            handle.result = ProcessResult(
                request.run_id, native_exit_code, session_id,
                str(handle.directory / self.stdout_filename), str(handle.directory / "stderr.log"),
                str(handle.directory / "events.jsonl"), cancelled, timed_out, error, environment,
            )
            handle.done.set()
