"""契约：**跨模块传递的数据长什么样**，以及「同一版本不得被悄悄改掉」。

⭐ 用户设计 §3.7 `contracts/`：检查输入、输出、控制和异常契约。
本模块只做两件可机器判定的事：
1. 登记契约版本及其字段（名 + 类型 + 是否必填）；
2. 拿一份真实 payload 去校验，并给出**具体字段级**缺口。

不可变性：同一 `name/version` 的字段集合一旦登记就不再改写（⛔ 不静默改契约）；
真要改就发新版本，旧版本原文留在盘上 ⇒ 引用旧版本的 Edge/证据仍然可解释。

⛔ 本模块不判断语义正确（单位、时区、业务口径）；它只拦「字段缺了 / 类型不对」这一层。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re

from AgentOS.core import persistence, transactions
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now, require_text

SCHEMA = "agentos.contract/1"
TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
         "array": list, "object": dict, "any": object}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_FIELD = re.compile(r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*):(?P<type>[a-z]+)(?P<optional>\?)?$")


def _path(root: str, name: str, *, create: bool = True) -> str:
    if not _NAME.fullmatch(name or ""):
        raise AgentOSError(f"契约名只允许字母、数字、点、下划线与连字符：{name!r}")
    directory = os.path.join(persistence.store_root(root), "contracts")
    if create:
        os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, f"{name}.json")


def _fields(specs) -> list[dict]:
    rows = []
    for spec in specs or ():
        match = _FIELD.fullmatch(require_text(spec, "field"))
        if not match:
            raise AgentOSError(f"字段须为 name:type[?]，type ∈ {sorted(TYPES)}，收到 {spec!r}")
        kind = match.group("type")
        if kind not in TYPES:
            raise AgentOSError(f"字段类型 {kind!r} 不在闭集 {sorted(TYPES)}")
        rows.append({"name": match.group("name"), "type": kind,
                     "required": not match.group("optional")})
    if not rows:
        raise AgentOSError("契约至少需要一个字段（空契约拦不住任何东西）")
    if len({row["name"] for row in rows}) != len(rows):
        raise AgentOSError("契约字段名重复")
    return rows


def _digest(payload: dict) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def define(*, name: str, version: int, fields, owner: str, description: str = "",
           root: str = "", by: str = "") -> dict:
    if not isinstance(version, int) or isinstance(version, bool) or version <= 0:
        raise AgentOSError("version 必须是正整数")
    body = {"schema": SCHEMA, "name": require_text(name, "name"), "version": version,
            "fields": _fields(fields), "owner": require_text(owner, "owner"),
            "description": str(description or ""), "defined_at": now(), "defined_by": by}
    body["definition_sha256"] = _digest({k: body[k] for k in ("name", "version", "fields")})

    def mutate(record: dict):
        record.setdefault("schema", SCHEMA)
        record.setdefault("name", body["name"])
        versions = record.setdefault("versions", {})
        key = str(version)
        existing = versions.get(key)
        if existing is not None:
            if existing.get("definition_sha256") != body["definition_sha256"]:
                raise AgentOSError(
                    f"契约 {name}/{version} 已登记且字段不同 ⇒ 拒绝改写；请发新版本")
            return {**existing, "existing": True}
        versions[key] = body
        record["latest_version"] = max(int(v) for v in versions)
        return body

    _, row = transactions.update(_path(root, name), mutate,
                                 default={"schema": SCHEMA, "name": name, "versions": {}})
    return row


def get(name: str, version: int | None = None, root: str = "") -> dict:
    record = transactions.read(_path(root, name, create=False))
    versions = record.get("versions") or {}
    if not versions:
        raise AgentOSError(f"契约 {name} 没有任何版本")
    if version is None:
        version = int(record.get("latest_version") or max(int(key) for key in versions))
    row = versions.get(str(version))
    if row is None:
        raise AgentOSError(f"契约 {name} 没有版本 {version}（现有 {sorted(versions)}）")
    return row


def list_contracts(root: str = "") -> list[dict]:
    directory = os.path.join(persistence.store_root(root), "contracts")
    if not os.path.isdir(directory):
        return []
    rows = []
    for entry in sorted(os.listdir(directory)):
        if not entry.endswith(".json"):
            continue
        record = persistence.read_json(os.path.join(directory, entry))
        rows.append({"name": record.get("name"),
                     "latest_version": record.get("latest_version"),
                     "versions": sorted(int(key) for key in record.get("versions") or {})})
    return rows


def resolve(ref: str, root: str = "") -> dict:
    """把 Edge 上的 `contract` 字面量解析成契约登记；解析不到 ⇒ `registered=False`。

    ⛔ 不因为「名字看起来对」就算登记：未登记的契约在集成验收里只能是 UNRESOLVED。
    """
    ref = (ref or "").strip()
    if not ref:
        return {"ref": ref, "registered": False, "reason": "Edge 未声明契约"}
    name, sep, tail = ref.partition("/")
    # ⛔ 版本必须显式钉住：无版本会随「最新版」漂移，非数字版本是写错，
    # 两者都不得静默解析成 latest —— 那正是「同一条 Edge 在不同日子验的是不同契约」。
    if not sep:
        return {"ref": ref, "registered": False,
                "reason": "契约引用必须带版本（形如 name/1）；⛔ 不接受浮动最新版"}
    if not tail.isdigit() or int(tail) <= 0:
        return {"ref": ref, "registered": False,
                "reason": f"契约版本必须为正整数，收到 {tail!r}"}
    version = int(tail)
    try:
        row = get(name, version, root)
    except AgentOSError as exc:
        return {"ref": ref, "registered": False, "reason": str(exc)}
    return {"ref": ref, "registered": True, "name": row["name"],
            "version": row["version"], "definition_sha256": row["definition_sha256"]}


def check(payload, *, name: str, version: int | None = None, root: str = "") -> dict:
    """字段级校验：返回缺口列表；`[]` = 该 payload 满足该版本契约。"""
    row = get(name, version, root)
    if not isinstance(payload, dict):
        return {"contract": f"{row['name']}/{row['version']}", "ok": False,
                "gaps": [{"kind": "payload-not-object", "detail": "payload 必须是对象"}]}
    gaps = []
    for field in row["fields"]:
        key = field["name"]
        if key not in payload:
            if field["required"]:
                gaps.append({"kind": "field-missing", "field": key,
                             "detail": f"缺必填字段 {key}（{field['type']}）"})
            continue
        value = payload[key]
        expected = TYPES[field["type"]]
        if field["type"] == "integer":
            ok = isinstance(value, int) and not isinstance(value, bool)
        elif field["type"] == "number":
            ok = (isinstance(value, (int, float)) and not isinstance(value, bool)
                  and (not isinstance(value, float) or math.isfinite(value)))
        else:
            ok = isinstance(value, expected)
        if not ok:
            gaps.append({"kind": "field-type", "field": key,
                         "detail": f"{key} 应为 {field['type']}，实际 {type(value).__name__}"})
    return {"contract": f"{row['name']}/{row['version']}",
            "definition_sha256": row["definition_sha256"],
            "ok": not gaps, "gaps": gaps}
