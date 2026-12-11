"""影响面分析（Impact Analysis）系统。

实现参考内容 §3.4 impact_analysis：
在实施变更前，系统化评估方案的爆炸半径（Blast Radius），涵盖：
- FILE：直接修改文件与传递依赖文件
- MODULE：涉及的架构领域与模块
- CONTRACT：受影响的数据与接口契约
- PERMISSION：变更所触发的权限等级（L1 / L2 / L3）
- DATA：持久化数据与生产存储影响
"""
from __future__ import annotations

import os
from typing import Any

from AgentOS.core.errors import AgentOSError
from AgentOS.governance.authority import permissions

IMPACT_KINDS = ("FILE", "MODULE", "CONTRACT", "PERMISSION", "DATA")


def analyze_impact(*, target: str, changes: list[dict[str, Any]] | None = None,
                   repo_root: str = "") -> dict:
    """分析变更的影响面与爆炸半径。"""
    if not str(target or "").strip():
        raise AgentOSError("影响面分析必须指定目标 target")

    changes_list = list(changes or [])

    files_touched = set()
    modules_touched = set()
    contracts_touched = set()
    permissions_touched = set()
    data_touched = set()

    for item in changes_list:
        kind = str(item.get("kind", "")).strip().upper()
        val = str(item.get("value", "")).strip()
        if not val:
            continue
        if kind == "FILE":
            files_touched.add(val)
            # 提取顶层或二级目录作为 module
            parts = val.split(os.sep)
            if len(parts) > 1:
                modules_touched.add(parts[0])
        elif kind == "MODULE":
            modules_touched.add(val)
        elif kind == "CONTRACT":
            contracts_touched.add(val)
        elif kind == "PERMISSION":
            permissions_touched.add(val)
        elif kind == "DATA":
            data_touched.add(val)

    # 如果 target 是文件路径，加入 files
    if target.endswith((".py", ".json", ".md", ".yaml", ".yml", ".rs")):
        files_touched.add(target)
        parts = target.split(os.sep)
        if len(parts) > 1:
            modules_touched.add(parts[0])

    # 如果有 repo_root，尝试用 dependency_graph 计算下游依赖
    downstream_dependents = []
    if repo_root and os.path.exists(repo_root) and files_touched:
        try:
            from AgentOS.reality.dependency_graph.graph import build_graph
            dep_graph = build_graph(repo_root)
            # 找到哪些文件 import 了当前修改的文件模块
            imported_by = dep_graph.get("imported_by", {})
            for f in files_touched:
                # 模块名归一化
                mod = f.replace("/", ".").replace("\\", ".").rstrip(".py")
                if mod in imported_by:
                    for dep in imported_by[mod]:
                        if dep not in files_touched:
                            downstream_dependents.append(dep)
        except Exception:
            pass

    # 计算触发的权限等级
    level = "L1"
    requires_approval = False

    # 检查是否有高危路径或高危权限
    for f in files_touched:
        if any(f.startswith(p) for p in ("/root/quant-strategy/", "secret/", "strategy/fundrate/deployment/")):
            level = "L3"
            requires_approval = True
            break

    if level != "L3":
        if contracts_touched or len(modules_touched) > 1 or permissions_touched:
            level = "L2"

    return {
        "target": target,
        "impact_level": level,
        "requires_human_approval": requires_approval,
        "direct_files": sorted(files_touched),
        "downstream_dependents": sorted(set(downstream_dependents)),
        "affected_modules": sorted(modules_touched),
        "affected_contracts": sorted(contracts_touched),
        "data_impacts": sorted(data_touched),
        "summary": f"影响等级 {level}: 涉及 {len(files_touched)} 个文件、{len(modules_touched)} 个模块、{len(contracts_touched)} 个契约"
    }
