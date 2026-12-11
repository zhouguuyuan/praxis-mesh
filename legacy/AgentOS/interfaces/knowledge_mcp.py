"""任务范围固定的知识 MCP 薄适配；复用项目权威、检索和原租约回写。

运行示例（使用已安装 mcp==2.3.0 的独立解释器）：
    python -m AgentOS.interfaces.knowledge_mcp --repo-root /project --root /state \
        --subject B50.01 --scope feature.redundancy

默认只读；显式 --allow-write 仅启用受原任务租约/CAS 约束的 apply_change，
不代替平台工具权限、任务认领或正式采用决定。stdio 是唯一传输，不监听网络。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from AgentOS.core.errors import AgentOSError
from AgentOS.knowledge import compiler, project
from AgentOS.knowledge.retrieval import index, retrieval
from AgentOS.knowledge.retrieval import service as query_service
from AgentOS.missions.decomposition import tasks

MAX_RESPONSE_BYTES = 64 * 1024
_PARTITIONS = ("canonical", "source")
_PRIVATE_PARTS = frozenset({
    ".agentos", ".claude", ".omc", ".git", ".worktrees", "secret", "secrets",
    "transcript", "transcripts", "mailbox", "mailboxes", "_sessions", "handoffs",
})


class KnowledgeAccessError(AgentOSError):
    """请求超出启动时已确定的对象或公开引用范围。"""


class KnowledgeService:
    """每个进程固定一个已解析工程对象/精确 scope，不接受工具参数更换根。"""

    def __init__(self, *, repo_root: str | Path, root: str | Path,
                 subject: str, scope: str, allow_write: bool = False, socket_path: str | Path = "",
                 query_timeout_seconds: float = 120.0):
        self.repo_root = Path(repo_root).resolve(strict=True)
        self.root = Path(root).resolve(strict=True)
        if not self.repo_root.is_dir() or not self.root.is_dir():
            raise KnowledgeAccessError("项目与状态根必须是已存在的目录")
        if not scope or any(char in scope for char in "*?[]"):
            raise KnowledgeAccessError("MCP 启动必须声明非空、精确的 scope")
        self.scope = scope
        self.allow_write = allow_write
        initial = project.lookup_project_knowledge(self.repo_root, subject, scope)
        if len(initial.get("subjects", [])) != 1 or initial["conflicts"]:
            raise KnowledgeAccessError("启动对象未唯一解析；先用 lookup 核对身份/范围")
        self.subject = initial["subjects"][0]["ref"]
        if not self._current()["authorities"]:
            raise KnowledgeAccessError("启动对象没有当前可公开读取的权威引用")
        self.socket_path = str(Path(socket_path).resolve(strict=True)) if socket_path else ""
        self.server_id = ""
        self.query_timeout_seconds = query_timeout_seconds
        if self.socket_path:
            self.server_id = query_service.validate_binding(
                query_service.request(self.socket_path, action="status"),
                repo_root=self.repo_root, root=self.root, scope=self.scope, partitions=_PARTITIONS)

    def _public_ref(self, ref: str) -> bool:
        """限制传输可访问的公开文件，不把仓内路径解析当作全仓读取许可。"""
        try:
            path = project.reference_path(self.repo_root, ref)
            raw = Path(ref.split("::", 1)[0].split("#", 1)[0])
            for parts in (raw.parts, path.relative_to(self.repo_root).parts):
                if any(part in _PRIVATE_PARTS or part == ".env" or part.startswith(".env.")
                       or part.endswith(".gpg") for part in parts):
                    return False
            return project._reference_role(self.repo_root, ref) == "CURRENT"
        except (AgentOSError, OSError, RuntimeError, ValueError):
            return False

    def _current(self) -> dict:
        current = project.lookup_project_knowledge(self.repo_root, self.subject, self.scope)
        if current.get("conflicts"):
            raise KnowledgeAccessError("当前对象权威已冲突；暂停该对象读取/发布并重新协调")
        # 只导出当前公开权威，不把候选/历史/证据正文加入 MCP 默认读域。
        authorities = [row for row in current.get("authorities", [])
                       if row.get("fact_type") not in project.REFERENCE_FACTS
                       and self._public_ref(row["target_ref"])]
        return {**current, "authorities": authorities, "candidates": []}

    def _check_subject(self, query: str) -> dict:
        found = project.lookup_project_knowledge(self.repo_root, query, self.scope)
        if ([row["ref"] for row in found.get("subjects", [])] != [self.subject]
                or found.get("conflicts")):
            raise KnowledgeAccessError("请求超出进程启动时固定的 subject/scope")
        return self._current()

    def _allowed_ref(self, ref: str) -> str:
        allowed = {row["target_ref"] for row in self._current()["authorities"]}
        if not isinstance(ref, str) or ref not in allowed or not self._public_ref(ref):
            raise KnowledgeAccessError("引用不属于此对象当前允许的公开绑定；不可扩大到任意仓内文件")
        return ref

    @staticmethod
    def _bounded(result: dict) -> dict:
        if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_RESPONSE_BYTES:
            raise KnowledgeAccessError("结果超过64 KiB；请缩小查询/符号，或通过原CLI定向读取")
        return result

    def lookup(self, query: str = "") -> dict:
        """查固定对象的现行权威；别名可用，但不能查询其他对象。"""
        return self._bounded(self._check_subject(query or self.subject))

    def search(self, query: str, limit: int = 10) -> dict:
        """在固定 scope 的当前公开分区检索，不读取会话/观察记忆。"""
        if not isinstance(query, str) or not query.strip() or len(query.encode("utf-8")) > 4096:
            raise KnowledgeAccessError("query 必须是非空且不超过4 KiB的文本")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 25:
            raise KnowledgeAccessError("limit 必须在1..25之间")
        current = self._current()
        allowed = {row["target_ref"] for row in current["authorities"]}
        shared = {}
        if self.socket_path:
            response = query_service.request(self.socket_path, query, limit=limit,
                                             expected_server_id=self.server_id,
                                             timeout_seconds=self.query_timeout_seconds)
            if response.get("status") != "OK":
                raise KnowledgeAccessError(f"共享查询失败，未回退到其他读域：{response.get('error', response)}")
            result = response["result"]
            shared = {key: response[key] for key in ("pid", "server_id", "execution_mode", "resource_admission")}
        else:
            result = retrieval.search(query, str(self.root), repo_root=self.repo_root,
                                      scope=self.scope, partitions=list(_PARTITIONS), limit=limit, method="lexical")
        hits = [row for row in result.get("hits", [])
                if row.get("target_ref") in allowed and row.get("scope") == self.scope]
        status = result.get("project_index", {})
        return self._bounded({"query": query, "subject_ref": self.subject, "scope": self.scope,
                              "hits": hits, "index_status": status.get("index_status", "UNKNOWN"),
                              **({"service": shared} if shared else {}),
                              "boundary": "检索只提供当前公开对象引用，不是执行或科学采用证明。"})

    def expand(self, ref: str) -> dict:
        """按 lookup/search 的 target_ref 展开，拒绝任意文件及历史/私有路径。"""
        return self._bounded(index.expand(self._allowed_ref(ref), self.repo_root,
                                          str(self.root), partitions=list(_PARTITIONS), scope=self.scope))

    def related(self, limit: int = 10) -> dict:
        """仅查询固定对象的跨 Mission 公共协调元数据，不读取任何任务片正文。"""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 25:
            raise KnowledgeAccessError("limit 必须在1..25之间")
        self._current()
        result = tasks.related(str(self.root), targets=[
            {"ref": self.subject, "scope": self.scope, "intent": "READ"}], repo_root=str(self.repo_root))
        rows = result["tasks"]
        return self._bounded({**result, "tasks": rows[:limit], "truncated": len(rows) > limit})

    def submit_delta(self, delta: dict[str, Any], *, apply_change: bool = False,
                     mission_id: str = "", task_id: str = "", owner: str = "", token: str = "") -> dict:
        """默认只生成候选；写入需启动允许且携带原任务/owner/fencing token。"""
        if not isinstance(delta, dict) or delta.get("scope") != self.scope:
            raise KnowledgeAccessError("delta.scope 必须等于启动时固定的 scope")
        self._check_subject(delta.get("subject_ref", ""))
        if delta.get("target_ref"):
            self._allowed_ref(delta["target_ref"])
        prepared = compiler.prepare(self.repo_root, delta)
        if prepared.get("target_ref"):
            self._allowed_ref(prepared["target_ref"])
        if not apply_change:
            return self._bounded(prepared)
        if not self.allow_write:
            raise KnowledgeAccessError("本进程只读；需由启动方显式 --allow-write，工具参数不能提权")
        if not all(isinstance(value, str) and value for value in (mission_id, task_id, owner, token)):
            raise KnowledgeAccessError("apply_change 需要实际 mission_id/task_id/owner/token")
        if delta.get("operation", "update") != "update":
            raise KnowledgeAccessError("仅 update 增量可以申请正文修改")
        return self._bounded(compiler.apply(
            repo_root=self.repo_root, root=str(self.root), mission_id=mission_id,
            task_id=task_id, owner=owner, token=token, delta=delta))


def create_server(service: KnowledgeService):
    """延迟导入官方 SDK；普通知识CLI无须安装MCP依赖。"""
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    def invoke(action, *args, **kwargs):
        try:
            return action(*args, **kwargs)
        except (AgentOSError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    server = MCPServer("AgentOS Knowledge", instructions=(
        "仅访问启动时固定对象的当前公开知识。lookup/search返回target_ref后按需expand；"
        "related仅返回公共协调元数据。submit_delta默认只准备候选；写入仍需原任务租约/CAS。"))

    @server.tool(name="knowledge.lookup")
    def lookup(query: str = "") -> dict[str, Any]:
        """查当前固定对象/别名的权威，不允许更换项目或scope。"""
        return invoke(service.lookup, query)

    @server.tool(name="knowledge.search")
    def search(query: str, limit: int = 10) -> dict[str, Any]:
        """检索当前对象的公开知识，返回可进一步展开的target_ref。"""
        return invoke(service.search, query, limit)

    @server.tool(name="knowledge.expand")
    def expand(ref: str) -> dict[str, Any]:
        """展开当前对象已允许的target_ref，不接受任意文件路径。"""
        return invoke(service.expand, ref)

    @server.tool(name="knowledge.related")
    def related(limit: int = 10) -> dict[str, Any]:
        """查看同对象的公共任务协调元数据，不读取会话或任务片私有正文。"""
        return invoke(service.related, limit)

    @server.tool(name="knowledge.submit_delta")
    def submit_delta(delta: dict[str, Any], apply_change: bool = False,
                     mission_id: str = "", task_id: str = "", owner: str = "", token: str = "") -> dict[str, Any]:
        """准备知识增量；写入需显式apply_change和有效原任务租约，且启动方已允许。"""
        return invoke(service.submit_delta, delta, apply_change=apply_change, mission_id=mission_id,
                      task_id=task_id, owner=owner, token=token)

    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", required=True, help="固定项目根")
    parser.add_argument("--root", required=True, help="固定现有AgentOS状态根")
    parser.add_argument("--subject", required=True, help="当前工程对象ID或精确别名")
    parser.add_argument("--scope", required=True, help="该对象精确适用范围")
    parser.add_argument("--socket", default="", help="显式复用同项目/状态根/scope/分区的共享查询服务；不自动启动或回退")
    parser.add_argument("--query-timeout-seconds", type=float, default=120.0,
                        help="共享查询结果等待1..300秒；须由启动方限制在外层任务剩余预算内")
    parser.add_argument("--allow-write", action="store_true", help="允许申请原任务租约内的CAS写入")
    args = parser.parse_args(argv)
    service = KnowledgeService(repo_root=args.repo_root, root=args.root, subject=args.subject,
                               scope=args.scope, allow_write=args.allow_write, socket_path=args.socket,
                               query_timeout_seconds=args.query_timeout_seconds)
    create_server(service).run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
