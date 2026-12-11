"""持久化指令结构块的迁移处置，保留原始来源并标记版本漂移。"""
from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone

from AgentOS.core import persistence, transactions
from AgentOS.core.errors import AgentOSError
from AgentOS.environment.compilation import capability_compiler
from AgentOS.environment.instructions import instruction_registry
from AgentOS.reality.runtime_tracing import record_consumption_for

SCHEMA = "agentos.instruction-migration/1"
DISPOSITIONS = ("MAPPED", "RETAINED", "RETIRED")


def _path(store_root: str) -> str:
    return os.path.join(persistence.store_root(store_root), "state", "environment",
                        "instruction-migration.json")


def _validate_records(records: dict, path: str) -> None:
    for source_id, record in records.items():
        if not isinstance(source_id, str) or not isinstance(record, dict):
            raise AgentOSError(f"迁移台账记录结构无效：{path}")
        digest = record.get("source_sha256", "")
        reason = record.get("reason")
        source_path = record.get("source_path")
        source_text = record.get("source_text")
        start, end = record.get("source_line_start"), record.get("source_line_end")
        history = record.get("history", [])
        if (record.get("disposition") not in DISPOSITIONS
                or not isinstance(reason, str) or not reason.strip()
                or not isinstance(digest, str) or len(digest) != 64
                or any(char not in "0123456789abcdef" for char in digest)
                or not isinstance(source_path, str) or not source_path
                or os.path.isabs(source_path) or ".." in source_path.split("/")
                or not isinstance(source_text, str)
                or not isinstance(start, int) or isinstance(start, bool) or start < 1
                or not isinstance(end, int) or isinstance(end, bool) or end < start
                or not isinstance(history, list)
                or not all(isinstance(item, dict) for item in history)):
            raise AgentOSError(f"迁移台账记录字段无效：{source_id} ({path})")
        target = record.get("target", "")
        if not isinstance(target, str):
            raise AgentOSError(f"迁移 target 结构无效：{source_id} ({path})")
        if record["disposition"] == "MAPPED" and not target.strip():
            raise AgentOSError(f"MAPPED 记录缺少 target：{source_id} ({path})")
        if target and (os.path.isabs(target) or ".." in target.split("/")):
            raise AgentOSError(f"迁移目标越出仓库：{source_id} ({path})")
        if record.get("superseded_by") is not None and not isinstance(
                record["superseded_by"], str):
            raise AgentOSError(f"SUPERSEDED 来源引用无效：{source_id} ({path})")


def _event(atom: dict, disposition: str, target: str, reason: str,
           updated_at: str) -> dict:
    return {"disposition": disposition, "target": target, "reason": reason,
            "source_sha256": atom["content_sha256"], "source_path": atom["path"],
            "source_line_start": atom["line_start"], "source_line_end": atom["line_end"],
            "source_text": atom["text"], "updated_at": updated_at}


def _append_record(records: dict, source_id: str, event: dict) -> dict:
    previous = records.get(source_id, {})
    history = previous.get("history", []) if isinstance(previous, dict) else []
    if previous:
        history = [*history, {key: value for key, value in previous.items()
                              if key != "history"}]
    records[source_id] = {**event, "history": history}
    return records[source_id]


def _target_status(project_root: str, record: dict) -> tuple[str, str]:
    target = record.get("target", "")
    if target == "NOT_COPIED":
        return "NOT_APPLICABLE", ""
    if target == "$source":
        target = record.get("source_path", "")
    root = os.path.realpath(project_root)
    resolved = os.path.realpath(os.path.join(root, target))
    try:
        inside_project = os.path.commonpath((root, resolved)) == root
    except ValueError:
        inside_project = False
    if not inside_project:
        return "OUTSIDE_PROJECT", ""
    relative = os.path.relpath(resolved, root)
    if os.path.isfile(resolved) or os.path.isdir(resolved):
        return "PRESENT", relative
    return "MISSING", relative


def report(project_root: str, store_root: str) -> dict:
    inventory = instruction_registry.scan(project_root)
    path = _path(store_root)
    ledger = transactions.read(path, default={"schema": SCHEMA, "records": {}})
    records = ledger.get("records") if isinstance(ledger, dict) else None
    if not isinstance(records, dict):
        raise AgentOSError(f"迁移台账结构无效：{path}")
    _validate_records(records, path)
    blocks = []
    current_ids = set()
    for atom in inventory["atoms"]:
        source_id = atom["source_id"]
        current_ids.add(source_id)
        record = records.get(source_id)
        if record and record.get("source_sha256") != atom["content_sha256"]:
            disposition = "STALE"
        elif record:
            disposition = record["disposition"]
        else:
            disposition = "UNREVIEWED"
        row = {**atom, "disposition": disposition, "migration": record}
        if disposition == "MAPPED":
            target_status, target_path = _target_status(project_root, record)
            row["target_status"] = target_status
            row["resolved_target"] = target_path
        blocks.append(row)
    current_by_id = {atom["source_id"]: atom for atom in inventory["atoms"]}
    for source_id, record in records.items():
        if source_id in current_ids:
            continue
        replacement_id = record.get("superseded_by")
        replacement = records.get(replacement_id)
        replacement_atom = current_by_id.get(replacement_id)
        if record.get("disposition") == "RETIRED":
            disposition = "RETIRED"
        elif (replacement_atom and replacement
                and record.get("source_path") == replacement_atom["path"]
                and replacement.get("source_sha256") == replacement_atom["content_sha256"]):
            disposition = "SUPERSEDED"
        else:
            disposition = "STALE"
        blocks.append({
            "source_id": source_id, "path": record.get("source_path", ""),
            "line_start": record.get("source_line_start"),
            "line_end": record.get("source_line_end"),
            "content_sha256": record.get("source_sha256", ""),
            "text": record.get("source_text", ""),
            "disposition": disposition, "migration": record,
        })
    counts = {state: sum(row["disposition"] == state for row in blocks)
              for state in (*DISPOSITIONS, "UNREVIEWED", "STALE", "SUPERSEDED")}
    target_gaps = [{"source_id": row["source_id"],
                    "target": row["migration"].get("target", ""),
                    "status": row["target_status"]}
                   for row in blocks if row.get("target_status") not in
                   (None, "PRESENT", "NOT_APPLICABLE")]
    return {"schema": SCHEMA, "project_root": inventory["project_root"],
            "blocks": blocks, "counts": counts, "target_gaps": target_gaps,
            "complete": (counts["UNREVIEWED"] == 0 and counts["STALE"] == 0
                         and not target_gaps),
            "boundary": "按结构块逐条追踪迁移处置并核对 MAPPED 目标存在；不宣称语义原子化或运行时已加载，也不删改源文件。"}


def mark(project_root: str, store_root: str, source_id: str, disposition: str,
         *, target: str = "", reason: str = "") -> dict:
    if disposition not in DISPOSITIONS:
        raise AgentOSError(f"无效迁移处置：{disposition}")
    if disposition == "MAPPED" and not target.strip():
        raise AgentOSError("MAPPED 必须提供 --target")
    if disposition == "MAPPED" and (os.path.isabs(target) or ".." in target.split("/")):
        raise AgentOSError("--target 必须是仓库内相对路径")
    if not reason.strip():
        raise AgentOSError("迁移处置必须提供 --reason")
    inventory = instruction_registry.scan(project_root)
    atom = next((row for row in inventory["atoms"] if row["source_id"] == source_id), None)
    if atom is None:
        raise AgentOSError(f"当前指令清单中不存在来源 {source_id}；请重新扫描并保留旧记录")
    path = _path(store_root)
    event = _event(atom, disposition, target.strip(), reason.strip(),
                   datetime.now(timezone.utc).isoformat())

    def update(ledger):
        if not isinstance(ledger, dict) or ledger.get("schema") != SCHEMA:
            raise AgentOSError(f"迁移台账 schema 不受支持：{path}")
        records = ledger.setdefault("records", {})
        if not isinstance(records, dict):
            raise AgentOSError(f"迁移台账 records 结构无效：{path}")
        _validate_records(records, path)
        return _append_record(records, source_id, event)

    _ledger, saved = transactions.update(
        path, update, default={"schema": SCHEMA, "records": {}})
    return {"source_id": source_id, **saved, "path": path}


def supersede(project_root: str, store_root: str, stale_source_id: str,
              replacement_source_id: str, *, reason: str) -> dict:
    if not reason.strip():
        raise AgentOSError("SUPERSEDE 必须提供 --reason")
    atoms = instruction_registry.scan(project_root)["atoms"]
    current = {atom["source_id"]: atom for atom in atoms}
    replacement_atom = current.get(replacement_source_id)
    if replacement_atom is None:
        raise AgentOSError(f"当前指令清单中不存在替代来源 {replacement_source_id}")
    if stale_source_id in current:
        raise AgentOSError(f"来源仍在当前指令清单中，不能标为过期：{stale_source_id}")
    path = _path(store_root)
    timestamp = datetime.now(timezone.utc).isoformat()

    def update(ledger):
        if not isinstance(ledger, dict) or ledger.get("schema") != SCHEMA:
            raise AgentOSError(f"迁移台账 schema 不受支持：{path}")
        records = ledger.get("records")
        if not isinstance(records, dict):
            raise AgentOSError(f"迁移台账 records 结构无效：{path}")
        _validate_records(records, path)
        old = records.get(stale_source_id)
        new = records.get(replacement_source_id)
        if old is None:
            raise AgentOSError(f"过期来源没有历史记录：{stale_source_id}")
        if old.get("source_path") != replacement_atom["path"]:
            raise AgentOSError("过期来源与替代来源不在同一指令文件，拒绝自动关联")
        if new is None or new.get("source_sha256") != replacement_atom["content_sha256"]:
            raise AgentOSError("替代来源必须先有与当前内容匹配的迁移处置")
        previous_replacement = old.get("superseded_by")
        if previous_replacement:
            previous_atom = current.get(previous_replacement)
            previous_record = records.get(previous_replacement)
            if (previous_atom and previous_record
                    and previous_record.get("source_sha256") == previous_atom["content_sha256"]):
                raise AgentOSError(f"过期来源已关联当前替代项：{previous_replacement}")
            old.setdefault("supersession_history", []).append({
                "by": previous_replacement,
                "reason": old.get("superseded_reason", ""),
                "at": old.get("superseded_at", ""),
            })
        old["superseded_by"] = replacement_source_id
        old["superseded_reason"] = reason.strip()
        old["superseded_at"] = timestamp
        return {"source_id": stale_source_id, "superseded_by": replacement_source_id,
                "reason": reason.strip(), "status": "SUPERSEDED"}

    _ledger, result = transactions.update(path, update)
    return {**result, "path": path}


def retire_stale(project_root: str, store_root: str, source_id: str, *, reason: str) -> dict:
    if not reason.strip():
        raise AgentOSError("退休过期来源必须提供 --reason")
    current_ids = {atom["source_id"] for atom in instruction_registry.scan(project_root)["atoms"]}
    if source_id in current_ids:
        raise AgentOSError(f"来源仍在当前来源清单中，不能按过期来源退休：{source_id}")
    path = _path(store_root)
    timestamp = datetime.now(timezone.utc).isoformat()

    def update(ledger):
        if not isinstance(ledger, dict) or ledger.get("schema") != SCHEMA:
            raise AgentOSError(f"迁移台账 schema 不受支持：{path}")
        records = ledger.get("records")
        if not isinstance(records, dict):
            raise AgentOSError(f"迁移台账 records 结构无效：{path}")
        _validate_records(records, path)
        record = records.get(source_id)
        if record is None:
            raise AgentOSError(f"过期来源没有历史记录：{source_id}")
        if record.get("disposition") == "RETIRED":
            return {"source_id": source_id, "disposition": "RETIRED",
                    "reason": record["reason"], "changed": False}
        history = record.setdefault("history", [])
        history.append({key: value for key, value in record.items() if key != "history"})
        record.update({"disposition": "RETIRED", "target": "", "reason": reason.strip(),
                       "updated_at": timestamp})
        for key in ("superseded_by", "superseded_reason", "superseded_at"):
            record.pop(key, None)
        return {"source_id": source_id, "disposition": "RETIRED",
                "reason": record["reason"], "changed": True}

    _ledger, result = transactions.update(path, update)
    return {**result, "path": path}


def seed(project_root: str, store_root: str) -> dict:
    """Derive dispositions from explicit mappings; verify compiled files against staging."""
    inventory = instruction_registry.scan(project_root)
    candidates = []
    compiled_atoms = []
    for atom in inventory["atoms"]:
        mapping = atom.get("authority_mapping", {})
        disposition = mapping.get("disposition")
        if disposition in ("RETAIN", "RETAIN_HANDWRITTEN"):
            candidates.append((atom, "RETAINED", "",
                               f"authority matrix 保留该来源：{mapping['authority_owner']}"))
        elif disposition == "COMPILE_FROM_CANONICAL":
            compiled_atoms.append(atom)

    build_id = ""
    compiled_verified = 0
    if compiled_atoms:
        built = capability_compiler.build(project_root, store_root, target="claude_code")
        manifest = persistence.read_json(built["manifest_path"])
        generated = {row["path"]: row["sha256"] for row in manifest.get("files", [])}
        entries = {row["path"]: row for row in inventory["entries"]}
        build_id = manifest["build_id"]
        for atom in compiled_atoms:
            path = atom["path"]
            expected = generated.get(path)
            observed = entries.get(path, {}).get("sha256")
            if expected and expected == observed:
                mapping = atom["authority_mapping"]
                target = mapping["declaration_owner"]
                candidates.append((atom, "MAPPED", target,
                                   f"与 {build_id} 编译产物 SHA-256 一致；canonical={target}"))
                compiled_verified += 1

    path = _path(store_root)
    timestamp = datetime.now(timezone.utc).isoformat()

    def update(ledger):
        if not isinstance(ledger, dict) or ledger.get("schema") != SCHEMA:
            raise AgentOSError(f"迁移台账 schema 不受支持：{path}")
        records = ledger.setdefault("records", {})
        if not isinstance(records, dict):
            raise AgentOSError(f"迁移台账 records 结构无效：{path}")
        _validate_records(records, path)
        seeded = 0
        for atom, disposition, target, reason in candidates:
            source_id = atom["source_id"]
            previous = records.get(source_id)
            if previous and previous.get("source_sha256") == atom["content_sha256"]:
                continue
            event = _event(atom, disposition, target, reason, timestamp)
            _append_record(records, source_id, event)
            seeded += 1
        return seeded

    _ledger, seeded = transactions.update(
        path, update, default={"schema": SCHEMA, "records": {}})
    trace_error = ""
    runtime_edges = []
    if candidates:
        try:
            runtime_edges = record_consumption_for(
                "AgentOS/environment/instructions/instruction_registry.py::_source_blocks",
                "AgentOS/environment/instructions/migration.py::seed",
                candidates[0][0], root=store_root, repo_root=project_root)
        except (AgentOSError, OSError) as exc:
            trace_error = f"{type(exc).__name__}: {exc}"
    return {"seeded": seeded, "candidate_blocks": len(candidates),
            "compiled_verified": compiled_verified, "build_id": build_id,
            "runtime_edges_recorded": len(runtime_edges), "runtime_trace_error": trace_error,
            "path": path, "source": "explicit_authority_matrix_and_compiler_hash"}
