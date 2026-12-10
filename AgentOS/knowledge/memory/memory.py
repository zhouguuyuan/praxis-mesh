"""长期记忆：**带来源的经验事实**，可纠正、可追溯、可失效。

⭐ 为什么不是又一个 Markdown 清单：经验一旦只以自然语言追加，就无法判断
「它当初依据什么」「现在还成立吗」。所以每条记忆都必须带来源指针，
被纠正时旧文本逐字保留（划去不删），并按状态而不是按印象判断是否还可用。

⛔ 记忆不是要求：它不进 Mission 验收，也不改变任何决策；引用时必须回原始来源。
"""
from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path

from AgentOS.core import persistence, transactions
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now, require_text
from AgentOS.knowledge.sources import sources as source_mod

SCHEMA = "agentos.knowledge-memory/1"
STATUSES = ("ACTIVE", "SUPERSEDED")
KINDS = ("working", "episodic", "semantic", "procedural")


def _path(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "knowledge")
    os.makedirs(path, exist_ok=True)
    return os.path.join(path, "memory.json")


def _empty() -> dict:
    return {"schema": SCHEMA, "facts": [], "next_serial": 1}


def _parse_iso_tz(value: str | None, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise AgentOSError(f"{field} 必须是非空 ISO-8601 时间字符串（带时区）")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise AgentOSError(f"{field} 时间格式非法：{value!r}") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise AgentOSError(f"{field} 必须包含显式时区（如 Z 或 +08:00）：{value!r}")
    return dt


def _normalize_kind(kind: str | None) -> str | None:
    if kind is None:
        return None
    if not isinstance(kind, str) or kind not in KINDS:
        raise AgentOSError(f"kind 非法：{kind!r}（允许：{KINDS}）")
    return kind


def _normalize_scope(scope: str | None) -> str | None:
    if scope is None:
        return None
    return require_text(scope, "scope")


def _normalize_refs(refs, field: str) -> list[str]:
    if refs is None:
        return []
    if isinstance(refs, (str, bytes)) or not hasattr(refs, "__iter__"):
        raise AgentOSError(f"{field} 必须是字符串序列")
    seen: set[str] = set()
    out: list[str] = []
    for item in refs:
        text = require_text(item, field)
        if text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _validate_temporal(recorded_at: str | None, valid_from: str | None,
                       valid_to: str | None) -> tuple[str, str | None, str | None]:
    rec_dt = _parse_iso_tz(recorded_at, "recorded_at")
    rec_str = recorded_at.strip() if rec_dt is not None else now()
    vf_dt = _parse_iso_tz(valid_from, "valid_from")
    vt_dt = _parse_iso_tz(valid_to, "valid_to")
    if vf_dt is not None and vt_dt is not None and vf_dt >= vt_dt:
        raise AgentOSError(f"valid_from ({valid_from}) 必须早于 valid_to ({valid_to})")
    return (
        rec_str,
        valid_from.strip() if vf_dt is not None else None,
        valid_to.strip() if vt_dt is not None else None,
    )


def _intervals_overlap(a_from: str | None, a_to: str | None,
                       b_from: str | None, b_to: str | None) -> bool:
    af = _parse_iso_tz(a_from, "valid_from")
    at = _parse_iso_tz(a_to, "valid_to")
    bf = _parse_iso_tz(b_from, "valid_from")
    bt = _parse_iso_tz(b_to, "valid_to")
    if at is not None and bf is not None and at <= bf:
        return False
    return not (bt is not None and af is not None and bt <= af)


def _subjects_overlap(a: list[str], b: list[str]) -> bool:
    if not a and not b:
        return True
    if not a or not b:
        return False
    return bool(set(a) & set(b))


def _provenance(root: str, sources) -> list[dict]:
    """来源指针：`SRC-...` 必须已登记；`user:<位置>` 允许但标 `declared` 不标 verified。"""
    rows = []
    for item in sources or ():
        ref = require_text(item, "source")
        if ref.startswith("user:"):
            rows.append({"ref": ref, "kind": "USER_DECLARED", "verified": False})
            continue
        record = source_mod.get(ref, root)               # 不存在则抛
        state = source_mod.status(root, ref)
        rows.append({"ref": ref, "kind": record["kind"],
                     "verified": state["status"] == "CURRENT",
                     "source_status": state["status"], "sha256": record["sha256"]})
    if not rows:
        raise AgentOSError("记忆必须带来源（已登记的 `SRC-...` 或 `user:<原文位置>`）"
                           "——⛔ 无来源的经验不得进入长期记忆")
    return rows


def _refresh_sources(row: dict, root: str) -> dict:
    """来源现状是读取投影，不改写记忆原文或登记时证据。"""
    projected = []
    for source in row.get("sources", []):
        current = dict(source)
        ref = source.get("ref", "")
        if ref.startswith("user:"):
            current.update(verified=False, source_status="USER_DECLARED")
        else:
            # 原sources.get会创建缺失目录；查询投影不得触发该写入或接受路径型ID。
            directory = Path(persistence.store_root(root)) / "knowledge" / "sources"
            if not re.fullmatch(r"SRC-[a-f0-9]{12}", ref):
                state = "UNRESOLVED"
            elif not directory.is_dir():
                state = "MISSING"
            elif directory.is_symlink() or (directory / f"{ref}.json").is_symlink():
                state = "UNRESOLVED"
            else:
                try:
                    state = source_mod.status(root, ref)["status"]
                except (OSError, ValueError, AgentOSError):
                    state = "UNRESOLVED"
            current.update(verified=state == "CURRENT", source_status=state)
        projected.append(current)
    return {**row, "sources": projected, "authoritative": False}


def _merge_sources(existing: list[dict], incoming: list[dict]) -> list[dict]:
    seen = {item.get("ref") for item in existing if item.get("ref")}
    added = []
    for item in incoming:
        ref = item.get("ref")
        if ref and ref not in seen:
            seen.add(ref)
            existing.append(item)
            added.append(ref)
        elif ref:
            current = next(row for row in existing if row.get("ref") == ref)
            current.update({key: item[key] for key in ("verified", "source_status") if key in item})
    return added


def _merge_refs(existing: list[str], incoming: list[str]) -> list[str]:
    seen = set(existing)
    added = []
    for item in incoming:
        if item not in seen:
            seen.add(item)
            existing.append(item)
            added.append(item)
    return added


def remember(*, topic: str, fact: str, sources, root: str = "", by: str = "",
             kind: str | None = None, subject_refs=None, scope: str | None = None,
             evidence_refs=None, recorded_at: str | None = None,
             valid_from: str | None = None, valid_to: str | None = None) -> dict:
    topic = require_text(topic, "topic")
    fact = require_text(fact, "fact")
    norm_kind = _normalize_kind(kind)
    norm_scope = _normalize_scope(scope)
    norm_subjects = _normalize_refs(subject_refs, "subject_refs")
    norm_evidence = _normalize_refs(evidence_refs, "evidence_refs")
    rec_at, vf_str, vt_str = _validate_temporal(recorded_at, valid_from, valid_to)
    provenance = _provenance(root, sources)

    def mutate(record: dict):
        record.setdefault("schema", SCHEMA)
        record.setdefault("facts", [])

        target_key = (
            topic,
            fact,
            norm_kind,
            norm_scope,
            tuple(sorted(norm_subjects)),
            _parse_iso_tz(vf_str, "valid_from"),
            _parse_iso_tz(vt_str, "valid_to"),
        )
        conflicts = []
        for existing in record["facts"]:
            if existing.get("status") != "ACTIVE":
                continue
            ex_subjects = list(existing.get("subject_refs") or ())
            ex_key = (
                existing.get("topic"),
                existing.get("fact"),
                existing.get("kind"),
                existing.get("scope"),
                tuple(sorted(ex_subjects)),
                _parse_iso_tz(existing.get("valid_from"), "valid_from"),
                _parse_iso_tz(existing.get("valid_to"), "valid_to"),
            )
            if ex_key == target_key:
                added_sources = _merge_sources(existing.setdefault("sources", []), provenance)
                added_ev = _merge_refs(existing.setdefault("evidence_refs", []), norm_evidence)
                if added_sources or added_ev:
                    existing.setdefault("history", []).append({
                        "event": "MERGED",
                        "at": rec_at,
                        "by": by,
                        "added_sources": added_sources,
                        "added_evidence_refs": added_ev,
                    })
                return existing

            if (existing.get("topic") == topic
                    and existing.get("scope") == norm_scope
                    and _subjects_overlap(ex_subjects, norm_subjects)
                    and existing.get("fact") != fact
                    and _intervals_overlap(existing.get("valid_from"), existing.get("valid_to"),
                                           vf_str, vt_str)):
                conflicts.append(existing)

        serial = int(record.get("next_serial", 1))
        memory_id = f"MEM-{serial:04d}"
        row = {
            "memory_id": memory_id,
            "topic": topic,
            "fact": fact,
            "sources": provenance,
            "status": "ACTIVE",
            "recorded_at": rec_at,
            "recorded_by": by,
            "history": [],
            "kind": norm_kind,
            "scope": norm_scope,
            "subject_refs": norm_subjects,
            "evidence_refs": norm_evidence,
            "valid_from": vf_str,
            "valid_to": vt_str,
        }
        if conflicts:
            row["possible_conflict"] = True
            row["conflict_with"] = [c["memory_id"] for c in conflicts]
            for c in conflicts:
                c["possible_conflict"] = True
                _merge_refs(c.setdefault("conflict_with", []), [memory_id])
        record["facts"].append(row)
        record["next_serial"] = serial + 1
        return row

    _, row = transactions.update(_path(root), mutate, default=_empty())
    return row


def get(memory_id: str, root: str = "") -> dict:
    record = transactions.read(_path(root), default=_empty())
    for row in record["facts"]:
        if row["memory_id"] == memory_id:
            return row
    raise AgentOSError(f"记忆不存在：{memory_id}")


def list_memories(root: str = "") -> list[dict]:
    return list(transactions.read(_path(root), default=_empty())["facts"])


def supersede(memory_id: str, *, fact: str, sources, reason: str, root: str = "",
              by: str = "", kind: str | None = None, subject_refs=None,
              scope: str | None = None, evidence_refs=None,
              recorded_at: str | None = None, valid_from: str | None = None,
              valid_to: str | None = None) -> dict:
    """纠正一条记忆：旧文本逐字保留在 `superseded`，新事实成为 ACTIVE。"""
    fact = require_text(fact, "fact")
    reason = require_text(reason, "reason")
    norm_kind = _normalize_kind(kind)
    norm_scope = _normalize_scope(scope)
    norm_subjects = _normalize_refs(subject_refs, "subject_refs") if subject_refs is not None else None
    norm_evidence = _normalize_refs(evidence_refs, "evidence_refs") if evidence_refs is not None else None
    rec_at, vf_str, vt_str = _validate_temporal(recorded_at, valid_from, valid_to)
    provenance = _provenance(root, sources)

    def mutate(record: dict):
        target = next((row for row in record["facts"] if row["memory_id"] == memory_id), None)
        if target is None:
            raise AgentOSError(f"记忆不存在：{memory_id}")
        if target["status"] != "ACTIVE":
            raise AgentOSError(f"记忆 {memory_id} 已是 {target['status']}，不可再纠正")
        serial = int(record.get("next_serial", 1))
        replacement = {
            "memory_id": f"MEM-{serial:04d}",
            "topic": target["topic"],
            "fact": fact,
            "sources": provenance,
            "status": "ACTIVE",
            "recorded_at": rec_at,
            "recorded_by": by,
            "history": [],
            "kind": norm_kind if norm_kind is not None else target.get("kind"),
            "scope": norm_scope if norm_scope is not None else target.get("scope"),
            "subject_refs": norm_subjects if norm_subjects is not None else list(target.get("subject_refs") or ()),
            "evidence_refs": norm_evidence if norm_evidence is not None else list(target.get("evidence_refs") or ()),
            "valid_from": vf_str,
            "valid_to": vt_str,
        }
        # 划去不删：旧行**原文不动**，只标 SUPERSEDED 并指向新行。
        target["status"] = "SUPERSEDED"
        target["superseded_by"] = replacement["memory_id"]
        target["superseded_reason"] = reason
        target["superseded_at"] = rec_at
        record["facts"].append(replacement)
        record["next_serial"] = serial + 1
        return replacement

    _, row = transactions.update(_path(root), mutate)
    return row


def recall(root: str = "", *, topic: str = "", scope: str | None = None,
           kind: str | None = None, as_of: str | None = None) -> list[dict]:
    """按主题前缀/scope/kind/as_of 取 ACTIVE 记忆；空条件 ⇒ 全部 ACTIVE。"""
    norm_kind = _normalize_kind(kind)
    norm_scope = _normalize_scope(scope)
    as_of_dt = _parse_iso_tz(as_of, "as_of")

    rows = [row for row in list_memories(root) if row.get("status") == "ACTIVE"]
    if topic:
        needle = topic.strip().lower()
        rows = [row for row in rows if needle in str(row.get("topic", "")).lower()
                or re.search(re.escape(needle), str(row.get("fact", "")).lower())]
    if norm_scope is not None:
        rows = [row for row in rows if row.get("scope") == norm_scope]
    if norm_kind is not None:
        rows = [row for row in rows if row.get("kind") == norm_kind]
    if as_of_dt is not None:
        filtered = []
        for row in rows:
            vf = _parse_iso_tz(row.get("valid_from"), "valid_from")
            vt = _parse_iso_tz(row.get("valid_to"), "valid_to")
            if vf is not None and as_of_dt < vf:
                continue
            if vt is not None and as_of_dt >= vt:
                continue
            filtered.append(row)
        rows = filtered
    return [_refresh_sources(row, root) for row in rows]


def _query_terms(text: str) -> set[str]:
    terms = set()
    for part in re.findall(r"[a-z0-9_.:-]+|[㐀-鿿]+", text.casefold()):
        if re.fullmatch(r"[㐀-鿿]+", part) and len(part) > 1:
            terms.update(part[i:i + 2] for i in range(len(part) - 1))
        else:
            terms.add(part)
    return terms


def query_memories(root: str, query: str, *, scope: str, limit: int = 3) -> dict:
    """原单JSON存储上的有界逻辑scope查询，不是文件系统强隔离。"""
    if not isinstance(query, str) or len(query) > 4096:
        raise AgentOSError("query 必须是最多4096字符的字符串")
    if not isinstance(scope, str) or len(scope) > 256:
        raise AgentOSError("scope 必须是最多256字符的字符串")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise AgentOSError("limit 必须为1到20的整数")
    result = {"memories": [], "status": "COMPLETE", "problems": []}

    def problem(ref: str, code: str) -> None:
        result["status"] = "PARTIAL"
        if len(result["problems"]) < 16:
            result["problems"].append({"ref": ref, "code": code})

    if not scope.strip() or not query.strip():
        return result
    base = Path(persistence.store_root(root))
    path = base / "knowledge" / "memory.json"
    try:
        if any(parent.is_symlink() for parent in (path, *path.parents)):
            raise AgentOSError("记忆查询不允许符号链接存储")
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
                raise AgentOSError("记忆文件超过1MiB查询预算或不是普通文件")
            raw = handle.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise AgentOSError("记忆文件超过1MiB查询预算")
        document = json.loads(raw)
        if not isinstance(document, dict) or not isinstance(document.get("facts"), list):
            raise AgentOSError("记忆记录必须包含facts数组")
    except FileNotFoundError:
        return result
    except (OSError, ValueError, AgentOSError):
        problem("knowledge/memory.json", "MEMORY_UNAVAILABLE")
        return result
    facts = document["facts"]
    if len(facts) > 256:
        problem("knowledge/memory.json", "MEMORY_SCAN_LIMIT")
    now_dt = datetime.now(timezone.utc)
    terms, ranked = _query_terms(query), []
    for row in facts[:256]:
        # 在读取正文与复核来源前过滤精确scope，不把其它域资料返给context。
        if not isinstance(row, dict) or row.get("scope") != scope.strip():
            continue
        if row.get("status") != "ACTIVE":
            continue
        try:
            start, end = _parse_iso_tz(row.get("valid_from"), "valid_from"), _parse_iso_tz(row.get("valid_to"), "valid_to")
            if (start is not None and now_dt < start) or (end is not None and now_dt >= end):
                continue
            ident = require_text(row.get("memory_id"), "memory_id")
            text = f"{require_text(row.get('topic'), 'topic')} {require_text(row.get('fact'), 'fact')}"
        except AgentOSError:
            problem("knowledge/memory.json", "INVALID_SCOPED_MEMORY")
            continue
        score = len(terms & _query_terms(text)) + 100 * (query.strip() == ident)
        if score:
            ranked.append((-score, ident, row))
    for _, ident, row in sorted(ranked, key=lambda item: item[:2]):
        try:
            projected = _refresh_sources(row, root)
        except (TypeError, ValueError, AttributeError):
            problem(ident, "INVALID_PROVENANCE")
            continue
        for source in projected["sources"]:
            if source["source_status"] not in ("CURRENT", "USER_DECLARED"):
                problem(ident, "SOURCE_NOT_CURRENT")
        if not projected["sources"]:
            problem(ident, "SOURCE_UNRESOLVED")
        result["memories"].append(projected)
        if len(json.dumps(result, ensure_ascii=False).encode()) > 60 * 1024:
            result["memories"].pop()
            problem(ident, "MEMORY_RESPONSE_BUDGET")
            continue
        if len(result["memories"]) == limit:
            break
    return result
