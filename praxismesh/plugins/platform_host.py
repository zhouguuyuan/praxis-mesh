"""可信宿主显式绑定平台只读能力；插件不能选择另一 Workspace/Run。"""
from __future__ import annotations

from .manifest import PluginError
from .sdk import HostServices


def _arguments(arguments, allowed=()):
    if arguments.keys() - set(allowed):
        raise PluginError("invalid_data", "能力参数含未知字段；Workspace/Run/Task 身份只能由可信宿主绑定")


def _integer(value, name, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise PluginError("invalid_data", f"{name} 必须是 {minimum}..{maximum} 的整数")
    return value


def _text(value, byte_limit):
    if not isinstance(value, str):
        return value, False
    raw = value.encode("utf-8")
    return raw[:byte_limit].decode("utf-8", errors="ignore"), len(raw) > byte_limit


def platform_host(platform, *, workspace_id: str | None = None, run_id: str | None = None) -> HostServices:
    """返回固定作用域的 HostServices；不扫描、不创建 Run，不自动授予插件权限。

    project.map 提供已保存地图的有界区域摘要；context.search 复用四级检索。
    只有显式绑定真实 Run 才提供 task.get；作用域由平台推导，不接收片身份。
    SQLite 所属线程内调用，不能把此对象缓存为多请求共享的权限上下文。
    """
    engine = platform.context(workspace_id=workspace_id, run_id=run_id)
    initial = engine.scope_for_run(run_id) if run_id is not None else engine.workspace_scope(workspace_id)

    def scope():
        current = engine.scope_for_run(run_id) if run_id is not None else engine.workspace_scope(workspace_id)
        if (current.workspace_id, current.task_id, current.slice_id) != (
                initial.workspace_id, initial.task_id, initial.slice_id):
            raise PluginError("scope_changed", "绑定的 Run 归属已变化；请由可信宿主重新绑定")
        return current

    def project_map(arguments, invocation):
        _arguments(arguments, {"offset", "limit"})
        offset = _integer(arguments.get("offset", 0), "offset", 0, 1_000_000)
        limit = _integer(arguments.get("limit", 10), "limit", 1, 10)
        document = platform.project_map(scope().workspace_id)
        if document is None:
            return {"status": "missing", "instruction_priority": "data_only", "regions": [], "total_regions": 0}
        regions = document.get("physical", {}).get("regions", [])
        selected = []
        for region in regions[offset:offset + limit]:
            row = {key: region.get(key) for key in ("id", "understanding")}
            row["path"], row["path_truncated"] = _text(region.get("path"), 1024)
            row["responsibility"], row["responsibility_truncated"] = _text(region.get("responsibility"), 2048)
            selected.append(row)
        return {"schema": document.get("schema"), "status": document.get("status", "unknown"),
                "generated_at": document.get("generated_at"),
                "runtime_verified": document.get("semantic", {}).get("runtime_verified"),
                "model_understanding": document.get("semantic", {}).get("model_understanding", "unknown"),
                "regions": selected, "total_regions": len(regions), "offset": offset,
                "next_offset": offset + len(selected) if offset + len(selected) < len(regions) else None,
                "instruction_priority": "data_only"}

    def search(arguments, invocation):
        _arguments(arguments, {"query", "limit"})
        query = arguments.get("query")
        if not isinstance(query, str) or not query.strip() or len(query) > 400:
            raise PluginError("invalid_data", "query 必须是 1..400 字符的非空文本")
        limit = _integer(arguments.get("limit", 10), "limit", 1, 10)
        results = []
        for record in engine.search(scope(), query, limit=limit):
            row = {key: record.get(key) for key in (
                "id", "scope", "kind", "valid", "created_at", "updated_at", "score", "retrieval")}
            row["content"], row["content_truncated"] = _text(record["content"], 3072)
            row["source"], row["source_truncated"] = _text(record["source"], 1024)
            row["instruction_priority"] = "data_only"
            results.append(row)
        return {"records": results, "vector_status": dict(engine.vector_status),
                "instruction_priority": "data_only"}

    def task_get(arguments, invocation):
        _arguments(arguments)
        task = platform.tasks.get(scope().task_id)
        goal, truncated = _text(task.goal, 4096)
        return {"id": task.id, "workspace_id": task.workspace_id, "slice_id": task.slice_id,
                "status": task.status, "goal": goal, "goal_truncated": truncated,
                "instruction_priority": "data_only"}

    host = HostServices()
    host.register("project.map", project_map, required_permissions={"workspace.read"})
    host.register("context.search", search, required_permissions={"context.read"})
    if run_id is not None:
        host.register("task.get", task_get, required_permissions={"context.read"})
    return host
