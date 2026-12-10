"""Skill 行为评估：**正例要绿、反例必须真的红**。

⭐ 用户设计 §5.2：只有正例的 Skill 评估证明不了它会失败。所以门禁是：
- positive 夹具按声明 exit 0；
- negative 夹具按声明 **非 0**（若它自己 exit 0 ⇒ 该夹具是恒绿子句，评估 FAIL）；
- 记录绑定源码版本；版本变了 ⇒ 由 `skill_registry.staleness` 报 `REVALIDATION_REQUIRED`。

⛔ 评估结果写到 `.agentos/environment/validation/`，**不进 Mission evidence**，
也不改任何部署配置。它证明的是「这台机器、这一版代码上命令的行为」。
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import time
from datetime import datetime, timezone

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.reality import workspace

SCHEMA = "agentos.skill-validation/1"
DEFAULT_TIMEOUT = 120


def _run(command: str, cwd: str, timeout: int) -> dict:
    argv = shlex.split(command)
    if not argv:
        raise AgentOSError(f"夹具命令为空：{command!r}")
    started = time.monotonic()
    try:
        completed = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=timeout,
                                   check=False)
        code, timed_out = completed.returncode, False
        stderr = completed.stderr[-500:].decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        code, timed_out, stderr = None, True, "timeout"
    except OSError as exc:
        return {"command": command, "argv": argv, "exit_code": None, "timed_out": False,
                "duration_seconds": 0.0, "error": f"{type(exc).__name__}: {exc}"}
    return {"command": command, "argv": argv, "exit_code": code, "timed_out": timed_out,
            "duration_seconds": round(time.monotonic() - started, 3),
            "stderr_tail": stderr}


def evaluate(skill: dict, project_root: str, store_root: str = "",
             *, timeout: int = DEFAULT_TIMEOUT) -> dict:
    """跑一条 Skill 的正/负夹具并落盘；返回 `{status, fixtures, path}`。"""
    name = str(skill.get("name") or "").strip()
    if not name:
        raise AgentOSError("Skill 缺 name，无法评估")
    fixtures = skill.get("fixtures") or {}
    project_root = os.path.abspath(project_root)
    results = []
    for kind in ("positive", "negative"):
        spec = fixtures.get(kind) or {}
        command = str(spec.get("command") or "").strip()
        expected_zero = spec.get("expect_exit_zero")
        if not command or not isinstance(expected_zero, bool):
            results.append({"fixture": kind, "status": "MISSING",
                            "reason": "夹具缺 command 或 expect_exit_zero"})
            continue
        run = _run(command, project_root, timeout)
        if run.get("error"):
            results.append({"fixture": kind, "status": "ERROR", "run": run})
            continue
        observed_zero = run["exit_code"] == 0 and not run["timed_out"]
        ok = observed_zero == expected_zero
        reason = ""
        if not ok and kind == "negative" and observed_zero:
            reason = "negative 夹具自身 exit 0 ⇒ 它是恒绿子句，证明不了门禁会变红"
        elif not ok:
            reason = f"期望 exit_zero={expected_zero}，实际 exit={run['exit_code']} timed_out={run['timed_out']}"
        results.append({"fixture": kind, "status": "PASS" if ok else "FAIL",
                        "reason": reason, "run": run})
    status = "PASS" if results and all(row["status"] == "PASS" for row in results) else "FAIL"
    record = {
        "schema": SCHEMA, "capability": name,
        "skill_id": skill.get("skill_id", ""),
        "status": status, "fixtures": results,
        "source_revision": workspace.revision(project_root),
        "source_clean": workspace.is_clean(project_root),
        "observed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "boundary": "只证明本机这一版上的命令行为；⛔ 不证明客户端已加载该 Skill。",
    }
    path = ""
    if store_root:
        directory = os.path.join(persistence.store_root(store_root), "environment", "validation")
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"{name}.json")
        persistence.atomic_write_json(path, record)
    return {"status": status, "fixtures": results, "path": path, "record": record}


def evaluate_all(project_root: str, store_root: str = "", *, timeout: int = DEFAULT_TIMEOUT) -> dict:
    """逐个评估 canonical 登记里的 Skill；⛔ 不因单个失败中断其余。"""
    from AgentOS.environment.skills import skill_registry

    rows = []
    for skill in skill_registry.specs():
        try:
            result = evaluate(skill, project_root, store_root, timeout=timeout)
        except AgentOSError as exc:
            result = {"status": "ERROR", "reason": str(exc), "path": ""}
        rows.append({"name": skill.get("name"), "status": result["status"],
                     "path": result.get("path", ""),
                     "reason": result.get("reason", "")})
    failed = [row for row in rows if row["status"] != "PASS"]
    return {"schema": "agentos.skill-validation-batch/1",
            "results": rows,
            "counts": {"skills": len(rows), "passed": len(rows) - len(failed),
                       "failed": len(failed)},
            "status": "ALL_PASS" if rows and not failed else "GAPS"}
