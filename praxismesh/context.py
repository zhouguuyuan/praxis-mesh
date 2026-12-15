"""统一作用域记忆与有界上下文；检索数据从不自动提升为执行指令。"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import time
from typing import Protocol

from .core.store import Store, encode, new_id


class VectorSearch(Protocol):
    """可选本地检索器；只返回候选 ID，不授予读取记录的权限。"""
    def search(self, query: str, limit: int) -> list[str]: ...


@dataclass(frozen=True)
class ContextScope:
    workspace_id: str
    task_id: str | None = None
    slice_id: str | None = None
    session_owner: str | None = None


try:
    from praxismesh_context_kernel import fuse as _fuse
except ModuleNotFoundError as exc:
    if exc.name != "praxismesh_context_kernel":
        raise
    _fuse = None


def reciprocal_rank_fusion(channels: list[list[str]], k: int = 60) -> list[tuple[str, float]]:
    if k < 1:
        raise ValueError("RRF k 必须为正")
    if _fuse is not None and isinstance(k, int) and k < 2**52:
        try:
            return _fuse(channels, k)
        except UnicodeEncodeError:
            pass  # Python 字符串也允许孤立代理码点。
    scores: dict[str, float] = {}
    for channel in channels:
        seen = set()
        for rank, item in enumerate(channel, 1):
            if item in seen:
                continue
            seen.add(item)
            scores[item] = scores.get(item, 0) + 1 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


class ContextEngine:
    def __init__(self, store: Store, vector: VectorSearch | None = None):
        self.store = store
        self.vector = vector
        self.vector_status = {"status": "not_configured"}
        # 能力自有的兼容迁移；不要求 Core 加载记忆插件才可工作。
        columns = {row[1] for row in store.connection.execute("PRAGMA table_info(contexts)")}
        if "updated_at" not in columns:
            with store.schema_transaction() as db:
                columns = {row[1] for row in db.execute("PRAGMA table_info(contexts)")}
                if "updated_at" not in columns:
                    db.execute("ALTER TABLE contexts ADD COLUMN updated_at REAL")

    def workspace_scope(self, workspace_id: str) -> ContextScope:
        if not self.store.connection.execute("SELECT 1 FROM workspaces WHERE id=?", (workspace_id,)).fetchone():
            raise ValueError("工作空间不存在")
        return ContextScope(workspace_id)

    def scope_for_run(self, run_id: str) -> ContextScope:
        row = self.store.connection.execute(
            "SELECT t.workspace_id,t.id,t.slice_id,r.session_id FROM runs r JOIN tasks t ON t.id=r.task_id WHERE r.id=?",
            (run_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Run 不存在；不能从调用方自报的任务片推导权限")
        # 同一原生 Session 也不能跨 Task 获取临时上下文。
        owner = encode([row["id"], row["session_id"] or run_id])
        return ContextScope(row["workspace_id"], row["id"], row["slice_id"], owner)

    def _validate_scope(self, scope: ContextScope):
        self.workspace_scope(scope.workspace_id)
        if scope.task_id:
            row = self.store.connection.execute("SELECT workspace_id,slice_id FROM tasks WHERE id=?", (scope.task_id,)).fetchone()
            if row is None or row["workspace_id"] != scope.workspace_id or row["slice_id"] != scope.slice_id:
                raise ValueError("任务身份或任务片与工作空间不匹配")
        elif scope.slice_id or scope.session_owner:
            raise ValueError("任务片/会话上下文必须具有实际 Task 归属")
        if scope.session_owner:
            try:
                owner = json.loads(scope.session_owner)
            except (TypeError, json.JSONDecodeError) as exc:
                raise ValueError("会话作用域无效") from exc
            if (not isinstance(owner, list) or len(owner) != 2 or owner[0] != scope.task_id
                    or not isinstance(owner[1], str)):
                raise ValueError("会话与当前 Task 不匹配")
            session = self.store.connection.execute(
                "SELECT 1 FROM runs WHERE task_id=? AND (session_id=? OR (session_id IS NULL AND id=?))",
                (scope.task_id, owner[1], owner[1]),
            ).fetchone()
            if session is None:
                raise ValueError("会话没有对应的实际 Run")

    def _visibility(self, scope: ContextScope) -> tuple[str, list]:
        self._validate_scope(scope)
        parts = ["(scope='global' AND owner_id='global')", "(scope='workspace' AND owner_id=?)"]
        params: list = [scope.workspace_id]
        if scope.task_id:
            parts.append("(scope='task' AND owner_id IN (SELECT id FROM tasks WHERE workspace_id=? AND slice_id=?))")
            params.extend([scope.workspace_id, scope.slice_id])
        if scope.session_owner:
            parts.append("(scope='session' AND owner_id=?)")
            params.append(scope.session_owner)
        return "valid=1 AND (" + " OR ".join(parts) + ")", params

    def _owner(self, scope: ContextScope, target: str) -> str:
        self._validate_scope(scope)
        owners = {"global": "global", "workspace": scope.workspace_id,
                  "task": scope.task_id, "session": scope.session_owner}
        if target not in owners or not owners[target]:
            raise ValueError("目标作用域不可用：global/workspace/task/session；私有作用域须从 Run 推导")
        return owners[target]

    def write(self, scope: ContextScope, content: str, *, source: str,
              kind="knowledge", target="workspace") -> dict:
        if not isinstance(content, str) or not content.strip() or len(content) > 64_000:
            raise ValueError("记忆须为 1–64000 字符；不要无差别存入完整会话")
        if not isinstance(source, str) or not source.strip() or len(source) > 2000:
            raise ValueError("记忆须有明确且有界的来源")
        if kind not in {"knowledge", "decision", "experience", "procedure"}:
            raise ValueError("kind 须为 knowledge/decision/experience/procedure")
        owner = self._owner(scope, target)
        record_id = new_id("mem")
        now = time.time()
        with self.store.transaction() as db:
            db.execute("INSERT INTO contexts(id,scope,owner_id,content,source,kind,valid,created_at,updated_at) VALUES(?,?,?,?,?,?,1,?,?)",
                       (record_id, target, owner, content, source, kind, now, now))
            db.execute("INSERT INTO context_fts(context_id,content) VALUES(?,?)", (record_id, content))
            self.store.emit(db, "memory.written", workspace_id=scope.workspace_id,
                            task_id=scope.task_id if target in {"task", "session"} else None,
                            payload={"id": record_id, "scope": target, "kind": kind})
        return self.get(scope, record_id)

    def get(self, scope: ContextScope, record_id: str) -> dict:
        condition, params = self._visibility(scope)
        row = self.store.connection.execute(f"SELECT * FROM contexts WHERE id=? AND {condition}", [record_id, *params]).fetchone()
        if row is None:
            raise ValueError("记忆不存在、已失效或超出当前上下文作用域")
        return {**dict(row), "instruction_priority": "data_only"}

    def update(self, scope: ContextScope, record_id: str, *, content: str | None = None,
               source: str | None = None) -> dict:
        current = self.get(scope, record_id)
        body = current["content"] if content is None else content
        origin = current["source"] if source is None else source
        if not isinstance(body, str) or not body.strip() or len(body) > 64_000:
            raise ValueError("更新记忆须为 1–64000 字符")
        if not isinstance(origin, str) or not origin.strip() or len(origin) > 2000:
            raise ValueError("记忆来源无效")
        with self.store.transaction() as db:
            db.execute("UPDATE contexts SET content=?,source=?,updated_at=? WHERE id=?",
                       (body, origin, time.time(), record_id))
            db.execute("DELETE FROM context_fts WHERE context_id=?", (record_id,))
            db.execute("INSERT INTO context_fts(context_id,content) VALUES(?,?)", (record_id, body))
            self.store.emit(db, "memory.updated", workspace_id=scope.workspace_id,
                            task_id=scope.task_id if current["scope"] in {"task", "session"} else None,
                            payload={"id": record_id, "scope": current["scope"], "kind": current["kind"]})
        return self.get(scope, record_id)

    def invalidate(self, scope: ContextScope, record_id: str) -> dict:
        current = self.get(scope, record_id)
        with self.store.transaction() as db:
            db.execute("UPDATE contexts SET valid=0,updated_at=? WHERE id=?", (time.time(), record_id))
            self.store.emit(db, "memory.invalidated", workspace_id=scope.workspace_id,
                            task_id=scope.task_id if current["scope"] in {"task", "session"} else None,
                            payload={"id": record_id, "scope": current["scope"], "kind": current["kind"]})
        return {"id": record_id, "valid": False}

    def search(self, scope: ContextScope, query: str, *, limit=10) -> list[dict]:
        if not isinstance(query, str) or not query.strip() or len(query) > 400 or not 1 <= limit <= 100:
            raise ValueError("查询须为 1–400 字符，limit 须为 1–100")
        condition, params = self._visibility(scope)
        tokens = re.findall(r"\w+", query, flags=re.UNICODE)[:16]
        channels: list[list[str]] = []
        if tokens:
            match = " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)
            rows = self.store.connection.execute(
                f"SELECT c.id FROM context_fts f JOIN contexts c ON c.id=f.context_id WHERE context_fts MATCH ? AND {condition} ORDER BY rank LIMIT ?",
                [match, *params, limit * 2],
            )
            channels.append([row[0] for row in rows])
        # unicode61 不提供中文分词；有界字面匹配补足中文子串，不将用户输入当 FTS 语法。
        literal = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = self.store.connection.execute(
            f"SELECT id FROM contexts WHERE {condition} AND content LIKE ? ESCAPE '\\' ORDER BY updated_at DESC,created_at DESC LIMIT ?",
            [*params, "%" + literal + "%", limit * 2],
        )
        channels.append([row[0] for row in rows])
        self.vector_status = {"status": "not_configured"}
        if self.vector is not None:
            # 向量索引只能提高当前可见记录的排序，不能绕过 SQLite 的作用域/失效过滤。
            try:
                candidates = self.vector.search(query, min(limit * 2, 200))
                if not isinstance(candidates, list) or any(not isinstance(item, str) for item in candidates):
                    raise ValueError("向量检索器须返回记录 ID 列表")
                channels.append(candidates[:200])
                self.vector_status = {"status": "available"}
            except Exception as exc:
                # 可选能力失败不关闭 FTS5；不将异常中的路径、内容或凭据复制进上下文。
                self.vector_status = {"status": "degraded", "error_type": type(exc).__name__[:80], "fallback": "sqlite_fts5"}
        ranked = reciprocal_rank_fusion(channels)
        output = []
        for start in range(0, len(ranked), limit):
            # 检索期间归属可能发生变化；按批复核，向量候选不能绕过可见性过滤。
            self._validate_scope(scope)
            batch = ranked[start:start + limit]
            ids = [record_id for record_id, _ in batch]
            placeholders = ",".join("?" for _ in ids)
            rows = self.store.connection.execute(
                f"SELECT * FROM contexts WHERE id IN ({placeholders}) AND {condition}",
                [*ids, *params],
            )
            visible = {row["id"]: row for row in rows}
            for record_id, score in batch:
                if record_id in visible:
                    output.append({**visible[record_id], "instruction_priority": "data_only",
                                   "score": score, "retrieval": "rrf"})
                    if len(output) == limit:
                        return output
        return output

    def build(self, run_id: str, *, query: str | None = None, max_chars=16_000, include_retrieval=True) -> dict:
        if type(max_chars) is not int or not 1000 <= max_chars <= 200_000:
            raise ValueError("上下文字符预算须为 1000–200000；不是估计 token 数")
        content_limit = max_chars - 128  # 为预算元数据预留空间，实际返回 JSON 仍落在总预算内。
        scope = self.scope_for_run(run_id)
        task = dict(self.store.connection.execute("SELECT * FROM tasks WHERE id=?", (scope.task_id,)).fetchone())
        records = self.search(scope, query or task["goal"][:400], limit=10) if include_retrieval else []
        result = {
            "schema": "agentos.context/1", "instruction_priority": "data_only",
            "workspace_id": scope.workspace_id, "task_id": scope.task_id, "slice_id": scope.slice_id,
            "task": {"goal": task["goal"], "context": task["context"],
                     "constraints": json.loads(task["constraints_json"]),
                     "acceptance": json.loads(task["acceptance_json"])},
            "project_regions": [], "memories": [], "truncated": False,
            "retrieval": {"vector": self.vector_status if include_retrieval else {"status": "not_requested"}},
        }
        base_size = len(encode(result))
        if base_size > content_limit:
            raise ValueError("任务目标和约束已超过预算；提高 max_chars，不静默截断用户目标")

        # 空数组的括号已计入基础大小；紧凑 JSON 每项仅增加自身和可选的逗号。
        added = 0

        def append_if_fits(items, item):
            nonlocal added
            delta = len(encode(item)) + int(bool(items))
            # 标记从 false 变为 true 后少一个字符。
            if base_size + added + delta - int(result["truncated"]) > content_limit:
                result["truncated"] = True
                return False
            items.append(item)
            added += delta
            return True

        project = None
        if include_retrieval:
            project = self.store.connection.execute(
                "SELECT payload_json FROM project_maps WHERE workspace_id=?", (scope.workspace_id,)
            ).fetchone()
        if project:
            document = json.loads(project[0])
            regions = document.get("physical", {}).get("regions", [])
            if len(regions) > 100:
                result["truncated"] = True
            for region in regions[:100]:
                item = {key: region.get(key) for key in ["id", "path", "responsibility", "understanding"]}
                if not append_if_fits(result["project_regions"], item):
                    break
        for row in records:
            item = {key: row[key] for key in ["id", "scope", "kind", "source", "updated_at"]}
            item.update(content=row["content"][:4000], excerpt_truncated=len(row["content"]) > 4000,
                        instruction_priority="data_only")
            if not append_if_fits(result["memories"], item):
                break
            if item["excerpt_truncated"]:
                result["truncated"] = True
        result["budget"] = {"unit": "characters", "limit": max_chars, "used_content_chars": len(encode(result))}
        return result
