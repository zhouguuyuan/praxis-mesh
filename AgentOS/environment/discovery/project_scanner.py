"""项目发现：**只报观测到的结构**，⛔ 不把「文件存在」读成「能力已验证」。

⭐ 用户设计 §4.1：发现不等于理解。本模块只回答「项目里有什么」：
语言与源码规模、Python 模块与入口、测试件数量、Agent 指令文件、配置面
（settings / MCP / CAP / 架构登记）。语义结论留给 profiling 与 validation。

复用既有读数：源码清单来自 `reality/discovery`，指令文件来自 `reality/snapshots`，
版本来自 `reality/workspace`——⛔ 不在这里重写 `git ls-files` 或 `walk`。
"""
from __future__ import annotations

import os

from AgentOS.reality import snapshots, workspace
from AgentOS.reality.discovery import discovery

SCHEMA = "agentos.project-scan/1"

_SURFACES = (
    (".claude/settings.json", "claude_settings"),
    (".claude/settings.local.json", "claude_settings_local"),
    (".mcp.json", "mcp_config"),
    ("architecture/registry", "architecture_registry"),
    ("requirements/cap/sources", "cap_sources"),
    ("workflow/workflow_adapter.py", "workflow_entry"),
    ("start/deployment/live", "live_deployment"),
    ("AgentOS/configs", "agentos_configs"),
)


def _surface(project_root: str) -> list[dict]:
    rows = []
    for relative, kind in _SURFACES:
        path = os.path.join(project_root, relative)
        rows.append({"path": relative, "kind": kind,
                     "present": os.path.exists(path),
                     "form": "dir" if os.path.isdir(path) else ("file" if os.path.isfile(path) else "")})
    return rows


def scan(project_root: str, *, include_modules: bool = False) -> dict:
    """`include_modules=True` 才带上逐模块清单（画像用；命令行默认不带，避免输出膨胀）。"""
    project_root = os.path.abspath(project_root)
    if not os.path.isdir(project_root):
        raise ValueError(f"项目根不存在：{project_root}")
    source = discovery.scan(project_root)
    modules = source["python_modules"]
    tests = [row for row in modules if row.get("test")]
    result = {
        "schema": SCHEMA,
        "project_root": project_root,
        "git": {"head": workspace.revision(project_root),
                "clean": workspace.is_clean(project_root),
                "is_repo": workspace.revision(project_root) != workspace.UNVERSIONED},
        "source": {"source_files": source["source_files"],
                   "languages": source["languages"],
                   "python_modules": len(modules),
                   "test_modules": len(tests),
                   "entry_points": source["entry_points"],
                   "skipped": source["skipped_unreadable_or_oversized"]},
        "instruction_files": snapshots.instruction_paths(project_root),
        "surfaces": _surface(project_root),
        "boundary": "发现只报结构；能力是否生效需要 environment validation 取证。",
    }
    if include_modules:
        result["source"]["python_modules_detail"] = modules
    return result


def feature_flags(scan_result: dict) -> dict:
    """把扫描读数翻成规划用的布尔特征（⛔ 只读事实，不做能力判断）。"""
    surfaces = {row["kind"]: row["present"] for row in scan_result.get("surfaces") or ()}
    instruction = scan_result.get("instruction_files") or []
    source = scan_result.get("source") or {}
    return {
        "has_cap_tracking": bool(surfaces.get("cap_sources")),
        "has_architecture_registry": bool(surfaces.get("architecture_registry")),
        "has_e2e_tests": (source.get("test_modules") or 0) > 0,
        "has_research_artifacts": os.path.isdir(
            os.path.join(scan_result.get("project_root", ""), "model")),
        "has_live_deployment": bool(surfaces.get("live_deployment")),
        "multi_session_work": ".claude/settings.json" in instruction
        or bool(surfaces.get("claude_settings")),
        "has_mcp": bool(surfaces.get("mcp_config")),
        "has_skills": any(path.startswith(".claude/skills/") for path in instruction),
        "has_agents": any(path.startswith(".claude/agents/") for path in instruction),
        "has_rules": any(path.startswith(".claude/rules/") for path in instruction),
    }
