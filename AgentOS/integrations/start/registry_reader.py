"""START 架构登记适配：**只读**读取 `configs/architecture/registry/`，⛔ 不重写架构权威。

⭐ 用户设计 §3.3 / §5.1：设计事实的权威是业务仓库的 `architecture/`；
AgentOS 只把它读成 ExpectedGraph，再与 ImplementationGraph / ObservedGraph 比较。

边界：
- 缺登记文件 ⇒ 具名拒（⛔ 不返回空图冒充「没有声明」）；
- 只做结构读取，不做语义解释（`status: partial` 的含义仍以登记件为准）。
"""
from __future__ import annotations

import os

from AgentOS.core.errors import AgentOSError

try:                                      # 仓库已依赖 PyYAML（architecture 登记用它）
    import yaml
except ImportError:                       # pragma: no cover - 环境缺失时具名拒
    yaml = None

REGISTRY_DIR = os.path.join("configs", "architecture", "registry")
SCHEMA_VERSION = "agentos.expected-graph/1"


def _load(repo_root: str, name: str) -> dict:
    if yaml is None:
        raise AgentOSError("PyYAML 不可用 ⇒ 无法读取 architecture 登记")
    path = os.path.join(os.path.abspath(repo_root), REGISTRY_DIR, name)
    if not os.path.isfile(path):
        raise AgentOSError(f"架构登记文件不存在：{path}")
    try:
        with open(path, encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except (OSError, yaml.YAMLError) as exc:
        raise AgentOSError(f"架构登记不可解析：{path}（{type(exc).__name__}）") from exc
    if not isinstance(data, dict):
        raise AgentOSError(f"架构登记不是映射：{path}")
    return data


def _rows(repo_root: str, name: str, key: str) -> list[dict]:
    """顶层键必须存在且是列表：⛔ 缺键/拼错键 ⇒ 具名拒，不返回空图冒充「没有声明」。"""
    data = _load(repo_root, name)
    value = data.get(key)
    if not isinstance(value, list):
        path = os.path.join(os.path.abspath(repo_root), REGISTRY_DIR, name)
        raise AgentOSError(
            f"架构登记 {path} 缺少顶层列表键 {key!r}（收到 {type(value).__name__}）⇒ "
            "无法判断是「没有声明」还是「键名写错」")
    return value


def blocks(repo_root: str) -> list[dict]:
    return _rows(repo_root, "blocks.yaml", "blocks")


def domains(repo_root: str) -> list[dict]:
    data = _load(repo_root, "domains.yaml")
    for key in ("domains", "physical_domains", "entries"):
        if isinstance(data.get(key), list):
            return list(data[key])
    path = os.path.join(os.path.abspath(repo_root), REGISTRY_DIR, "domains.yaml")
    raise AgentOSError(
        f"架构登记 {path} 缺少顶层列表键（可用 domains/physical_domains/entries）⇒ "
        "无法判断是「没有声明」还是「键名写错」")


def contracts(repo_root: str) -> list[dict]:
    return _rows(repo_root, "contracts.yaml", "contracts")


def compatibility(repo_root: str) -> list[dict]:
    return _rows(repo_root, "compatibility.yaml", "shims")


def expected(repo_root: str) -> dict:
    """ExpectedGraph：登记声明的块/契约/域/兼容层。⛔ 这里不判它们是否成立。"""
    rows = blocks(repo_root)
    return {
        "schema": SCHEMA_VERSION,
        "registry_dir": os.path.join(os.path.abspath(repo_root), REGISTRY_DIR),
        "blocks": [{"id": row.get("id"), "name": row.get("name"),
                    "domain": row.get("domain"), "status": row.get("status"),
                    "anchors": list(row.get("anchors") or ())} for row in rows],
        "contracts": [{"id": row.get("id"), "name": row.get("name"),
                       "owner": row.get("owner"), "anchor": row.get("anchor"),
                       "status": row.get("status")} for row in contracts(repo_root)],
        "domains": domains(repo_root),
        "compatibility": compatibility(repo_root),
        "authority": "架构设计的权威仍是 architecture/；本视图只是只读派生。",
    }
