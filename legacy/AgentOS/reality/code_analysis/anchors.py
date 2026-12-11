"""工程现实认知：**代码里真正存在什么**。

⭐ 与设计态的分工（`AgentOS/README.md::§5`）：
- 设计事实的权威 = 业务项目的架构登记（本仓 `architecture/`）——AgentOS **只读**；
- 观测事实 = 本模块现读出来的结果，带版本与时刻。

⛔ 静态分析找不到某条连接，**不等于**该连接不存在（动态派发、插件注册、消息队列都可能
让 AST 看不见）。所以结论闭集是 `RESOLVED / ABSENT / UNRESOLVED` 三态，⛔ 不塌成两态。
"""
from __future__ import annotations

import ast
import os

from AgentOS.core import persistence

RESOLVED = "RESOLVED"
ABSENT = "ABSENT"
UNRESOLVED = "UNRESOLVED"


def _has_symbol(body, names) -> bool:
    """在 AST body 里找 `a.b.c`（类属性链只走 ClassDef）。"""
    head, rest = names[0], names[1:]
    for node in body:
        if getattr(node, "name", None) == head:
            if not rest:
                return True
            return isinstance(node, ast.ClassDef) and _has_symbol(node.body, rest)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == head for t in targets):
                return not rest
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                imported_name = alias.asname if alias.asname else alias.name
                if imported_name == head:
                    return not rest
    return False


def anchor_state(anchor: str, repo_root: str | None = None) -> tuple[str, str]:
    """`path::symbol` → `(三态, 说明)`。⛔ 点号锚点不吃行号。"""
    if "::" not in anchor:
        return UNRESOLVED, "锚点格式须为 `完整路径::符号名`（禁行号）"
    rel, _, symbol = anchor.partition("::")
    rel, symbol = rel.strip(), symbol.strip()
    root = os.path.realpath(os.path.abspath(repo_root or persistence.REPO_ROOT))
    path = os.path.realpath(rel if os.path.isabs(rel) else os.path.join(root, rel))
    try:
        if os.path.commonpath((root, path)) != root:
            return UNRESOLVED, f"锚点路径超出仓库根目录：{rel}"
    except ValueError:
        return UNRESOLVED, f"锚点路径超出仓库根目录：{rel}"
    if not os.path.isfile(path):
        return ABSENT, f"锚点文件不存在：{rel}"
    if not rel.endswith(".py"):
        return RESOLVED, f"非 Python 件只核存在性：{rel}"
    try:
        with open(path, encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
    except (SyntaxError, UnicodeDecodeError, OSError) as exc:
        return UNRESOLVED, f"锚点文件读不出 AST：{type(exc).__name__}"
    if not _has_symbol(tree.body, symbol.split(".")):
        return ABSENT, f"符号 {symbol!r} 未在 {rel} 中被定义"
    return RESOLVED, ""


def anchor_problem(anchor: str, repo_root: str | None = None) -> str:
    """解析不到 ⇒ 返回原因；解析得到 ⇒ `""`。"""
    state, detail = anchor_state(anchor, repo_root)
    return "" if state == RESOLVED else detail
