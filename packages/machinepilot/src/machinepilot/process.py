"""有界捕获、无 shell 的子进程；不把进程隔离描述为安全沙箱。"""
import os
import signal
import subprocess
import tempfile
import threading
import time


class ProcessError(RuntimeError):
    pass


class ProcessCancelled(ProcessError):
    pass


def run_process(argv, *, input_text="", cwd=None, env=None, timeout=60, max_output_bytes=1024 * 1024, cancel_event=None):
    if not isinstance(argv, list) or not argv or not all(isinstance(x, str) and "\0" not in x for x in argv):
        raise ProcessError("命令需要非空 argv 字符串数组")
    output = [bytearray(), bytearray()]
    total = [0]
    mutex = threading.Lock()
    excessive = threading.Event()
    process_env = dict(os.environ) if env is None else dict(env)
    process_env.update(LC_ALL="C.UTF-8", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    with tempfile.TemporaryFile() as source:
        source.write(input_text.encode("utf-8"))
        source.seek(0)
        try:
            proc = subprocess.Popen(argv, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    cwd=cwd, env=process_env, start_new_session=True)
        except OSError as error:
            raise ProcessError(f"无法启动 {argv[0]}：{error}") from error
        def kill_group():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        def drain(pipe, index):
            try:
                while chunk := pipe.read(65536):
                    with mutex:
                        available = max(0, max_output_bytes - total[0])
                        output[index].extend(chunk[:available])
                        total[0] += len(chunk)
                        if total[0] > max_output_bytes:
                            excessive.set()
                            kill_group()
            finally:
                pipe.close()
        threads = [threading.Thread(target=drain, args=(pipe, index), daemon=True)
                   for index, pipe in enumerate((proc.stdout, proc.stderr))]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + timeout
        try:
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    raise ProcessCancelled("用户取消任务；已终止整个进程组")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                try:
                    proc.wait(timeout=min(0.2, remaining))
                except subprocess.TimeoutExpired:
                    continue
            for thread in threads:
                thread.join(timeout=max(0, deadline - time.monotonic()))
            if any(thread.is_alive() for thread in threads):
                raise subprocess.TimeoutExpired(argv, timeout)
        except BaseException as error:
            kill_group()
            proc.wait()
            for thread in threads:
                thread.join(timeout=2)
            if isinstance(error, subprocess.TimeoutExpired):
                raise ProcessError(f"命令超时（{timeout}秒）；已终止进程组：{argv[0]}") from error
            raise
        finally:
            # 父进程正常退出也不能留下无输出的后台子进程。
            kill_group()
        if excessive.is_set():
            raise ProcessError(f"命令输出超过 {max_output_bytes} 字节；已终止进程组")
        return {"returncode": proc.returncode, "stdout": output[0].decode("utf-8", errors="replace"),
                "stderr": output[1].decode("utf-8", errors="replace"), "truncated": False}
