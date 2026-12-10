"""显式 PTY 模式：复用进程生命周期，原始字节不是结构化任务收据。"""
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
        raise ValueError("终端 cols/rows 必须是 1 到 1000 的整数")


class TerminalRuntime(ProcessRuntime):
    """仅由可信宿主显式选择；不创建 Shell、后台任务或权限代理。"""
    stdout_filename = "stdout.terminal"

    def __init__(self, home, *, native_runtime="claude-code", executable=None,
                 arguments=(), environment=None, rows=24, cols=80):
        if native_runtime not in {"claude-code", "codex", "opencode", "custom"}:
            raise ValueError("PTY 仅支持 claude-code/codex/opencode 或显式 custom 程序")
        if environment is not None and getattr(environment, "name", None) not in {"local", "worktree"}:
            raise NotImplementedError("PTY 目前仅支持 Local/Worktree，不转发宿主 helper 到远端或容器")
        _dimensions(cols, rows)
        if isinstance(arguments, (str, bytes)):
            raise ValueError("arguments 必须是参数列表，不能是 Shell 字符串")
        self.arguments = tuple(arguments)
        if any(not isinstance(arg, str) or "\x00" in arg for arg in self.arguments):
            raise ValueError("arguments 必须是无 NUL 的字符串参数")
        if native_runtime != "custom" and self.arguments:
            raise ValueError("原生 PTY 参数由适配器构造；额外参数仅用于宿主显式 custom 程序")
        selected = executable or {"claude-code": "claude", "codex": "codex", "opencode": "opencode"}.get(native_runtime)
        if not isinstance(selected, str) or not selected or selected.startswith("-") or "\x00" in selected:
            raise ValueError("custom 必须明确指定 executable，不能传 Shell 命令字符串")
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
            "detail": "显式 POSIX PTY；原生交互与审批保持，终端退出不证明任务成功",
        })
        return result

    def command(self, request: RuntimeRequest):
        if os.name != "posix":
            raise NotImplementedError("PTY 需要 POSIX；当前平台没有实现 ConPTY")
        if self.native_runtime == "custom":
            if request.model is not None or request.session_id is not None:
                raise NotImplementedError("custom PTY 不猜测模型或 session 恢复参数")
            # 自定义程序显式接收 -- 后的初始目标，不把目标解释成 CLI 选项。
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
        # 私有原生服务模式，避免隐式接入或修改已有的共享 OpenCode 服务。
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
            # 在新 session 内由 exec helper 取得 controlling terminal；不在多线程宿主用 preexec_fn。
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
                return b""  # Linux PTY 在最后一个 slave 关闭后返回 EIO，即 EOF。
            raise

    def _output_events(self, chunk):
        return [RuntimeEvent("terminal.output", {
            "data": base64.b64encode(chunk).decode("ascii"), "encoding": "base64",
        })]

    @staticmethod
    def _active_stream(handle):
        stream = handle.process.stdout
        if handle.done.is_set() or handle.stop.is_set() or handle.process.poll() is not None or stream is None or stream.closed:
            raise ValueError("终端 Run 已结束或正在取消，不能发送、调整或隐式重开会话")
        return stream

    def send(self, run_id, data):
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not isinstance(data, bytes) or not 1 <= len(data) <= MAX_TERMINAL_CHUNK:
            raise ValueError("终端输入必须是 1 到 65536 字节的 str/bytes")
        handle = self._get(run_id)
        with handle.io_lock:
            stream = self._active_stream(handle)
            # 单次非阻塞 write；部分写入时返回准确数目，不隐式重放或吞掉背压。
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
            raise ValueError("offset 必须是非负文件偏移")
        if type(limit) is not int or not 1 <= limit <= MAX_TERMINAL_CHUNK:
            raise ValueError("limit 必须是 1 到 65536 的整数")
        handle = self._get(run_id)
        with (handle.directory / self.stdout_filename).open("rb") as log:
            log.seek(offset)
            data = log.read(limit)
            end = log.seek(0, os.SEEK_END)
        next_offset = offset + len(data)
        return {"data": base64.b64encode(data).decode("ascii"), "encoding": "base64",
                "offset": offset, "next_offset": next_offset,
                "eof": handle.done.is_set() and next_offset >= end}
