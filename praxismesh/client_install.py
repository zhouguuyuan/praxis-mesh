"""显式安装客户端技能和单条可选 Hook；不改变权限、模型或业务状态。"""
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
# 安装与只读发现共享同一目录契约。客户端布局不代表运行能力或 Hook 授权。
CLIENT_ROOTS = {
    "claude-code": {"user": ".claude", "project": ".claude"},
    "codex": {"user": ".agents", "project": ".agents"},
    "pi": {"user": ".pi/agent", "project": ".pi"},
}
CLIENTS = tuple(CLIENT_ROOTS)


def _safe(path):
    for part in (path, *path.parents):
        if part.is_symlink():
            raise ValueError(f"接入路径不能经过符号链接：{part}")


def _read(path):
    _safe(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f"接入文件须为当前用户的普通文件：{path}")
        value = stream.read(LIMIT + 1)
    if len(value) > LIMIT:
        raise ValueError(f"接入文件超过 2MiB：{path}")
    return value


def _object(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("配置含重复 JSON 键；请先修复，不会替换原文件")
            result[key] = value
        return result
    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("接入配置不是有效 JSON 对象；保留原文件，请先修复") from exc
    if not isinstance(value, dict):
        raise TypeError("接入配置必须是 JSON 对象")
    return value


def _encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def _hook_groups(settings):
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        raise TypeError("现有 hooks 不是对象，不会覆盖")
    for groups in hooks.values():
        if not isinstance(groups, list):
            raise TypeError("现有 Hook 事件不是数组，不会覆盖")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise TypeError("现有 Hook 分组格式无效，不会覆盖")
            if any(not isinstance(h, dict) for h in group["hooks"]):
                raise ValueError("现有 Hook 条目格式无效，不会覆盖")
    return hooks


def _remove_owned(settings, owned):
    """只移除精确自有命令，保留同一分组内用户后来添加的 Hook。"""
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
        raise ValueError("自有 SessionStart Hook 缺失、重复或已漂移；请先核对原生 /hooks")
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
            raise ValueError(f"客户端设置 {key} 禁止此接入；不会覆盖客户端策略")
    plugins = settings.get("enabledPlugins", {})
    if isinstance(plugins, dict) and any(
        name.split("@", 1)[0] == "praxismesh" and enabled
        for name, enabled in plugins.items()
    ):
        raise ValueError("已启用同名原生插件；不要同时安装设置型接入")
    for groups in _hook_groups(settings).values():
        for group in groups:
            for hook in group["hooks"]:
                command = hook.get("command", "")
                if not isinstance(command, str):
                    raise TypeError("现有 Hook command 不是字符串")
                try:
                    words = shlex.split(command)
                except ValueError:
                    words = command.split()
                names = {Path(word).name for word in words}
                if "hook" in words and names.intersection({"agentos", "praxismesh"}):
                    raise ValueError("发现未归属本安装的旧框架或重复平台 Hook；请先由其安装者退役")


def _paths(client, root, scope, bundle="platform"):
    base = root / CLIENT_ROOTS[client][scope]
    settings = base / ("settings.json" if scope == "user" else "settings.local.json") if client == "claude-code" and bundle == "platform" else None
    name = "praxismesh" if bundle == "platform" else "praxismesh-skills"
    receipt = ".praxismesh-integration.json" if bundle == "platform" else ".praxismesh-skills.json"
    return base, base / "skills" / name / "SKILL.md", settings, base / receipt


def _project_guard(root, client, bundle="platform"):
    """只忽略本接入的机器文件，不把其他技能或用户配置藏起来。"""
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
            raise ValueError("不能核对 Git 索引；未写入项目接入")
        if tracked.stdout:
            raise ValueError("接入机器文件已被 Git 跟踪，忽略规则不能保护；请先保留内容并显式从索引移除")
        location = git("rev-parse", "--path-format=absolute", "--git-path", "info/exclude")
        if location.returncode:
            raise ValueError("不能定位 Git 本地 exclude；未写入项目接入")
        path = Path(os.fsdecode(location.stdout).strip())
        prefix = "/" + "".join("\\" + c if c in "\\ !#*?[]" else c for c in prefix)
    else:
        # 非 Git 项目也预置最小忽略规则，之后 git init 不会暴露机器路径/备份。
        path = base / ".gitignore"
        prefix = "/"
    if fallback:
        path, prefix = base / ".gitignore", "/"
    marker = f"# PraxisMesh local integration {tag} {prefix}"
    block = ("\n" + marker + " begin\n" + "\n".join(prefix + p for p in patterns)
             + "\n" + marker + " end\n").encode()
    return path, block, marker.encode()


def _client_command(python, home):
    return [python, "-I", "-m", "praxismesh", "--data-home", str(home)]


def _plan(action, client, root, scope, home, python, bundle="platform", *, skill_only=False):
    base, skill, settings_path, receipt_path = _paths(client, root, scope, bundle)
    report = {"status": "planned", "client": client, "bundle": bundle, "scope": scope, "client_home": str(root),
              "data_home": str(home), "activation": "next_session", "client_loaded": "unverified",
              "hook_registered": False, "hook_support": "SessionStart" if settings_path else "not_supported",
              "changes": [], "conflicts": [], "model_calls": 0}
    snapshots = {p: _read(p) for p in (skill, receipt_path)}
    receipt = _object(snapshots[receipt_path]) if snapshots[receipt_path] is not None else None
    # 自动部署不接管 settings；已明确安装的 Hook 仍由原接入管理。
    if skill_only or (action in ("status", "uninstall") and receipt and receipt.get("hook") is None):
        settings_path = None
    if settings_path:
        snapshots[settings_path] = _read(settings_path)
    guard = _project_guard(root, client, bundle) if scope == "project" else None
    if guard:
        snapshots[guard[0]] = _read(guard[0])
        raw = snapshots[guard[0]] or b""
        if receipt is not None and (raw.count(guard[1]) != 1 or raw.count(guard[2]) != 2):
            raise ValueError("项目本地忽略规则缺失或已漂移；先修复隐私保护，避免备份进入 Git 候选")
        if receipt is None and guard[2] in raw:
            raise ValueError("已有未归属本安装的忽略规则；请先核对原安装记录")
    settings = _object(snapshots[settings_path]) if settings_path and snapshots[settings_path] is not None else {}
    original_settings = deepcopy(settings)
    if settings_path:
        _hook_groups(settings)
    if receipt is not None:
        required = {"schema", "client", "scope", "data_home", "python", "skill_content", "hook"}
        if (set(receipt) != required or receipt["schema"] != SCHEMA or receipt["client"] != client
                or receipt["scope"] != scope or not isinstance(receipt["skill_content"], str)):
            raise ValueError("安装所有权记录格式不匹配；拒绝接管或删除")
        if snapshots[skill] != receipt["skill_content"].encode():
            raise ValueError("自有技能缺失或已被修改；拒绝覆盖或删除，请先保留修改")
        if receipt["hook"] is not None:
            if not isinstance(receipt["hook"], dict) or client != "claude-code" or bundle != "platform":
                raise ValueError("自有 Hook 记录无效")
            if settings_path:
                settings = _remove_owned(settings, receipt["hook"])
            elif skill_only:
                if receipt["python"] != python:
                    raise ValueError("已有 Hook 绑定其他解释器，请显式升级客户端接入")
                _remove_owned(_object(_read(base / "settings.json") or b"{}"), receipt["hook"])
        if action in ("install", "plan") and receipt["data_home"] != str(home):
            raise ValueError("同一客户端已绑定另一实例；先显式卸载原接入，再安装新绑定")
        report["data_home"] = receipt["data_home"]
    elif snapshots[skill] is not None:
        raise ValueError("同名技能没有本安装的所有权记录；不会接管用户文件")
    if action in ("install", "plan", "status") and settings_path:
        _conflicts(settings)
        # 项目接入也检查同目录 settings.json，不能与共享项目配置重复注册。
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
        command = shlex.join(_client_command(python, home))
        resource = "SKILL.md" if bundle == "platform" else "DISCOVERY.md"
        content = files("praxismesh").joinpath(f"_client/{resource}").read_text(encoding="utf-8").replace("{{command}}", command)
        hook = {"type": "command", "command": command + " hook --client claude-code", "timeout": 10} if settings_path else None
        if skill_only and receipt:
            hook = receipt["hook"]
        desired = {"schema": SCHEMA, "client": client, "scope": scope, "data_home": str(home),
                   "python": python, "skill_content": content, "hook": hook}
        changes.append((skill, snapshots[skill], content.encode()))
        if settings_path:
            settings.setdefault("hooks", {}).setdefault("SessionStart", []).append({"hooks": [hook]})
            # 不因格式化或分组顺序改变重复写入未变化的设置。
            value = snapshots[settings_path] if settings == original_settings else _encode(settings)
            changes.append((settings_path, snapshots[settings_path], value))
        changes.append((receipt_path, snapshots[receipt_path], _encode(desired)))
    changes = [(p, old, new) for p, old, new in changes if old != new]
    report["changes"] = [{"path": str(p), "operation": "delete" if new is None else "create" if old is None else "update"}
                         for p, old, new in changes]
    report["hook_registered"] = bool(receipt and receipt["hook"])
    if not changes:
        report["status"] = "unchanged"
    return report, changes


def _replace(path, expected, content):
    """受控安装者的 CAS；不宣称能隔离任意同 UID 外部写者。"""
    if _read(path) != expected:
        raise ValueError(f"文件在计划后发生漂移，未覆盖：{path}")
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
            raise ValueError(f"文件在写入期间发生漂移，未覆盖：{path}")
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
            raise ValueError("接入锁不是当前用户的普通文件")
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("另一个接入安装正在修改此客户端；请稍后重试") from exc
        yield


def _commit(changes):
    done = []
    backups = []
    try:
        for path, old, new in changes:
            if path.name in ("settings.json", "settings.local.json", ".claude.json", "config.toml") and old is not None:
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
        detail = f"；补偿恢复未完成，请保留现场：{unrestored}" if unrestored else "；本次已写内容已补偿恢复"
        raise ValueError(f"接入写入失败：{type(exc).__name__}: {exc}{detail}") from exc
    return backups


def manage(action, *, client, client_home, data_home, scope="user", apply=False, python=None, bundle="platform", skill_only=False):
    """plan/status 无写入；安装和卸载须显式 apply，目标必须由调用者选择。"""
    if client not in CLIENTS or bundle not in ("platform", "skills") or scope not in ("user", "project") or action not in ("plan", "install", "status", "uninstall"):
        raise ValueError("未知接入动作、客户端或作用域")
    if skill_only and (scope != "user" or action != "install"):
        raise ValueError("自动技能部署仅支持用户级安装")
    root = Path(client_home).expanduser().absolute()
    home = Path(data_home).expanduser().resolve()
    python = str(Path(python or sys.executable).absolute())  # 不 resolve venv 的解释器符号链接。
    if not root.is_dir():
        raise ValueError("--client-home 必须是明确存在的用户目录或项目目录")
    if any(ord(c) < 32 for c in str(root)):
        raise ValueError("客户端根目录不能包含控制字符，以免破坏本地配置和 Git 忽略规则")
    _safe(root)
    def planned():
        if scope == "user" and action == "uninstall" and _read(_paths(client, root, scope)[0] / ".praxismesh-agent.json"):
            raise ValueError("此客户端由工作台整套管理；先在扩展页撤销部署")
        return _plan(action, client, root, scope, home, python, bundle, skill_only=skill_only)
    try:
        report, changes = planned()
        if not apply or action in ("plan", "status") or not changes:
            return report
        with _lock(_paths(client, root, scope, bundle)[0]):
            report, changes = planned()
            if not changes:
                return report
            backups = _commit(changes)
            report["status"] = "removed" if action == "uninstall" else "installed"
            if not skill_only:
                report["hook_registered"] = bool(client == "claude-code" and bundle == "platform" and action != "uninstall")
            report["settings_backups"] = backups
            return report
    except (TypeError, ValueError) as exc:
        return {"status": "conflict", "client": client, "scope": scope, "client_home": str(root),
                "conflicts": [str(exc)], "changes": [], "client_loaded": "unverified", "model_calls": 0}


def install_discovered_skills(runtimes, data_home, *, hooks=False):
    """每个客户端目录只部署一次；codex 是现有 .agents 目录的收据标识。"""
    reports = []
    for client, supported in (("claude-code", {"claude-code"}), ("codex", {"codex", "opencode", "dsh"})):
        detected = sorted(supported.intersection(runtimes))
        if not detected:
            continue
        for bundle in ("platform", "skills"):
            try:
                result = manage("install", client=client, client_home=Path.home(), data_home=data_home,
                                bundle=bundle, apply=True,
                                skill_only=not (hooks and client == "claude-code" and bundle == "platform"))
            except (OSError, ValueError) as exc:
                result = {"client": client, "status": "error", "conflicts": [str(exc)]}
            reports.append(dict(result, bundle=bundle, runtimes=detected))
    return reports


def configure(commands):
    parser = commands.add_parser("integration", help="显式部署客户端技能/可选 SessionStart；不覆盖权限或自动接管旧 Hook")
    parser.add_argument("action", choices=("plan", "install", "status", "uninstall"))
    parser.add_argument("--client", choices=CLIENTS, required=True)
    parser.add_argument("--client-home", type=Path, required=True, help="明确选择的用户目录或项目目录，不自动扫描 HOME")
    parser.add_argument("--scope", choices=("user", "project"), default="user")
    parser.add_argument("--apply", action="store_true", help="实际安装/卸载；省略时只读计划")
    parser.add_argument("--bundle", choices=("platform", "skills"), default="platform",
                        help="platform 部署平台技能及受支持 Hook；skills 仅部署技能发现入口，不写 settings")
