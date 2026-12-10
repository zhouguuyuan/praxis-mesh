"""canonical 配置读取：项目实例声明与能力登记的唯一加载处。

⛔ 各模块不要自己 `yaml.safe_load`：字段校验只做一次，否则「拼错的字段」会在
某个消费者那里静默变成默认值（本仓反复出现过）。

路径：默认读 `AgentOS/configs/{project,capabilities}.yaml`；`AGENTOS_CONFIG_DIR` 可覆盖
（测试与「AgentOS 装到别的项目」时用）。
"""
from __future__ import annotations

import os

from AgentOS.core.errors import AgentOSError
from AgentOS.core.persistence import repo_root

try:
    import yaml
except ImportError:                      # pragma: no cover
    yaml = None

DEFAULT_CONFIG_DIR = str(repo_root() / "AgentOS" / "configs")
PROJECT_SCHEMA = "agentos.project/1"
CAPABILITIES_SCHEMA = "agentos.capabilities/1"
# `compiled` = 产物由 AgentOS 生成（编译器拥有正文）；`handwritten` = 正文由人维护，
# AgentOS 只观测/评估，⛔ 不生成、⛔ 不覆盖。两者都进同一个能力清单。
MANAGED_BY = ("compiled", "handwritten")
INSTRUCTION_CATEGORIES = {
    "GLOBAL_POLICY", "SCOPED_RULE", "WORKFLOW_SKILL", "REFERENCE_KNOWLEDGE",
    "AGENT_ROLE", "RUNTIME_STATE", "ENFORCEMENT_CHECK", "HISTORICAL_RECORD",
    "INSTRUCTION_ENTRYPOINT",
}


def managed_by(item: dict) -> str:
    """能力的归属模式；缺省 `compiled`。非法值由 `capabilities()` 拒绝。"""
    return str(item.get("managed_by") or "compiled").strip().lower()


def config_dir() -> str:
    return os.environ.get("AGENTOS_CONFIG_DIR") or DEFAULT_CONFIG_DIR


def _load(name: str) -> dict:
    if yaml is None:
        raise AgentOSError("PyYAML 不可用 ⇒ 无法读取 AgentOS 配置")
    path = os.path.join(config_dir(), f"{name}.yaml")
    if not os.path.isfile(path):
        raise AgentOSError(f"AgentOS 配置不存在：{path}")
    try:
        with open(path, encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise AgentOSError(f"AgentOS 配置不可解析：{path}（{type(exc).__name__}）") from exc
    if not isinstance(data, dict):
        raise AgentOSError(f"AgentOS 配置不是映射：{path}")
    return data


def project() -> dict:
    data = _load("project")
    if data.get("schema") != PROJECT_SCHEMA:
        raise AgentOSError(f"project.yaml schema 应为 {PROJECT_SCHEMA}，收到 {data.get('schema')!r}")
    if not data.get("project_id"):
        raise AgentOSError("project.yaml 缺 project_id")
    if not isinstance(data.get("targets"), list) or not data["targets"]:
        raise AgentOSError("project.yaml 必须声明至少一个 target")
    mappings = data.get("instruction_mappings", [])
    if not isinstance(mappings, list):
        raise AgentOSError("project.yaml instruction_mappings 必须是列表")
    seen = set()
    for row in mappings:
        if not isinstance(row, dict):
            raise AgentOSError("project.yaml instruction_mappings 包含非映射项")
        source, category = row.get("source"), row.get("category")
        owner, target = row.get("authority_owner"), row.get("migration_target")
        if not all(isinstance(value, str) and value.strip()
                   for value in (source, category, owner, target)):
            raise AgentOSError("instruction_mappings 必须提供 source/category/authority_owner/migration_target")
        if (source.startswith("/") or ".." in source.split("/")
                or target.startswith("/") or (target != "$source" and ".." in target.split("/"))):
            raise AgentOSError("instruction_mappings 路径必须是仓库内相对路径")
        if category not in INSTRUCTION_CATEGORIES:
            raise AgentOSError(f"instruction_mappings category 不认识：{category!r}")
        if source in seen:
            raise AgentOSError(f"instruction_mappings source 重复：{source!r}")
        seen.add(source)
    return data


def capabilities() -> dict:
    data = _load("capabilities")
    if data.get("schema") != CAPABILITIES_SCHEMA:
        raise AgentOSError(
            f"capabilities.yaml schema 应为 {CAPABILITIES_SCHEMA}，收到 {data.get('schema')!r}")
    for key in ("skills", "agents", "rules", "hooks"):
        rows = data.get(key)
        if not isinstance(rows, list):
            raise AgentOSError(f"capabilities.yaml 的 {key} 必须是列表")
        for row in rows:
            if not isinstance(row, dict) or not (row.get("name") or row.get("skill_id")
                                                 or row.get("role_id") or row.get("rule_id")
                                                 or row.get("hook_id")):
                raise AgentOSError(f"capabilities.yaml 的 {key} 存在无标识条目")
            mode = managed_by(row)
            if mode not in MANAGED_BY:
                raise AgentOSError(
                    f"capabilities.yaml 的 {key} 条目 managed_by={mode!r} 不认识"
                    f"（允许 {MANAGED_BY}）——⛔ 拼错的字段会被静默当成默认值")
    return data
