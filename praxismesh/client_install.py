"""Explicit client skill and optional single-Hook installation, without changing permissions, models or business state."""
from __future__ import annotations

import fcntl
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from importlib.resources import files
from pathlib import Path

SCHEMA = "praxismesh.client-install/1"
LIMIT = 2 * 1024 * 1024
CLIENTS = ("claude-code", "codex")


def _safe(path):
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError(f"Integration path must not traverse symbolic links:{part}")


def _read(path):
    _safe(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f"Integration file must be a regular file owned by the current user:{path}")
        value = stream.read(LIMIT + 1)
    if len(value) > LIMIT:
        raise ValueError(f"Integration file exceeds 2MiB:{path}")
    return value


def _object(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON keys in configuration; repair first, with the original file unchanged")
            result[key] = value
        return result
    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Integration configuration is not a valid JSON object; original retained, repair first") from exc
    if not isinstance(value, dict):
        raise TypeError("Integration configuration must be a JSON object")
    return value


def _encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def _hook_groups(settings):
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        raise TypeError("Existing hooks is not an object; overwrite rejected")
    for groups in hooks.values():
        if not isinstance(groups, list):
            raise TypeError("Existing Hook event is not an array; overwrite rejected")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise TypeError("Existing Hook group format invalid; overwrite rejected")
            if any(not isinstance(h, dict) for h in group["hooks"]):
                raise ValueError("Existing Hook entry format invalid; overwrite rejected")
    return hooks


def _remove_owned(settings, owned):
    """Remove only the exact owned command, retaining user-added Hooks in the same group."""
    result = deepcopy(settings)
    hooks = _hook_groups(result)
    count = 0
    kept = []
    for group in hooks.get("SessionStart", []):
        remaining = []
        for hook in group["hooks"]:
            if hook == owned and not group.get("matcher"):
                count += 1
            else:
                remaining.append(hook)
        if remaining:
            group["hooks"] = remaining
            kept.append(group)
    if count != 1:
        raise ValueError("Owned SessionStart Hook missing, duplicated or changed; inspect native /hooks first")
    if kept:
        hooks["SessionStart"] = kept
    else:
        hooks.pop("SessionStart", None)
    if hooks:
        result["hooks"] = hooks
    else:
        result.pop("hooks", None)
    return result


def _conflicts(settings):
    for key in ("disableAllHooks", "allowManagedHooksOnly", "strictPluginOnlyCustomization"):
        if settings.get(key):
            raise ValueError(f"Client settings {key} forbid this integration; client policy will not be overwritten")
    plugins = settings.get("enabledPlugins", {})
    if isinstance(plugins, dict) and any(
        name.split("@", 1)[0] == "praxismesh" and enabled
        for name, enabled in plugins.items()
    ):
        raise ValueError("A native plugin with the same name is enabled; do not also install settings-based integration")
    for groups in _hook_groups(settings).values():
        for group in groups:
            for hook in group["hooks"]:
                command = hook.get("command", "")
                if not isinstance(command, str):
                    raise TypeError("Existing Hook command is not a string")
                try:
                    words = shlex.split(command)
                except ValueError:
                    words = command.split()
                names = {Path(word).name for word in words}
                if "hook" in words and names.intersection({"agentos", "praxismesh"}):
                    raise ValueError("Unowned legacy framework or duplicate platform Hook found; its original installer must retire it first")


def _paths(client, root, scope, bundle="platform"):
    base = root / (".claude" if client == "claude-code" else ".agents")
    settings = base / ("settings.json" if scope == "user" else "settings.local.json") if client == "claude-code" and bundle == "platform" else None
    name = "praxismesh" if bundle == "platform" else "praxismesh-skills"
    receipt = ".praxismesh-integration.json" if bundle == "platform" else ".praxismesh-skills.json"
    return base, base / "skills" / name / "SKILL.md", settings, base / receipt


def _project_guard(root, client, bundle="platform"):
    """Ignore only integration-owned machine files without hiding other skills or user configuration."""
    base, skill, settings, receipt = _paths(client, root, "project", bundle)
    patterns = [f"skills/{skill.parent.name}/", receipt.name, ".praxismesh-integration.lock",
                ".praxismesh-settings-backup-*", ".praxismesh-write-*"]
    if settings:
        patterns.append("settings.local.json")
    tag = client + (" skills" if bundle == "skills" else "")
    fallback = f"# PraxisMesh local integration {tag} / begin".encode() in (_read(base / ".gitignore") or b"")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["LC_ALL"] = "C"

    def git(*arguments):
        return subprocess.run(["git", "-C", str(root), *arguments], env=env,
                              capture_output=True, timeout=5, check=False)

    try:
        probe = git("rev-parse", "--show-toplevel")
    except FileNotFoundError:
        probe = None
    if probe is not None and probe.returncode == 0:
        repository = Path(os.fsdecode(probe.stdout).strip()).resolve()
        relative = root.resolve().relative_to(repository)
        prefix = ("" if relative == Path(".") else relative.as_posix() + "/") + base.name + "/"
        tracked = git("ls-files", "-z", "--", *(base.name + "/" + p for p in patterns))
        if tracked.returncode:
            raise ValueError("Cannot inspect Git index; project integration not written")
        if tracked.stdout:
            raise ValueError("Integration machine files are tracked by Git, so ignore rules cannot protect them; preserve contents and explicitly remove them from the index first")
        location = git("rev-parse", "--path-format=absolute", "--git-path", "info/exclude")
        if location.returncode:
            raise ValueError("Cannot locate local Git exclude; project integration not written")
        path = Path(os.fsdecode(location.stdout).strip())
        prefix = "/" + "".join("\\" + c if c in "\\ !#*?[]" else c for c in prefix)
    else:
        # Also preconfigure minimal ignores for non-Git projects so a later git init does not expose machine paths/backups.
        path = base / ".gitignore"
        prefix = "/"
    if fallback:
        path, prefix = base / ".gitignore", "/"
    marker = f"# PraxisMesh local integration {tag} {prefix}"
    block = ("\n" + marker + " begin\n" + "\n".join(prefix + p for p in patterns)
             + "\n" + marker + " end\n").encode()
    return path, block, marker.encode()


def _plan(action, client, root, scope, home, python, bundle="platform"):
    base, skill, settings_path, receipt_path = _paths(client, root, scope, bundle)
    report = {"status": "planned", "client": client, "bundle": bundle, "scope": scope, "client_home": str(root),
              "data_home": str(home), "activation": "next_session", "client_loaded": "unverified",
              "hook_registered": False, "hook_support": "SessionStart" if settings_path else "not_supported",
              "changes": [], "conflicts": [], "model_calls": 0}
    snapshots = {p: _read(p) for p in (skill, receipt_path)}
    if settings_path:
        snapshots[settings_path] = _read(settings_path)
    guard = _project_guard(root, client, bundle) if scope == "project" else None
    if guard:
        snapshots[guard[0]] = _read(guard[0])
    receipt = _object(snapshots[receipt_path]) if snapshots[receipt_path] is not None else None
    if guard:
        raw = snapshots[guard[0]] or b""
        if receipt is not None and (raw.count(guard[1]) != 1 or raw.count(guard[2]) != 2):
            raise ValueError("Project-local ignore rules missing or changed; repair privacy protection before backups enter Git candidates")
        if receipt is None and guard[2] in raw:
            raise ValueError("Existing ignore rules are not owned by this install; inspect the original installation record first")
    settings = _object(snapshots[settings_path]) if settings_path and snapshots[settings_path] is not None else {}
    original_settings = deepcopy(settings)
    if settings_path:
        _hook_groups(settings)
    if receipt is not None:
        required = {"schema", "client", "scope", "data_home", "python", "skill_content", "hook"}
        if (set(receipt) != required or receipt["schema"] != SCHEMA or receipt["client"] != client
                or receipt["scope"] != scope or not isinstance(receipt["skill_content"], str)):
            raise ValueError("Installation ownership record format mismatch; takeover/deletion rejected")
        if snapshots[skill] != receipt["skill_content"].encode():
            raise ValueError("Owned skill missing or modified; preserve changes before any overwrite/removal")
        if settings_path:
            if not isinstance(receipt["hook"], dict):
                raise ValueError("Invalid owned Hook record")
            settings = _remove_owned(settings, receipt["hook"])
        elif receipt["hook"] is not None:
            raise ValueError("This client does not support the recorded Hook")
        if action in ("install", "plan") and receipt["data_home"] != str(home):
            raise ValueError("Client already bound to another instance; explicitly uninstall the old integration before binding a new one")
        report["data_home"] = receipt["data_home"]
    elif snapshots[skill] is not None:
        raise ValueError("Same-name skill has no ownership record for this install; user files will not be taken over")
    if action in ("install", "plan", "status") and settings_path:
        _conflicts(settings)
        # Project integration also checks adjacent settings.json to prevent duplicate registration in shared project configuration.
        shared = base / "settings.json"
        if scope == "project" and _read(shared) is not None:
            _conflicts(_object(_read(shared)))
    changes = []
    if guard and receipt is None and action in ("install", "plan"):
        changes.append((guard[0], snapshots[guard[0]], (snapshots[guard[0]] or b"") + guard[1]))
    if action == "status":
        report["status"] = "installed" if receipt else "absent"
        report["hook_registered"] = bool(receipt and settings_path)
        return report, changes
    if action == "uninstall":
        if receipt is None:
            report["status"] = "absent"
            return report, changes
        changes.append((skill, snapshots[skill], None))
        if settings_path and settings != original_settings:
            changes.append((settings_path, snapshots[settings_path], _encode(settings)))
        changes.append((receipt_path, snapshots[receipt_path], None))
    else:
        command = shlex.join([python, "-I", "-m", "praxismesh", "--data-home", str(home)])
        resource = "SKILL.md" if bundle == "platform" else "DISCOVERY.md"
        content = files("praxismesh").joinpath(f"_client/{resource}").read_text(encoding="utf-8").replace("{{command}}", command)
        hook = {"type": "command", "command": command + " hook --client claude-code", "timeout": 10} if settings_path else None
        desired = {"schema": SCHEMA, "client": client, "scope": scope, "data_home": str(home),
                   "python": python, "skill_content": content, "hook": hook}
        changes.append((skill, snapshots[skill], content.encode()))
        if settings_path:
            settings.setdefault("hooks", {}).setdefault("SessionStart", []).append({"hooks": [hook]})
            # Formatting or group-order changes must not cause unchanged settings to be rewritten.
            value = snapshots[settings_path] if settings == original_settings else _encode(settings)
            changes.append((settings_path, snapshots[settings_path], value))
        changes.append((receipt_path, snapshots[receipt_path], _encode(desired)))
    changes = [(p, old, new) for p, old, new in changes if old != new]
    report["changes"] = [{"path": str(p), "operation": "delete" if new is None else "create" if old is None else "update"}
                         for p, old, new in changes]
    report["hook_registered"] = bool(receipt and settings_path)
    if not changes:
        report["status"] = "unchanged"
    return report, changes


def _replace(path, expected, content):
    """CAS for controlled installers; no claim of isolation from arbitrary external writers with the same UID."""
    if _read(path) != expected:
        raise ValueError(f"File changed after planning; not overwritten:{path}")
    if content is None:
        path.unlink()
        return
    _safe(path.parent)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".praxismesh-write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            if expected is not None:
                os.fchmod(stream.fileno(), stat.S_IMODE(path.stat().st_mode))
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if _read(path) != expected:
            raise ValueError(f"File changed during writing; not overwritten:{path}")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def _lock(base):
    _safe(base)
    base.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd = os.open(base / ".praxismesh-integration.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "r+") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Integration lock is not a regular file owned by the current user")
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another installer is modifying this client; retry later") from exc
        yield


def manage(action, *, client, client_home, data_home, scope="user", apply=False, python=None, bundle="platform"):
    """plan/status never write; installation/removal require explicit apply and a caller-selected target."""
    if client not in CLIENTS or bundle not in ("platform", "skills") or scope not in ("user", "project") or action not in ("plan", "install", "status", "uninstall"):
        raise ValueError("Unknown integration action, client or scope")
    root = Path(client_home).expanduser().absolute()
    home = Path(data_home).expanduser().resolve()
    python = str(Path(python or sys.executable).absolute())  # Do not resolve a venv interpreter symlink.
    if not root.is_dir():
        raise ValueError("--client-home must explicitly select an existing user or project directory")
    if any(ord(c) < 32 for c in str(root)):
        raise ValueError("Client root must not contain control characters that could corrupt local configuration or Git ignores")
    _safe(root)
    def planned():
        return _plan(action, client, root, scope, home, python, bundle)
    try:
        report, changes = planned()
        if not apply or action in ("plan", "status") or not changes:
            return report
        with _lock(_paths(client, root, scope, bundle)[0]):
            report, changes = planned()
            if not changes:
                return report
            done = []
            backups = []
            try:
                for path, old, new in changes:
                    if path.name in ("settings.json", "settings.local.json") and old is not None:
                        fd, backup = tempfile.mkstemp(prefix=".praxismesh-settings-backup-", dir=path.parent)
                        with os.fdopen(fd, "wb") as stream:
                            stream.write(old)
                            stream.flush()
                            os.fsync(stream.fileno())
                        backups.append(backup)
                    _replace(path, old, new)
                    done.append((path, old, new))
            except (OSError, ValueError) as exc:
                unrestored = []
                for path, old, new in reversed(done):
                    try:
                        _replace(path, new, old)
                    except (OSError, ValueError):
                        unrestored.append(str(path))
                detail = f"; compensating restoration incomplete; preserve the current state:{unrestored}" if unrestored else "; writes from this operation were restored through compensation"
                raise ValueError(f"Integration write failed:{type(exc).__name__}: {exc}{detail}") from exc
            report["status"] = "removed" if action == "uninstall" else "installed"
            report["hook_registered"] = bool(client == "claude-code" and bundle == "platform" and action != "uninstall")
            report["settings_backups"] = backups
            return report
    except (TypeError, ValueError) as exc:
        return {"status": "conflict", "client": client, "scope": scope, "client_home": str(root),
                "conflicts": [str(exc)], "changes": [], "client_loaded": "unverified", "model_calls": 0}


def configure(commands):
    parser = commands.add_parser("integration", help="Explicit client skill/optional SessionStart deployment without overwriting permissions or taking over old Hooks")
    parser.add_argument("action", choices=("plan", "install", "status", "uninstall"))
    parser.add_argument("--client", choices=CLIENTS, required=True)
    parser.add_argument("--client-home", type=Path, required=True, help="Explicit user or project directory; HOME is not scanned automatically")
    parser.add_argument("--scope", choices=("user", "project"), default="user")
    parser.add_argument("--apply", action="store_true", help="Actually install/remove; omission returns a read-only plan")
    parser.add_argument("--bundle", choices=("platform", "skills"), default="platform",
                        help="platform deploys platform skill and supported Hook; skills deploys only discovery guidance without writing settings")
