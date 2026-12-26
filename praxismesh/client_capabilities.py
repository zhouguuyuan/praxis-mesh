"""有界只读客户端发现；配置声明不等于当前会话实际加载。"""
from __future__ import annotations

import json
import os
import re
import stat
from itertools import islice
from pathlib import Path

LIMIT = 256 * 1024
ENTRY_LIMIT = 256


def _text(path: Path, warnings: list[str], *, skill=False):
    try:
        # skills CLI 常以目录链接安装；仅技能元数据允许解析链接。
        if skill:
            path = path.resolve()
        elif any(part.is_symlink() for part in (path, *path.parents)):
            raise ValueError("符号链接配置不读取")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError("不是当前用户的普通文件")
            data = stream.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("超过 256KiB 上限")
        return data.decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) else type(exc).__name__
        warnings.append(f"{path}：未读取（{reason}）")
        return None


def _object(path, warnings):
    text = _text(path, warnings)
    if text is None:
        return None
    try:
        value = json.loads(text)
        if not isinstance(value, dict):
            raise TypeError
        return value
    except (ValueError, TypeError):
        warnings.append(f"{path}：无效 JSON 对象，未读取配置")
        return None


def _metadata(text, fallback):
    fields = {}
    lines = text.splitlines()
    if lines and lines[0] == "---" and "---" in lines[1:]:
        for index, line in enumerate(lines[1:], 1):
            if line == "---":
                break
            match = re.match(r"^(name|description):\s*(.*)$", line)
            if not match:
                continue
            key, value = match.groups()
            if value in (">", "|", ">-", "|-"):
                block = []
                for following in lines[index + 1:]:
                    if not following.startswith((" ", "\t")):
                        break
                    block.append(following.strip())
                value = " ".join(block)
            elif len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            fields[key] = value[:2000]
    return fields.get("name") or fallback, fields.get("description", "")


def _hooks(value, *, source, scope, result):
    hooks = value.get("hooks", {})
    if not isinstance(hooks, dict):
        result["warnings"].append(f"{source}：hooks 不是对象")
        return
    for event, groups in islice(hooks.items(), ENTRY_LIMIT):
        if not isinstance(groups, list):
            result["warnings"].append(f"{source}：{event} Hook 分组格式无效")
            continue
        for group in groups[:ENTRY_LIMIT]:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                result["warnings"].append(f"{source}：{event} Hook 条目格式无效")
                continue
            entries = group["hooks"][:ENTRY_LIMIT]
            # 只投影声明类型；命令、prompt、URL、环境及 headers 永不返回。
            result["hooks"].append({"event": event, "matcher": str(group.get("matcher", ""))[:500],
                                    "types": sorted({h.get("type") for h in entries if isinstance(h, dict)
                                                     and isinstance(h.get("type"), str) and h["type"] in {"command", "prompt", "agent", "http"}}),
                                    "count": len(entries), "scope": scope, "source": str(source)})
            if len(group["hooks"]) > ENTRY_LIMIT:
                result["warnings"].append(f"{source}：{event} Hook 条目达到扫描上限")
        if len(groups) > ENTRY_LIMIT:
            result["warnings"].append(f"{source}：{event} Hook 分组达到扫描上限")
    if len(hooks) > ENTRY_LIMIT:
        result["warnings"].append(f"{source}：Hook 事件达到扫描上限")


def _skills(directory, *, client, scope, result):
    try:
        with os.scandir(directory) as iterator:
            entries = list(islice(iterator, ENTRY_LIMIT + 1))
        if len(entries) > ENTRY_LIMIT:
            result["warnings"].append(f"{directory}：达到 {ENTRY_LIMIT} 个技能扫描上限")
        for entry in sorted(entries[:ENTRY_LIMIT], key=lambda e: e.name):
            if not entry.is_dir():
                continue
            path = Path(entry.path) / "SKILL.md"
            text = _text(path, result["warnings"], skill=True)
            if text is not None:
                name, description = _metadata(text, entry.name)
                result["skills"].append({"name": name, "description": description, "scope": scope,
                                         "client": client, "path": str(path)})
    except FileNotFoundError:
        pass
    except OSError as exc:
        result["warnings"].append(f"{directory}：未扫描（{type(exc).__name__}）")


def discover(*, user_home=None, project_root=None):
    """只扫描明确标准入口，不递归 vendor cache，不执行 Hook 或技能脚本。"""
    home = Path(user_home).expanduser().absolute() if user_home is not None else Path.home()
    roots = [(home, "user")]
    if project_root is not None:
        project = Path(project_root).expanduser().absolute()
        if not project.is_dir():
            raise ValueError("所选项目目录不存在")
        roots.append((project, "project"))
    result = {"skills": [], "hooks": [], "plugins": [], "warnings": [], "client_loaded": "unverified"}
    enabled = set()
    from .client_install import CLIENT_ROOTS

    for root, scope in roots:
        for client, layout in CLIENT_ROOTS.items():
            _skills(root / layout[scope] / "skills", client=client, scope=scope, result=result)
        settings_paths = [root / ".claude/settings.json"]
        if scope == "project":
            settings_paths.append(root / ".claude/settings.local.json")
        for path in settings_paths:
            settings = _object(path, result["warnings"])
            if settings is None:
                continue
            _hooks(settings, source=path, scope=scope, result=result)
            if settings.get("disableAllHooks"):
                result["warnings"].append(f"{path}：disableAllHooks 已声明；列出配置不表示 Hook 会执行")
            plugins = settings.get("enabledPlugins", {})
            if isinstance(plugins, dict):
                for name, active in islice(plugins.items(), ENTRY_LIMIT):
                    result["plugins"].append({"id": name, "enabled": active is True, "scope": scope})
                    # 后加载的项目声明覆盖用户声明；不伪造 native managed policy 的最终状态。
                    if active is True:
                        enabled.add(name)
                    else:
                        enabled.discard(name)
                if len(plugins) > ENTRY_LIMIT:
                    result["warnings"].append(f"{path}：插件声明达到扫描上限")
    registry_path = home / ".claude/plugins/installed_plugins.json"
    if enabled:
        registry = _object(registry_path, result["warnings"])
        installed = (registry or {}).get("plugins", {})
        if isinstance(installed, dict):
            for name in sorted(enabled):
                entries = installed.get(name, [])
                if not isinstance(entries, list):
                    result["warnings"].append(f"{name}：插件安装记录格式无效")
                    continue
                found = False
                for entry in entries[:ENTRY_LIMIT]:
                    if not isinstance(entry, dict) or not isinstance(entry.get("installPath"), str):
                        continue
                    scope = entry.get("scope", "user")
                    if scope != "user" and (project_root is None or scope not in {"project", "local"}
                                             or entry.get("projectPath") != str(roots[-1][0])):
                        continue
                    path = Path(entry["installPath"])
                    if not path.is_absolute():
                        continue
                    _skills(path / "skills", client="claude-code", scope=f"plugin:{name}", result=result)
                    source = path / "hooks/hooks.json"
                    value = _object(source, result["warnings"])
                    if value is not None:
                        _hooks(value, source=source, scope=f"plugin:{name}", result=result)
                    found = True
                if not found:
                    result["warnings"].append(f"{name}：已声明启用，未找到所选范围的可读安装记录")
                if len(entries) > ENTRY_LIMIT:
                    result["warnings"].append(f"{name}：插件安装记录达到扫描上限")
    return result
