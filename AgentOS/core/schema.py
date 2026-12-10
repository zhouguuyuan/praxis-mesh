"""零依赖的 JSON Schema 子集校验器：只支持本仓 `AgentOS/schemas/` 实际用到的关键字。

支持：`type` / `required` / `properties` / `additionalProperties: false` /
`items` / `enum` / `pattern` / `$ref: "#/$defs/<name>"`。

⛔ 未支持的关键字会被拒绝（不是静默忽略）——否则 schema 写得越严，校验反而越松。
"""
from __future__ import annotations

import json
import os
import re

from AgentOS.core.errors import AgentOSError


def _schema_dir(package_root: str) -> str:
    """部署包消费随包资源；canonical 源码消费仓库保留的资源宿主。"""
    local = os.path.join(package_root, "schemas")
    if os.path.lexists(local):
        return local
    tools_root = os.path.dirname(package_root)
    repo_root = os.path.dirname(tools_root)
    if (os.path.basename(package_root) == "agentos"
            and os.path.basename(tools_root) == "tools"
            and os.path.isfile(os.path.join(repo_root, "pyproject.toml"))):
        return os.path.join(repo_root, "AgentOS", "schemas")
    return local


SCHEMA_DIR = _schema_dir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_SUPPORTED = {"$schema", "$id", "$defs", "type", "required", "properties",
              "additionalProperties", "items", "enum", "pattern", "$ref", "description", "title"}

_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool,
    "integer": int, "number": (int, float), "null": type(None),
}


def load(name: str) -> dict:
    path = os.path.join(SCHEMA_DIR, f"{name}.schema.json")
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise AgentOSError(f"schema 不可读：{path}（{type(exc).__name__}）") from exc


def _check_keywords(schema: dict, where: str) -> None:
    unknown = set(schema) - _SUPPORTED
    if unknown:
        raise AgentOSError(f"{where} 含校验器未支持的 schema 关键字：{sorted(unknown)}")


def _type_ok(value, name) -> bool:
    if isinstance(name, list):
        return any(_type_ok(value, item) for item in name)
    if name not in _TYPES:
        raise AgentOSError(f"未知 type 取值：{name!r}（支持 {sorted(_TYPES)}）")
    expected = _TYPES[name]
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "boolean":
        return isinstance(value, bool)
    return isinstance(value, expected)


def _validate(value, schema: dict, root: dict, path: str, errors: list[str]) -> None:
    where = path or "$"
    _check_keywords(schema, where)
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/$defs/"):
            raise AgentOSError(f"{where} 只支持本地 $defs 引用：{ref}")
        target = (root.get("$defs") or {}).get(ref[len("#/$defs/"):])
        if not isinstance(target, dict):
            raise AgentOSError(f"{where} 引用不存在的 $defs：{ref}")
        _validate(value, target, root, path, errors)
        return
    if "type" in schema and not _type_ok(value, schema["type"]):
        errors.append(f"{where}: 类型应为 {schema['type']}，实际 {type(value).__name__}")
        return
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: 取值 {value!r} 不在闭集 {schema['enum']}")
    if "pattern" in schema and isinstance(value, str) and not re.search(schema["pattern"], value):
        errors.append(f"{where}: 取值 {value!r} 不匹配 {schema['pattern']}")
    if isinstance(value, dict):
        for key in schema.get("required") or ():
            if key not in value:
                errors.append(f"{where}: 缺必填字段 {key!r}")
        properties = schema.get("properties") or {}
        if schema.get("additionalProperties") is False:
            extra = sorted(set(value) - set(properties))
            if extra:
                errors.append(f"{where}: 出现未登记字段 {extra}")
        for key, child in properties.items():
            if key in value:
                _validate(value[key], child, root, f"{path}.{key}" if path else key, errors)
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            _validate(item, schema["items"], root, f"{path}[{index}]", errors)


def validate(instance, schema: dict) -> list[str]:
    """返回错误列表；空列表 = 通过。⛔ 不抛异常，便于一次报全。"""
    errors: list[str] = []
    _validate(instance, schema, schema, "", errors)
    return errors


def validate_named(instance, name: str) -> list[str]:
    return validate(instance, load(name))
