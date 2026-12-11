"""可复用工程经验（Lessons Learned）系统。

实现参考内容 §3.8 lessons：
沉淀跨任务、跨架构可复用的经验教训。
经验不仅要有总结，还必须包含适用领域（applicable_domains）、背后的因果原理（why）与事故出处。
经验更正遵循不可变追加原则：老条目标记为 SUPERSEDED，新条目单独生成。
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import stat
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

MAX_SCAN = 256
MAX_DIRECTORY_ENTRIES = 4096
MAX_RECORD_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
_MAX_PROBLEMS = 16

from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.lesson/1"
_ID = re.compile(r"^AGOS-LES-[0-9]{4}$")


def _directory(root: str) -> str:
    path = _safe_directory(root)
    os.makedirs(path, exist_ok=True)
    return str(path)


def _path(root: str, lesson_id: str) -> str:
    if not isinstance(lesson_id, str) or not _ID.fullmatch(lesson_id):
        raise AgentOSError(f"经验 id 形如 AGOS-LES-0001，收到 {lesson_id!r}")
    return os.path.join(_directory(root), f"{lesson_id}.json")


@contextmanager
def _lock(directory: str):
    fd = os.open(os.path.join(directory, ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield handle


def _safe_directory(root: str) -> Path:
    base = Path(persistence.store_root(root))
    path = base / "evolution" / "lessons"
    for directory in (*base.parents, base, base / "evolution", path):
        if directory.is_symlink():
            raise AgentOSError(f"经验存储不允许符号链接目录：{directory}")
    return path


def _write_record(path: str, row: dict) -> None:
    if len((json.dumps(row, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()) > MAX_RECORD_BYTES:
        raise AgentOSError("经验记录超过写入预算，请缩小正文或引用数量")
    persistence.atomic_write_json(path, row)


def _normalized(text: str) -> str:
    return " ".join(text.split())


def _refs(value, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(ref, str) or not ref.strip() for ref in value
    ):
        raise AgentOSError(f"{field} 必须是非空引用字符串列表")
    return list(dict.fromkeys(ref.strip() for ref in value))


def _time(value, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AgentOSError(f"{field} 必须是带时区的 ISO 时间")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AgentOSError(f"{field} 必须是带时区的 ISO 时间") from exc
    if result.tzinfo is None:
        raise AgentOSError(f"{field} 必须有时区")
    return result


def _key(row: dict) -> tuple:
    return (
        *(_normalized(row[field]) for field in ("title", "rule_summary", "why")),
        tuple(sorted(row["applicable_domains"])),
        _time(row.get("valid_from"), "valid_from"),
        _time(row.get("valid_to"), "valid_to"),
    )


def _read_record(path: str | Path) -> dict:
    # 不跟随最终文件的符号链接，也不读取无界或特殊文件。
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_RECORD_BYTES:
            raise AgentOSError("经验记录不是普通文件或超过读取预算")
        raw = handle.read(MAX_RECORD_BYTES + 1)
    if len(raw) > MAX_RECORD_BYTES:
        raise AgentOSError("经验记录超过读取预算")
    row = json.loads(raw)
    if not isinstance(row, dict) or row.get("lesson_id") != Path(path).stem:
        raise AgentOSError("经验记录身份与文件名不一致")
    if row.get("schema") != SCHEMA or row.get("status") not in ("ACTIVE", "SUPERSEDED"):
        raise AgentOSError("经验记录 schema 或状态无效")
    for field in ("title", "rule_summary", "why"):
        identity.require_text(row.get(field), field)
    domains = _refs(row.get("applicable_domains"), "applicable_domains")
    if not domains:
        raise AgentOSError("经验缺少适用范围")
    row["applicable_domains"] = domains
    for field in ("source_refs", "source_incident_ids", "evidence_refs"):
        row[field] = _refs(row.get(field), field)
    for field in ("source_incident_id", "created_at", "superseded_by"):
        if field in row and not isinstance(row[field], str):
            raise AgentOSError(f"{field} 必须是字符串")
    start = _time(row.get("valid_from"), "valid_from")
    end = _time(row.get("valid_to"), "valid_to")
    if start and end and start >= end:
        raise AgentOSError("经验有效期必须为正区间")
    return row


def record_lesson(*, title: str, rule_summary: str, why: str,
                  applicable_domains: list[str],
                  source_incident_id: str = "",
                  by: str = "", root: str = "", evidence_refs=None,
                  source_refs=None, valid_from: str | None = None,
                  valid_to: str | None = None) -> dict:
    """沉淀一条可复用的工程经验。"""
    title = identity.require_text(title, "title")
    rule_summary = identity.require_text(rule_summary, "rule_summary")
    why = identity.require_text(why, "why")
    domains = _refs(applicable_domains, "applicable_domains")
    if not domains:
        raise AgentOSError("经验必须指定适用领域（applicable_domains，例如 ['governance', 'testing']）")
    if not isinstance(source_incident_id, str):
        raise AgentOSError("source_incident_id 必须是字符串")
    start, end = _time(valid_from, "valid_from"), _time(valid_to, "valid_to")
    if start and end and start >= end:
        raise AgentOSError("经验有效期必须为正区间")
    incoming = {
        "title": title, "rule_summary": rule_summary, "why": why,
        "applicable_domains": domains, "valid_from": valid_from, "valid_to": valid_to,
    }
    evidence = _refs(evidence_refs, "evidence_refs")
    sources = _refs(source_refs, "source_refs")
    incident = source_incident_id.strip()
    directory = _directory(root)
    with _lock(directory):
        for name in sorted(os.listdir(directory)):
            if not re.fullmatch(r"AGOS-LES-[0-9]{4}\.json", name):
                continue
            existing = _read_record(os.path.join(directory, name))
            if existing["status"] != "ACTIVE" or _key(existing) != _key(incoming):
                continue
            merged = dict(existing)
            for field, additions in (("evidence_refs", evidence), ("source_refs", sources)):
                merged[field] = list(dict.fromkeys([*existing.get(field, []), *additions]))
            original = existing.get("source_incident_id", "")
            merged["source_incident_ids"] = list(dict.fromkeys(
                ref for ref in [original, *existing.get("source_incident_ids", []), incident] if ref
            ))
            if not original and incident:
                merged["source_incident_id"] = incident
            _write_record(os.path.join(directory, name), merged)
            return merged
        serials = [int(name[-9:-5]) for name in os.listdir(directory)
                   if re.fullmatch(r"AGOS-LES-[0-9]{4}\.json", name)]
        serial = max([persistence.id_highwater(directory), *serials]) + 1
        if serial > 9999:
            raise AgentOSError("AGOS-LES 编号已用尽")
        persistence.set_id_highwater(directory, serial)
        les_id = identity.make_id("LES", serial)

        row = {
            "schema": SCHEMA,
            "lesson_id": les_id,
            "title": title,
            "rule_summary": rule_summary,
            "why": why,
            "applicable_domains": domains,
            "source_incident_id": incident,
            "source_incident_ids": [incident] if incident else [],
            "source_refs": sources,
            "evidence_refs": evidence,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "status": "ACTIVE",
            "superseded_by": "",
            "supersede_reason": "",
            "created_by": by,
            "created_at": identity.now()
        }
        _write_record(_path(root, les_id), row)
        return row


def supersede_lesson(lesson_id: str, *, new_lesson_id: str, reason: str,
                     root: str = "") -> dict:
    """更正经验：将老经验标记为被新经验取代。"""
    reason = identity.require_text(reason, "supersede_reason")
    path = _path(root, lesson_id)
    replacement = _path(root, new_lesson_id)
    if lesson_id == new_lesson_id:
        raise AgentOSError("经验不能取代自身")
    with _lock(_directory(root)):
        if not os.path.exists(path) or not os.path.exists(replacement):
            raise AgentOSError("旧经验和替代经验必须都存在")
        record = _read_record(path)
        target = _read_record(replacement)
        if record["status"] == "SUPERSEDED":
            if record.get("superseded_by") != new_lesson_id:
                raise AgentOSError("经验已有不同的替代目标，请重新读取后协调")
            return record
        # 只允许指向现役记录，避免环路以及悬挂的替代链。
        if target["status"] != "ACTIVE":
            raise AgentOSError("替代目标必须是现役经验")
        record["status"] = "SUPERSEDED"
        record["superseded_by"] = new_lesson_id
        record["supersede_reason"] = reason
        record["superseded_at"] = identity.now()
        _write_record(path, record)
        return record


def get_lesson(lesson_id: str, *, root: str = "") -> dict:
    return persistence.read_json(_path(root, lesson_id))


def list_lessons(*, domain: str = "", status: str = "", root: str = "") -> list[dict]:
    directory = _directory(root)
    if not os.path.exists(directory):
        return []
    records = []
    for name in sorted(os.listdir(directory)):
        if re.fullmatch(r"AGOS-LES-[0-9]{4}\.json", name):
            rec = persistence.read_json(os.path.join(directory, name))
            if status and rec.get("status") != status:
                continue
            if domain and domain not in rec.get("applicable_domains", []):
                continue
            records.append(rec)
    return records


def _terms(text: str) -> set[str]:
    terms = set()
    for part in re.findall(r"[a-z0-9_.:-]+|[㐀-鿿]+", text.casefold()):
        if re.fullmatch(r"[㐀-鿿]+", part) and len(part) > 1:
            terms.update(part[i:i + 2] for i in range(len(part) - 1))
        else:
            terms.add(part)
    return terms


def query_lessons(root: str, query: str, *, scope: str = "", limit: int = 3) -> dict:
    """只读、有界的现役经验检索；命中不等于正式权威或验证通过。"""
    if not isinstance(query, str) or len(query) > 4096:
        raise AgentOSError("query 必须是最多4096字符的字符串")
    if not isinstance(scope, str) or len(scope) > 256:
        raise AgentOSError("scope 必须是最多256字符的字符串")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise AgentOSError("limit 必须为1到20的整数")
    result = {"lessons": [], "status": "COMPLETE", "problems": []}

    def problem(ref: str, code: str) -> None:
        result["status"] = "PARTIAL"
        if len(result["problems"]) < _MAX_PROBLEMS:
            result["problems"].append({"ref": ref, "code": code})

    if not query.strip():
        return result
    try:
        directory = _safe_directory(root)
    except AgentOSError:
        problem("evolution/lessons", "UNSAFE_DIRECTORY")
        return result
    names = []
    try:
        with os.scandir(directory) as entries:
            for count, entry in enumerate(entries, 1):
                if count > MAX_DIRECTORY_ENTRIES:
                    problem("evolution/lessons", "DIRECTORY_SCAN_LIMIT")
                    break
                if re.fullmatch(r"AGOS-LES-[0-9]{4}\.json", entry.name):
                    if len(names) >= MAX_SCAN:
                        problem("evolution/lessons", "RECORD_SCAN_LIMIT")
                        break
                    names.append(entry.name)
    except FileNotFoundError:
        return result
    except OSError:
        problem("evolution/lessons", "DIRECTORY_UNREADABLE")
        return result

    rows = []
    now = datetime.now(timezone.utc)
    for name in sorted(names):
        try:
            row = _read_record(directory / name)
        except (OSError, ValueError, AgentOSError):
            problem(name, "INVALID_OR_UNREADABLE_RECORD")
            continue
        if row["status"] != "ACTIVE" or (scope and scope not in row["applicable_domains"]):
            continue
        start, end = _time(row.get("valid_from"), "valid_from"), _time(row.get("valid_to"), "valid_to")
        if (start and now < start) or (end and now >= end):
            continue
        rows.append(row)

    ranked = []
    terms = _terms(query)
    for row in rows:
        score = 0
        if query.strip().casefold() == row["lesson_id"].casefold():
            score = 1000
        for field, weight in (("title", 4), ("rule_summary", 3), ("why", 1)):
            text = row[field].casefold()
            score += weight * len(terms & _terms(text))
            if query.strip().casefold() in text:
                score += weight * 3
        if score:
            ranked.append((-score, row["lesson_id"], row))

    for _, _, row in sorted(ranked):
        incidents = list(dict.fromkeys(ref for ref in [
            row.get("source_incident_id", ""), *row.get("source_incident_ids", []),
        ] if ref))
        sources = list(dict.fromkeys([
            *row.get("source_refs", []), *(f"incident:{ref}" for ref in incidents),
        ]))
        conflicts = [other["lesson_id"] for other in rows
                     if other["lesson_id"] != row["lesson_id"]
                     and _normalized(other["title"]) == _normalized(row["title"])
                     and sorted(other["applicable_domains"]) == sorted(row["applicable_domains"])
                     and _key(other) != _key(row)]
        hit = {field: row.get(field) for field in (
            "lesson_id", "title", "rule_summary", "why", "applicable_domains",
            "source_incident_id", "created_at", "status", "superseded_by",
            "valid_from", "valid_to",
        )}
        hit.update({
            "source_refs": sources, "source_incident_ids": incidents,
            "evidence_refs": row.get("evidence_refs", []),
            "authoritative": False, "authority_owner": "evolution.lessons",
            "verification_status": "UNVERIFIED",
            "source_status": "REFERENCED" if sources else "UNKNOWN",
            "temporal_status": "CURRENT" if row.get("valid_from") or row.get("valid_to") else "UNKNOWN",
            "possible_conflicts": conflicts[:3],
        })
        result["lessons"].append(hit)
        # 留出空间容纳有界的降级原因，不截断经验原文冒充完整定义。
        if len(json.dumps(result, ensure_ascii=False).encode()) > MAX_RESPONSE_BYTES - 4096:
            result["lessons"].pop()
            problem(row["lesson_id"], "RESPONSE_BUDGET")
            continue
        if len(result["lessons"]) == limit:
            break
    return result
