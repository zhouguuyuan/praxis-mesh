"""显式会话绑定的有界 Stop 适配；不安装默认 Hook，不拥有任务状态。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import sys
from pathlib import Path

from AgentOS.core import identity, persistence, transactions
from AgentOS.core.errors import AgentOSError
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.missions.planning import planner
from AgentOS.reality import workspace
from AgentOS.verification.acceptance import acceptance
from AgentOS.verification.evidence import evidence as evidence_mod

SCHEMA = "agentos.execution-stop/1"


def _control_path(root: str, session_id: str) -> str:
    value = identity.require_text(session_id, "session_id")
    key = hashlib.sha256(value.encode()).hexdigest()
    return os.path.join(persistence.store_root(root), "state", "execution-stop", key + ".json")


def bind(*, root: str, repo_root: str, mission_id: str, session_id: str,
         max_continuations: int = 2) -> dict:
    """仅保存会话控制计数与 Mission 引用，不复制任务表；重复 bind 不重置预算。"""
    if (not isinstance(max_continuations, int) or isinstance(max_continuations, bool)
            or not 1 <= max_continuations <= 3):
        raise AgentOSError("Stop 继续执行预算必须为 1..3")
    mission = Mission.load(root, mission_id)
    repo_root = str(Path(repo_root).resolve(strict=True))
    path = _control_path(root, session_id)

    def initialize(row):
        if row:
            if (row.get("mission_id"), row.get("repo_root")) != (mission_id, repo_root):
                raise AgentOSError("一个会话只能绑定一个执行作用域；新作用域请用新会话")
            return
        row.update({"schema": SCHEMA, "mission_id": mission.mission_id,
                    "repo_root": repo_root, "session_id": session_id,
                    "max_continuations": max_continuations, "continuations": 0,
                    "no_progress": 0, "last_progress": "", "outcome": "ACTIVE"})

    row, _ = transactions.update(path, initialize, default={})
    return row


def settings(*, python: str, root: str, repo_root: str) -> dict:
    """供显式 --settings 使用的补丁；不写项目配置、不修改权限模式。"""
    argv = [python, "-m", "AgentOS.integrations.claude_code.execution_hooks",
            "--root", root, "--repo-root", repo_root]
    return {"hooks": {"Stop": [{"hooks": [{"type": "command",
            "command": shlex.join(argv), "timeout": 10}]}]}}


def _snapshot(mission, root: str, repo_root: str) -> tuple[list[dict], str]:
    view = planner.plan(mission, root=root)
    ready = [*view["ready"], *view["needs_owner"]]
    # 尝试数、报告和反馈不计进度；证据只计 Mission 实际登记的记录。
    valid_evidence = [row for row in mission.data.get("evidence", [])
                      if evidence_mod.outcome_of(row) == "PASS"
                      and not acceptance.evidence_revision_gaps([row], repo_root)]
    valid_ids = {row["id"] for row in valid_evidence}
    tasks = []
    for row in mission.data.get("tasks", []):
        paths = (row.get("execution") or {}).get("input_paths")
        binding = workspace.content_binding(repo_root, paths) if paths else None
        tasks.append({"id": row["task_id"], "status": row.get("status"),
                      "source_binding": binding,
                      "evidence": sorted(set(row.get("evidence", [])) & valid_ids)})
    actual = {"tasks": tasks, "evidence": valid_evidence}
    digest = hashlib.sha256(json.dumps(actual, sort_keys=True,
                            ensure_ascii=False).encode()).hexdigest()
    return ready, digest


def handle_event(payload: dict, *, root: str, repo_root: str) -> dict:
    """返回原生 Stop JSON；异常只保存未完成，不把日常会话永远锁住。"""
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "Stop":
        return {"systemMessage": "非 Stop 事件；执行作用域未变更"}
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip():
        return {"systemMessage": "Stop 未归属会话；未改变任务状态"}
    path = _control_path(root, session_id)
    if not os.path.isfile(path):
        return {}  # 未显式绑定的日常会话永不拦截。

    def check(row):
        if (row.get("schema") != SCHEMA or row.get("session_id") != session_id
                or row.get("repo_root") != str(Path(repo_root).resolve())):
            raise AgentOSError("Stop 作用域不匹配；不得扫描或拦截其他项目")
        try:
            mission = Mission.load(root, row["mission_id"])
            ready, progress = _snapshot(mission, root, repo_root)
        except (AgentOSError, OSError, ValueError, TypeError, KeyError) as exc:
            row.update(outcome="REPORTED_INCOMPLETE", blocker=f"{type(exc).__name__}: {exc}")
            return {"systemMessage": "REPORTED_INCOMPLETE：任务状态不可读取，保留现场后恢复"}
        if not ready:
            done = all(task.get("status") == "DONE" for task in mission.data.get("tasks", []))
            row.update(outcome="NO_READY_TASKS", last_progress=progress)
            return {"systemMessage": ("无就绪任务；任务记录已保存，等待批准/事件或依赖。"
                                     if not done else "当前任务队列已无可执行项；最终验收仍以独立证据为准。")}
        same = row.get("last_progress") == progress
        row["no_progress"] = row.get("no_progress", 0) + 1 if same else 0
        row["last_progress"] = progress
        reason = ""
        if payload.get("stop_hook_active") is True:
            reason = "原生 Stop 已触发继续执行，禁止递归拦截"
        elif row["no_progress"] >= 2:
            reason = "连续两轮无实际进度，需改变修复策略而非重复会话"
        elif row.get("continuations", 0) >= row["max_continuations"]:
            reason = "当前会话继续执行预算耗尽"
        if reason:
            row.update(outcome="REPORTED_INCOMPLETE", blocker=reason)
            return {"systemMessage": f"REPORTED_INCOMPLETE：{reason}；未将任务标成完成。"}
        row["continuations"] += 1
        row["outcome"] = "CONTINUE"
        goals = "；".join(f"{item['task']}: {item['goal']}" for item in ready[:3])
        return {"decision": "block", "reason": (
            f"显式执行作用域尚有 {len(ready)} 个就绪任务：{goals}。"
            "执行一个可行修复并独立验收，再推进后继；遇到真实权限拒绝则记录等待，不得绕过。")}

    try:
        _, result = transactions.update(path, check)
        return result
    except (OSError, ValueError, TypeError, KeyError, AgentOSError) as exc:
        return {"systemMessage": f"REPORTED_INCOMPLETE：Stop 控制记录异常：{type(exc).__name__}: {exc}"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--repo-root", required=True)
    args = parser.parse_args(argv)
    try:
        payload = json.load(sys.stdin)
    except (ValueError, UnicodeError):
        payload = {}
    print(json.dumps(handle_event(payload, root=args.root, repo_root=args.repo_root),
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
