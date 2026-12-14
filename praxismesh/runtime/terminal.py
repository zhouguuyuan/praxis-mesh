"""Explicit PTY mode reuses process lifecycle; raw bytes are not structured task receipts."""
from __future__ import annotations

import base64
import errno
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys

from .process import ProcessRuntime, RuntimeEvent, RuntimeRequest

MAX_TERMINAL_CHUNK = 65536


def _dimensions(cols, rows):
    if any(type(value) is not int or not 1 <= value <= 1000 for value in (cols, rows)):
        raise ValueError("Terminal cols/rows must be integers from 1 to 1000")


class TerminalRuntime(ProcessRuntime):
    """Selected explicitly by trusted hosts only; creates no Shell, background task or permission proxy."""
    stdout_filename = "stdout.terminal"

    def __init__(self, home, *, native_runtime="claude-code", executable=None,
                 arguments=(), environment=None, rows=24, cols=80):
        if native_runtime not in {"claude-code", "codex", "opencode", "custom"}:
            raise ValueError("PTY supports only claude-code/codex/opencode or an explicit custom program")
        if environment is not None and getattr(environment, "name", None) not in {"local", "worktree"}:
            raise NotImplementedError("PTY currently supports Local/Worktree only; host helpers are not forwarded to remote hosts or containers")
        _dimensions(cols, rows)
        if isinstance(arguments, (str, bytes)):
            raise ValueError("arguments must be an argument list, not a Shell string")
        self.arguments = tuple(arguments)
        if any(not isinstance(arg, str) or "\x00" in arg for arg in self.arguments):
            raise ValueError("arguments must contain NUL-free string arguments")
        if native_runtime != "custom" and self.arguments:
            raise ValueError("Adapters construct native PTY arguments; extra arguments require an explicitly selected custom program")
        selected = executable or {"claude-code": "claude", "codex": "codex", "opencode": "opencode"}.get(native_runtime)
        if not isinstance(selected, str) or not selected or selected.startswith("-") or "\x00" in selected:
            raise ValueError("custom requires an explicit executable, not a Shell command string")
        self.name = native_runtime
        self.native_runtime = native_runtime
        self.cols, self.rows = cols, rows
        self.supports_resume = native_runtime != "custom"
        self.supports_read_only = native_runtime == "codex"
        super().__init__(home, executable=selected, environment=environment)

    def capabilities(self):
        result = super().capabilities()
        result.update({
            "installed": os.name == "posix" and bool(shutil.which(self.executable)),
            "terminal": True, "send": True, "resize": True, "read": True,
            "environments": ["local", "worktree"], "stderr_merged": True,
            "structured_receipts": False,
            "detail": "Explicit POSIX PTY preserves native interaction/approvals; terminal exit does not prove task success",
        })
        return result

    def command(self, request: RuntimeRequest):
        if os.name != "posix":
            raise NotImplementedError("PTY requires POSIX; ConPTY is not implemented on this platform")
        if self.native_runtime == "custom":
            if request.model is not None or request.session_id is not None:
                raise NotImplementedError("custom PTY does not infer model or session-resume arguments")
            # Pass the custom program’s initial goal after --, never as CLI options.
            return [self.executable, *self.arguments, "--", request.prompt]
        if self.native_runtime == "claude-code":
            command = [self.executable]
            if request.session_id:
                command.append(f"--resume={request.session_id}")
            if request.model:
                command.append(f"--model={request.model}")
            return [*command, "--", request.prompt]
        if self.native_runtime == "codex":
            command = [self.executable]
            if request.session_id:
                command.append("resume")
            command.append("--sandbox=" + ("read-only" if request.access == "read-only" else "workspace-write"))
            if request.model:
                command.append(f"--model={request.model}")
            command.append("--")
            if request.session_id:
                command.append(request.session_id)
            return [*command, request.prompt]
        # Use a private native server instead of implicitly connecting to or modifying a shared OpenCode service.
        command = [self.executable, "--standalone", "mini", f"--prompt={request.prompt}"]
        if request.session_id:
            command.append(f"--session={request.session_id}")
        if request.model:
            command.append(f"--model={request.model}")
        return command

    def _spawn(self, command, cwd, request):
        import fcntl
        import pty
        import termios

        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", self.rows, self.cols, 0, 0))
            os.set_blocking(master, False)
            environment = dict(os.environ)
            if not environment.get("TERM") or environment["TERM"] == "dumb":
                environment["TERM"] = "xterm-256color"
            worker = Path(__file__).with_name("terminal_worker.py")
            # The exec helper acquires a controlling terminal in a new session; no preexec_fn in multithreaded hosts.
            process = subprocess.Popen(
                [sys.executable, "-I", str(worker), "--", *command], cwd=cwd,
                stdin=slave, stdout=slave, stderr=slave, env=environment,
                start_new_session=True,
            )
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)
        process.stdout = os.fdopen(master, "rb", buffering=0)
        return process

    def _read_stream(self, stream):
        try:
            return super()._read_stream(stream)
        except OSError as exc:
            if exc.errno == errno.EIO:
                return b""  # Linux PTYs return EIO, treated as EOF, when the final slave closes.
            raise

    def _output_events(self, chunk):
        return [RuntimeEvent("terminal.output", {
            "data": base64.b64encode(chunk).decode("ascii"), "encoding": "base64",
        })]

    @staticmethod
    def _active_stream(handle):
        stream = handle.process.stdout
        if handle.done.is_set() or handle.stop.is_set() or handle.process.poll() is not None or stream is None or stream.closed:
            raise ValueError("Terminal Run has ended or is cancelling; input, resize and implicit reopening are forbidden")
        return stream

    def send(self, run_id, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not isinstance(data, bytes) or not 1 <= len(data) <= MAX_TERMINAL_CHUNK:
            raise ValueError("Terminal input must be 1 to 65536 bytes of str/bytes")
        handle = self._get(run_id)
        with handle.io_lock:
            stream = self._active_stream(handle)
            # One nonblocking write reports actual partial progress; no implicit replay or swallowed backpressure.
            return os.write(stream.fileno(), data)

    def resize(self, run_id, cols, rows):
        import fcntl
        import termios

        _dimensions(cols, rows)
        handle = self._get(run_id)
        with handle.io_lock:
            stream = self._active_stream(handle)
            fcntl.ioctl(stream.fileno(), termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        return True

    def read(self, run_id, *, offset=0, limit=MAX_TERMINAL_CHUNK):
        if type(offset) is not int or not 0 <= offset < 2**63:
            raise ValueError("offset must be a nonnegative file offset")
        if type(limit) is not int or not 1 <= limit <= MAX_TERMINAL_CHUNK:
            raise ValueError("limit must be an integer from 1 to 65536")
        handle = self._get(run_id)
        with (handle.directory / self.stdout_filename).open("rb") as log:
            log.seek(offset)
            data = log.read(limit)
            end = log.seek(0, os.SEEK_END)
        next_offset = offset + len(data)
        return {"data": base64.b64encode(data).decode("ascii"), "encoding": "base64",
                "offset": offset, "next_offset": next_offset,
                "eof": handle.done.is_set() and next_offset >= end}
