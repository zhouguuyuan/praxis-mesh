"""基于 SQLite FTS5 的项目权威知识增量派生索引。

仅索引 Registry bindings 中登记的文档与源码；权威性始终由
`AgentOS.knowledge.project.lookup_project_knowledge` 实时判定，
派生索引本身不授予权威，也不修改任何源文件。
"""
from __future__ import annotations

import ast
import hashlib
import re
import sqlite3
from collections.abc import Collection, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from AgentOS.knowledge.project import (
    _reference_role,
    lookup_project_knowledge,
    reference_path,
    reference_state,
)

from AgentOS.core.errors import AgentOSError
from AgentOS.core.persistence import store_root
from AgentOS.integrations.start import registry_reader

MAX_SOURCE_RECORDS = 256
MAX_DOC_BYTES = 128 * 1024
MAX_SNIPPET_CHARS = 512
MAX_CHUNK_CHARS = 4096
SQLITE_TIMEOUT_SEC = 5.0

DEFAULT_PARTITIONS = ("canonical", "source", "work")
ALL_PARTITIONS = ("canonical", "source", "work", "experience", "archive")

_ASCII_TOKEN_RE = re.compile(r"[a-zA-Z0-9_.:-]+")
_CJK_RUN_RE = re.compile(r"[一-鿿]+")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_ORIGIN = "knowledge.project"


def _validate_partitions(partitions: Any) -> tuple[str, ...]:
    if partitions is None:
        return DEFAULT_PARTITIONS
    if isinstance(partitions, str):
        items = (partitions,)
    else:
        items = tuple(partitions)
    invalid = [p for p in items if p not in ALL_PARTITIONS]
    if invalid:
        raise ValueError(f"未知分区: {invalid}; 允许值: {ALL_PARTITIONS}")
    return tuple(dict.fromkeys(items))


def _normalize_fts_text(text: str) -> str:
    """将文本转为对中英文短词友好的 FTS5 索引文本（保留原词 + CJK unigram/bigram）。"""
    if not text:
        return ""
    parts: list[str] = [text]
    for run in _CJK_RUN_RE.findall(text):
        if len(run) == 1:
            parts.append(run)
        else:
            parts.extend(run)
            parts.extend(run[i:i + 2] for i in range(len(run) - 1))
    return " ".join(parts)


def _extract_query_terms(query: str) -> list[str]:
    """安全提取查询词项，剥离 FTS5 语法操作符与引号，防止语法注入或异常。"""
    terms: list[str] = []
    for tok in _ASCII_TOKEN_RE.findall(query):
        cleaned = tok.strip(".:-")
        if not cleaned:
            continue
        if cleaned.upper() in {"AND", "OR", "NOT", "NEAR"}:
            continue
        terms.append(cleaned)
    for run in _CJK_RUN_RE.findall(query):
        if len(run) == 1 or len(run) == 2:
            terms.append(run)
        else:
            terms.append(run)
            terms.extend(run[i:i + 2] for i in range(len(run) - 1))
    return list(dict.fromkeys(terms))


def _build_fts_match(terms: list[str]) -> str:
    """构造参数化安全的 FTS5 MATCH 表达式。"""
    if not terms:
        return ""
    quoted = ['"' + t.replace('"', '""') + '"' for t in terms[:24]]
    return " OR ".join(quoted)


def _db_path(repo_root: str | Path, root: str = "") -> Path:
    resolved_repo = Path(repo_root).resolve()
    ws_hash = hashlib.sha256(str(resolved_repo).encode("utf-8")).hexdigest()[:16]
    base = Path(store_root(root)) / "knowledge"
    return base / f"project_fts_{ws_hash}.sqlite3"


def _file_revision(path: Path) -> str:
    stat = path.stat()
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        chunk = fh.read(MAX_DOC_BYTES)
        hasher.update(chunk)
    return f"{stat.st_mtime_ns}:{stat.st_size}:{hasher.hexdigest()[:16]}"


def _read_bounded_text(path: Path) -> tuple[str, str, bool, str | None]:
    """读取受限字节文本并校验读取前后 revision 一致性。

    返回 (text, revision, truncated, error_detail)。
    """
    try:
        stat_before = path.stat()
        with path.open("rb") as fh:
            raw = fh.read(MAX_DOC_BYTES + 1)
        stat_after = path.stat()
        if (stat_before.st_mtime_ns != stat_after.st_mtime_ns
                or stat_before.st_size != stat_after.st_size):
            with path.open("rb") as fh:
                raw = fh.read(MAX_DOC_BYTES + 1)
            stat_after = path.stat()
        truncated = len(raw) > MAX_DOC_BYTES
        if truncated:
            raw = raw[:MAX_DOC_BYTES]
        rev = f"{stat_after.st_mtime_ns}:{stat_after.st_size}:{hashlib.sha256(raw).hexdigest()[:16]}"
        text = raw.decode("utf-8", errors="replace")
        return text, rev, truncated, None
    except (OSError, UnicodeError) as exc:
        return "", "", False, str(exc)


def _classify_partition(repo_root: str | Path, binding: dict[str, Any]) -> str:
    ref = binding.get("target_ref", "")
    fact_type = binding.get("fact_type", "")
    status = binding.get("status", "")
    role = _reference_role(repo_root, ref)
    if role == "HISTORICAL_REFERENCE" or status == "RETIRED":
        return "archive"
    if role == "GENERATED_PROJECTION":
        return "experience"
    if status == "EXPERIMENTAL" or fact_type in ("evidence", "reference"):
        return "experience"
    if fact_type in ("work", "handoff"):
        return "work"
    raw_path = ref.split("::", 1)[0].split("#", 1)[0]
    if fact_type in ("implementation", "source", "code") or Path(raw_path).suffix.lower() == ".py":
        return "source"
    return "canonical"


def _is_private_work_ref(ref: str) -> bool:
    raw = ref.split("::", 1)[0].split("#", 1)[0].replace("\\", "/")
    parts = set(Path(raw).parts)
    return (bool(parts & {"tasks", "transcript", "transcripts", ".omc", ".agentos",
                          ".coop", "sessions", "teams", "secret", "secrets"})
            or any(part == ".env" or part.startswith(".env.") for part in parts)
            or "LEASE.log" in raw)


def _chunk_markdown(text: str, *, subject_ref: str, target_ref: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    chunks: list[dict[str, Any]] = []
    stack: list[tuple[int, str]] = []
    cur_title = target_ref
    cur_start = 1
    buf: list[str] = []

    def _flush(end_line: int) -> None:
        body = "\n".join(buf).strip()
        if not body and cur_title == target_ref:
            return
        parents = " > ".join(t for _, t in stack)
        header = f"[{subject_ref}] {parents}" if parents else f"[{subject_ref}] {cur_title}"
        full_body = f"{header}\n{body}" if body else header
        chunks.append({
            "title": cur_title,
            "body": full_body,
            "citation": f"{target_ref}#L{cur_start}-L{max(cur_start, end_line)}",
        })

    for idx, line in enumerate(lines, 1):
        m = _MD_HEADING_RE.match(line)
        if m:
            _flush(idx - 1)
            level = len(m.group(1))
            heading = m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
            cur_title = heading
            cur_start = idx
            buf = [line]
        else:
            buf.append(line)
    _flush(len(lines))
    if not chunks and text.strip():
        chunks.append({
            "title": target_ref,
            "body": f"[{subject_ref}] {text.strip()}",
            "citation": target_ref,
        })
    return chunks


def _chunk_python(text: str, *, subject_ref: str, target_ref: str) -> list[dict[str, Any]]:
    symbol_filter = target_ref.partition("::")[2] if "::" in target_ref else ""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [{
            "title": target_ref,
            "body": f"[{subject_ref}] {text.strip()}",
            "citation": target_ref,
        }]

    lines = text.splitlines()
    chunks: list[dict[str, Any]] = []

    def _add_node(node: ast.AST, qual_name: str) -> None:
        start = getattr(node, "lineno", 1)
        end = getattr(node, "end_lineno", start)
        src = "\n".join(lines[start - 1:end])
        chunks.append({
            "title": qual_name,
            "body": f"[{subject_ref}] {qual_name}\n{src}",
            "citation": f"{target_ref.split('::', 1)[0]}:: {qual_name}#L{start}-L{end}".replace(":: ", "::"),
        })

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            if not symbol_filter or symbol_filter == node.name:
                _add_node(node, node.name)
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qname = f"{node.name}.{child.name}"
                    if not symbol_filter or symbol_filter in (child.name, qname):
                        _add_node(child, qname)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                not symbol_filter or symbol_filter == node.name):
            _add_node(node, node.name)

    if not chunks and text.strip():
        chunks.append({
            "title": target_ref,
            "body": f"[{subject_ref}] {text.strip()}",
            "citation": target_ref,
        })
    return chunks


def _chunk_document(text: str, *, path: Path, subject_ref: str, target_ref: str,
                    partition: str) -> list[dict[str, Any]]:
    if partition == "work":
        first_line = next((ln.strip() for ln in text.splitlines() if ln.strip()), target_ref)
        return [{
            "title": target_ref,
            "body": f"[{subject_ref}] [work] {first_line}"[:MAX_SNIPPET_CHARS],
            "citation": target_ref,
        }]
    suffix = path.suffix.lower()
    if suffix == ".md":
        chunks = _chunk_markdown(text, subject_ref=subject_ref, target_ref=target_ref)
    elif suffix == ".py":
        chunks = _chunk_python(text, subject_ref=subject_ref, target_ref=target_ref)
    else:
        chunks = [{"title": target_ref, "body": f"[{subject_ref}] {text.strip()}",
                   "citation": target_ref}]
    # 保持语义边界；过长章节/符号分成带原身份的连续片段，不能静默丢掉尾部。
    result = []
    for chunk in chunks:
        body = chunk["body"]
        for offset in range(0, max(1, len(body)), MAX_CHUNK_CHARS):
            result.append({**chunk, "body": body[offset:offset + MAX_CHUNK_CHARS],
                           "title": chunk["title"] + (f" [续{offset // MAX_CHUNK_CHARS}]" if offset else "")})
    return result


def _source_path(repo_root: str | Path, ref: str,
                 allowed_paths: frozenset[str] | Mapping[str, str] | None) -> Path:
    """显式选域时同时检查词法成员与每级软链；不是文件系统沙箱。"""
    if allowed_paths is None:
        return reference_path(repo_root, ref)
    raw = ref.split("::", 1)[0].split("#", 1)[0]
    relative = Path(raw)
    if (not raw or relative.is_absolute() or ".." in relative.parts
            or relative.as_posix() not in allowed_paths or _is_private_work_ref(raw)):
        raise AgentOSError(f"来源不在允许路径内: {ref}")
    if isinstance(allowed_paths, Mapping):
        # 映射只选择逻辑 key；value 不是额外候选。每次实际回源都重新核 pin。
        pinned = allowed_paths[relative.as_posix()]
        physical = _source_path(repo_root, pinned, frozenset({pinned}))
        resolved = reference_path(repo_root, ref)
        if resolved != physical:
            raise AgentOSError(f"逻辑来源指向与固定物理路径不符: {ref}")
        return physical
    path = Path(repo_root).resolve()
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            raise AgentOSError(f"显式来源不允许软链: {ref}")
    resolved = reference_path(repo_root, ref)
    if _is_private_work_ref(resolved.relative_to(Path(repo_root).resolve()).as_posix()):
        raise AgentOSError(f"私有来源不可选: {ref}")
    return resolved


def _freeze_allowed_paths(repo_root: Path,
                          paths: Collection[str] | Mapping[str, str] | None) -> frozenset[str] | Mapping[str, str] | None:
    """入口只复制一次；选择器不能新增 Registry 绑定或授予读取权限。"""
    if paths is None:
        return None
    if isinstance(paths, Mapping):
        selected_pins: dict[str, str] = {}
        for logical, physical in dict(paths).items():
            if not isinstance(logical, str) or not isinstance(physical, str):
                raise TypeError("allowed_paths 映射的逻辑/物理路径必须是字符串")
            if not logical or not physical or any(token in p for p in (logical, physical) for token in ("::", "#")):
                raise ValueError("allowed_paths 映射只接受非空相对路径，不接受锚点")
            key, pin = Path(logical).as_posix(), Path(physical).as_posix()
            if key in selected_pins and selected_pins[key] != pin:
                raise ValueError(f"同一逻辑路径不能固定到多个物理目标: {logical}")
            selected_pins[key] = pin
        frozen = MappingProxyType(selected_pins)
        for logical in frozen:
            try:
                _source_path(repo_root, logical, frozen)
            except (AgentOSError, OSError, ValueError) as exc:
                raise ValueError(f"非法 allowed_paths 固定映射: {logical}") from exc
        return frozen
    if isinstance(paths, (str, bytes)) or not isinstance(paths, Collection):
        raise TypeError("allowed_paths 必须是相对路径集合或逻辑→物理路径映射")
    selected = set()
    for raw in paths:
        if not isinstance(raw, str):
            raise TypeError("allowed_paths 成员必须是字符串")
        if "::" in raw or "#" in raw:
            raise ValueError("allowed_paths 仅接受物理路径，不接受锚点")
        normalized = Path(raw).as_posix()
        try:
            _source_path(repo_root, raw, frozenset({normalized}))
        except (AgentOSError, OSError, ValueError) as exc:
            raise ValueError(f"非法 allowed_paths 成员: {raw}") from exc
        selected.add(normalized)
    return frozenset(selected)


def _path_selected(repo_root: str | Path, ref: str,
                   allowed_paths: frozenset[str] | Mapping[str, str] | None) -> bool:
    if allowed_paths is None:
        return True
    try:
        _source_path(repo_root, ref, allowed_paths)
    except (AgentOSError, OSError, ValueError):
        return False
    return True


def _collect_registry_entries(repo_root: str | Path,
                              partitions: tuple[str, ...] | None = None,
                              scope: str = "", *,
                              allowed_paths: frozenset[str] | Mapping[str, str] | None = None
                              ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """从 Registry 读取待索引条目，保留多 scope 绑定，不扫描私有目录。"""
    problems: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    allowed = set(partitions) if partitions is not None else set(ALL_PARTITIONS)
    scope = (scope or "").strip()
    try:
        all_blocks = registry_reader.blocks(str(Path(repo_root).resolve()))
    except (AgentOSError, OSError, ValueError) as exc:
        problems.append({"kind": "REGISTRY_UNAVAILABLE", "detail": str(exc)})
        return entries, problems, False

    seen_keys: set[tuple[str, str, str, str]] = set()
    truncated_sources = False
    for blk in all_blocks:
        if not isinstance(blk, dict):
            continue
        subject_ref = blk.get("id", "")
        if not subject_ref:
            continue
        knowledge = blk.get("knowledge") or {}
        bindings = knowledge.get("bindings") or []
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            target_ref = binding.get("target_ref", "")
            binding_scope = binding.get("scope", "")
            fact_type = binding.get("fact_type", "")
            if not target_ref or not binding_scope:
                continue
            if scope and binding_scope != scope:
                continue
            if not _path_selected(repo_root, target_ref, allowed_paths):
                continue
            partition = _classify_partition(repo_root, binding)
            if partition not in allowed:
                continue
            if _is_private_work_ref(target_ref):
                problems.append({"kind": "PRIVATE_SOURCE_SKIPPED", "ref": target_ref})
                continue
            try:
                resolved_ref = reference_path(repo_root, target_ref).relative_to(Path(repo_root).resolve()).as_posix()
            except (OSError, ValueError, AgentOSError):
                problems.append({"kind": "PATH_REJECTED", "ref": target_ref})
                continue
            if _is_private_work_ref(resolved_ref):
                problems.append({"kind": "PRIVATE_SOURCE_SKIPPED", "ref": target_ref})
                continue
            if partition in ("canonical", "source") and binding.get("status") != "ADOPTED":
                continue
            key = (subject_ref, binding_scope, fact_type, target_ref)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            if len(entries) >= MAX_SOURCE_RECORDS:
                truncated_sources = True
                break
            entries.append({
                "subject_ref": subject_ref,
                "scope": binding_scope,
                "fact_type": fact_type,
                "target_ref": target_ref,
                "partition": partition,
                "status": binding.get("status", ""),
            })
        if truncated_sources:
            break
    if truncated_sources:
        problems.append({"kind": "SOURCE_LIMIT_REACHED", "limit": MAX_SOURCE_RECORDS})
    return entries, problems, truncated_sources


def _authority_map(repo_root: str | Path, pairs: set[tuple[str, str]],
                   cache: dict[tuple[str, str], dict[str, Any]]) -> None:
    for subject_ref, scope in pairs:
        key = (subject_ref, scope)
        if key in cache:
            continue
        try:
            cache[key] = lookup_project_knowledge(repo_root, subject_ref, scope)
        except (AgentOSError, OSError, ValueError) as exc:
            cache[key] = {"status": "UNKNOWN", "authorities": [], "conflicts": [],
                          "problems": [{"kind": "LOOKUP_FAILED", "detail": str(exc)}]}


def _check_authority(entry: dict[str, Any],
                     cache: dict[tuple[str, str], dict[str, Any]]) -> tuple[bool, str]:
    lookup = cache.get((entry["subject_ref"], entry["scope"]), {})
    if lookup.get("conflicts"):
        return False, entry["subject_ref"]
    for auth in lookup.get("authorities", []):
        if (auth.get("target_ref") == entry["target_ref"]
                and auth.get("scope") == entry["scope"]
                and auth.get("fact_type") == entry["fact_type"]
                and auth.get("authoritative") is True):
            return True, f"{entry['subject_ref']} ({entry['scope']})"
    return False, entry["subject_ref"]


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sources (
            source_key TEXT PRIMARY KEY,
            subject_ref TEXT NOT NULL,
            scope TEXT NOT NULL,
            fact_type TEXT NOT NULL,
            target_ref TEXT NOT NULL,
            partition TEXT NOT NULL,
            workspace TEXT NOT NULL,
            revision TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chunks (
            chunk_id TEXT PRIMARY KEY,
            source_key TEXT NOT NULL,
            subject_ref TEXT NOT NULL,
            scope TEXT NOT NULL,
            fact_type TEXT NOT NULL,
            target_ref TEXT NOT NULL,
            partition TEXT NOT NULL,
            workspace TEXT NOT NULL,
            revision TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            citation TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            chunk_id UNINDEXED,
            title,
            body,
            subject_ref,
            target_ref,
            tokenize='unicode61'
        )
    """)


def _open_db(path: Path, *, readonly: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro" if readonly else str(path),
                           uri=readonly, timeout=SQLITE_TIMEOUT_SEC)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {int(SQLITE_TIMEOUT_SEC * 1000)}")
    return conn


def sync(repo_root: str | Path, root: str = "", *, paths: list[str] | None = None,
         scope: str = "", partitions=None) -> dict[str, Any]:
    """增量同步项目派生 FTS5 索引；仅更新变化文件，删除陈旧投影，不修改源文件。"""
    resolved_repo = Path(repo_root).resolve()
    workspace_str = str(resolved_repo)
    db_file = _db_path(resolved_repo, root)
    scope = (scope or "").strip()
    allowed = _validate_partitions(partitions)
    entries, problems, truncated_sources = _collect_registry_entries(resolved_repo, allowed, scope=scope)

    path_filter: set[str] | None = None
    if paths is not None:
        path_filter = {str(p).split("::", 1)[0].split("#", 1)[0] for p in paths}

    db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = _open_db(db_file)
    try:
        _init_schema(conn)
        existing_rows = list(conn.execute("SELECT source_key, revision, partition, scope, target_ref FROM sources"))
        existing_revs = {row["source_key"]: row["revision"] for row in existing_rows}
        existing_sources = {row["source_key"]: row for row in existing_rows}

        desired_keys: set[str] = set()
        updated = 0
        unchanged = 0
        deleted = 0

        with conn:
            for entry in entries:
                skey = f"{entry['subject_ref']}|{entry['scope']}|{entry['fact_type']}|{entry['target_ref']}"
                desired_keys.add(skey)
                raw_target = entry["target_ref"].split("::", 1)[0].split("#", 1)[0]
                if path_filter is not None and raw_target not in path_filter and entry["target_ref"] not in path_filter:
                    continue

                state = reference_state(resolved_repo, entry["target_ref"])
                if state.get("status") != "RESOLVED":
                    problems.append({"kind": "SOURCE_UNRESOLVED", "ref": entry["target_ref"],
                                     "detail": state.get("detail", state.get("status"))})
                    if skey in existing_revs:
                        conn.execute("DELETE FROM chunks_fts WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE source_key = ?)", (skey,))
                        conn.execute("DELETE FROM chunks WHERE source_key = ?", (skey,))
                        conn.execute("DELETE FROM sources WHERE source_key = ?", (skey,))
                        deleted += 1
                    continue

                try:
                    resolved_path = reference_path(resolved_repo, entry["target_ref"])
                except (AgentOSError, OSError, ValueError) as exc:
                    problems.append({"kind": "PATH_REJECTED", "ref": entry["target_ref"], "detail": str(exc)})
                    continue

                text, rev, truncated, err = _read_bounded_text(resolved_path)
                if err is not None:
                    problems.append({"kind": "SOURCE_UNREADABLE", "ref": entry["target_ref"], "detail": err})
                    continue
                if truncated:
                    problems.append({"kind": "SOURCE_TRUNCATED", "ref": entry["target_ref"], "limit": MAX_DOC_BYTES})

                if existing_revs.get(skey) == rev:
                    unchanged += 1
                    continue

                chunks = _chunk_document(
                    text,
                    path=resolved_path,
                    subject_ref=entry["subject_ref"],
                    target_ref=entry["target_ref"],
                    partition=entry["partition"],
                )
                conn.execute("DELETE FROM chunks_fts WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE source_key = ?)", (skey,))
                conn.execute("DELETE FROM chunks WHERE source_key = ?", (skey,))
                conn.execute(
                    """INSERT OR REPLACE INTO sources
                       (source_key, subject_ref, scope, fact_type, target_ref, partition, workspace, revision)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (skey, entry["subject_ref"], entry["scope"], entry["fact_type"],
                     entry["target_ref"], entry["partition"], workspace_str, rev),
                )
                for idx, chunk in enumerate(chunks):
                    cid = f"{skey}#{idx}"
                    conn.execute(
                        """INSERT INTO chunks
                           (chunk_id, source_key, subject_ref, scope, fact_type, target_ref,
                            partition, workspace, revision, title, body, citation)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (cid, skey, entry["subject_ref"], entry["scope"], entry["fact_type"],
                         entry["target_ref"], entry["partition"], workspace_str, rev,
                         chunk["title"], chunk["body"], chunk["citation"]),
                    )
                    conn.execute(
                        """INSERT INTO chunks_fts (chunk_id, title, body, subject_ref, target_ref)
                           VALUES (?, ?, ?, ?, ?)""",
                        (cid, _normalize_fts_text(chunk["title"]), _normalize_fts_text(chunk["body"]),
                         _normalize_fts_text(entry["subject_ref"]), _normalize_fts_text(entry["target_ref"])),
                    )
                updated += 1

            stale_keys = [k for k in existing_revs if k not in desired_keys]
            for skey in stale_keys:
                source = existing_sources[skey]
                if source["partition"] not in allowed:
                    continue
                if scope and source["scope"] != scope:
                    continue
                if path_filter is not None:
                    ref_part = source["target_ref"].split("::", 1)[0].split("#", 1)[0]
                    if ref_part not in path_filter:
                        continue
                conn.execute("DELETE FROM chunks_fts WHERE chunk_id IN (SELECT chunk_id FROM chunks WHERE source_key = ?)", (skey,))
                conn.execute("DELETE FROM chunks WHERE source_key = ?", (skey,))
                conn.execute("DELETE FROM sources WHERE source_key = ?", (skey,))
                deleted += 1
    finally:
        conn.close()

    status = "PARTIAL" if (problems or truncated_sources) else "COMPLETE"
    return {
        "index_status": status,
        "db_path": str(db_file),
        "workspace": workspace_str,
        "updated": updated,
        "unchanged": unchanged,
        "deleted": deleted,
        "problems": problems,
    }


def _score_text_fallback(terms: list[str], title: str, body: str, subject_ref: str, target_ref: str) -> float:
    hay = f"{title}\n{body}\n{subject_ref}\n{target_ref}".lower()
    score = 0.0
    for term in terms:
        tl = term.lower()
        if tl in hay:
            score += 1.0
        if tl == subject_ref.lower() or tl == target_ref.lower() or tl == title.lower():
            score += 3.0
    return score


def _format_hit(row: dict[str, Any], *, score: float, authoritative: bool,
                authority_owner: str) -> dict[str, Any]:
    body = row["body"]
    return {
        "origin": _ORIGIN,
        "id": row["chunk_id"],
        "title": row["title"],
        "citation": row["citation"],
        "score": float(score),
        "vector_score": 0.0,
        "graph_score": 0.0,
        "authoritative": authoritative,
        "authority_owner": authority_owner,
        "snippet": body[:MAX_SNIPPET_CHARS],
        "text": body,
        "subject_ref": row["subject_ref"],
        "scope": row["scope"],
        "fact_type": row["fact_type"],
        "target_ref": row["target_ref"],
        "revision": row["revision"],
        "partition": row["partition"],
        "workspace": row["workspace"],
    }


def _fallback_search(query: str, repo_root: Path, *, limit: int,
                     allowed: tuple[str, ...], scope: str,
                     reason: dict[str, Any],
                     allowed_paths: frozenset[str] | Mapping[str, str] | None = None) -> dict[str, Any]:
    """当索引缺失或损坏时回退到受限源扫描，不覆盖损坏库，并明确标明 DEGRADED。"""
    terms = _extract_query_terms(query)
    entries, problems, _ = _collect_registry_entries(repo_root, allowed, scope=scope,
                                                    allowed_paths=allowed_paths)
    problems.insert(0, reason)

    cache: dict[tuple[str, str], dict[str, Any]] = {}
    _authority_map(repo_root, {(e["subject_ref"], e["scope"]) for e in entries}, cache)

    workspace_str = str(repo_root)
    hits: list[dict[str, Any]] = []
    for entry in entries:
        try:
            path = _source_path(repo_root, entry["target_ref"], allowed_paths)
        except (AgentOSError, OSError, ValueError) as exc:
            problems.append({"kind": "PATH_REJECTED", "ref": entry["target_ref"], "detail": str(exc)})
            continue
        if not path.is_file():
            continue
        text, rev, truncated, err = _read_bounded_text(path)
        if err is not None:
            problems.append({"kind": "SOURCE_UNREADABLE", "ref": entry["target_ref"], "detail": err})
            continue
        if truncated:
            problems.append({"kind": "SOURCE_TRUNCATED", "ref": entry["target_ref"], "limit": MAX_DOC_BYTES})
        auth, owner = _check_authority(entry, cache)
        for idx, chunk in enumerate(_chunk_document(
            text, path=path, subject_ref=entry["subject_ref"],
            target_ref=entry["target_ref"], partition=entry["partition"],
        )):
            sc = _score_text_fallback(terms, chunk["title"], chunk["body"],
                                      entry["subject_ref"], entry["target_ref"])
            if sc <= 0:
                continue
            row = {
                "chunk_id": f"{entry['subject_ref']}|{entry['scope']}|{entry['fact_type']}|{entry['target_ref']}#{idx}",
                "subject_ref": entry["subject_ref"],
                "scope": entry["scope"],
                "fact_type": entry["fact_type"],
                "target_ref": entry["target_ref"],
                "partition": entry["partition"],
                "workspace": workspace_str,
                "revision": rev,
                "title": chunk["title"],
                "body": chunk["body"],
                "citation": chunk["citation"],
            }
            hits.append(_format_hit(row, score=sc, authoritative=auth, authority_owner=owner))

    hits.sort(key=lambda h: (
        not (h["authoritative"] and h["partition"] == "canonical"),
        -h["authoritative"], -h["score"], h["id"]))
    return {"hits": hits[:limit], "index_status": "DEGRADED", "problems": problems}


def _refresh_if_stale(row: dict[str, Any], repo_root: Path, terms: list[str],
                      problems: list[dict[str, Any]], *,
                      allowed_paths: frozenset[str] | Mapping[str, str] | None = None
                      ) -> tuple[dict[str, Any] | None, float | None]:
    """若磁盘文件相对索引已陈旧，回源读取当前字节重新分块评分，绝不返回旧正文。"""
    try:
        path = _source_path(repo_root, row["target_ref"], allowed_paths)
    except (AgentOSError, OSError, ValueError) as exc:
        problems.append({"kind": "PATH_REJECTED", "ref": row["target_ref"], "detail": str(exc)})
        return None, None
    if not path.is_file():
        problems.append({"kind": "STALE_SOURCE_MISSING", "ref": row["target_ref"]})
        return None, None
    text, cur_rev, truncated, err = _read_bounded_text(path)
    if err is not None:
        problems.append({"kind": "SOURCE_UNREADABLE", "ref": row["target_ref"], "detail": err})
        return None, None
    if truncated:
        problems.append({"kind": "SOURCE_TRUNCATED", "ref": row["target_ref"], "limit": MAX_DOC_BYTES})
    if cur_rev == row["revision"]:
        return row, None

    fresh_chunks = _chunk_document(
        text, path=path, subject_ref=row["subject_ref"],
        target_ref=row["target_ref"], partition=row["partition"],
    )
    best_row = None
    best_score = -1.0
    for idx, ch in enumerate(fresh_chunks):
        sc = _score_text_fallback(terms, ch["title"], ch["body"],
                                  row["subject_ref"], row["target_ref"])
        if sc > best_score:
            best_score = sc
            best_row = {
                **row,
                "chunk_id": f"{row['subject_ref']}|{row['scope']}|{row['fact_type']}|{row['target_ref']}#{idx}",
                "revision": cur_rev,
                "title": ch["title"],
                "body": ch["body"],
                "citation": ch["citation"],
            }
    if best_row is None or best_score <= 0:
        return None, None
    return best_row, best_score


def search(query: str, repo_root: str | Path, root: str = "", *, limit: int = 10,
           partitions: list[str] | tuple[str, ...] | None = None,
           scope: str = "", allowed_paths: Collection[str] | Mapping[str, str] | None = None) -> dict[str, Any]:
    """检索许可来源；allowed_paths 限定排名正文，不限制原权威核验的传递依赖。"""
    query = (query or "").strip()
    if not query:
        raise ValueError("检索查询不能为空")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("limit 必须是正整数")
    allowed = _validate_partitions(partitions)
    resolved_repo = Path(repo_root).resolve()
    allowed_paths = _freeze_allowed_paths(resolved_repo, allowed_paths)
    if allowed_paths is not None and not allowed_paths:
        return {"hits": [], "index_status": "COMPLETE", "problems": []}
    db_file = _db_path(resolved_repo, root)

    if not db_file.is_file():
        return _fallback_search(
            query, resolved_repo, limit=limit, allowed=allowed, scope=scope,
            reason={"kind": "INDEX_MISSING", "path": str(db_file)},
            allowed_paths=allowed_paths,
        )

    terms = _extract_query_terms(query)
    match_expr = _build_fts_match(terms)
    problems: list[dict[str, Any]] = []

    try:
        conn = _open_db(db_file, readonly=True)
        try:
            # 先核对当前许可来源集合与版本，避免新词在旧FTS中零命中而永远不回源。
            entries, entry_problems, truncated = _collect_registry_entries(
                resolved_repo, allowed, scope=scope, allowed_paths=allowed_paths)
            problems.extend(entry_problems)
            placeholders = ",".join("?" for _ in allowed)
            source_sql = f"SELECT source_key, subject_ref, scope, fact_type, target_ref, revision FROM sources WHERE partition IN ({placeholders})"
            source_params = list(allowed)
            if scope:
                source_sql += " AND scope = ?"
                source_params.append(scope)
            saved_rows = [row for row in conn.execute(source_sql, source_params)
                          if _path_selected(resolved_repo, row["target_ref"], allowed_paths)]
            identity_current = all(
                row["source_key"] == f"{row['subject_ref']}|{row['scope']}|{row['fact_type']}|{row['target_ref']}"
                for row in saved_rows)
            saved = {(r["subject_ref"], r["scope"], r["fact_type"], r["target_ref"]): r["revision"]
                     for r in saved_rows}
            live = {(e["subject_ref"], e["scope"], e["fact_type"], e["target_ref"]):
                    _file_revision(_source_path(resolved_repo, e["target_ref"], allowed_paths))
                    for e in entries}
            if not identity_current or saved != live or truncated:
                return _fallback_search(query, resolved_repo, limit=limit, allowed=allowed,
                    scope=scope, reason={"kind": "INDEX_STALE", "detail": "当前许可来源、投影身份或内容版本变化"},
                    allowed_paths=allowed_paths)
            if not match_expr:
                return {"hits": [], "index_status": "COMPLETE", "problems": []}
            placeholders = ",".join("?" for _ in allowed)
            params: list[Any] = [match_expr, *allowed]
            scope_sql = ""
            if scope:
                scope_sql = " AND c.scope = ?"
                params.append(scope)
            source_selection_sql = ""
            if allowed_paths is not None:
                # sources 只读元数据先选域；正文候选必须在 SQL LIMIT 前限定身份。
                if not saved_rows:
                    return {"hits": [], "index_status": "COMPLETE", "problems": problems}
                source_keys = [row["source_key"] for row in saved_rows]
                source_selection_sql = f" AND c.source_key IN ({','.join('?' for _ in source_keys)})"
                params.extend(source_keys)
            params.append(max(limit * 4, 32))
            sql = f"""
                SELECT c.chunk_id, c.subject_ref, c.scope, c.fact_type, c.target_ref,
                       c.partition, c.workspace, c.revision, c.title, c.body, c.citation,
                       bm25(chunks_fts) AS raw_bm25
                FROM chunks_fts
                JOIN chunks c ON chunks_fts.chunk_id = c.chunk_id
                WHERE chunks_fts MATCH ?
                  AND c.partition IN ({placeholders})
                  {scope_sql}
                  {source_selection_sql}
                ORDER BY raw_bm25 ASC
                LIMIT ?
            """
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()
    except (sqlite3.Error, OSError, AgentOSError) as exc:
        return _fallback_search(
            query, resolved_repo, limit=limit, allowed=allowed, scope=scope,
            reason={"kind": "INDEX_CORRUPT_OR_LOCKED", "detail": str(exc)},
            allowed_paths=allowed_paths,
        )

    pairs = {(r["subject_ref"], r["scope"]) for r in rows}
    auth_cache: dict[tuple[str, str], dict[str, Any]] = {}
    _authority_map(resolved_repo, pairs, auth_cache)

    hits: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    q_lower = query.lower()
    for row in rows:
        fresh_row, override_score = _refresh_if_stale(
            row, resolved_repo, terms, problems, allowed_paths=allowed_paths)
        if fresh_row is None:
            continue
        if fresh_row["chunk_id"] in seen_ids:
            continue
        seen_ids.add(fresh_row["chunk_id"])

        auth, owner = _check_authority(fresh_row, auth_cache)
        if override_score is not None:
            score = override_score
        else:
            score = max(0.01, -float(row.get("raw_bm25") or 0.0))
        if (q_lower == fresh_row["subject_ref"].lower()
                or q_lower == fresh_row["target_ref"].lower()
                or q_lower == fresh_row["title"].lower()
                or any(t.lower() in (fresh_row["subject_ref"].lower(), fresh_row["title"].lower())
                       for t in terms)):
            score += 5.0
        hits.append(_format_hit(fresh_row, score=score, authoritative=auth, authority_owner=owner))

    hits.sort(key=lambda h: (
        not (h["authoritative"] and h["partition"] == "canonical"),
        -h["authoritative"], -h["score"], h["id"]))
    status = "PARTIAL" if problems else "COMPLETE"
    return {"hits": hits[:limit], "index_status": status, "problems": problems}


def expand(ref: str, repo_root: str | Path, root: str = "", *,
           partitions: list[str] | tuple[str, ...] | None = None,
           scope: str = "") -> dict[str, Any]:
    """按仓内引用展开当前源文件分块与权威状态；拒绝越出项目路径与越域读取。"""
    allowed = _validate_partitions(partitions)
    scope = (scope or "").strip()
    resolved_repo = Path(repo_root).resolve()
    path = reference_path(resolved_repo, ref)

    entries, reg_problems, _ = _collect_registry_entries(resolved_repo, allowed, scope=scope)
    matching = [e for e in entries if e["target_ref"] == ref or e["target_ref"].split("::", 1)[0] == ref.split("::", 1)[0]]
    if not matching:
        return {
            "ref": ref,
            "status": "SCOPE_DENIED",
            "chunks": [],
            "authoritative": False,
            "authority_owner": "",
            "problems": [*reg_problems, {"kind": "SCOPE_MISMATCH", "ref": ref, "scope": scope}],
        }

    state = reference_state(resolved_repo, ref)
    if state.get("status") != "RESOLVED" or not path.is_file():
        return {
            "ref": ref,
            "status": state.get("status", "MISSING"),
            "chunks": [],
            "authoritative": False,
            "authority_owner": "",
            "problems": [*reg_problems, {"kind": "REF_UNRESOLVED", "ref": ref, "detail": state.get("detail", "")}],
        }

    text, rev, truncated, err = _read_bounded_text(path)
    problems: list[dict[str, Any]] = list(reg_problems)
    if err is not None:
        return {
            "ref": ref,
            "status": "UNREADABLE",
            "chunks": [],
            "authoritative": False,
            "authority_owner": "",
            "problems": [*problems, {"kind": "SOURCE_UNREADABLE", "ref": ref, "detail": err}],
        }
    if truncated:
        problems.append({"kind": "SOURCE_TRUNCATED", "ref": ref, "limit": MAX_DOC_BYTES})

    auth_cache: dict[tuple[str, str], dict[str, Any]] = {}
    _authority_map(resolved_repo, {(e["subject_ref"], e["scope"]) for e in matching}, auth_cache)

    authoritative = False
    authority_owner = ""
    subject_ref = matching[0]["subject_ref"] if matching else ref
    partition = matching[0]["partition"] if matching else (
        "source" if path.suffix.lower() == ".py" else "canonical"
    )
    for entry in matching:
        is_auth, owner = _check_authority(entry, auth_cache)
        if is_auth:
            authoritative = True
            authority_owner = owner
            subject_ref = entry["subject_ref"]
            partition = entry["partition"]
            break

    chunks = _chunk_document(text, path=path, subject_ref=subject_ref,
                             target_ref=ref, partition=partition)
    return {
        "ref": ref,
        "status": "PARTIAL" if problems else "RESOLVED",
        "revision": rev,
        "partition": partition,
        "authoritative": authoritative,
        "authority_owner": authority_owner,
        "chunks": chunks,
        "problems": problems,
    }


def candidates(repo_root: str | Path, root: str = "", *,
               partitions: list[str] | tuple[str, ...] | None = None,
               scope: str = "", limit: int = 256,
               allowed_paths: Collection[str] | Mapping[str, str] | None = None) -> dict[str, Any]:
    """返回许可排名语料的有界 chunks；原权威核验的传递依赖不属于此路径选择器。"""
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ValueError("limit 必须是正整数")
    allowed = _validate_partitions(partitions)
    scope = (scope or "").strip()
    resolved_repo = Path(repo_root).resolve()
    allowed_paths = _freeze_allowed_paths(resolved_repo, allowed_paths)
    entries, problems, _ = _collect_registry_entries(
        resolved_repo, allowed, scope=scope, allowed_paths=allowed_paths)

    cache: dict[tuple[str, str], dict[str, Any]] = {}
    _authority_map(resolved_repo, {(e["subject_ref"], e["scope"]) for e in entries}, cache)

    workspace_str = str(resolved_repo)
    results: list[dict[str, Any]] = []
    for entry in entries:
        try:
            path = _source_path(resolved_repo, entry["target_ref"], allowed_paths)
        except (AgentOSError, OSError, ValueError) as exc:
            problems.append({"kind": "PATH_REJECTED", "ref": entry["target_ref"], "detail": str(exc)})
            continue
        if not path.is_file():
            continue
        text, rev, truncated, err = _read_bounded_text(path)
        if err is not None:
            problems.append({"kind": "SOURCE_UNREADABLE", "ref": entry["target_ref"], "detail": err})
            continue
        if truncated:
            problems.append({"kind": "SOURCE_TRUNCATED", "ref": entry["target_ref"], "limit": MAX_DOC_BYTES})
        auth, owner = _check_authority(entry, cache)
        for idx, chunk in enumerate(_chunk_document(
            text, path=path, subject_ref=entry["subject_ref"],
            target_ref=entry["target_ref"], partition=entry["partition"],
        )):
            row = {
                "chunk_id": f"{entry['subject_ref']}|{entry['scope']}|{entry['fact_type']}|{entry['target_ref']}#{idx}",
                "subject_ref": entry["subject_ref"],
                "scope": entry["scope"],
                "fact_type": entry["fact_type"],
                "target_ref": entry["target_ref"],
                "partition": entry["partition"],
                "workspace": workspace_str,
                "revision": rev,
                "title": chunk["title"],
                "body": chunk["body"],
                "citation": chunk["citation"],
            }
            results.append(_format_hit(row, score=0.0, authoritative=auth, authority_owner=owner))
            if len(results) > limit:
                return {
                    "hits": results[:limit], "candidate_truncated": True,
                    "candidate_limit": limit, "scan_complete": False,
                    "index_status": "PARTIAL",
                    "problems": [*problems, {"kind": "CANDIDATE_LIMIT_REACHED", "limit": limit}],
                }
    return {
        "hits": results, "candidate_truncated": False,
        "candidate_limit": limit, "scan_complete": not problems,
        "index_status": "PARTIAL" if problems else "COMPLETE",
        "problems": problems,
    }
