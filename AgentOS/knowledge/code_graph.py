"""现有 code-review-graph 的有界只读投影；静态关系不证明运行消费者。"""
from __future__ import annotations

import ast
import hashlib
import re
import sqlite3
from pathlib import Path

from AgentOS.knowledge.project import (
    _reference_role,
    lookup_project_knowledge,
    reference_path,
)

from AgentOS.core.errors import AgentOSError
from AgentOS.reality.code_analysis.anchors import _has_symbol

MAX_SEEDS = 16
MAX_NODES = 64
MAX_EDGES = 128
MAX_FILE_BYTES = 1024 * 1024
SOURCE_ROOTS = ("start", "packages", "apps", "infra", "tools", "tests", "configs")
SOURCE_SUFFIXES = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go",
                   ".rs", ".c", ".cpp", ".h", ".hpp", ".java", ".sh"}
NODE_COLUMNS = {"kind", "name", "qualified_name", "file_path", "file_hash",
                "line_start", "line_end", "signature"}
EDGE_COLUMNS = {"kind", "source_qualified", "target_qualified", "file_path", "line",
                "confidence_tier"}
BOUNDARY = "只报告当前源码的静态图候选；无边不等于无消费者，CONFIG/RUNTIME 证据仍为 UNKNOWN。"


def _source_ref(root: Path, raw: str) -> str:
    """同时约束词法和实际路径；索引中的绝对路径只能落在本项目。"""
    path = Path(raw)
    if path.is_absolute():
        path = path.relative_to(root)
    ref = path.as_posix()
    resolved = reference_path(root, ref)
    if (not path.parts or path.parts[0] not in SOURCE_ROOTS
            or resolved.relative_to(root).parts[0] not in SOURCE_ROOTS
            or any(part.startswith(".") or part.lower() in {"secret", "secrets"}
                   for part in (*path.parts, *resolved.relative_to(root).parts))
            or _reference_role(root, ref) != "CURRENT"):
        raise ValueError("不是允许的现役源码路径")
    return ref


def _scopes(root: Path, scope: str) -> list[str]:
    if not scope:
        return list(SOURCE_ROOTS)
    try:
        return [_source_ref(root, scope.rstrip("/"))]
    except (AgentOSError, OSError, ValueError, RuntimeError):
        knowledge = lookup_project_knowledge(root, scope, scope)
        if knowledge["status"] not in {"RESOLVED", "PARTIAL"}:
            return []
        refs = [row["target_ref"] for row in knowledge["authorities"]]
        refs.extend(ref for row in knowledge["subjects"] for ref in row.get("anchors", []))
        allowed = []
        for ref in refs:
            try:
                allowed.append(_source_ref(root, ref.partition("::")[0]))
            except (AgentOSError, OSError, ValueError, RuntimeError):
                continue
        return list(dict.fromkeys(allowed))


def _within(ref: str, scopes: list[str]) -> bool:
    return any(ref == prefix or ref.startswith(prefix + "/") for prefix in scopes)


def _like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _path_filter(root: Path, scopes: list[str]) -> tuple[str, list[str]]:
    clauses, parameters = [], []
    for ref in scopes:
        for prefix in (ref, str(root / ref)):
            clauses.append("(file_path = ? OR file_path LIKE ? ESCAPE '\\')")
            parameters.extend((prefix, _like(prefix) + "/%"))
    return "(" + " OR ".join(clauses) + ")", parameters


def related(query: str, repo_root: str | Path, *, limit: int = 10, scope: str = "") -> dict:
    """读取有限种子和一跳关系；图失效时返回具名降级，不修改任何索引。"""
    if not isinstance(query, str) or not query.strip() or len(query) > 512:
        raise ValueError("query 必须是 1..512 字符的非空字符串")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
        raise ValueError("limit 必须是 1..50 的整数")
    if not isinstance(scope, str) or len(scope) > 512:
        raise ValueError("scope 必须是至多 512 字符的字符串")
    query, root = query.strip(), Path(repo_root).resolve()
    result = {"query": query, "scope": scope, "hits": [], "status": "UNAVAILABLE",
              "index_status": "UNAVAILABLE", "problems": [], "boundary": BOUNDARY,
              "evidence_type": "STATIC", "runtime_evidence": "UNKNOWN"}
    scopes = _scopes(root, scope)
    if not scopes:
        result["status"] = "UNRESOLVED"
        result["problems"].append({"kind": "SCOPE_UNRESOLVED"})
        return result
    database = root / ".code-review-graph" / "graph.db"
    if not database.is_file() or database.is_symlink() or database.resolve().parent != root / ".code-review-graph":
        result["problems"].append({"kind": "GRAPH_UNAVAILABLE"})
        return result
    connection = None
    problems = result["problems"]
    try:
        connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        steps = 0

        def bounded():
            nonlocal steps
            steps += 1
            return steps > 2500

        connection.set_progress_handler(bounded, 2000)
        connection.execute("BEGIN")
        for table, required in (("nodes", NODE_COLUMNS), ("edges", EDGE_COLUMNS)):
            # 表名是源码常量，查询参数不参与 SQL 结构。
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            if not required <= columns:
                problems.append({"kind": "GRAPH_SCHEMA_UNSUPPORTED", "table": table})
                return result
        filter_sql, filter_args = _path_filter(root, scopes)
        seeds = {}

        def select_seeds(condition, args):
            rows = connection.execute(
                f"SELECT * FROM nodes WHERE {filter_sql} AND ({condition}) LIMIT ?",
                [*filter_args, *args, MAX_SEEDS + 1]).fetchall()
            for row in rows[:MAX_SEEDS]:
                if len(seeds) >= MAX_SEEDS:
                    problems.append({"kind": "SEED_BUDGET"})
                    break
                seeds[row["qualified_name"]] = dict(row)
            if len(rows) > MAX_SEEDS:
                problems.append({"kind": "SEED_BUDGET"})

        # 精确图身份和路径不需要向量，也不受 FTS 分词影响。
        select_seeds("qualified_name = ?", [query])
        ref_query, _, symbol = query.partition("::")
        try:
            ref = _source_ref(root, ref_query)
            refs = (ref, str(root / ref))
            if symbol:
                select_seeds("qualified_name IN (?, ?)", [r + "::" + symbol for r in refs])
            elif Path(ref).suffix:
                select_seeds("file_path IN (?, ?)", list(refs))
        except (AgentOSError, OSError, ValueError, RuntimeError):
            pass
        if not seeds:
            knowledge = lookup_project_knowledge(root, query, scope if scope not in SOURCE_ROOTS else "")
            for row in knowledge.get("authorities", [])[:MAX_SEEDS]:
                try:
                    path, _, name = row["target_ref"].partition("::")
                    ref = _source_ref(root, path)
                    if name:
                        select_seeds("qualified_name IN (?, ?)", [ref + "::" + name, str(root / ref) + "::" + name])
                    else:
                        select_seeds("file_path IN (?, ?)", [ref, str(root / ref)])
                except (AgentOSError, OSError, ValueError, RuntimeError):
                    continue
        if not seeds:
            has_fts = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='nodes_fts' AND type='table'").fetchone()
            if has_fts:
                phrase = '"' + query.replace('"', '""') + '"'
                select_seeds("id IN (SELECT rowid FROM nodes_fts WHERE nodes_fts MATCH ?)", [phrase])
            else:
                select_seeds("name = ? OR name LIKE ? ESCAPE '\\'", [query, "%" + _like(query) + "%"])

        file_cache, nodes, relations = {}, {}, {}

        def current_node(row):
            name = row["qualified_name"]
            if name in nodes:
                return nodes[name]
            if len(nodes) >= MAX_NODES:
                return None
            nodes[name] = None
            try:
                if (any(not isinstance(row[key], str) for key in ("kind", "name", "qualified_name", "file_path"))
                        or not isinstance(row["signature"], (str, type(None)))):
                    raise ValueError("NODE_UNVERIFIED")
                ref = _source_ref(root, row["file_path"])
                if not _within(ref, scopes) or Path(ref).suffix not in SOURCE_SUFFIXES:
                    return None
                if ref not in file_cache:
                    with reference_path(root, ref).open("rb") as handle:
                        raw = handle.read(MAX_FILE_BYTES + 1)
                    if len(raw) > MAX_FILE_BYTES:
                        raise ValueError("SOURCE_BUDGET")
                    file_cache[ref] = (hashlib.sha256(raw).hexdigest(), raw)
                revision, raw = file_cache[ref]
                if not isinstance(row["file_hash"], str) or not re.fullmatch(r"[0-9a-f]{64}", row["file_hash"]):
                    raise ValueError("HASH_UNVERIFIED")
                if revision != row["file_hash"]:
                    raise ValueError("SOURCE_STALE")
                sym = name.partition("::")[2]
                # 数据库没有符号则只报告文件；不能把任意另一文件的符号接过来。
                if row["kind"] != "File" and not sym:
                    raise ValueError("SYMBOL_UNVERIFIED")
                if sym and name.partition("::")[0] not in (ref, str(root / ref)):
                    raise ValueError("SYMBOL_PATH_MISMATCH")
                if sym and Path(ref).suffix == ".py" and not _has_symbol(ast.parse(raw).body, sym.split(".")):
                    raise ValueError("SYMBOL_UNVERIFIED")
                start, end = row["line_start"], row["line_end"]
                if not isinstance(start, int) or not isinstance(end, int) or not 1 <= start <= end <= raw.count(b"\n") + 1:
                    raise ValueError("LINES_UNVERIFIED")
                target = ref + ("::" + sym if sym else "")
                hit = {"origin": "project.code_graph", "partition": "source", "id": target, "title": row["name"],
                       "citation": f"{ref}:{start}", "target_ref": target, "file_path": ref,
                       "scope": scope, "signature": row["signature"], "line_start": start,
                       "line_end": end, "revision": revision, "freshness": "CURRENT",
                       "score": 1.0 if name in seeds else 0.5, "graph_score": 0.0,
                       "relations": [], "evidence_type": "STATIC", "confidence_tier": "EXTRACTED",
                       "authoritative": False, "authority_owner": "source graph reference"}
                nodes[name] = hit
                return hit
            except (AgentOSError, OSError, ValueError, RuntimeError, SyntaxError, UnicodeError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                # 不泄漏被拒绝的路径、源码或数据库原始异常正文。
                problems.append({"kind": reason if reason in {"SOURCE_BUDGET", "HASH_UNVERIFIED", "SOURCE_STALE", "SYMBOL_UNVERIFIED", "SYMBOL_PATH_MISMATCH", "LINES_UNVERIFIED"} else "SOURCE_UNAVAILABLE"})
                return None

        for row in seeds.values():
            if current_node(row) is None:
                continue
            name = row["qualified_name"]
            for column in ("source_qualified", "target_qualified"):
                edges = connection.execute(f"SELECT * FROM edges WHERE {column}=? LIMIT ?", (name, MAX_EDGES + 1)).fetchall()
                if len(edges) > MAX_EDGES:
                    problems.append({"kind": "EDGE_BUDGET"})
                for edge in edges[:MAX_EDGES]:
                    if len(relations) >= MAX_EDGES:
                        break
                    key = (edge["kind"], edge["source_qualified"], edge["target_qualified"], edge["file_path"], edge["line"])
                    if key in relations:
                        continue
                    endpoints = []
                    for qualified in (edge["source_qualified"], edge["target_qualified"]):
                        node = connection.execute("SELECT * FROM nodes WHERE qualified_name=?", (qualified,)).fetchone()
                        endpoints.append(current_node(node) if node is not None else None)
                    if not all(endpoints):
                        problems.append({"kind": "EDGE_ENDPOINT_UNVERIFIED"})
                        continue
                    try:
                        callsite = _source_ref(root, edge["file_path"])
                    except (AgentOSError, OSError, ValueError, RuntimeError):
                        problems.append({"kind": "EDGE_LOCATION_UNVERIFIED"})
                        continue
                    # 静态提取边必须来自已核实的源端文件，目标端 current 不足以证明调用处 current。
                    if (callsite != endpoints[0]["file_path"]
                            or not isinstance(edge["line"], int)
                            or not endpoints[0]["line_start"] <= edge["line"] <= endpoints[0]["line_end"]):
                        problems.append({"kind": "EDGE_LOCATION_UNVERIFIED"})
                        continue
                    if edge["kind"] not in {"CALLS", "IMPORTS_FROM", "INHERITS", "IMPLEMENTS",
                                            "REFERENCES", "CONTAINS", "TESTS", "DECORATES",
                                            "RETURNS", "USES_TYPE", "DEPENDS_ON", "OVERRIDES",
                                            "EXPORTS", "RE_EXPORTS", "READS_FROM", "WRITES_TO"}:
                        problems.append({"kind": "EDGE_KIND_UNVERIFIED"})
                        continue
                    relation = {"kind": edge["kind"], "source": endpoints[0]["id"],
                                "target": endpoints[1]["id"], "file_path": callsite,
                                "line": edge["line"], "evidence_type": "STATIC",
                                "confidence_tier": edge["confidence_tier"] if edge["confidence_tier"] in {"EXTRACTED", "INFERRED", "HEURISTIC", "RESOLVED"} else "UNKNOWN"}
                    relations[key] = relation
                    for endpoint in {hit["id"]: hit for hit in endpoints}.values():
                        direction = ("SELF" if relation["source"] == relation["target"] else
                                     "OUTGOING" if endpoint["id"] == relation["source"] else "INCOMING")
                        endpoint["relations"].append({**relation, "direction": direction})
                        endpoint["graph_score"] = 1.0
        if len(nodes) >= MAX_NODES:
            problems.append({"kind": "NODE_BUDGET"})
        hits = [hit for name, hit in nodes.items()
                if hit is not None and (name in seeds or hit["relations"])]
        result["hits"] = sorted(hits, key=lambda hit: (-hit["score"], -hit["graph_score"], hit["id"]))[:limit]
        if len(hits) > limit:
            result["truncated"] = True
        if not hits and any(p["kind"] == "SOURCE_STALE" for p in problems):
            state = "STALE"
        else:
            state = "PARTIAL" if problems else ("CURRENT" if hits else "NO_MATCH")
        result.update(status=state, index_status=state, scanned_nodes=len(nodes))
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as exc:
        result.update(status="UNAVAILABLE", index_status="UNAVAILABLE", hits=[])
        problems.append({"kind": "GRAPH_QUERY_BUDGET" if isinstance(exc, sqlite3.OperationalError) and "interrupted" in str(exc) else "GRAPH_UNREADABLE"})
    finally:
        if connection is not None:
            connection.close()
    # 坏边数量不应让上下文随索引规模增长。
    result["problems"] = list({row["kind"]: row for row in problems}.values())
    return result
