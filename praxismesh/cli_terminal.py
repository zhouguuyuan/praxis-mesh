"""前台原生 PTY 桥接；控制线程只消费 SDK，不接管进程或权限。"""
from __future__ import annotations

import base64
import os
import select
import sys
import threading

from .sdk import Platform


def run_terminal(platform, task_id, runtime, **options):
    if os.name != "posix" or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("--terminal 需要真实 POSIX TTY；Web 客户端请使用已认证的终端 WebSocket")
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
        # SQLite 连接不跨线程；只有活动 Runtime handle 按同 home 共享。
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
                                api.cancel(run_id)  # Ctrl-] 明确取消，不遗留后台原生会话。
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
                        # 主线程完成后再读取最后一页，不丢弃尾部输出。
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
    print("原生终端：审批仍由客户端处理；Ctrl-] 取消本次运行。", file=sys.stderr, flush=True)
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
        raise RuntimeError("终端桥接未在清理期限内结束；请核实本次运行状态")
    if errors:
        raise errors[0]
    return result
