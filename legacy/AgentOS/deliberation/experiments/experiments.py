"""隔离实验：**探索性读数，⛔ 不是验收证据**。

⭐ 用户设计 §3.4：`experiments/` 用来在隔离环境里回答「这个方案会不会更好」。
它与 `verification/e2e/` 的区别不是「谁跑命令」，而是**读数算什么**：
实验回答假设，验收回答交付。所以实验记录**不登记 Mission evidence、不覆盖验收项**，
只绑定当时的源码版本与工作区状态，供决策引用。

边界：
- ⛔ 只按显式 argv 执行（`shell=False`），⛔ 不猜默认命令；
- 失败/超时照常留痕（负读数也是读数）；
- 产物写入 `.agentos/experiments/`，与不可变证据同层但分目录。
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import re
import shlex
import subprocess
import time
from datetime import datetime, timezone

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.deliberation.proposals import proposals as proposal_mod
from AgentOS.reality import workspace

SCHEMA = "agentos.experiment/1"
DEFAULT_TIMEOUT = 120
OUTPUT_TAIL_BYTES = 2000
_ID = re.compile(r"^AGOS-EXP-[0-9]{4}$")


def _directory(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "experiments")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, experiment_id: str) -> str:
    if not isinstance(experiment_id, str) or not _ID.fullmatch(experiment_id):
        raise AgentOSError(f"实验 id 形如 AGOS-EXP-0001，收到 {experiment_id!r}")
    return os.path.join(_directory(root), f"{experiment_id}.json")


def _next_id(root: str) -> str:
    directory = _directory(root)
    with open(os.path.join(directory, ".ids.lock"), "a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            serials = [int(name[-9:-5]) for name in os.listdir(directory)
                       if re.fullmatch(r"AGOS-EXP-[0-9]{4}\.json", name)]
            # ⛔ ID 永不复用：删掉最后一条记录也不得让编号回退（高水位单调）。
            serial = max([persistence.id_highwater(directory), *serials]) + 1
            if serial > 9999:
                raise AgentOSError("AGOS-EXP 编号已用尽；需登记新的 ID 命名空间容量")
            persistence.set_id_highwater(directory, serial)
            return identity.make_id("EXP", serial)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def run(*, question: str, command: str, root: str = "", repo_root: str = "",
        proposal_id: str = "", cwd: str = "", timeout: int = DEFAULT_TIMEOUT,
        env: dict | None = None, by: str = "") -> dict:
    """执行一次隔离实验并落盘；返回 `{experiment_id, path, record}`。"""
    question = identity.require_text(question, "--question")
    command = identity.require_text(command, "--command")
    argv = shlex.split(command)
    if not argv:
        raise AgentOSError("--command 解析后为空")
    if timeout <= 0:
        raise AgentOSError("--timeout 必须是正整数秒")
    if proposal_id:
        proposal_mod.get(proposal_id, root)            # 不存在则抛；⛔ 不写悬空引用
    repo_root = os.path.abspath(repo_root or persistence.REPO_ROOT)
    workdir = os.path.abspath(cwd or repo_root)
    if not os.path.isdir(workdir):
        raise AgentOSError(f"工作目录不存在：{workdir}")
    run_env = dict(os.environ)
    run_env.update({str(k): str(v) for k, v in (env or {}).items()})

    started = time.monotonic()
    try:
        completed = subprocess.run(argv, cwd=workdir, capture_output=True,
                                   timeout=timeout, check=False, env=run_env)
        exit_code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        exit_code, timed_out = None, True
        stdout, stderr = exc.stdout or b"", exc.stderr or b""
    except OSError as exc:
        raise AgentOSError(f"实验命令无法启动：{type(exc).__name__}: {exc}") from exc
    duration = round(time.monotonic() - started, 3)
    digest = hashlib.sha256(stdout + b"\0" + stderr).hexdigest()

    experiment_id = _next_id(root)
    record = {
        "schema": SCHEMA,
        "experiment_id": experiment_id,
        "question": question,
        "proposal_id": proposal_id,
        "argv": argv,
        "command": command,
        "cwd": workdir,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "timeout_seconds": timeout,
        "duration_seconds": duration,
        "passed": exit_code == 0 and not timed_out,
        "stdout_tail": stdout[-OUTPUT_TAIL_BYTES:].decode("utf-8", "replace"),
        "stderr_tail": stderr[-OUTPUT_TAIL_BYTES:].decode("utf-8", "replace"),
        "output_sha256": digest,
        "source_revision": workspace.revision(repo_root),
        "source_clean": workspace.is_clean(repo_root),
        "evidence_class": "EXPERIMENT",
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "by": by,
        "boundary": "实验读数不得当作验收证据，也不得覆盖任何验收项。",
    }
    path = _path(root, experiment_id)
    persistence.atomic_write_json(path, record)
    return {"experiment_id": experiment_id, "path": path, "record": record}


def get(experiment_id: str, root: str = "") -> dict:
    return persistence.read_json(_path(root, experiment_id))


def list_experiments(root: str = "") -> list[dict]:
    directory = _directory(root)
    return [persistence.read_json(os.path.join(directory, name))
            for name in sorted(os.listdir(directory))
            if re.fullmatch(r"AGOS-EXP-[0-9]{4}\.json", name)]
