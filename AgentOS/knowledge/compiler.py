"""把已有任务成果路由到原权威文档；候选、正文发布和索引消费分别报告。"""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from AgentOS.core.errors import AgentOSError
from AgentOS.knowledge import project, writeback


def work_events(result: dict) -> list[dict]:
    """提取结果中的引用，不把 Agent 自报的命令提升为实际执行证明。"""
    events = []
    for field, kind in (("modified_files", "CODE_CHANGED"),
                        ("verification_commands", "TEST_REPORTED"),
                        ("evidence_paths", "ARTIFACT_REFERENCED")):
        values = result.get(field, [])
        if not isinstance(values, list) or len(values) > 256 or any(
                not isinstance(value, str) for value in values):
            raise AgentOSError(f"{field} 必须是至多256个字符串的数组")
        events.extend({"task_ref": result.get("task_id"), "event_type": kind,
                       "artifact_ref": value, "evidence_status": "REPORTED"}
                      for value in dict.fromkeys(values))
    return events


def compile_result(repo_root: str | Path, result: dict, *, task_ref: str) -> dict:
    """从原任务结果产生只读候选；原结果、正文及任务状态均不在此修改。"""
    if not isinstance(result, dict):
        raise AgentOSError("result 必须是原 TaskResult 对象")
    task_id = result.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip() or not isinstance(task_ref, str):
        raise AgentOSError("编译必须绑定真实 task_id/task_ref")
    if not (task_ref == f"task:{task_id}" or (
        task_ref.startswith("mission:") and task_ref.rpartition(":task:")[2] == task_id
        and task_ref.partition(":task:")[0] != "mission:"
    )):
        raise AgentOSError("task_ref 与原 TaskResult.task_id 不一致")
    events = [{**event, "task_ref": task_ref} for event in work_events(result)]
    validation = writeback.validate_changes(repo_root, result.get("knowledge_changes"))
    output = {"status": validation["status"], "source_task_ref": task_ref,
              "events": events, "deltas": [], "problems": [],
              "published": False, "content_verified": False}
    if validation["status"] in ("UNKNOWN", "NO_DURABLE_CHANGE"):
        output["problems"] = validation["problems"]
        return output
    seen = set()
    for declared, validated in zip(result["knowledge_changes"], validation["changes"], strict=True):
        delta = deepcopy(declared)
        source = delta.get("source_task_ref")
        problems = list(validated["problems"])
        if source is not None and source not in (task_ref, f"task:{task_id}"):
            problems.append({"kind": "SOURCE_TASK_MISMATCH", "ref": source,
                             "expected_ref": task_ref})
        else:
            delta["source_task_ref"] = task_ref
        key = json.dumps(delta, sort_keys=True, ensure_ascii=False)
        if key in seen:
            continue
        seen.add(key)
        if problems:
            candidate = {"status": "UNRESOLVED", "change": delta,
                         "problems": problems, "published": False}
        elif "statement" not in delta:
            candidate = {"status": "DECLARATION_ONLY", "change": delta,
                         "problems": [], "published": False}
        elif delta["operation"] in ("reference", "unchanged"):
            # 引用观测证据不应被改写为另一个 canonical 文档的更新。
            candidate = {"status": "REFERENCE_ONLY", "change": delta,
                         "problems": [], "published": False}
        else:
            candidate = prepare(repo_root, delta)
        candidate["content_verified"] = False
        output["deltas"].append(candidate)
        output["problems"].extend(candidate.get("problems", []))
    if output["problems"]:
        output["status"] = "UNRESOLVED"
    elif any(row["status"] in ("PREPARED", "REFERENCE_ONLY") for row in output["deltas"]):
        output["status"] = "COMPILED"
    else:
        output["status"] = "DECLARATIONS_ONLY"
    return output


def prepare(repo_root: str | Path, delta: dict) -> dict:
    """只生成定向候选，不写正文、不采用研究结论，也不申请任务权限。"""
    if not isinstance(delta, dict):
        raise AgentOSError("知识增量必须是对象")
    for key in ("subject_ref", "fact_type", "scope", "statement"):
        if not isinstance(delta.get(key), str) or not delta[key].strip():
            raise AgentOSError(f"知识增量缺少 {key}")
    writeback.validate_delta_metadata(delta)
    current = project.lookup_project_knowledge(repo_root, delta["subject_ref"], delta["scope"])
    options = [row for row in current["authorities"]
               if row["fact_type"] == delta["fact_type"]]
    target = delta.get("target_ref")
    if target:
        options = [row for row in options if row["target_ref"] == target]
    if current["conflicts"] or len(options) != 1:
        return {"status": "CONFLICT" if current["conflicts"] else "UNRESOLVED",
                "delta": delta, "problems": current["conflicts"] or
                [{"kind": "AUTHORITY_TARGET_UNRESOLVED"}], "published": False}
    target = options[0]["target_ref"]
    change = {key: delta[key] for key in ("subject_ref", "fact_type", "scope")}
    change.update(operation=delta.get("operation", "update"), target_ref=target,
                  evidence_refs=delta.get("evidence_refs", []))
    change.update({key: delta[key] for key in (
        "statement", "source_task_ref", "expected_revision", "result_revision",
        "recorded_at", "valid_from", "valid_to") if key in delta})
    validation = writeback.validate_changes(repo_root, [change])
    if validation["status"] != "REFERENCES_VALID":
        return {"status": "UNRESOLVED", "delta": delta,
                "problems": validation["problems"], "published": False}
    if "::" in target or "#" in target:
        return {"status": "REFERENCE_ONLY", "change": change,
                "problems": [{"kind": "CODE_OR_FRAGMENT_REQUIRES_NORMAL_EDIT"}],
                "published": False}
    revision = writeback.document_revision(repo_root, target)
    return {"status": "PREPARED", "change": {**change, "statement": delta["statement"]},
            "target_ref": target, "current_revision": revision,
            "expected_revision": delta.get("expected_revision", revision),
            "published": False, "boundary": "候选不是正式发布或科学采用。"}


def refresh(repo_root: str | Path, root: str = "", *, paths=None) -> dict:
    """索引异常不撤销已经成功保存的正文；下次按真实版本恢复。"""
    import sqlite3

    from AgentOS.knowledge.retrieval import index

    try:
        return index.sync(repo_root, root, paths=paths)
    except (OSError, ValueError, sqlite3.Error, AgentOSError) as exc:
        return {"status": "UNAVAILABLE", "pending_paths": list(paths or []),
                "problems": [{"kind": "INDEX_REFRESH_FAILED", "detail": str(exc)}]}


def apply(*, repo_root: str | Path, root: str, mission_id: str,
          task_id: str, owner: str, token: str, delta: dict) -> dict:
    """复用当前任务的租约与写域；相同正文结果可幂等恢复，不伪造执行记录。"""
    from AgentOS.integrations.claude_code.mission_execution import update_task_document

    candidate = prepare(repo_root, delta)
    if candidate["status"] != "PREPARED":
        return candidate
    if candidate["change"]["operation"] != "update":
        raise AgentOSError("reference/unchanged 不执行正文更新")
    old, new = delta.get("old_string"), delta.get("new_string")
    if not isinstance(old, str) or not old or not isinstance(new, str) or old == new:
        raise AgentOSError("发布需要真实且不同的 old_string/new_string")
    target = candidate["target_ref"]
    expected = delta.get("expected_revision")
    if not isinstance(expected, str) or len(expected) != 64:
        raise AgentOSError("发布必须提供实际读取基准 expected_revision")
    change = {"target_ref": target, "expected_revision": expected,
              "old_string": old, "new_string": new}
    # 幂等恢复也由原任务意图/收据校验，不由候选自行认证。
    receipt = update_task_document(root=root, mission_id=mission_id, task_id=task_id,
        owner=owner, repo_root=str(repo_root), token=token, change=change)
    if receipt["status"] not in ("UPDATED", "ALREADY_APPLIED"):
        return {**candidate, "status": receipt["status"], "document": receipt}
    return {"status": receipt["status"], "change": candidate["change"],
            "document": receipt, "index": refresh(repo_root, root, paths=[target]),
            "published": True, "task_result_published": False,
            "boundary": "正文已保存；任务结果仍须按实际验证另行发布。"}
