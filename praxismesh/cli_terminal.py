"""Foreground native PTY bridge; control thread uses SDK without taking over processes/permissions."""
from __future__ import annotations

import base64
import os
import select
import sys
import threading

from .sdk import Platform


def run_terminal(platform, task_id, runtime, **options):
    if os.name != "posix" or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("--terminal requires a real POSIX TTY; Web clients must use the authenticated terminal WebSocket")
    import termios
    import tty

    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    ready, finished = threading.Event(), threading.Event()
    identity, errors = [], []

    def started(run_id):
        identity.append(run_id)
        if errors:
            raise errors[0]
        ready.set()

    def control():
        # Do not share SQLite connections across threads; share only active Runtime handles by home.
        with Platform(platform.store.home) as api:
            while not ready.wait(0.05):
                if finished.is_set():
                    return
            run_id, offset, pending, dimensions = identity[0], 0, b"", None
            try:
                while True:
                    page = api.terminal_read(run_id, offset=offset)
                    raw = base64.b64decode(page["data"], validate=True)
                    if raw:
                        sys.stdout.buffer.write(raw)
                        sys.stdout.buffer.flush()
                    offset = page["next_offset"]
                    if page["eof"]:
                        return
                    capabilities = api.terminal_capabilities(run_id)
                    if capabilities["send"]:
                        size = os.get_terminal_size(fd)
                        if dimensions != size:
                            api.run_resize(run_id, rows=size.lines, cols=size.columns)
                            dimensions = size
                        if not pending and select.select([fd], [], [], 0.05)[0]:
                            pending = os.read(fd, 65536)
                            if not pending or b"\x1d" in pending:
                                api.cancel(run_id)  # Ctrl-] explicitly cancels, leaving no background native session.
                                pending = b""
                        if pending:
                            try:
                                written = api.run_send(run_id, pending)
                            except BlockingIOError:
                                written = 0
                            pending = pending[written:]
                            if written == 0:
                                finished.wait(0.01)
                    elif finished.wait(0.05):
                        # Read the final page after the main thread completes to retain trailing output.
                        continue
            except (ValueError, OSError):
                if api.tasks.get_run(run_id).status not in {"pending", "running"}:
                    page = api.terminal_read(run_id, offset=offset)
                    sys.stdout.buffer.write(base64.b64decode(page["data"], validate=True))
                    sys.stdout.buffer.flush()
                    return
                raise

    def guarded_control():
        try:
            control()
        except BaseException as exc:
            errors.append(exc)
            if identity:
                with Platform(platform.store.home) as api:
                    api.cancel(identity[0])

    thread = threading.Thread(target=guarded_control, name="praxismesh-cli-terminal", daemon=True)
    print("Native terminal: client retains approvals; Ctrl-] cancels this Run.", file=sys.stderr, flush=True)
    try:
        tty.setraw(fd)
        thread.start()
        result = platform.run(task_id, runtime, terminal=True, on_started=started, **options)
    finally:
        finished.set()
        if thread.ident is not None:
            thread.join(timeout=5)
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    if thread.is_alive():
        raise RuntimeError("Terminal bridge exceeded cleanup deadline; verify this Run’s state")
    if errors:
        raise errors[0]
    return result
