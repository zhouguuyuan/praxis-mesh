"""记录完整性自检：**门禁吃进去的那份记录本身有没有坏**。

⭐ 与 `verification/acceptance/` 的分工（⛔ 不重叠）：
- `acceptance` 判**交付**：引用能否解析、运行证据是否成立；
- 这里判**记录结构**：id 是否重复、Task 依赖是否成环、行为字段是否残缺。

为什么需要它：Mission 是手可编辑的 JSON。一个重复 id 会让「按 id 找行」静默选到错行；
一个依赖环会让每个任务都「等人」，而 `finalize`/`plan` 都只会说「前置未完成」——
不说「永远不可能完成」。这类坏记录能在完成门禁之前就被点名。

⛔ 只读：不改状态、不修数据、不代替人决定怎么修。
"""
from __future__ import annotations

SCHEMA = "agentos.static-checks/1"

#: 每类记录必须有的字段（缺了就是坏行，⛔ 不按默认值补齐）
REQUIRED = {
    "acceptance": ("id",),
    "evidence": ("id", "kind", "ref"),
    "edges": ("edge_id", "producer", "consumer", "contract", "owner"),
    "tasks": ("task_id", "goal", "status"),
    "dissents": ("dissent_id", "target", "claim", "evidence", "severity", "status"),
    "required_paths": ("path_id", "nodes", "owner", "contract"),
}
ID_FIELD = {"acceptance": "id", "evidence": "id", "edges": "edge_id", "tasks": "task_id",
            "dissents": "dissent_id", "required_paths": "path_id"}


def _rows(data: dict, key: str, defects: list[dict]) -> list[dict]:
    value = data.get(key, [])
    if not isinstance(value, list):
        defects.append({"check": "row-container-invalid", "where": key,
                        "detail": f"{key} 必须是列表，实际是 {type(value).__name__}"})
        return []
    out = []
    for index, row in enumerate(value):
        if not isinstance(row, dict):
            defects.append({"check": "row-container-invalid", "where": f"{key}[{index}]",
                            "detail": f"行必须是对象，实际是 {type(row).__name__}"})
            continue
        out.append(row)
    return out


def _duplicates(rows: list[dict], field: str, where: str, defects: list[dict]) -> None:
    seen: dict[str, int] = {}
    for row in rows:
        value = row.get(field)
        if not isinstance(value, str) or not value:
            continue
        seen[value] = seen.get(value, 0) + 1
    for ident, count in sorted(seen.items()):
        if count > 1:
            defects.append({"check": "duplicate-id", "where": where, "id": ident, "count": count,
                            "detail": f"{where} 里 {ident} 出现 {count} 次 ⇒ 按 id 取行会静默选错"})


def _missing_fields(rows: list[dict], key: str, defects: list[dict]) -> None:
    for row in rows:
        for field in REQUIRED[key]:
            if field not in row or row[field] in (None, ""):
                ident = row.get(ID_FIELD[key], "?")
                defects.append({"check": "row-incomplete", "where": f"{key}:{ident}",
                                "field": field, "detail": f"{key} 行 {ident} 缺字段 {field}"})


def _cycles(nodes: dict[str, list[str]]) -> list[list[str]]:
    """DFS 找环；返回去重后的环路径（每个环给一条代表路径）。"""
    found: list[list[str]] = []
    state: dict[str, int] = {}          # 0=未访问 1=栈中 2=完成
    stack: list[str] = []

    def walk(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in nodes.get(node, ()):
            if nxt not in nodes:
                continue
            if state.get(nxt, 0) == 1:
                found.append(stack[stack.index(nxt):] + [nxt])
            elif state.get(nxt, 0) == 0:
                walk(nxt)
        stack.pop()
        state[node] = 2

    for node in sorted(nodes):
        if state.get(node, 0) == 0:
            walk(node)
    return found


def check(mission) -> dict:
    """返回结构化缺陷清单；空列表 = 记录结构自洽（⛔ 不表示交付完成）。"""
    data = mission.data
    defects: list[dict] = []
    rows = {key: _rows(data, key, defects) for key in REQUIRED}
    for key, items in rows.items():
        _duplicates(items, ID_FIELD[key], key, defects)
        _missing_fields(items, key, defects)

    task_ids = {row.get("task_id") for row in rows["tasks"] if row.get("task_id")}
    graph: dict[str, list[str]] = {}
    for row in rows["tasks"]:
        task_id = row.get("task_id")
        if not task_id:
            continue
        deps = row.get("depends_on") or []
        if not isinstance(deps, list):
            defects.append({"check": "row-container-invalid", "where": f"tasks:{task_id}",
                            "detail": "depends_on 必须是列表"})
            deps = []
        for dep in deps:
            if dep not in task_ids:
                defects.append({"check": "task-dependency-missing", "task": task_id,
                                "dependency": dep,
                                "detail": f"Task {task_id} 依赖了不存在的 Task {dep!r}"})
        graph[task_id] = [dep for dep in deps if dep in task_ids]
    for cycle in _cycles(graph):
        defects.append({"check": "task-dependency-cycle", "tasks": cycle,
                        "detail": f"Task 依赖成环：{' → '.join(cycle)} ⇒ 这些任务永远不会进入可开工状态"})

    counts: dict[str, int] = {}
    for row in defects:
        counts[row["check"]] = counts.get(row["check"], 0) + 1
    return {
        "schema": SCHEMA,
        "mission_id": mission.mission_id,
        "status": "OK" if not defects else "DEFECTS",
        "counts": dict(sorted(counts.items())),
        "defects": defects,
        "bound": "本检查只判记录结构自洽；交付是否完成由 `agentos finalize` 判定。",
    }
