"""Plugin Manifest 数据契约；声明权限不授予 OS 权限。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import re
import tomllib

MANIFEST_FILE = "praxismesh-plugin.toml"
EXTENSION_POINTS = frozenset({"runtime", "model_provider", "context_provider", "analyzer", "workflow",
                              "trigger", "tool", "ui_extension", "integration"})
PERMISSIONS = frozenset({"workspace.read", "workspace.write", "context.read", "context.write",
                         "network", "process.execute", "ui.extend"})
PROFILES = frozenset({"minimal", "developer", "team", "researcher", "automation", "custom"})
_ID = re.compile(r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$")


class PluginError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class UnsupportedPlugin(PluginError):
    def __init__(self, message: str):
        super().__init__("unsupported", message)


def identifier(value, label: str = "id") -> str:
    if not isinstance(value, str) or len(value) > 100 or not _ID.fullmatch(value):
        raise PluginError("invalid_identifier", f"{label} 必须是小写字母数字及点/连字符标识")
    return value


def _versions():
    try:
        from packaging.specifiers import InvalidSpecifier, SpecifierSet
        from packaging.version import InvalidVersion, Version
    except ImportError as exc:
        raise UnsupportedPlugin("插件版本校验需要 packaging；请安装项目的 plugins extra") from exc
    return Version, InvalidVersion, SpecifierSet, InvalidSpecifier


def version(value) -> str:
    Version, InvalidVersion, _, _ = _versions()
    if not isinstance(value, str) or len(value) > 64:
        raise PluginError("invalid_version", "插件版本必须是有界 PEP 440 字符串")
    try:
        return str(Version(value))
    except InvalidVersion as exc:
        raise PluginError("invalid_version", "插件版本不是合法 PEP 440 版本") from exc


def _strings(values, allowed: frozenset, label: str) -> tuple[str, ...]:
    if (not isinstance(values, list) or len(values) > 64 or any(not isinstance(v, str) for v in values)
            or len(set(values)) != len(values) or not set(values) <= allowed):
        raise PluginError("invalid_manifest", f"{label} 必须是已知且不重复的字符串数组")
    return tuple(values)


@dataclass(frozen=True)
class Extension:
    id: str
    point: str
    kind: str
    handler: str | None
    config: dict
    command: tuple[str, ...]


@dataclass(frozen=True)
class Manifest:
    schema_version: int
    id: str
    name: str
    version: str
    description: str
    requires_praxismesh: str
    permissions: tuple[str, ...]
    profiles: tuple[str, ...]
    extensions: tuple[Extension, ...]

    def compatible(self, platform_version: str) -> bool:
        Version, InvalidVersion, SpecifierSet, _ = _versions()
        try:
            # dev/prerelease 平台只有在声明范围明确接纳时才兼容，不静默忽略预发布。
            return Version(platform_version) in SpecifierSet(self.requires_praxismesh)
        except InvalidVersion as exc:
            raise PluginError("invalid_platform_version", "平台版本不是合法 PEP 440 版本") from exc

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def parse(cls, raw: bytes | str | dict) -> "Manifest":
        try:
            if isinstance(raw, dict):
                data = raw
            else:
                if len(raw) > 64 * 1024:
                    raise PluginError("manifest_too_large", "Manifest 超过 64 KiB")
                data = tomllib.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except (tomllib.TOMLDecodeError, UnicodeError, TypeError) as exc:
            raise PluginError("invalid_manifest", "Manifest 必须是有效 UTF-8 TOML") from exc
        fields = {"schema_version", "id", "name", "version", "description", "requires_praxismesh",
                  "permissions", "profiles", "extensions"}
        if not isinstance(data, dict) or data.keys() - fields or fields - data.keys():
            raise PluginError("invalid_manifest", "Manifest 字段必须完整且不含未知字段")
        if type(data["schema_version"]) is not int or data["schema_version"] != 1:
            raise PluginError("unsupported_manifest", "仅支持 schema_version=1")
        plugin_id = identifier(data["id"], "plugin id")
        for name in ("name", "description", "requires_praxismesh"):
            value = data[name]
            if not isinstance(value, str) or not value.strip() or len(value) > 2000 or "\x00" in value:
                raise PluginError("invalid_manifest", f"{name} 必须是有界非空文本")
        _, _, SpecifierSet, InvalidSpecifier = _versions()
        try:
            if not data["requires_praxismesh"].strip():
                raise InvalidSpecifier()
            SpecifierSet(data["requires_praxismesh"])
        except InvalidSpecifier as exc:
            raise PluginError("invalid_compatibility", "requires_praxismesh 必须是合法 PEP 440 范围") from exc
        permissions = _strings(data["permissions"], PERMISSIONS, "permissions")
        profiles = _strings(data["profiles"], PROFILES - {"minimal", "custom"}, "profiles")
        extensions = data["extensions"]
        if not isinstance(extensions, list) or not 1 <= len(extensions) <= 64:
            raise PluginError("invalid_manifest", "插件必须提供 1..64 个扩展")
        parsed, seen = [], set()
        for row in extensions:
            allowed = {"id", "point", "kind", "handler", "config", "command"}
            if not isinstance(row, dict) or row.keys() - allowed or not {"id", "point", "kind"} <= row.keys():
                raise PluginError("invalid_extension", "扩展字段不合法")
            ext_id = identifier(row["id"], "extension id")
            if ext_id in seen:
                raise PluginError("invalid_extension", "扩展 id 重复")
            seen.add(ext_id)
            point, kind = row["point"], row["kind"]
            if not isinstance(point, str) or point not in EXTENSION_POINTS:
                raise PluginError("invalid_extension", "未知扩展点")
            if kind == "declarative":
                if "command" in row or "handler" not in row:
                    raise PluginError("invalid_extension", "声明式扩展须指定 handler，不得声明 command")
                handler = identifier(row["handler"], "handler")
                config = row.get("config", {})
                if not isinstance(config, dict):
                    raise PluginError("invalid_extension", "config 必须是对象")
                try:
                    if len(json.dumps(config, ensure_ascii=False, allow_nan=False).encode()) > 64 * 1024:
                        raise PluginError("invalid_extension", "扩展配置超过 64 KiB")
                except (TypeError, ValueError, RecursionError) as exc:
                    raise PluginError("invalid_extension", "扩展配置必须是有界 JSON 数据") from exc
                parsed.append(Extension(ext_id, point, kind, handler, config, ()))
            elif kind == "process":
                command = row.get("command")
                if ("handler" in row or "config" in row or not isinstance(command, list) or not 1 <= len(command) <= 32
                        or any(not isinstance(arg, str) or not arg or "\x00" in arg or len(arg) > 2000 for arg in command)):
                    raise PluginError("invalid_extension", "进程扩展须指定有界 command argv，不能混用 handler/config")
                if "process.execute" not in permissions:
                    raise PluginError("invalid_permission", "进程扩展必须声明 process.execute；声明本身不是执行授权")
                parsed.append(Extension(ext_id, point, kind, None, {}, tuple(command)))
            else:
                raise PluginError("invalid_extension", "kind 必须是 declarative 或 process")
        return cls(1, plugin_id, data["name"], version(data["version"]), data["description"],
                   data["requires_praxismesh"], permissions, profiles, tuple(parsed))

    @classmethod
    def from_json(cls, data: dict) -> "Manifest":
        data = dict(data)
        data["permissions"] = list(data["permissions"])
        data["profiles"] = list(data["profiles"])
        rows = []
        for extension in data["extensions"]:
            row = dict(extension)
            if row["kind"] == "declarative":
                row.pop("command", None)
            else:
                row.pop("handler", None)
                row.pop("config", None)
                row["command"] = list(row["command"])
            rows.append(row)
        data["extensions"] = rows
        return cls.parse(data)
