"""旧工具只读桥接；不接管旧调度、认证或永久删除。"""
import os
import sys
import tempfile
from pathlib import Path

from ..config import ConfigError, atomic_json, identifier, number, parse_json, read_json, text
from ..process import run_process


def _entries(path, kind):
    data = read_json(path)
    if not isinstance(data, dict):
        raise ConfigError("旧配置根必须为对象")
    if kind == "tc" and (type(data.get("version")) is not int or data["version"] != 1):
        raise ConfigError("T-C 仅支持 version=1")
    entries = data.get("policies" if kind == "tc" else "repositories")
    if not isinstance(entries, list) or len(entries) > 200:
        raise ConfigError("旧登记表需要最多200项策略数组")
    seen = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ConfigError("旧策略必须为对象")
        identifier(entry.get("id"))
        if entry["id"] in seen:
            raise ConfigError("旧登记表包含重复 id")
        seen.add(entry["id"])
        if kind == "tc":
            if type(entry.get("enabled")) is not bool or entry.get("kind") not in ("directory", "claude_sessions", "claude_outputs", "package_cache", "legacy_gc", "system"):
                raise ConfigError("T-C 策略类型或 enabled 无效")
            if "root" in entry:
                text(entry["root"], "T-C root")
        else:
            text(entry.get("source"), "T-G source")
            if not isinstance(entry.get("mode"), str):
                raise ConfigError("T-G mode 必须为字符串")
    return data, entries


def _import(path, kind, tool=None):
    path = Path(path).expanduser().absolute()
    data, entries = _entries(path, kind)
    result = []
    for entry in entries:
        target_id = identifier(kind + "-" + entry["id"])
        interval = entry.get("interval_hours", 24) if kind == "tc" else data.get("scan_interval_hours", 6)
        number(interval, "interval_hours", 1, 8760)
        source = {"file": str(path), "id": entry["id"]}
        if tool is not None:
            source["tool"] = str(Path(tool).expanduser().absolute())
        result.append({"id": target_id, "plugin": "clean" if kind == "tc" else "git", "backend": kind,
                       "path": entry.get("root") if kind == "tc" else entry["source"], "enabled": False,
                       "authorization": {"trash": False, "ai": False}, "policy": entry,
                       "runtime": None, "schedule": {"owner": "external", "interval_hours": interval}, "source": source})
    return result


def import_tc(registry_path, tool=None):
    return _import(registry_path, "tc", tool)


def import_tg(policy_path):
    return _import(policy_path, "tg")


def _current(resource):
    _, entries = _entries(resource["source"]["file"], resource["backend"])
    for entry in entries:
        if entry["id"] == resource["source"]["id"]:
            return entry
    raise ConfigError("原配置已移除该资源；平台不继续执行旧快照")


def status(resource, receipt=None):
    current = _current(resource)
    result = {"status": "external", "resource_id": resource["id"], "source_policy": current,
              "source_changed": current != resource["policy"], "schedule_owner": "external",
              "platform_execution_enabled": False, "publication_enabled": False}
    if resource["backend"] == "tc":
        result.update(recoverable=False, note="T-C 原生清理可能永久删除；其 restore 不是被删文件恢复")
    else:
        result["mode"] = current["mode"]
        result["note"] = "只读读取既有记录，不调用 steward、不触发认证或模型；源模式不代表平台获得写权限"
    if receipt is not None:
        result["receipt"] = read_json(receipt)
        result["receipt_verified_current"] = False
    return result


def _tool(tool):
    path = Path(tool).expanduser().absolute()
    if not path.is_file() or path.resolve() != path:
        raise ConfigError("T-C 入口必须是显式、存在、无符号链接的可信 Python 文件")
    return path


def _invoke(tool, args, workspace, registry):
    env = dict(os.environ, TC_REGISTRY=str(registry), TC_STATE=str(Path(workspace) / "tc-state"))
    result = run_process([sys.executable, "-I", str(_tool(tool)), *args], cwd=workspace, env=env,
                         timeout=90, max_output_bytes=1024 * 1024)
    try:
        output = parse_json(result["stdout"])
    except ValueError as error:
        raise ConfigError("T-C 未返回合法 JSON；不执行或重放清理") from error
    return {"returncode": result["returncode"], "output": output}


def inspect_tc(tool, root, state_dir):
    parent = Path(state_dir) / "tc-workspaces"
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=parent) as workspace:
        reply = _invoke(tool, ["enroll", str(root)], workspace, Path(workspace) / "registry.json")
        if reply["returncode"] or not isinstance(reply["output"], dict):
            raise RuntimeError("T-C 离线探测失败；未登记、未授权、未调用模型")
        return reply["output"]


def preview_tc(resource, state_dir):
    tool = resource["source"].get("tool")
    if not tool:
        return {"status": "blocked", "reason": "导入时未指定 --tool；仅可读取旧配置"}
    policy = _current(resource)
    parent = Path(state_dir) / "tc-workspaces"
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=parent) as workspace:
        registry = Path(workspace) / "registry.json"
        atomic_json(registry, {"version": 1, "policies": [policy]})
        reply = _invoke(tool, ["preview", policy["id"]], workspace, registry)
        output = reply["output"]
        failed = reply["returncode"] != 0
        if isinstance(output, list):
            failed |= any(not isinstance(item, dict) or item.get("status") not in {"success", "managed_native"} for item in output)
        else:
            failed = True
        return {"status": "blocked" if failed else "success", "backend": "tc", "mode": "preview", **reply,
                "recoverable": False, "note": "仅调用原生预览；平台状态临时隔离，原登记表/状态/定时器不变"}
