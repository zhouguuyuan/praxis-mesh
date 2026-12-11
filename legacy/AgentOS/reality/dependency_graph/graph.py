"""实现图：仓库内模块**实际 import 了什么**（静态 AST）。

⛔ 局限写在前头：静态图看不见 `importlib.import_module` / `__import__` / 字符串派发。
所以每个模块带 `dynamic` 标记，并且**逐处记录动态导入站点**：

    字面量目标   `import_module("pkg.mod")`      ⇒ 目标可静态枚举
    前缀模式     `import_module(f"pkg.{name}")`  ⇒ 只有前缀可信
    未知目标     `import_module(name)`           ⇒ 只有「这处枚举不了」可信

⭐ **`sys.path` 注入是第三种「静态看得见但默认会漏掉」的情形**（本仓实测：`coop.py` 用
`sys.path.insert(0, <自身目录>)` 后 `import cooplib`，于是 `cooplib.py` 被误判孤儿 `ABSENT`——
这正是「静态看不见 ⇒ 断言没人用」的不变量违反）。处置：记录注入站点，**能唯一解析就补成真边**，
**解析不唯一或无法解析就记 `UNRESOLVED`**，⛔ 绝不靠猜加边、也绝不靠猜判 `ABSENT`。

结论闭集与 `code_analysis/anchors.py` 一致：`RESOLVED / ABSENT / UNRESOLVED`，⛔ 不塌成两态。
"""
from __future__ import annotations

import ast
import os
import sys

from AgentOS.core.errors import AgentOSError
from AgentOS.reality.discovery import discovery

SCHEMA = "agentos.reality-graph/1"

RESOLVED = "RESOLVED"
ABSENT = "ABSENT"
UNRESOLVED = "UNRESOLVED"

_DYNAMIC_CALLS = {"importlib.import_module", "importlib.reload", "__import__"}
_PATH_CALLS = {"sys.path.insert", "sys.path.append", "sys.path.extend"}
SELF_DIR = "self"
UNKNOWN_DIR = "unknown"                                  # 注入某目录，但静态判不出是哪个
_STDLIB = frozenset(getattr(sys, "stdlib_module_names", ()))


def _file_derived(node, derived: dict) -> bool:
    """表达式是否由 `__file__` 派生（含经过 `HERE = Path(__file__)...` 这类简单绑定）。"""
    if isinstance(node, ast.Name):
        return node.id == "__file__" or node.id in derived
    return any(_file_derived(child, derived) for child in ast.iter_child_nodes(node))


def _own_dir(node, derived: dict, seen: frozenset = frozenset()) -> bool:
    """表达式是否**恰好**指向本文件所在目录（`__file__` + `parent`/`dirname`）。

    ⛔ 只认这一种：`__file__` 派生但指向别处的（如 `Path(__file__).parent.parent / "tools"`）
    一律当作「不可判定目录」，不得当成自身目录去加边。
    """
    if isinstance(node, ast.Name):
        if node.id in derived:
            return node.id in seen or _own_dir(derived[node.id], derived, seen | {node.id})
        return node.id == "dirname"                      # `from os.path import dirname`
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        return True
    if isinstance(node, ast.Call) and _dotted(node.func) == "os.path.dirname":
        return True
    return any(_own_dir(child, derived, seen) for child in ast.iter_child_nodes(node))


def _derived_names(tree) -> dict:
    """模块级 `NAME = <表达式>` 绑定（用于判定 `__file__` 派生与自身目录）。"""
    derived: dict = {}
    assignments = list(ast.walk(tree))
    for _ in range(3):                                   # 少量迭代即可覆盖 `HERE → ROOT`
        for node in assignments:
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            else:
                continue
            if not _file_derived(value, derived):
                continue
            for target in targets:
                if isinstance(target, ast.Name) and derived.get(target.id) is not value:
                    derived[target.id] = value
    return derived


def _dotted(node) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _target(node) -> tuple[str, bool]:
    """动态导入参数 → `(字面量或前缀, 是否模式)`；⛔ 猜不出的目标记空前缀 + 模式。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, False
    if isinstance(node, ast.JoinedStr):
        prefix = ""
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                prefix += part.value
            else:
                break
        return prefix, True
    return "", True


class _Visitor(ast.NodeVisitor):
    def __init__(self, package: str, derived: set[str] | None = None):
        self.package = package
        self.derived = derived or set()
        self.imports: set[str] = set()
        self.sites: list[tuple[str, str, bool]] = []
        self.path_sites: list[dict] = []
        self.strings: set[str] = set()

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and len(node.value) <= 200:
            self.strings.add(node.value)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.add(alias.name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = node.module or ""
        if node.level:
            anchor = self.package.split(".")
            drop = max(0, node.level - 1)
            anchor = anchor[:len(anchor) - drop] if drop <= len(anchor) else []
            parts = [part for part in anchor if part]
            base = ".".join(parts + ([base] if base else []))
        if base:
            self.imports.add(base)
            for alias in node.names:
                self.imports.add(f"{base}.{alias.name}")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        call = _dotted(node.func)
        if call in _DYNAMIC_CALLS:
            literal, pattern = _target(node.args[0]) if node.args else ("", True)
            self.sites.append((call, literal, pattern))
        elif call in _PATH_CALLS:
            # `sys.path.insert(0, X)` / `append(X)` / `extend([X])`：X 决定裸名 import 能落到哪个目录
            for arg in node.args[1:] if call.endswith("insert") else node.args[:1]:
                for expr in (arg.elts if isinstance(arg, (ast.List, ast.Tuple)) else [arg]):
                    self.path_sites.append({"call": call, "dir": _injected_dir(expr, self.derived)})
        self.generic_visit(node)


def _injected_dir(expr, derived: dict) -> str:
    """注入目录：字面量 ⇒ 该字面量；`__file__` + `parent`/`dirname` ⇒ `SELF_DIR`；其余 ⇒ `UNKNOWN_DIR`。"""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if _own_dir(expr, derived):
        return SELF_DIR
    return UNKNOWN_DIR


def _resolve(name: str, known: set[str]) -> str | None:
    """`a.b.c` → 仓库内最长可解析前缀（精确模块或包）。"""
    parts = name.split(".")
    for end in range(len(parts), 0, -1):
        candidate = ".".join(parts[:end])
        if candidate in known:
            return candidate
    return None


def _stem(relative: str) -> str:
    """文件路径 → 它能被 `import <stem>` 命中的名字（`__init__.py` 用包名）。"""
    base = os.path.basename(relative)
    if base == "__init__.py":
        return os.path.basename(os.path.dirname(relative))
    return base[:-3] if base.endswith(".py") else base


def _same_stem(name: str, paths: dict[str, str], exclude: str) -> list[str]:
    """注入目录判不出时，仓库里任何同名的模块都可能被命中（⛔ 只作证据，⛔ 不成边）。

    ⛔ 标准库名不算：`import ast` 即使在注入目录里也只会命中标准库本身，把它算成
    「可能命中仓库里的 `ast.py`」会让真孤儿永远洗不白（假 UNRESOLVED 与假 ABSENT 一样有害）。
    """
    if name in _STDLIB:
        return []
    return sorted(module for module, path in paths.items()
                  if module != exclude and _stem(path) == name)


def _injected_candidates(name: str, directory: str, source_path: str,
                         paths: dict[str, str], exclude: str) -> list[str]:
    """`sys.path` 注入某目录后，裸名 `import <name>` 可能落到哪些仓库内模块。"""
    if "." in name or not name:
        return []
    source_dir = os.path.dirname(source_path)
    literal = directory.lstrip("./").rstrip("/")
    hits = []
    for module, path in paths.items():
        if module == exclude or _stem(path) != name:
            continue
        if directory == SELF_DIR:
            if os.path.dirname(path) == source_dir:
                hits.append(module)
        elif path == f"{literal}/{name}.py" or path == f"{literal}/{name}/__init__.py":
            hits.append(module)
    return sorted(hits)


def build(repo_root: str) -> dict:
    """扫描仓库并返回内部 import 图；解析失败的模块记为 `UNRESOLVED`，⛔ 不当作无依赖。"""
    scan = discovery.scan(repo_root)
    rows = scan["python_modules"]
    paths = {row["module"]: row["path"] for row in rows}
    known = set(paths)
    modules: dict[str, dict] = {}
    sites: list[dict] = []
    unparsed: list[dict] = []
    path_injections: list[dict] = []
    path_literals: dict[str, list[str]] = {}
    for row in rows:
        module, relative = row["module"], row["path"]
        entry = {"path": relative, "imports": [], "external_imports": 0,
                 "dynamic": False, "state": RESOLVED,
                 "entry_point": row["entry_point"], "test": row["test"]}
        path = os.path.join(scan["repo_root"], relative)
        try:
            with open(path, "rb") as handle:
                source = handle.read(discovery.MAX_SOURCE_BYTES)
            tree = ast.parse(source, filename=path)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError) as exc:
            entry["state"] = UNRESOLVED
            unparsed.append({"module": module, "path": relative,
                             "reason": f"AST 不可读：{type(exc).__name__}"})
            modules[module] = entry
            continue
        package = module if relative.endswith("__init__.py") else module.rsplit(".", 1)[0]
        visitor = _Visitor(package, _derived_names(tree))
        visitor.visit(tree)
        internal, external = set(), 0
        unresolved_bare: list[str] = []
        for name in sorted(visitor.imports):
            target = _resolve(name, known)
            if target is None or target == module:
                external += 1
                if target is None and "." not in name:
                    unresolved_bare.append(name)         # 可能由 `sys.path` 注入后才可解析
                continue
            # 导入子模块会执行父包 `__init__` ⇒ 父包同样有消费方（⛔ 否则包永久假孤儿）
            parts = target.split(".")
            for end in range(1, len(parts) + 1):
                ancestor = ".".join(parts[:end])
                if ancestor in known and ancestor != module:
                    internal.add(ancestor)
        for site in visitor.path_sites:
            site["module"] = module
            matched, ambiguous = [], []
            for name in unresolved_bare:
                if site["dir"] == UNKNOWN_DIR:            # 目录判不出 ⇒ 只记「可能命中」，⛔ 不加边
                    matches = _same_stem(name, paths, module)
                else:
                    matches = _injected_candidates(name, site["dir"], relative, paths, module)
                if not matches:
                    continue
                matched.append(name)
                if site["dir"] == UNKNOWN_DIR:
                    ambiguous.extend(matches)
                elif len(matches) == 1:
                    internal.add(matches[0])              # 唯一匹配 ⇒ 这是真实的静态 import
                    site.setdefault("resolved", []).append(matches[0])
                else:
                    ambiguous.extend(matches)             # 多义 ⇒ ⛔ 不猜，留证据
            site["bare_names"] = sorted(matched)
            if ambiguous:
                site["ambiguous"] = sorted(set(ambiguous))
                entry["state"] = UNRESOLVED               # 静态判不出落点 ⇒ 不得判 ABSENT
            path_injections.append(site)
        entry["imports"] = sorted(internal)
        entry["external_imports"] = external
        entry["dynamic"] = bool(visitor.sites)
        if visitor.sites:
            entry["state"] = UNRESOLVED
        for call, literal, pattern in visitor.sites:
            sites.append({"module": module, "call": call,
                          "literal": literal, "pattern": pattern})
        # 按路径调用的消费方（subprocess / 注册表清单）不产生 import 边，只能从字面量看出来
        for literal in visitor.strings:
            if literal.endswith(".py") and "/" in literal:
                path_literals.setdefault(literal.lstrip("./"), []).append(module)
        modules[module] = entry

    return {
        "schema": SCHEMA,
        "repo_root": scan["repo_root"],
        "modules": modules,
        "edges": [[module, target] for module, row in modules.items()
                  for target in row["imports"]],
        "entry_points": sorted(module for module, row in modules.items() if row["entry_point"]),
        "dynamic_sites": sites,
        "path_injections": path_injections,
        "path_literals": path_literals,
        "unparsed": unparsed,
    }


def path_evidence(graph: dict, module: str) -> str:
    """该模块的**文件路径**是否被别处作为字面量引用（按路径调用 / 清单注册）。"""
    path = graph["modules"][module]["path"]
    for literal, sources in (graph.get("path_literals") or {}).items():
        if literal != path and not literal.endswith("/" + path):
            continue
        others = [source for source in sources if source != module]
        if others:
            return f"{others[0]} 以路径字面量引用 {literal!r}"
    return ""


def importers(graph: dict) -> dict[str, list[str]]:
    table: dict[str, list[str]] = {module: [] for module in graph["modules"]}
    for source, target in graph["edges"]:
        table.setdefault(target, []).append(source)
    return table


def dispatch_evidence(graph: dict, module: str) -> str:
    """该模块能否被**某处动态导入站点**触及；返回可复核的线索，空串 = 没有。"""
    for site in graph.get("dynamic_sites") or ():
        literal = site.get("literal", "")
        if not site.get("pattern"):
            if literal == module or literal.startswith(module + "."):
                return f"{site['module']}::{site['call']}({literal!r})"
        elif literal and (module.startswith(literal) or literal.startswith(module + ".")):
            # `f"plugins.{name}"` 既触及子模块，也触及执行其 `__init__` 的父包
            return f"{site['module']}::{site['call']} 前缀 {literal!r}"
    return ""


def unresolvable_sites(graph: dict) -> list[dict]:
    """目标完全枚举不了的站点（`import_module(name)`）——结论上限由此决定。"""
    return [site for site in graph.get("dynamic_sites") or ()
            if site.get("pattern") and not site.get("literal")]


def syspath_evidence(graph: dict, module: str) -> str:
    """该模块能否被某处 `sys.path` 注入后的**裸名**导入命中；空串 = 没有这样的线索。

    ⛔ 这里只产出证据，⛔ 不产出 `ABSENT`：任一命中都必须落到 `UNRESOLVED`。
    """
    stem = _stem(graph["modules"][module]["path"])
    for site in graph.get("path_injections") or ():
        if stem not in (site.get("bare_names") or ()):
            continue
        where = f"{site['module']}::{site['call']}"
        if module in (site.get("resolved") or ()):
            return f"{where} 注入 {site['dir']!r} 后以裸名导入"
        if site["dir"] == UNKNOWN_DIR or site.get("ambiguous"):
            return f"{where} 注入目录不可静态判定，裸名 {stem!r} 可能命中"
    return ""


def orphan_state(graph: dict, module: str) -> tuple[str, str]:
    """无内部 import 方 ⇒ 三态判定；⛔ 有动态派发痕迹时不得判 `ABSENT`。"""
    row = graph["modules"][module]
    if row.get("entry_point"):
        return RESOLVED, ""
    if row["state"] == UNRESOLVED:
        return UNRESOLVED, "该模块 AST 不可读或自身含动态导入，静态图不能证明无人使用"
    evidence = dispatch_evidence(graph, module)
    if evidence:
        return UNRESOLVED, f"可被动态导入触及：{evidence}"
    evidence = path_evidence(graph, module)
    if evidence:
        return UNRESOLVED, f"可按路径被调用：{evidence}"
    evidence = syspath_evidence(graph, module)
    if evidence:
        return UNRESOLVED, f"可由 `sys.path` 注入后裸名导入：{evidence}"
    return ABSENT, ""


def reachable(graph: dict, source: str, target: str) -> tuple[bool, list[str]]:
    """BFS；返回（是否可达，最短路径）。未知模块直接报错，⛔ 不静默当不可达。"""
    modules = graph["modules"]
    for name in (source, target):
        if name not in modules:
            raise AgentOSError(f"实现图里没有模块 {name!r}")
    queue = [(source, [source])]
    seen = {source}
    while queue:
        node, path = queue.pop(0)
        if node == target:
            return True, path
        for nxt in modules[node]["imports"]:
            if nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, path + [nxt]))
    return False, []
