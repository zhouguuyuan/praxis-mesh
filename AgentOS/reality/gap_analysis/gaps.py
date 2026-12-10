"""缺口分析：把「静态实现图」翻译成**能分配给人的缺口清单**。

    ORPHAN       非入口、非测试模块，静态图里没有任何仓库内 import 方，
                 也没有任何动态导入站点能触及它
    UNRESOLVED   同上，但该模块自身含动态导入 / AST 不可读 / 能被动态导入站点触及
                 ⇒ ⛔ 只能报「静态看不见」，不得报「没人用」

⚠️ **结论上限**：仓库里若有 `import_module(name)` 这类目标无法枚举的站点，
`ORPHAN` 就只能读作「静态不可见消费方」，报告会同时给出站点数与处所。

⭐ 与 `code_analysis/paths.py` 的分工：那里核验 **Mission 显式声明的节点序列**；
这里只看**代码自身**的 import 结构。两者都不替换运行期消费证据。
"""
from __future__ import annotations

from AgentOS.reality.dependency_graph.graph import (  # noqa: F401
    ABSENT,
    RESOLVED,
    UNRESOLVED,
    build,
    dispatch_evidence,
    importers,
    orphan_state,
    reachable,
    syspath_evidence,
    unresolvable_sites,
)

SCHEMA = "agentos.reality-gaps/1"
DEFAULT_LIMIT = 200


def orphans(graph: dict, *, limit: int = DEFAULT_LIMIT, include_tests: bool = False) -> dict:
    """列出无静态 import 方的模块；超限截断并显式标注，⛔ 不静默丢件。"""
    table = importers(graph)
    rows, tests = [], 0
    for module in sorted(graph["modules"]):
        row = graph["modules"][module]
        if table.get(module):
            continue
        if row.get("test") and not include_tests:
            if not row.get("entry_point"):
                tests += 1
            continue
        state, reason = orphan_state(graph, module)
        if state == RESOLVED:
            continue
        rows.append({"module": module, "path": row["path"],
                     "status": state, "reason": reason,
                     "dispatch_literal": dispatch_evidence(graph, module)})
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    blind = unresolvable_sites(graph)
    injections = graph.get("path_injections") or []
    return {
        "schema": SCHEMA,
        "total": len(rows),
        "counts": dict(sorted(counts.items())),
        "returned": min(len(rows), max(0, limit)),
        "truncated": len(rows) > max(0, limit),
        "excluded_test_modules_without_importer": tests,
        "unresolvable_dynamic_sites": blind[:20],
        "unresolvable_dynamic_sites_total": len(blind),
        "path_injection_sites_total": len(injections),
        "bound": ("ABSENT 只表示静态图里没有消费方；"
                  f"仓库有 {len(blind)} 处动态导入目标无法静态枚举、"
                  f"{len(injections)} 处 `sys.path` 注入，不得据此断言运行期无人使用"),
        "rows": rows[:max(0, limit)],
    }


def summary(graph: dict, *, limit: int = DEFAULT_LIMIT) -> dict:
    """一次给全：模块数、边数、入口数、不可解析件与孤儿候选。"""
    return {
        "schema": SCHEMA,
        "repo_root": graph["repo_root"],
        "modules": len(graph["modules"]),
        "edges": len(graph["edges"]),
        "entry_points": len(graph["entry_points"]),
        "dynamic_sites_total": len(graph["dynamic_sites"]),
        "unparsed": graph["unparsed"][:limit],
        "unparsed_total": len(graph["unparsed"]),
        "orphans": orphans(graph, limit=limit),
    }


def _adjacency(graph: dict) -> dict[str, set[str]]:
    adjacency: dict[str, set[str]] = {module: set() for module in graph["modules"]}
    for source, target in graph["edges"]:
        if source in adjacency and target in adjacency:
            adjacency[source].add(target)
    return adjacency


def _strongly_connected(nodes: list[str], adjacency: dict[str, set[str]]) -> list[list[str]]:
    """迭代版 Tarjan：返回全部 SCC（含单点）。递归版在 2k 模块的仓上会撞递归上限。"""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: dict[str, bool] = {}
    stack: list[str] = []
    counter = [0]
    components: list[list[str]] = []
    for root in nodes:
        if root in index:
            continue
        index[root] = low[root] = counter[0]
        counter[0] += 1
        stack.append(root)
        on_stack[root] = True
        work = [(root, iter(sorted(adjacency.get(root, ()))))]
        while work:
            node, edges = work[-1]
            advanced = False
            for target in edges:
                if target not in index:
                    index[target] = low[target] = counter[0]
                    counter[0] += 1
                    stack.append(target)
                    on_stack[target] = True
                    work.append((target, iter(sorted(adjacency.get(target, ())))))
                    advanced = True
                    break
                if on_stack.get(target):
                    low[node] = min(low[node], index[target])
            if advanced:
                continue
            work.pop()
            if low[node] == index[node]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack[member] = False
                    component.append(member)
                    if member == node:
                        break
                components.append(sorted(component))
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
    return components


def cycles(graph: dict, *, limit: int = DEFAULT_LIMIT) -> dict:
    """构建期 import 环（SCC 规模 > 1，或自环）。

    ⛔ 只报「构建期互相 import」，不判它是否合法：运行期的状态反馈环可能是设计如此。
    判「这个环该不该拆」需要契约与运行证据，不在本模块的结论范围内。

    ⚠️ 包初始化噪声：`import pkg.sub` 会执行 `pkg/__init__`，图里同时有 `pkg → pkg.sub`
    与 `pkg.sub → pkg` 两条边。这类环全部由父子包边构成时标 `package_initialization_only`，
    与跨模块互相 import 分开报——⛔ 不把两者混成一个数。
    """
    adjacency = _adjacency(graph)
    packages = {module for module, row in graph["modules"].items()
                if str(row.get("path", "")).endswith("__init__.py")}

    def _ancestor_pair(left: str, right: str) -> bool:
        """两条边是否只是「子模块 ↔ 其父包」：一侧是另一侧的点号前缀且前者是包。"""
        for child, parent in ((left, right), (right, left)):
            if parent in packages and child.startswith(parent + "."):
                return True
        return False

    found = []
    for component in _strongly_connected(sorted(graph["modules"]), adjacency):
        members = set(component)
        self_loop = len(component) == 1 and component[0] in adjacency.get(component[0], ())
        if len(component) == 1 and not self_loop:
            continue
        internal = [(source, target) for source in component
                    for target in adjacency.get(source, ()) if target in members]
        only_package_edges = bool(internal) and all(
            _ancestor_pair(source, target) for source, target in internal) and not self_loop
        found.append({"modules": component, "size": len(component),
                      "self_loop": self_loop,
                      "package_initialization_only": only_package_edges})
    found.sort(key=lambda row: (-row["size"], row["modules"]))
    cross = [row for row in found if not row["package_initialization_only"]]
    return {"schema": SCHEMA, "total": len(found), "cross_module_total": len(cross),
            "package_initialization_total": len(found) - len(cross),
            "returned": min(len(found), max(0, limit)),
            "truncated": len(found) > max(0, limit), "rows": found[:max(0, limit)],
            "bound": ("只表示构建期 import 互相依赖；⛔ 不判断运行期反馈环是否合法；"
                      "`package_initialization_only` 的环由父包 `__init__` 与子模块互相引用造成")}


def _articulation_points(nodes: list[str], neighbors: dict[str, set[str]]) -> list[str]:
    """无向投影上的割点（迭代版 Tarjan），按模块名排序返回。"""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    parent: dict[str, str | None] = {}
    children: dict[str, int] = {}
    counter = [0]
    points: set[str] = set()
    for root in nodes:
        if root in index:
            continue
        index[root] = low[root] = counter[0]
        counter[0] += 1
        parent[root] = None
        children[root] = 0
        work = [(root, iter(sorted(neighbors.get(root, ()))))]
        while work:
            node, edges = work[-1]
            advanced = False
            for target in edges:
                if target not in index:
                    index[target] = low[target] = counter[0]
                    counter[0] += 1
                    parent[target] = node
                    children[target] = 0
                    children[node] += 1
                    work.append((target, iter(sorted(neighbors.get(target, ())))))
                    advanced = True
                    break
                if target != parent[node]:
                    low[node] = min(low[node], index[target])
            if advanced:
                continue
            work.pop()
            if work:
                upper = work[-1][0]
                low[upper] = min(low[upper], low[node])
                if parent[upper] is not None and low[node] >= index[upper]:
                    points.add(upper)
        if children[root] > 1:
            points.add(root)
    return sorted(points)


def blockers(graph: dict, *, limit: int = 20) -> dict:
    """割点：去掉它会让无向投影更碎 ⇒ 粗粒度阻塞信号。

    ⚠️ 结论上限：无向投影忽略了方向，也忽略动态导入站点；它回答「这个模块是否是大量
    静态连接的必经点」，⛔ 不回答「这条 Mission 路径会不会断」（那要看 `paths.py` 与运行证据）。
    """
    adjacency = _adjacency(graph)
    neighbors: dict[str, set[str]] = {module: set() for module in graph["modules"]}
    for source, targets in adjacency.items():
        for target in targets:
            neighbors[source].add(target)
            neighbors[target].add(source)
    importer_count = importers(graph)
    rows = [{"module": module, "path": graph["modules"][module]["path"],
             "importers": len(importer_count.get(module, ())),
             "imports": len(adjacency.get(module, ()))}
            for module in _articulation_points(sorted(graph["modules"]), neighbors)]
    rows.sort(key=lambda row: (-row["importers"], -row["imports"], row["module"]))
    return {"schema": SCHEMA, "total": len(rows), "returned": min(len(rows), max(0, limit)),
            "truncated": len(rows) > max(0, limit), "rows": rows[:max(0, limit)],
            "bound": ("无向投影上的割点，只说明它是大量静态连接的必经点；"
                      "⛔ 不代表某条 Mission 路径会断，也不含动态导入与运行证据")}
