"""Linux 本机后代树的所有权看护；不是 OS 沙箱，也不清理历史 PID。

宿主只持有 lifetime pipe 的写端。worker 在启动 native 前成为 subreaper，
以当前 PPID 树和 pidfd 清理后代，包括新 session 与 double-fork 的正常用法。
native_exit_code 仅来自 direct child 的 Popen.wait/poll，不抢其退出状态。
参考：man7.org/linux/man-pages/man2/pidfd_send_signal.2.html；
www.man7.org/linux/man-pages/man2/PR_SET_CHILD_SUBREAPER.2const.html。
GitHub gadievron/raptor 的 death-pipe sibling-fd 回归说明了写端不可继承的原因。
本模块独立通过 python -I 执行，只依赖标准库，不导入项目或用户配置。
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
        raise NotImplementedError("owner watchdog 需要 Linux pidfd_open/pidfd_send_signal")
    # 不能仅凭 Python 有同名函数便声称当前内核/权限支持。
    fd = os.pidfd_open(os.getpid())
    try:
        signal.pidfd_send_signal(fd, 0)
    finally:
        os.close(fd)


def spawn_owned(command, cwd, stdin, *, directory, run_id, env=None) -> subprocess.Popen:
    """启动当前宿主持有的 supervisor；不启用任何其他 Runtime 路径。"""
    _supported()
    if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", run_id):
        raise ValueError("owner run_id 无效")
    command = [os.fspath(item) for item in command]
    if not command:
        raise ValueError("owner command 不能为空")
    directory = Path(directory).absolute()
    if directory.is_symlink():
        raise ValueError("owner 事实目录不能是符号链接")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_mode & 0o077:
        raise ValueError("owner 事实目录必须是私有目录（0700）")
    facts = directory / "owner.json"
    initial = _facts(run_id)
    fd = os.open(facts, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(initial, stream)
    read_fd, write_fd = os.pipe()  # Python 创建的两端均为 close-on-exec。
    try:
        process = subprocess.Popen(
            [sys.executable, "-I", str(Path(__file__).resolve()),
             "--lifetime-fd", str(read_fd), "--directory", str(directory),
             "--run-id", run_id, "--", *command],
            cwd=cwd, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True, close_fds=True, pass_fds=(read_fd,), env=env,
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
    """幂等关闭当前宿主的写端；不按 PID 终止任何进程。"""
    with _CLOSE_LOCK:
        fd = getattr(process, "_praxismesh_owner_fd", None)
        if fd is not None:
            process._praxismesh_owner_fd = None
            os.close(fd)


def read_owned(process) -> dict:
    """有界读取此 Popen 绑定的受信事实，不能把 wrapper 码代作 native 码。"""
    path = getattr(process, "_praxismesh_owner_facts", None)
    run_id = getattr(process, "_praxismesh_owner_run_id", None)
    if path is None or run_id is None:
        raise ValueError("Popen 未绑定 owner 事实")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("owner 事实必须是当前用户的私有普通文件")
        data = stream.read(_MAX_FACT_BYTES + 1)
    if len(data) > _MAX_FACT_BYTES:
        raise ValueError("owner 事实超过 16 KiB")
    value = json.loads(data)
    if not isinstance(value, dict) or value.get("schema") != _SCHEMA or value.get("run_id") != run_id:
        raise ValueError("owner 事实 schema/run_id 不匹配")
    code = value.get("native_exit_code")
    if code is not None and type(code) is not int:
        raise ValueError("native_exit_code 必须是真实整数或 None")
    if value.get("cleanup") not in ("unknown", "confirmed") or type(value.get("owner_lost")) is not bool:
        raise ValueError("owner 清理事实无效")
    for key in ("native_pid", "supervisor_pid"):
        item = value.get(key)
        if item is not None and (type(item) is not int or item <= 0):
            raise ValueError(f"owner {key} 无效")
    if value.get("supervisor_pid") not in (None, process.pid):
        raise ValueError("owner 事实不属于此 supervisor")
    if value["cleanup"] == "confirmed" and (
        code is None or value.get("native_pid") is None or value.get("supervisor_pid") != process.pid
        or value.get("scope") != "process_tree"
    ):
        raise ValueError("owner 清理确认缺少真实 native 退出事实")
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
    """仅 worker 设置；不能改变宿主进程的子进程收养策略。"""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    libc.prctl.restype = ctypes.c_int
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        error = ctypes.get_errno()
        raise OSError(error, f"无法启用 owner subreaper: {os.strerror(error)}")


def _identity(pid: int):
    """返回 state/ppid/pgid/sid/starttime；comm 可包含空格和括号。"""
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
    """信号发送前重新沿当前 PPID 链验证，不凭历史 PID/组号判归属。"""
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
    # worker 只在主线程创建 native；孤儿也由该线程收养。读取失败须 unknown。
    return [int(value) for value in Path(f"/proc/{root}/task/{root}/children").read_text().split()]


def _reap_adopted(child: subprocess.Popen, root: int) -> None:
    for pid in _children(root):
        if pid == child.pid:
            continue  # direct child 的真实退出状态只准由其 Popen 回收。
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
        # subreaper 持续存活，direct child 已回收，内核证实没有任何直接子进程，
        # 才能确认没有尚存的后代；新 SID、double-fork 不能绕过此归属链。
        if code is not None and not _children(root):
            return code
        now = time.monotonic()
        if now >= deadline:
            raise TimeoutError("owner 后代树仍有未回收成员，清理未确认")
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
            raise RuntimeError("owner worker 必须是独立 session/process group leader")
        if not stat.S_ISFIFO(os.fstat(lifetime_fd).st_mode):
            raise ValueError("owner lifetime 必须是 pipe")
        os.set_blocking(lifetime_fd, False)
        _subreaper()  # 必须早于 native 创建，避免其 double-fork 孤儿先交给其他父进程。
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        # stdin/stdout/stderr 原样继承；lifetime R 与其他 FD 不传给真正 native。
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
            facts["error"] = f"owner 事实持久化失败: {type(exc).__name__}: {exc}"[:2048]
            print(facts["error"], file=sys.stderr)
        os.close(lifetime_fd)
    code = facts["native_exit_code"]
    if code is None or (code == 0 and (facts.get("error") or facts["cleanup"] != "confirmed")):
        return 70
    if code < 0:
        signum = -code
        signal.signal(signum, signal.SIG_DFL) if signum not in (signal.SIGKILL, signal.SIGSTOP) else None
        os.kill(os.getpid(), signum)
        return 70  # 信号未终止本进程时，不能伪报 native 成功。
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
        parser.error("native command 不能为空")
    return _worker(args.directory, args.run_id, args.lifetime_fd, command)


if __name__ == "__main__":
    raise SystemExit(main())
