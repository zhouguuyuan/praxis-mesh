"""把指令来源冲突审查接入既有 Dissent 与 Proposal，不自动裁决语义。"""
from __future__ import annotations

from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import require_text
from AgentOS.deliberation.challenges import dissent
from AgentOS.deliberation.proposals import proposals
from AgentOS.environment.instructions import instruction_registry


def propose(mission, *, project_root: str, store_root: str, source_ids,
            dissent_id: str, claim: str, hypothesis: str, alternatives, impact,
            evidence: str, severity: str = "blocking", by: str = "") -> dict:
    """创建来源可追溯的 Dissent 和 Decision Proposal；不推断语义冲突。"""
    dissent_id = require_text(dissent_id, "--id")
    source_ids = [require_text(source_id, "--source") for source_id in source_ids]
    if len(source_ids) < 2 or len(set(source_ids)) != len(source_ids):
        raise AgentOSError("来源冲突审查需要至少两个互不重复的 --source")
    if any(row.get("dissent_id") == dissent_id for row in mission.dissents):
        raise AgentOSError(f"异议 id {dissent_id} 已存在（⛔ 不静默覆盖）")

    atoms = {row["source_id"]: row for row in
             instruction_registry.scan(project_root)["atoms"]}
    missing = [source_id for source_id in source_ids if source_id not in atoms]
    if missing:
        raise AgentOSError(f"当前指令清单中不存在来源：{', '.join(missing)}")
    sources = [atoms[source_id] for source_id in source_ids]
    target = "instruction-sources:" + ",".join(source_ids)
    citations = "\n".join(
        f"{row['source_id']} {row['path']}:{row['line_start']}-{row['line_end']} "
        f"sha256={row['content_sha256']}"
        for row in sources)
    source_evidence = f"{require_text(evidence, '--evidence')}\n来源依据：\n{citations}"
    source_refs = [{"source_id": row["source_id"], "path": row["path"],
                    "line_start": row["line_start"], "line_end": row["line_end"],
                    "sha256": row["content_sha256"]} for row in sources]
    options = [require_text(option, "--alternative") for option in alternatives or ()]
    if len(options) < 2:
        raise AgentOSError("来源冲突提案必须至少给出两个 --alternative")

    proposal = proposals.propose(
        problem=claim, hypothesis=hypothesis, target=target,
        alternatives=options, impact=impact, evidence=source_evidence,
        mission_id=mission.mission_id, root=store_root, by=by)
    try:
        dissent_row = dissent.add(mission, dissent_id=dissent_id, target=target, claim=claim,
                                  evidence=source_evidence, alternative="；".join(options),
                                  severity=severity, by=by)
        dissent_row["proposal_id"] = proposal["proposal_id"]
        dissent_row["source_refs"] = source_refs
        mission.save(store_root)
    except Exception:
        proposals.reject(proposal["proposal_id"],
                         reason="来源异议未能写入 Mission；该提案未形成有效审查",
                         root=store_root, by=by)
        raise

    return {"dissent_id": dissent_id, "proposal_id": proposal["proposal_id"],
            "target": target,
            "relation_hint": ("EXACT_DUPLICATE_CANDIDATE"
                              if len({row["content_sha256"] for row in sources}) == 1
                              else "MANUAL_SEMANTIC_REVIEW_REQUIRED"),
            "semantic_conflict_decided": False,
            "source_refs": source_refs}


def _require_terminal_proposal(mission, dissent_row: dict, store_root: str) -> None:
    proposal_id = dissent_row.get("proposal_id")
    seen = set()
    while proposal_id:
        if proposal_id in seen:
            raise AgentOSError(
                f"来源异议 {dissent_row['dissent_id']} 的提案取代链有循环；修复 superseded_by 后再处置")
        seen.add(proposal_id)
        proposal = proposals.get(proposal_id, store_root)
        if (proposal.get("mission_id") != mission.mission_id
                or proposal.get("target") != dissent_row.get("target")):
            raise AgentOSError(
                f"来源异议 {dissent_row['dissent_id']} 的提案链已指向其他 Mission/target；"
                "关联到同一来源目标的提案后再处置")
        status = proposal.get("status")
        if status in ("ACCEPTED", "REJECTED"):
            return
        if status != "SUPERSEDED":
            raise AgentOSError(
                f"来源异议关联的提案 {proposal_id} 尚未形成正式处置：{status}")
        replacement_id = proposal.get("superseded_by")
        if not replacement_id:
            raise AgentOSError(
                f"来源异议关联的提案 {proposal_id} 标为 SUPERSEDED 但没有替代提案；"
                "补齐 superseded_by 后再处置")
        proposal_id = replacement_id


def resolve(mission, *, dissent_id: str, resolution: str, store_root: str,
            project_root: str, by: str = "") -> dict:
    row = next((item for item in mission.dissents
                if item.get("dissent_id") == dissent_id), None)
    if row is None:
        raise AgentOSError(f"异议 {dissent_id!r} 不存在")
    _require_terminal_proposal(mission, row, store_root)
    if row.get("source_refs"):
        current = {atom["source_id"]: atom for atom in
                   instruction_registry.scan(project_root)["atoms"]}
        stale = [ref["source_id"] for ref in row["source_refs"]
                 if ref["source_id"] not in current
                 or ref["path"] != current[ref["source_id"]]["path"]
                 or ref["line_start"] != current[ref["source_id"]]["line_start"]
                 or ref["line_end"] != current[ref["source_id"]]["line_end"]
                 or ref["sha256"] != current[ref["source_id"]]["content_sha256"]]
        if stale:
            raise AgentOSError(f"来源异议的 SourceID 已漂移：{', '.join(stale)}；重新审查后再处置")
    return dissent.resolve(mission, dissent_id=dissent_id,
                           resolution=resolution, by=by)
