"""端到端证据执行器：**把「跑过什么」变成可复核的证据件**。

⭐ 为什么要有它：`evidence add` 只接受人抄来的读数，抄错/抄漏都无从核对。
这里直接执行声明好的命令，把 argv、退出码、耗时、输出哈希与输出尾部一起落盘，
证据条目指向该件 ⇒ 读数由机器派生，⛔ 不需要谁手抄。

边界：
- ⛔ 不判断业务对错 —— 退出码 0 只说明「这条命令在这台机器上跑通了」；
- ⛔ 失败的命令照常登记证据，但**不覆盖任何验收项**（`accepts` 为空）；
- ⛔ 命令由调用方显式给出（`shell=False`，按 argv 执行），不允许隐式默认命令。
"""
from __future__ import annotations

import hashlib
import os
import shlex
import subprocess
import time
import uuid
from datetime import datetime, timezone

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import require_text
from AgentOS.verification.evidence import evidence as evidence_mod

SCHEMA = "agentos.e2e-run/1"
DEFAULT_TIMEOUT = 300
OUTPUT_TAIL_BYTES = 2000


def _artifact_dir(root: str) -> str:
    return os.path.join(persistence.store_root(root), "evidence", "e2e")


def run(mission, *, command, acceptance_ids=(), root: str = "", repo_root: str = "",
        cwd: str = "", timeout: int = DEFAULT_TIMEOUT, by: str = "") -> dict:
    """执行一条命令并登记证据；返回 `{ok, evidence_id, artifact, run}`。"""
    command = require_text(command, "--command")
    argv = shlex.split(command)
    if not argv:
        raise AgentOSError("--command 解析后为空")
    repo_root = os.path.abspath(repo_root or persistence.REPO_ROOT)
    accepts = evidence_mod.validate_accepts(mission, acceptance_ids)
    if timeout <= 0:
        raise AgentOSError("--timeout 必须是正整数秒")
    workdir = os.path.abspath(cwd or repo_root)
    if not os.path.isdir(workdir):
        raise AgentOSError(f"工作目录不存在：{workdir}")

    started = time.monotonic()
    try:
        completed = subprocess.run(argv, cwd=workdir, capture_output=True,
                                   timeout=timeout, check=False)
        exit_code, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        exit_code, timed_out = None, True
        stdout = exc.stdout or b""
        stderr = exc.stderr or b""
    except OSError as exc:
        raise AgentOSError(f"命令无法启动：{type(exc).__name__}: {exc}") from exc
    duration = round(time.monotonic() - started, 3)

    digest = hashlib.sha256(stdout + b"\0" + stderr).hexdigest()
    passed = exit_code == 0 and not timed_out
    record = {
        "schema": SCHEMA,
        "mission_id": mission.mission_id,
        "argv": argv,
        "command": command,
        "cwd": workdir,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "timeout_seconds": timeout,
        "duration_seconds": duration,
        "passed": passed,
        "stdout_tail": stdout[-OUTPUT_TAIL_BYTES:].decode("utf-8", "replace"),
        "stderr_tail": stderr[-OUTPUT_TAIL_BYTES:].decode("utf-8", "replace"),
        "stdout_bytes": len(stdout),
        "stderr_bytes": len(stderr),
        "output_sha256": digest,
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    directory = _artifact_dir(root)
    os.makedirs(directory, exist_ok=True)
    existing_evidence_ids = {row.get("id") for row in mission.evidence}
    while True:
        run_id = f"RUN-{uuid.uuid4().hex}"
        evidence_id = f"EV-{run_id[len('RUN-'):]}"
        if evidence_id in existing_evidence_ids:
            continue
        artifact = os.path.join(directory, f"{mission.mission_id}-{run_id}.json")
        record["run_id"] = run_id
        try:
            persistence.atomic_write_json(artifact, record, exclusive=True)
        except FileExistsError:
            continue
        break

    verdict = ("exit 0" if passed else
               ("超时" if timed_out else f"exit {exit_code}"))
    summary = (f"{command} → {verdict}; {duration}s; 证据件 {artifact}; "
               f"output_sha256={digest[:16]}")
    evidence_mod.add(mission, evidence_id=evidence_id, kind="test", ref=summary,
                     accepts=accepts if passed else (), repo_root=repo_root,
                     outcome="PASS" if passed else "FAIL")
    return {"ok": passed, "evidence_id": evidence_id, "artifact": artifact,
            "run": record}
