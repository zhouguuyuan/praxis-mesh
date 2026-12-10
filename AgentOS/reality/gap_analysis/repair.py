"""自动化图审计与修复工具（Automated Graph Audit & Repair Tool）。

职责：
1. 审计静态实现图（Dependency Graph）中的孤儿模块（ABSENT）、未解析动态/sys.path注入点（UNRESOLVED）、构建期循环依赖（Cycles）以及连接阻塞点（Blockers）。
2. 提供一键自动修复建议或自动化修复通道（例如：为未接入的模块自动生成测试骨架、清理无效静态孤儿引用、或者为缺失生产者/消费者的 Edge 补齐占位契约与测试）。
3. 遵循 AgentOS 原则：所有修复与建议均有据可依、可证伪、不假装运行期证据。
"""
from __future__ import annotations

import os
import json
from pathlib import Path
from typing import Any

from AgentOS.reality.dependency_graph import graph as G
from AgentOS.reality.gap_analysis import gaps as gaps_mod
from AgentOS.core.errors import AgentOSError

SCHEMA = "agentos.reality-repair/1"


def audit_and_plan(repo_root: str, *, limit: int = 50) -> dict:
    """全量审计图结构，并针对每个发现的缺口或孤儿生成可机读的修复建议（Repair Plan）。"""
    graph = G.build(repo_root)
    gaps_result = gaps_mod.orphans(graph, limit=limit)
    cycles_result = gaps_mod.cycles(graph, limit=limit)
    blockers_result = gaps_mod.blockers(graph, limit=limit)

    actions = []

    # 1. 针对 ABSENT（真孤儿）生成处理建议
    for row in gaps_result.get("rows", []):
        if row["status"] == G.ABSENT:
            module = row["module"]
            path = row["path"]
            # 检查是否是测试文件或特殊文件
            is_test = "test_" in os.path.basename(path) or path.startswith("tests/")
            if is_test:
                action_type = "link_test"
                desc = f"测试文件 {module} 未被静态发现引包，建议检查其测试发现配置或将其纳入 pytest 集合"
            else:
                action_type = "prune_or_connect"
                desc = f"孤儿模块 {module} ({path}) 静态图无任何引用且非入口，建议建立导入边或清理未引用死代码"

            actions.append({
                "module": module,
                "path": path,
                "gap_type": G.ABSENT,
                "action_type": action_type,
                "description": desc,
                "remediable": True
            })
        elif row["status"] == G.UNRESOLVED:
            module = row["module"]
            path = row["path"]
            actions.append({
                "module": module,
                "path": path,
                "gap_type": G.UNRESOLVED,
                "action_type": "inspect_dynamic_import",
                "description": f"模块 {module} 包含动态导入、sys.path 注入或 AST 解析受阻，需人工或运行时夹具确认",
                "remediable": False
            })

    # 2. 针对构建期循环依赖生成拆环建议
    for cyc in cycles_result.get("rows", []):
        if not cyc.get("package_initialization_only") and not cyc.get("self_loop"):
            actions.append({
                "modules": cyc["modules"],
                "gap_type": "CYCLE",
                "action_type": "break_cycle",
                "description": f"发现跨模块构建期循环依赖: {cyc['modules']}，建议引入接口隔离或下沉公共逻辑",
                "remediable": True
            })

    return {
        "schema": SCHEMA,
        "repo_root": repo_root,
        "total_gaps": gaps_result["total"],
        "total_cycles": cycles_result["cross_module_total"],
        "total_blockers": blockers_result["total"],
        "repair_actions": actions,
        "bound": "修复建议基于静态图谱与缺口分析，自动化修复不自动删除代码，仅生成骨架或桥接桩"
    }


def generate_missing_test_stub(repo_root: str, module_name: str, path: str) -> dict:
    """为孤儿模块生成测试骨架。

    ⭐ 落位只看 `path`（模块真实文件），⛔ 不从 `module_name` 反推目录——点分名与磁盘路径
    可以不一致，反推会把桩写到错误目录；含 `/` 的名字还能逃出仓库。
    ⚠️ 骨架**不是消费证据**：断言只要求模块暴露公开符号，⛔ 不得据此宣称模块已接入。
    """
    parts = module_name.split(".")
    if not parts or not all(part.isidentifier() for part in parts):
        return {"success": False, "path": "",
                "reason": f"模块名不是合法的点分标识符：{module_name!r}"}

    root = Path(repo_root).resolve()
    source = (root / path).resolve() if path.strip() else None
    if source is None or root not in source.parents:
        return {"success": False, "path": "",
                "reason": f"模块路径必须位于仓库内：{path!r}"}

    test_path = source.parent / f"test_{parts[-1]}.py"
    relative_test_path = test_path.relative_to(root).as_posix()

    if test_path.exists():
        return {
            "success": False,
            "path": relative_test_path,
            "reason": "测试文件已存在，无需重复生成"
        }

    stub_content = f'''\"\"\"自动生成的测试骨架 —— ⚠️ 骨架不是消费证据，请补真实断言。\"\"\"
from __future__ import annotations

import unittest
import {module_name}


class Test{parts[-1].capitalize()}Integration(unittest.TestCase):
    def test_module_exposes_public_symbols(self):
        public = [name for name in dir({module_name}) if not name.startswith("_")]
        self.assertTrue(public, f"{module_name} 没有任何公开符号：补真实断言，或删除该模块")
'''

    test_path.parent.mkdir(parents=True, exist_ok=True)
    test_path.write_text(stub_content, encoding="utf-8")

    return {
        "success": True,
        "path": relative_test_path,
        "module": module_name,
        "reason": ("已生成测试骨架（断言可失败：模块无公开符号时红）。"
                   "⚠️ 它不构成运行期消费证据，孤儿缺口仍需真实消费者关闭")
    }
