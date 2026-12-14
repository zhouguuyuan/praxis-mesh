"""Bounded read-only client discovery; configuration declarations do not establish loading in the current session."""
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
        # The skills CLI often installs directory symlinks; resolve links only for skill metadata.
        if skill:
            path = path.resolve()
        elif any(part.is_symlink() for part in (path, *path.parents)):
            raise ValueError("Symbolic-link configuration is not read")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise ValueError("Not a regular file owned by the current user")
            data = stream.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("Exceeds the 256KiB limit")
        return data.decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) else type(exc).__name__
        warnings.append(f"{path}: not read ({reason})")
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
        warnings.append(f"{path}: invalid JSON object; configuration not read")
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
        result["warnings"].append(f"{source}: hooks is not an object")
        return
    for event, groups in islice(hooks.items(), ENTRY_LIMIT):
        if not isinstance(groups, list):
            result["warnings"].append(f"{source}: {event} Invalid Hook group format")
            continue
        for group in groups[:ENTRY_LIMIT]:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                result["warnings"].append(f"{source}: {event} Invalid Hook entry format")
                continue
            entries = group["hooks"][:ENTRY_LIMIT]
            # Project declaration types only; never return commands, prompts, URLs, environment or headers.
            result["hooks"].append({"event": event, "matcher": str(group.get("matcher", ""))[:500],
                                    "types": sorted({h.get("type") for h in entries if isinstance(h, dict)
                                                     and isinstance(h.get("type"), str) and h["type"] in {"command", "prompt", "agent", "http"}}),
                                    "count": len(entries), "scope": scope, "source": str(source)})
            if len(group["hooks"]) > ENTRY_LIMIT:
                result["warnings"].append(f"{source}: {event} Hook entry scan limit reached")
        if len(groups) > ENTRY_LIMIT:
            result["warnings"].append(f"{source}: {event} Hook group scan limit reached")
    if len(hooks) > ENTRY_LIMIT:
        result["warnings"].append(f"{source}: Hook event scan limit reached")


def _skills(directory, *, client, scope, result):
    try:
        with os.scandir(directory) as iterator:
            entries = list(islice(iterator, ENTRY_LIMIT + 1))
        if len(entries) > ENTRY_LIMIT:
            result["warnings"].append(f"{directory}: reached {ENTRY_LIMIT} skill scan limit")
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
        result["warnings"].append(f"{directory}: not scanned ({type(exc).__name__})")


def discover(*, user_home=None, project_root=None):
    """Scan explicit standard entry points only; never recurse vendor caches or execute Hook/skill scripts."""
    home = Path(user_home).expanduser().absolute() if user_home is not None else Path.home()
    roots = [(home, "user")]
    if project_root is not None:
        project = Path(project_root).expanduser().absolute()
        if not project.is_dir():
            raise ValueError("Selected project directory does not exist")
        roots.append((project, "project"))
    result = {"skills": [], "hooks": [], "plugins": [], "warnings": [], "client_loaded": "unverified"}
    enabled = set()
    for root, scope in roots:
        for client, directory in (("claude-code", ".claude"), ("codex", ".agents")):
            _skills(root / directory / "skills", client=client, scope=scope, result=result)
        settings_paths = [root / ".claude/settings.json"]
        if scope == "project":
            settings_paths.append(root / ".claude/settings.local.json")
        for path in settings_paths:
            settings = _object(path, result["warnings"])
            if settings is None:
                continue
            _hooks(settings, source=path, scope=scope, result=result)
            if settings.get("disableAllHooks"):
                result["warnings"].append(f"{path}: disableAllHooks declared; listing configuration does not mean Hooks will run")
            plugins = settings.get("enabledPlugins", {})
            if isinstance(plugins, dict):
                for name, active in islice(plugins.items(), ENTRY_LIMIT):
                    result["plugins"].append({"id": name, "enabled": active is True, "scope": scope})
                    # Later project declarations override user declarations without fabricating the final native managed-policy state.
                    if active is True:
                        enabled.add(name)
                    else:
                        enabled.discard(name)
                if len(plugins) > ENTRY_LIMIT:
                    result["warnings"].append(f"{path}: plugin declaration scan limit reached")
    registry_path = home / ".claude/plugins/installed_plugins.json"
    if enabled:
        registry = _object(registry_path, result["warnings"])
        installed = (registry or {}).get("plugins", {})
        if isinstance(installed, dict):
            for name in sorted(enabled):
                entries = installed.get(name, [])
                if not isinstance(entries, list):
                    result["warnings"].append(f"{name}: invalid plugin installation record format")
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
                    result["warnings"].append(f"{name}: declared enabled, but no readable installation record found in the selected scope")
                if len(entries) > ENTRY_LIMIT:
                    result["warnings"].append(f"{name}: plugin installation record scan limit reached")
    return result
