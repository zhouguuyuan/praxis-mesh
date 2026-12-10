"""确定性任务验收的上下文指纹；复用 workspace 内容绑定，不另建证据库。"""
from __future__ import annotations

import hashlib
import json
import platform

from AgentOS.core import identity
from AgentOS.core.errors import AgentOSError
from AgentOS.reality import workspace
from AgentOS.verification.evidence import evidence as evidence_records

SCHEMA = "agentos.acceptance-reuse/1"


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _measure(paths, repo_root: str, context) -> tuple[dict, str]:
    if isinstance(paths, (str, bytes)):
        raise AgentOSError("验收输入必须为显式文件数组")
    inputs = workspace.content_binding(repo_root, paths)
    digest = _digest({"schema": SCHEMA, "inputs": inputs,
                      "context": context, "python": platform.python_version()})
    return inputs, digest


def fingerprint(paths, repo_root: str, context=None) -> str:
    """显式文件闭包含源码、配置、依赖锁及测试；context 含契约和验证器版本。"""
    return _measure(paths, repo_root, context)[1]


def _evidence_revisions(refs, rows) -> dict:
    """证据 ID 不是修订号；同 ID 改口也必须改变完整内容绑定。"""
    by_id = {row["id"]: row for row in rows}
    if any(ref not in by_id for ref in refs):
        raise AgentOSError("验收绑定引用的证据不存在")
    return {ref: {"sha256": _digest(by_id[ref]),
                  "outcome": evidence_records.outcome_of(by_id[ref])} for ref in refs}


def bind(*, paths, repo_root: str, context, producer: str, reviewer: str,
         evidence_ids, evidence_rows, verdict: str, kind: str = "deterministic",
         require_independent: bool = True) -> dict:
    """生成由 Task/Evidence 真源持有的验收绑定；不写第二份状态或缓存账本。"""
    producer = identity.require_text(producer, "producer")
    reviewer = identity.require_text(reviewer, "reviewer")
    if not isinstance(require_independent, bool):
        raise AgentOSError("require_independent 必须为布尔值")
    if require_independent and identity.agent_matches(producer, reviewer):
        raise AgentOSError("验收复核者必须独立于产出者")
    if verdict not in ("PASS", "FAIL", "UNKNOWN"):
        raise AgentOSError("验收判决必须为 PASS / FAIL / UNKNOWN")
    refs = list(evidence_ids)
    if not refs or any(not isinstance(value, str) or not value for value in refs):
        raise AgentOSError("验收绑定必须引用已登记证据 ID")
    inputs, digest = _measure(paths, repo_root, context)
    return {"schema": SCHEMA, "input_fingerprint": digest, "source_binding": inputs,
            "context": context, "python": platform.python_version(), "kind": kind,
            "producer": producer, "reviewer": reviewer, "evidence": refs,
            "require_independent": require_independent,
            "evidence_revisions": _evidence_revisions(refs, evidence_rows),
            "verdict": verdict, "observed_at": identity.now()}


def reusable(binding: dict, *, paths, repo_root: str, context, evidence_ids,
             evidence_rows, kind: str = "deterministic",
             require_independent: bool = True) -> bool:
    """消费当前证据真源；旧 PASS 不得覆盖同 ID 的新版拒绝或改口。"""
    if (kind != "deterministic" or not isinstance(binding, dict)
            or not isinstance(require_independent, bool)):
        return False
    try:
        revisions = _evidence_revisions(binding.get("evidence") or (), evidence_rows)
        if not (
            binding.get("schema") == SCHEMA and binding.get("kind") == kind
            and binding.get("verdict") == "PASS"
            and binding.get("producer") and binding.get("reviewer")
            and binding.get("require_independent", True) is require_independent
            and (not require_independent
                 or not identity.agent_matches(binding["producer"], binding["reviewer"]))
            and binding.get("python") == platform.python_version()
            and binding.get("context") == context
            and binding.get("evidence")
            and set(binding["evidence"]).issubset(set(evidence_ids))
            and binding.get("evidence_revisions") == revisions
            and all(value["outcome"] == "PASS" for value in revisions.values())
        ):
            return False
        inputs, digest = _measure(paths, repo_root, context)
        return binding.get("source_binding") == inputs and binding.get("input_fingerprint") == digest
    except (OSError, ValueError, TypeError, KeyError, AgentOSError):
        return False
