"""配置文件是资源、策略和授权的唯一事实来源。"""
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    pass


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ConfigError(f"重复 JSON 字段：{key}")
        result[key] = value
    return result


def parse_json(text):
    def invalid(value):
        raise ConfigError(f"非法 JSON 数值：{value}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ConfigError("JSON 数值必须为有限数字")
        return number
    return json.loads(text, object_pairs_hook=_pairs, parse_constant=invalid, parse_float=finite_float)


def read_json(path, limit=2 * 1024 * 1024):
    with Path(path).open("rb") as stream:
        content = stream.read(limit + 1)
    if len(content) > limit:
        raise ConfigError(f"JSON 文件超过 {limit} 字节：{path}")
    return parse_json(content.decode("utf-8"))


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@dataclass(frozen=True)
class Paths:
    config: Path
    state: Path
    home: Path | None = None

    @classmethod
    def resolve(cls, home=None):
        if home:
            root = Path(home).expanduser().absolute()
            if root.resolve() != root:
                raise ConfigError("--home 不得包含符号链接")
            return cls(root / "config", root / "state", root)
        return cls(Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "machinepilot",
                   Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "machinepilot")

    @property
    def registry(self):
        return self.config / "registry.json"


def fields(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise ConfigError(f"对象字段错误；允许 {sorted(allowed)}，必需 {sorted(required)}")


def number(value, name, minimum, maximum):
    if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise ConfigError(f"{name} 必须为 {minimum} 到 {maximum} 的有限数字")


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", value):
        raise ConfigError("id 仅允许小写字母开头、字母/数字/连字符，最长64字符")
    return value


def text(value, name="字符串"):
    if not isinstance(value, str) or not value or len(value) > 4096 or any(ord(c) < 32 for c in value):
        raise ConfigError(f"{name} 为空、过长或包含控制字符")
    return value


def patterns(value, name):
    if not isinstance(value, list) or not value or len(value) > 100:
        raise ConfigError(f"{name} 需要1到100项")
    for item in value:
        text(item, name)
        if Path(item).is_absolute() or ".." in Path(item).parts:
            raise ConfigError(f"{name} 只能使用根内相对路径")


PROTECTED_PARTS = {".git", ".ssh", ".gnupg", ".aws", ".claude", ".venv", "venv", "secrets", "secret", "memory", "backups", "backup"}


def native_path(path, plugin):
    root = Path(text(path, "资源路径")).expanduser()
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise ConfigError("资源需要存在、没有符号链接的绝对目录")
    if root == Path.home() or root in Path.home().parents or len(root.parts) < 3:
        raise ConfigError("不允许管理根目录或整个 HOME")
    if plugin == "clean":
        if PROTECTED_PARTS.intersection(root.parts) or str(root).startswith(("/etc/", "/usr/", "/var/", "/proc/", "/sys/", "/dev/")):
            raise ConfigError("该目录属于受保护范围")
        if root.name in {"Documents", "Downloads", "Desktop", "PycharmProjects", "toolbox", ".config", ".local", ".cache"}:
            raise ConfigError("清理范围过大，请选择具体临时子目录")
        if any((root / marker).exists() for marker in (".git", "pyproject.toml", "package.json", "CLAUDE.md")):
            raise ConfigError("项目根不能作为普通临时目录清理")
    return root


def default_policy(plugin):
    if plugin == "clean":
        return {"retention_days": 14, "include": ["**"], "exclude": [], "max_files": 10000,
                "max_bytes": 512 * 1024 * 1024, "scan_seconds": 10}
    return {"scope": ["."], "max_bytes": 256 * 1024}


def validate_policy(plugin, policy):
    defaults = default_policy(plugin)
    fields(policy, defaults, defaults)
    if plugin == "clean":
        number(policy["retention_days"], "retention_days", 0, 3650)
        patterns(policy["include"], "include")
        if policy["exclude"]:
            patterns(policy["exclude"], "exclude")
        elif policy["exclude"] != []:
            raise ConfigError("exclude 必须是数组")
        for key, maximum in (("max_files", 100000), ("max_bytes", 10 * 1024**3)):
            if type(policy[key]) is not int:
                raise ConfigError(f"{key} 必须为整数")
            number(policy[key], key, 1, maximum)
        number(policy["scan_seconds"], "scan_seconds", 0.01, 120)
    else:
        patterns(policy["scope"], "scope")
        if type(policy["max_bytes"]) is not int:
            raise ConfigError("max_bytes 必须为整数")
        number(policy["max_bytes"], "max_bytes", 1, 8 * 1024**2)
    return policy


def validate_runtime(runtime):
    fields(runtime, {"kind", "argv", "timeout_seconds", "max_output_bytes", "model"}, {"kind"})
    if runtime["kind"] not in ("external", "claude"):
        raise ConfigError("Runtime kind 只支持 external 或 claude")
    if runtime["kind"] == "external":
        argv = runtime.get("argv")
        if not isinstance(argv, list) or not argv or len(argv) > 50:
            raise ConfigError("external Runtime 需要 argv 数组")
        for arg in argv:
            text(arg, "argv")
        if not Path(argv[0]).is_absolute():
            raise ConfigError("Runtime 可执行文件必须是绝对路径；不通过 shell 执行")
    elif "argv" in runtime:
        raise ConfigError("Claude Runtime 不接受任意 argv")
    number(runtime.get("timeout_seconds", 60), "timeout_seconds", 0.01, 1800)
    limit = runtime.get("max_output_bytes", 1024 * 1024)
    if type(limit) is not int:
        raise ConfigError("max_output_bytes 必须为整数")
    number(limit, "max_output_bytes", 1024, 8 * 1024**2)
    if "model" in runtime:
        text(runtime["model"], "model")


def validate_resource(resource):
    required = {"id", "plugin", "backend", "path", "enabled", "authorization", "policy", "runtime", "schedule", "source"}
    fields(resource, required, required)
    identifier(resource["id"])
    if resource["plugin"] not in ("clean", "git") or resource["backend"] not in ("native", "tc", "tg"):
        raise ConfigError("不支持的插件或后端")
    if (resource["backend"] == "tc" and resource["plugin"] != "clean") or (resource["backend"] == "tg" and resource["plugin"] != "git"):
        raise ConfigError("插件与后端不匹配")
    if type(resource["enabled"]) is not bool:
        raise ConfigError("enabled 必须为布尔值")
    auth = resource["authorization"]
    fields(auth, {"trash", "ai"}, {"trash", "ai"})
    if any(type(x) is not bool for x in auth.values()):
        raise ConfigError("授权必须为布尔值")
    fields(resource["schedule"], {"owner", "interval_hours"}, {"owner", "interval_hours"})
    if resource["schedule"]["owner"] not in ("machinepilot", "external"):
        raise ConfigError("未知调度所有者")
    number(resource["schedule"]["interval_hours"], "interval_hours", 1, 8760)
    if resource["runtime"] is not None:
        identifier(resource["runtime"])
    if resource["backend"] == "native":
        native_path(resource["path"], resource["plugin"])
        validate_policy(resource["plugin"], resource["policy"])
        if resource["source"] is not None:
            raise ConfigError("原生资源不接受外部 source")
    else:
        if resource["path"] is not None:
            text(resource["path"], "旧资源路径")
        source = resource["source"]
        fields(source, {"file", "id", "tool"}, {"file", "id"})
        for key, value in source.items():
            text(value, f"source.{key}")
        if not Path(source["file"]).is_absolute():
            raise ConfigError("导入配置必须使用绝对路径")
        if source.get("tool") and not Path(source["tool"]).is_absolute():
            raise ConfigError("旧工具路径必须为绝对路径")
        if resource["schedule"]["owner"] != "external" or auth != {"trash": False, "ai": False}:
            raise ConfigError("旧资源仅外部管理；不能授予平台执行权限或重复调度")
        if not isinstance(resource["policy"], dict):
            raise ConfigError("旧策略必须是对象")
    return resource


def empty_registry():
    return {"version": 1, "resources": [], "runtimes": {}}


def validate_registry(data):
    fields(data, {"version", "resources", "runtimes"}, {"version", "resources", "runtimes"})
    if type(data["version"]) is not int or data["version"] != 1 or not isinstance(data["resources"], list) or len(data["resources"]) > 200:
        raise ConfigError("需要 version=1、最多200项 resources")
    if not isinstance(data["runtimes"], dict):
        raise ConfigError("runtimes 必须是对象")
    for name, runtime in data["runtimes"].items():
        identifier(name)
        validate_runtime(runtime)
    ids = set()
    for resource in data["resources"]:
        validate_resource(resource)
        if resource["id"] in ids:
            raise ConfigError("重复资源 id")
        ids.add(resource["id"])
        if resource["runtime"] is not None and resource["runtime"] not in data["runtimes"]:
            raise ConfigError("资源引用了不存在的 Runtime")
    return data


def load_registry(paths):
    return validate_registry(read_json(paths.registry)) if paths.registry.exists() else empty_registry()


def save_registry(paths, data):
    atomic_json(paths.registry, validate_registry(data))


def find_resource(data, resource_id):
    for resource in data["resources"]:
        if resource["id"] == resource_id:
            return resource
    raise ConfigError(f"未登记资源：{resource_id}")
