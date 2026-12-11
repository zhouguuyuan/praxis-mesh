"""用户级 AgentOS 入口 / Skill / 发现 hook 安装器。

只安装三类目标（其余一律不写）：

1. ``HOME/agentos``：Python bootstrap，``sys.path`` 最前放**包根的父目录**
   并把包根注册为 ``AgentOS`` 包，因此从任意 cwd 都优先加载用户级 package，
   而不是 cwd/PYTHONPATH 里的同名包。包根必须位于 ``HOME`` 之内；入口只写
   **相对 ``HOME`` 的包路径**（``PACKAGE_REL``），整棵树可整体搬移。
2. ``HOME.parent/skills/agentos/SKILL.md``：逐字节来自
   ``REPO/.claude/skills/agentos/SKILL.md``，⛔ 不编造第二份 Skill 真源。
3. ``HOME.parent/settings.json``：结构化读后合并 ``SessionStart`` 项目发现、
   ``SubagentStart`` 片身份继承和 ``PreToolUse`` 通信/私有上下文边界；
   退休 ``UserPromptSubmit`` 与旧 matcher 注册，保留所有其他 handler/属性、
   env/model/permissions/hooks。禁止不受控跨会话入站，片内必须经原生协作实测。
   重复安装幂等，不添加 Stop 判据，不恢复角色门禁。

安全边界：
- 全套 preflight 通过后才写；``--dry-run`` 零目标写（连目录都不建）。
- 目标是符号链接、或路径中间层是符号链接 ⇒ 具名拒绝。
- 同名 launcher/Skill 已存在且内容不同 ⇒ 拒绝（没有 ``--force``）。
  唯一例外：``--adopt-launcher`` 仅允许替换**内容含 AgentOS 入口标记**的既有
  launcher（把早期手写入口收敛到生成器的一次性通道），并在 manifest 记录替换。
- 所有 changed 目标在真正写入前重新做哈希 CAS 且要求普通文件/无符号链接：
  预检后被人新建、编辑或替换 ⇒ 具名拒绝并保留其内容。
- 覆盖前备份到 ``HOME/.deployment/host-installs/INSTALL_ID/``
  （目录 0700 / 文件 0600），清单记录目标前后 SHA、备份、原来是否存在。
- 安装失败只回滚本次自己的写入；补偿前核对目标仍是本次写入结果、未被他人
  改动；补偿失败如实记录为 failed / 补偿不完整并保留 ``backup_dir``，
  ⛔ 不吞掉失败、不谎称已全部回滚。
- ``--rollback`` 只认本工具 manifest，先检查全部 installed SHA 未漂移，
  再按备份还原/删除本次新建文件，⛔ 不删除未登记文件、项目状态或源码。
- 输出短 JSON（路径 / changed 数），⛔ 不打印 settings 正文或凭据。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shlex
import sys
import tempfile
import time

TOOL = "agentos-user-host-install"
MANIFEST_SCHEMA = "agentos.user-host-install/1"
DEFAULT_HOME = "~/.claude/AgentOS"
HOOK_EVENTS = ("SessionStart", "SubagentStart", "PreToolUse", "SessionEnd")
RETIRED_HOOK_EVENTS = ("UserPromptSubmit",)
STORE_PARTS = (".deployment", "host-installs")

#: 新安装使用中性共享目录；旧业务目录仅作为向后兼容，不再定义源码归属。
PACKAGE_ENV = "AGENTOS_PACKAGE"
DEFAULT_PACKAGE_REL = os.path.join("shared", "AgentOS")
LEGACY_PACKAGE_REL = os.path.join("crypto-quant", "AgentOS")
#: ``--adopt-launcher`` 只认这个标记，防止用它吃掉任意他人文件。
LAUNCHER_MARKER = "AgentOS 用户级入口"

#: bootstrap 不绑定安装时的绝对路径：HOME 由 ``__file__`` 推导，包根写成
#: 相对 HOME 的 ``PACKAGE_REL``，因此整个宿主目录可整体搬移。
LAUNCHER = '''#!/usr/bin/env python3
"""AgentOS 用户级入口（由 user_host_install 安装；也可 python3 显式调用）。"""
import os
import sys

#: 相对宿主根的包路径；安装时由 user_host_install 写入，⛔ 不是绝对路径。
PACKAGE_REL = {package_rel}


def _home():
    """注册表根 = 一级目录，不一定是包目录。"""
    return os.path.dirname(os.path.abspath(__file__))


def _package_root():
    """框架包目录（含 __init__.py 的那一层）。"""
    override = os.environ.get("AGENTOS_PACKAGE")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if PACKAGE_REL == ".":
        return _home()
    return os.path.join(_home(), *PACKAGE_REL.split("/"))


def _prepare_import_path():
    home = _home()
    package_root = _package_root()
    root = os.path.dirname(package_root)
    cwd = os.path.abspath(os.getcwd())
    cleaned = []
    for entry in sys.path:
        resolved = os.path.abspath(entry) if entry else cwd
        # 去掉脚本目录、包目录与 cwd：避免同名包抢先解析。
        if resolved in (home, package_root, cwd):
            continue
        cleaned.append(entry)
    sys.path[:] = cleaned
    sys.path.insert(0, root)
    # 有 __init__.py 时按正常包导入（会执行它）；
    # 否则把包根固定注册为 AgentOS，避免被别处的同名包抢占。
    package = sys.modules.get("AgentOS")
    if package is None and not os.path.isfile(
            os.path.join(package_root, "__init__.py")):
        import types
        package = types.ModuleType("AgentOS")
        sys.modules["AgentOS"] = package
    if package is not None:
        package.__path__ = [package_root]
        package.__package__ = "AgentOS"


def main(argv=None):
    _prepare_import_path()
    from AgentOS.integrations.claude_code.user_host import main as host_main
    return host_main(sys.argv[1:] if argv is None else list(argv))


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _launcher_bytes(package_rel: str) -> bytes:
    """生成入口正文；``package_rel`` 是相对宿主根、以 ``/`` 分隔的路径。"""
    return LAUNCHER.format(package_rel=repr(package_rel)).encode("utf-8")


class InstallRefused(ValueError):
    """前置条件不满足或现场不安全：具名拒绝，⛔ 不猜测、不静默覆盖。"""


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _abspath(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def _is_within(root: str, path: str) -> bool:
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:  # 不同盘符/根域：视为越界
        return False


def _read_regular(path: str, what: str) -> bytes:
    if os.path.islink(path):
        raise InstallRefused(f"{what} 是符号链接，拒绝：{path}")
    if not os.path.isfile(path):
        raise InstallRefused(f"{what} 不是普通文件：{path}")
    with open(path, "rb") as handle:
        return handle.read()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _atomic_write(path: str, data: bytes, mode: int) -> None:
    """同目录临时文件 + os.replace；替换前再次拒绝符号链接目标。"""
    directory = os.path.dirname(path)
    if os.path.islink(directory):
        raise InstallRefused(f"目标目录是符号链接，拒绝写入：{directory}")
    handle, temporary = tempfile.mkstemp(
        dir=directory, prefix=".agentos-host-install-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as writer:
            writer.write(data)
            writer.flush()
            os.fsync(writer.fileno())
        os.chmod(temporary, mode)
        if os.path.islink(path):
            raise InstallRefused(f"目标在写入前变成符号链接，拒绝：{path}")
        os.replace(temporary, path)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)


def _ensure_tree(base: str, target: str, mode: int) -> None:
    """在已存在的 base 之下逐级建目录；任何一层符号链接都拒绝。"""
    base = os.path.abspath(base)
    target = os.path.abspath(target)
    if not _is_within(base, target):
        raise InstallRefused(f"写入路径越界：{target}")
    if not os.path.isdir(base) or os.path.islink(base):
        raise InstallRefused(f"写入基目录不可用：{base}")
    relative = os.path.relpath(target, base)
    if relative == ".":
        return
    current = base
    for part in relative.split(os.sep):
        if part in ("", "."):
            continue
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise InstallRefused(f"写入路径包含符号链接，拒绝：{current}")
        if os.path.lexists(current):
            if not os.path.isdir(current):
                raise InstallRefused(f"写入路径的父级不是目录：{current}")
            continue
        os.mkdir(current, mode)
        os.chmod(current, mode)


# ---------------------------------------------------------------------------
# 布局 / 源
# ---------------------------------------------------------------------------

def _resolve_layout(home: str) -> dict:
    home_arg = _abspath(home)
    parent_arg = os.path.dirname(home_arg)
    if not os.path.isdir(parent_arg):
        raise InstallRefused(f"HOME.parent 不存在或不是目录：{parent_arg}")
    # 父目录允许经符号链接解析；HOME 自身必须是普通目录（或尚不存在）。
    parent = os.path.realpath(parent_arg)
    home_path = os.path.join(parent, os.path.basename(home_arg))
    if os.path.islink(home_path):
        raise InstallRefused(f"HOME 是符号链接，拒绝写入：{home_path}")
    if os.path.lexists(home_path) and not os.path.isdir(home_path):
        raise InstallRefused(f"HOME 已存在但不是普通目录：{home_path}")
    return {
        "home": home_path,
        "parent": parent,
        "launcher": os.path.join(home_path, "agentos"),
        "skill": os.path.join(parent, "skills", "agentos", "SKILL.md"),
        "settings": os.path.join(parent, "settings.json"),
        "store": os.path.join(home_path, *STORE_PARTS),
    }


def _resolve_package_root(home: str, explicit: str | None = None) -> dict:
    """推导并校验框架包根；⛔ 不要求人手填参数即可得到正确入口。

    顺序：``--package-root`` / ``AGENTOS_PACKAGE`` > ``<HOME>/shared/AgentOS``
    > 旧业务布局 > ``<HOME>``。包根必须在 ``HOME`` 之内（整棵树
    可整体搬移），且含普通文件 ``__init__.py``。
    """
    origin = None
    if explicit:
        candidate, origin = explicit, "--package-root"
    elif os.environ.get(PACKAGE_ENV):
        candidate, origin = os.environ[PACKAGE_ENV], PACKAGE_ENV
    else:
        for relative in (DEFAULT_PACKAGE_REL, LEGACY_PACKAGE_REL, "."):
            candidate = os.path.join(home, relative)
            if os.path.isfile(os.path.join(candidate, "__init__.py")):
                origin = "默认推导"
                break
        else:
            raise InstallRefused(
                "未找到 AgentOS 包根（依次尝试 "
                f"{PACKAGE_ENV}、{os.path.join(home, DEFAULT_PACKAGE_REL)}、{home}）；"
                "请用 --package-root 指定包含 __init__.py 的包目录")

    path = _abspath(candidate)
    if not os.path.isdir(path):
        raise InstallRefused(f"{origin} 指向的包根不是目录：{path}")
    real_home = os.path.realpath(home)
    real_package = os.path.realpath(path)
    if not _is_within(real_home, real_package):
        raise InstallRefused(
            f"{origin} 的包根越出宿主根，拒绝（整棵树必须可搬移）："
            f"{real_package} 不在 {real_home} 内")
    init = os.path.join(real_package, "__init__.py")
    if os.path.islink(init) or not os.path.isfile(init):
        raise InstallRefused(
            f"{origin} 的包根缺少普通文件 __init__.py：{init}")
    relative = os.path.relpath(real_package, real_home)
    return {
        "root": real_package,
        "rel": "." if relative == "." else relative.replace(os.sep, "/"),
        "origin": origin,
    }


def _resolve_source(source_root: str) -> dict:
    root = _abspath(source_root)
    if not os.path.isdir(root):
        raise InstallRefused(f"--source-root 不是目录：{root}")
    skill = os.path.join(root, ".claude", "skills", "agentos", "SKILL.md")
    if os.path.islink(skill) or not os.path.isfile(skill):
        raise InstallRefused(
            "源仓缺少普通文件 .claude/skills/agentos/SKILL.md："
            f"{skill}")
    real_root = os.path.realpath(root)
    real_skill = os.path.realpath(skill)
    if not _is_within(real_root, real_skill):
        raise InstallRefused(f"Skill 源文件越出源仓根，拒绝：{skill}")
    data = _read_regular(skill, "Skill 源文件")
    result = {"source_root": root, "skill_path": skill,
              "skill_bytes": data, "skill_sha": _sha256_bytes(data)}
    # 通用 handoff 与项目私有 skill 分离；旧版本源仓仍可安装原有入口。
    generic = os.path.join(root, ".claude", "skills", "handoff", "SKILL.md")
    if not os.path.lexists(generic):
        generic = os.path.join(root, "tools", "agentos", "integrations", "claude_code",
                               "skills", "handoff", "SKILL.md")
    if os.path.lexists(generic):
        if not _is_within(real_root, os.path.realpath(generic)):
            raise InstallRefused(f"handoff Skill 越出源仓根：{generic}")
        result["handoff_bytes"] = _read_regular(generic, "handoff Skill")
    return result


def _manifest_docs(store: str, home: str):
    """只读取本工具为同一 HOME 写下的 manifest；⛔ 不创建任何目录。"""
    if not os.path.isdir(store):
        return []
    rows = []
    for name in os.listdir(store):
        path = os.path.join(store, name, "manifest.json")
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as handle:
                doc = json.loads(handle.read().decode("utf-8"))
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(doc, dict) or doc.get("tool") != TOOL:
            continue
        if doc.get("home") != home:
            continue
        rows.append((str(doc.get("install_id") or name), doc))
    rows.sort(key=lambda item: item[0], reverse=True)
    return rows


def _source_from_manifests(store: str, home: str) -> dict | None:
    for _install_id, doc in _manifest_docs(store, home):
        root = doc.get("source_root")
        if isinstance(root, str) and root:
            try:
                return _resolve_source(root)
            except InstallRefused:
                continue
    return None


def _latest_install_id(store: str, home: str) -> str | None:
    rows = _manifest_docs(store, home)
    return rows[0][0] if rows else None


# ---------------------------------------------------------------------------
# 目标检查 / 计划（全部只读）
# ---------------------------------------------------------------------------

def _inspect_target(target: str, base: str, what: str) -> bytes | None:
    """返回既有普通文件内容；不存在返回 None；符号链接/异型一律拒绝。"""
    target = os.path.abspath(target)
    base = os.path.abspath(base)
    if not _is_within(base, target):
        raise InstallRefused(f"{what} 越出允许写入的根：{target}")
    relative = os.path.relpath(target, base)
    if relative == ".":
        raise InstallRefused(f"{what} 目标无效：{target}")
    parts = relative.split(os.sep)
    current = base
    for index, part in enumerate(parts):
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise InstallRefused(f"{what} 路径包含符号链接，拒绝：{current}")
        if not os.path.lexists(current):
            continue
        if index == len(parts) - 1:
            if not os.path.isfile(current):
                raise InstallRefused(f"{what} 不是普通文件：{current}")
        elif not os.path.isdir(current):
            raise InstallRefused(f"{what} 父级不是目录：{current}")
    if not os.path.lexists(target):
        return None
    return _read_regular(target, what)


def _plan_fixed(key: str, target: str, base: str, data: bytes, mode: int,
                what: str, *, expected_before_sha256: str | None = None) -> dict:
    existing = _inspect_target(target, base, what)
    existed = existing is not None
    if existed and existing != data and (
            expected_before_sha256 is None or _sha256_bytes(existing) != expected_before_sha256):
        raise InstallRefused(
            f"{what} 已存在且内容不同，拒绝覆盖（仅允许精确 expected-before 哈希升级）：{target}")
    if existed:
        mode = os.stat(target).st_mode & 0o777
    return {
        "key": key, "target": target, "base": base,
        "data": data, "mode": mode, "existed": existed,
        "before_bytes": existing, "before_sha": _sha256_bytes(existing)
        if existed else None,
        "after_sha": _sha256_bytes(data),
        "changed": existing != data, "what": what,
    }


def _plan_launcher(layout: dict, *, adopt: bool = False) -> dict:
    """launcher 计划；内容不同默认拒绝，只有显式 adopt 且带 AgentOS 标记才替换。"""
    target = layout["launcher"]
    data = _launcher_bytes(layout["package_rel"])
    existing = _inspect_target(target, layout["home"], "launcher")
    existed = existing is not None
    adopted = False
    if existed and existing != data:
        if not adopt:
            raise InstallRefused(
                "launcher 已存在且内容不同，拒绝覆盖（无 --force，不吃掉他人文件）："
                f"{target}；若确认是早期 AgentOS 手写入口，用 --adopt-launcher")
        if LAUNCHER_MARKER not in existing.decode("utf-8", "replace"):
            raise InstallRefused(
                f"既有 launcher 不是 AgentOS 入口（缺少标记 {LAUNCHER_MARKER!r}），"
                f"--adopt-launcher 也拒绝：{target}")
        adopted = True
    return {
        "key": "launcher", "target": target, "base": layout["home"],
        "data": data,
        "mode": (os.stat(target).st_mode & 0o777) if existed else 0o755,
        "existed": existed,
        "before_bytes": existing,
        "before_sha": _sha256_bytes(existing) if existed else None,
        "after_sha": _sha256_bytes(data),
        "changed": not existed or existing != data,
        "adopted": adopted,
        "what": "launcher",
    }


def _contains_command(node, command: str) -> bool:
    """递归判定某 event 下是否已有 command。"""
    if isinstance(node, dict):
        if node.get("command") == command:
            return True
        return any(_contains_command(value, command) for value in node.values())
    if isinstance(node, list):
        return any(_contains_command(item, command) for item in node)
    return False


def _remove_hook_command(groups: list, command: str) -> tuple[list, bool]:
    """精确删除匹配 command 的本宿主注册；保留同组其他 handler 与属性。"""
    updated: list = []
    removed = False
    for group in groups:
        if not isinstance(group, dict):
            updated.append(group)
            continue
        group_hooks = group.get("hooks")
        if isinstance(group_hooks, list):
            kept_hooks = [
                item for item in group_hooks
                if not (isinstance(item, dict) and item.get("command") == command)
            ]
            if len(kept_hooks) != len(group_hooks):
                removed = True
                if kept_hooks:
                    new_group = dict(group)
                    new_group["hooks"] = kept_hooks
                    updated.append(new_group)
                continue
        elif group.get("command") == command:
            removed = True
            continue
        updated.append(group)
    return updated, removed


def _hook_command(home: str, event: str) -> str:
    launcher = os.path.join(home, "agentos")
    return (f"python3 {shlex.quote(launcher)} --home {shlex.quote(home)} "
            f"hook --event {event}")


def _communication_hook_group(event: str, command: str) -> dict:
    group = {"hooks": [{"type": "command", "command": command}]}
    if event == "PreToolUse":
        from AgentOS.integrations.claude_code.communication_hook import PRE_TOOL_USE_MATCHER
        group["matcher"] = PRE_TOOL_USE_MATCHER
    return group


def _merge_settings(existing: bytes | None, home: str) -> tuple[dict, bool]:
    """结构化合并；返回 (文档, 是否有变更)。保留其他 handler、属性与配置。"""
    commands = {event: _hook_command(home, event) for event in HOOK_EVENTS}
    if existing is None:
        document = {"hooks": {}}
        for event in HOOK_EVENTS:
            document["hooks"][event] = [_communication_hook_group(event, commands[event])]
        return document, True
    try:
        document = json.loads(existing.decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise InstallRefused(
            f"settings.json 不是合法 UTF-8 JSON，拒绝合并：{exc}") from exc
    if not isinstance(document, dict):
        raise InstallRefused("settings.json 顶层不是对象，拒绝合并")
    hooks = document.get("hooks")
    if hooks is None:
        hooks = {}
        document["hooks"] = hooks
    elif not isinstance(hooks, dict):
        raise InstallRefused("settings.json 的 hooks 不是对象，拒绝合并")
    before = json.loads(json.dumps(document))
    # 不新增或改写 crossSessionInbound；已有 accept/hold/refuse 等配置属于用户设置。
    # 同 command 可能仍挂在旧 matcher 下；先移除本宿主 handler，保留全部其他 handler。
    for event in (*RETIRED_HOOK_EVENTS, *HOOK_EVENTS):
        if event not in hooks:
            continue
        groups = hooks[event]
        if groups is None:
            continue
        if not isinstance(groups, list):
            raise InstallRefused(
                f"settings.json hooks.{event} 不是数组，拒绝合并")
        cleaned, event_removed = _remove_hook_command(
            groups, _hook_command(home, event))
        if event_removed:
            changed = True
            if cleaned:
                hooks[event] = cleaned
            else:
                hooks.pop(event, None)
    for event in HOOK_EVENTS:
        groups = hooks.get(event)
        if groups is None:
            groups = []
            hooks[event] = groups
        elif not isinstance(groups, list):
            raise InstallRefused(
                f"settings.json hooks.{event} 不是数组，拒绝合并")
        if _contains_command(groups, commands[event]):
            continue
        groups.append(_communication_hook_group(event, commands[event]))
        changed = True
    return document, document != before


def _dump_settings(document: dict) -> bytes:
    text = json.dumps(document, ensure_ascii=False, indent=2)
    return (text + "\n").encode("utf-8")


def _plan_settings(layout: dict) -> dict:
    target = layout["settings"]
    existing = _inspect_target(target, layout["parent"], "settings.json")
    existed = existing is not None
    document, changed = _merge_settings(existing, layout["home"])
    if existed and not changed:
        data = existing
        mode = os.stat(target).st_mode & 0o777
    else:
        data = _dump_settings(document)
        mode = (os.stat(target).st_mode & 0o777) if existed else 0o600
        # 既有 settings 已被预检读取；写入前还要重新做 CAS。
    return {
        "key": "settings", "target": target, "base": layout["parent"],
        "data": data, "mode": mode, "existed": existed,
        "before_bytes": existing,
        "before_sha": _sha256_bytes(existing) if existed else None,
        "after_sha": _sha256_bytes(data),
        "changed": not existed or changed, "what": "settings.json",
    }


def _plan_install(layout: dict, source: dict, *,
                  adopt_launcher: bool = False, expected_skill_sha256: str | None = None) -> list[dict]:
    plans = [
        _plan_launcher(layout, adopt=adopt_launcher),
        _plan_fixed("skill", layout["skill"], layout["parent"],
                    source["skill_bytes"], 0o644, "Skill",
                    expected_before_sha256=expected_skill_sha256),
        _plan_settings(layout),
    ]
    if "handoff_bytes" in source:
        plans.append(_plan_fixed(
            "handoff_skill", os.path.join(layout["parent"], "skills", "handoff", "SKILL.md"),
            layout["parent"], source["handoff_bytes"], 0o644, "handoff Skill"))
    return plans


# ---------------------------------------------------------------------------
# manifest / 备份
# ---------------------------------------------------------------------------

def _manifest_file_entry(plan: dict, backup: str | None) -> dict:
    return {
        "key": plan["key"],
        "target": plan["target"],
        "existed_before": plan["existed"],
        "before_sha256": plan["before_sha"],
        "after_sha256": plan["after_sha"],
        "backup": backup,
        "mode": plan["mode"] & 0o777,
        "changed": plan["changed"],
        "adopted": bool(plan.get("adopted")),
    }


def _write_manifest(path: str, document: dict) -> None:
    data = (json.dumps(document, ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n").encode("utf-8")
    _atomic_write(path, data, 0o600)


def _new_install_id(store: str) -> str:
    while True:
        candidate = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        candidate += "-" + secrets.token_hex(4)
        if not os.path.lexists(os.path.join(store, candidate)):
            return candidate


# ---------------------------------------------------------------------------
# install / rollback
# ---------------------------------------------------------------------------

def _check_target_unchanged(plan: dict) -> None:
    """每个真正写入前核对目标仍与预检一致：哈希 CAS + 常规文件/无符号链接。

    预检后目标若被他人新建、编辑或换成符号链接，具名拒绝，⛔ 不吃掉其内容。
    """
    target = plan["target"]
    what = plan["what"]
    if os.path.islink(target):
        raise InstallRefused(
            f"{what} 在预检后变成符号链接，拒绝覆盖并保留其内容：{target}")
    if plan["existed"]:
        if not os.path.isfile(target):
            raise InstallRefused(
                f"{what} 在预检后不再是普通文件，拒绝覆盖并保留其内容：{target}")
        current = _read_regular(target, what)
        if _sha256_bytes(current) != plan["before_sha"]:
            raise InstallRefused(
                f"{what} 在预检后被其他进程修改，拒绝覆盖并保留其内容：{target}")
    elif os.path.lexists(target):
        raise InstallRefused(
            f"{what} 在预检后被创建，拒绝覆盖并保留其内容：{target}")


def _restore_plan(plan: dict) -> None:
    """安装失败时撤销本次对单个目标的写入。

    只撤销仍是本次写入结果的普通文件；安装后若被他人改动或换成符号链接，
    拒绝补偿并具名报告，⛔ 不吃掉后改内容。
    """
    target = plan["target"]
    what = plan["what"]
    if os.path.islink(target):
        raise InstallRefused(
            f"{what} 在安装后被替换为符号链接，未补偿（保留现场）：{target}")
    if plan["existed"]:
        if not os.path.isfile(target):
            raise InstallRefused(
                f"{what} 在安装后不再是普通文件，未补偿（保留现场）：{target}")
        if _sha256_file(target) != plan["after_sha"]:
            raise InstallRefused(
                f"{what} 在安装后被他人修改，未补偿（保留现场）：{target}")
        _atomic_write(target, plan["before_bytes"], plan["mode"])
        return
    if not os.path.lexists(target):
        return  # 本次写入未落地
    if not os.path.isfile(target):
        raise InstallRefused(
            f"{what} 在安装后不是普通文件，未补偿（保留现场）：{target}")
    if _sha256_file(target) != plan["after_sha"]:
        raise InstallRefused(
            f"{what} 在安装后被他人修改，未补偿（保留现场）：{target}")
    os.unlink(target)


def install(home: str, source_root: str | None = None,
            *, dry_run: bool = False, package_root: str | None = None,
            adopt_launcher: bool = False, expected_skill_sha256: str | None = None) -> dict:
    layout = _resolve_layout(home)
    package = _resolve_package_root(layout["home"], package_root)
    layout["package_root"] = package["root"]
    layout["package_rel"] = package["rel"]
    if source_root:
        source = _resolve_source(source_root)
    else:
        source = _source_from_manifests(layout["store"], layout["home"])
    if source is None:
        raise InstallRefused(
            "首次安装必须提供 --source-root（其后可从已保存 manifest 复用）；"
            "未找到可用 Skill 源 .claude/skills/agentos/SKILL.md")

    plans = _plan_install(layout, source, adopt_launcher=adopt_launcher,
                          expected_skill_sha256=expected_skill_sha256)
    changed = [plan for plan in plans if plan["changed"]]
    result = {
        "ok": True,
        "tool": TOOL,
        "action": "install",
        "home": layout["home"],
        "package_root": layout["package_root"],
        "package_rel": layout["package_rel"],
        "source_root": source["source_root"],
        "dry_run": bool(dry_run),
        "adopted": [plan["key"] for plan in plans if plan.get("adopted")],
        "changed": len(changed),
        "would_change": [plan["key"] for plan in changed],
        "paths": {plan["key"]: plan["target"] for plan in plans},
    }
    if dry_run:
        result["install_id"] = None
        result["state"] = "dry-run"
        return result
    if not changed:
        result["install_id"] = _latest_install_id(layout["store"], layout["home"])
        result["state"] = "unchanged"
        return result

    install_id = _new_install_id(layout["store"])
    install_dir = os.path.join(layout["store"], install_id)
    manifest_path = os.path.join(install_dir, "manifest.json")
    _ensure_tree(layout["parent"], layout["home"], 0o755)
    _ensure_tree(layout["home"], install_dir, 0o700)

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "tool": TOOL,
        "install_id": install_id,
        "home": layout["home"],
        "project_root": layout["parent"],
        "package_root": layout["package_root"],
        "package_rel": layout["package_rel"],
        "source_root": source["source_root"],
        "source_skill_sha256": source["skill_sha"],
        "created_at": _now(),
        "state": "applying",
        "changed": len(changed),
        "files": [],
    }

    backups: dict[str, str] = {}
    applied: list[dict] = []
    try:
        # 先落 manifest（state=applying），再写备份，最后写目标。
        _write_manifest(manifest_path, manifest)
        for plan in changed:
            backup = None
            if plan["existed"]:
                backup = f"files/{plan['key']}"
                backup_path = os.path.join(install_dir, *backup.split("/"))
                _ensure_tree(install_dir, os.path.dirname(backup_path), 0o700)
                _atomic_write(backup_path, plan["before_bytes"], 0o600)
                if _sha256_file(backup_path) != plan["before_sha"]:
                    raise InstallRefused(
                        f"备份校验失败，拒绝继续：{plan['target']}")
                backups[plan["key"]] = backup
        manifest["files"] = [_manifest_file_entry(plan, backups.get(plan["key"]))
                             for plan in plans]
        _write_manifest(manifest_path, manifest)

        for plan in changed:
            _ensure_tree(layout["parent"], os.path.dirname(plan["target"]),
                         0o755)
            # 所有 changed 目标都做写前 CAS，而不只是 settings：
            # launcher/Skill 在 preflight 后被人新建/编辑也拒绝，⛔ 不覆盖。
            _check_target_unchanged(plan)
            _atomic_write(plan["target"], plan["data"], plan["mode"])
            applied.append(plan)

        manifest["state"] = "committed"
        manifest["committed_at"] = _now()
        _write_manifest(manifest_path, manifest)
    except Exception as exc:
        # 补偿：逐项尝试还原本次写入。失败必须记录，⛔ 不吞掉后谎称已回滚。
        compensation_failures: list[dict] = []
        for plan in reversed(applied):
            try:
                _restore_plan(plan)
            except Exception as restore_exc:  # OSError / InstallRefused 等
                compensation_failures.append({
                    "key": plan["key"],
                    "target": plan["target"],
                    "error": str(restore_exc),
                })
        if not applied:
            outcome = "安装失败，本次未写入任何目标，无需补偿"
        elif compensation_failures:
            outcome = "安装失败，补偿不完整"
        else:
            outcome = "安装失败，已回滚本次写入"

        manifest["state"] = "failed"
        manifest["failed_at"] = _now()
        manifest["error"] = str(exc)
        manifest["backup_dir"] = install_dir
        manifest["compensation"] = {
            "applied": [plan["key"] for plan in applied],
            "complete": not compensation_failures,
            "message": outcome,
            "failures": compensation_failures,
        }
        # manifest 自身保存失败也必须保留原因，⛔ 不静默。
        manifest_save_error = None
        try:
            _write_manifest(manifest_path, manifest)
        except OSError as manifest_exc:
            manifest_save_error = str(manifest_exc)
            manifest["manifest_save_error"] = manifest_save_error

        parts = [f"{outcome}：{exc}"]
        if compensation_failures:
            parts.append("未能还原的目标：" + "、".join(
                f"{item['key']}（{item['target']}，原因：{item['error']}）"
                for item in compensation_failures))
        parts.append(f"保留 backup_dir：{install_dir}")
        if manifest_save_error is not None:
            parts.append(f"manifest 保存失败，原因：{manifest_save_error}")
        raise InstallRefused("；".join(parts)) from exc

    result.update({
        "install_id": install_id,
        "state": "committed",
        "backup_dir": install_dir,
        "manifest": manifest_path,
    })
    return result


def _load_rollback_manifest(layout: dict, install_id: str) -> tuple[dict, str]:
    if (not install_id or install_id in (".", "..")
            or "/" in install_id or os.sep in install_id):
        raise InstallRefused(f"非法 INSTALL_ID：{install_id!r}")
    install_dir = os.path.join(layout["store"], install_id)
    manifest_path = os.path.join(install_dir, "manifest.json")
    if os.path.islink(install_dir) or os.path.islink(manifest_path):
        raise InstallRefused("回滚记录路径包含符号链接，拒绝")
    if not os.path.isfile(manifest_path):
        raise InstallRefused(f"没有本工具为该 HOME 记录的安装：{install_id}")
    try:
        document = json.loads(
            _read_regular(manifest_path, "安装 manifest").decode("utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise InstallRefused(f"安装 manifest 无法解析，拒绝：{exc}") from exc
    if not isinstance(document, dict):
        raise InstallRefused("安装 manifest 顶层不是对象，拒绝")
    if document.get("tool") != TOOL or document.get("schema") != MANIFEST_SCHEMA:
        raise InstallRefused("不是本工具写下的 manifest，拒绝回滚")
    if document.get("home") != layout["home"]:
        raise InstallRefused("manifest 属于其他 HOME，拒绝回滚")
    if document.get("install_id") != install_id:
        raise InstallRefused("manifest 的 install_id 不一致，拒绝回滚")
    if document.get("state") != "committed":
        raise InstallRefused(
            f"manifest 状态为 {document.get('state')!r}，只有 committed 可回滚")
    return document, install_dir


def rollback(home: str, install_id: str, *, dry_run: bool = False) -> dict:
    layout = _resolve_layout(home)
    manifest, install_dir = _load_rollback_manifest(layout, install_id)

    expected = {
        "launcher": layout["launcher"],
        "skill": layout["skill"],
        "settings": layout["settings"],
    }
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise InstallRefused("manifest 没有文件清单，拒绝回滚")

    drift: list[str] = []
    actions: list[dict] = []
    for entry in files:
        if not isinstance(entry, dict) or entry.get("changed") is not True:
            continue
        key = entry.get("key")
        target = entry.get("target")
        if key not in expected or target != expected[key]:
            raise InstallRefused(
                f"manifest 目标不是本工具的安装目标，拒绝回滚：{target!r}")
        after_sha = entry.get("after_sha256")
        if not isinstance(after_sha, str) or len(after_sha) != 64:
            raise InstallRefused(f"manifest 缺少合法 after SHA，拒绝：{key}")
        if os.path.islink(target) or not os.path.isfile(target):
            drift.append(f"{key}: missing-or-not-regular")
            continue
        if _sha256_file(target) != after_sha:
            drift.append(key)
            continue
        action = {"key": key, "target": target,
                  "existed": bool(entry.get("existed_before")),
                  "after_sha": after_sha,
                  "before_sha": entry.get("before_sha256"),
                  "backup": entry.get("backup"),
                  "mode": int(entry.get("mode") or 0o600) & 0o777,
                  "previous_bytes": _read_regular(target, "已安装文件")}
        if action["existed"]:
            backup = action["backup"]
            if (not isinstance(backup, str) or not backup
                    or os.path.isabs(backup) or ".." in backup.split("/")):
                raise InstallRefused(f"manifest 备份路径无效，拒绝：{key}")
            backup_path = os.path.join(install_dir, *backup.split("/"))
            if (not _is_within(install_dir, backup_path)
                    or os.path.islink(backup_path)
                    or not os.path.isfile(backup_path)):
                raise InstallRefused(f"备份缺失，拒绝回滚：{backup_path}")
            backup_bytes = _read_regular(backup_path, "备份文件")
            if (_sha256_bytes(backup_bytes) != action["before_sha"]):
                raise InstallRefused(f"备份漂移，拒绝回滚：{backup_path}")
            action["restore_bytes"] = backup_bytes
        actions.append(action)

    if drift:
        raise InstallRefused(
            "安装后目标已漂移，拒绝回滚以免吃掉后改内容：" + "、".join(drift))

    result = {
        "ok": True,
        "tool": TOOL,
        "action": "rollback",
        "home": layout["home"],
        "install_id": install_id,
        "dry_run": bool(dry_run),
        "changed": len(actions),
        "restored": [item["key"] for item in actions if item["existed"]],
        "removed": [item["key"] for item in actions if not item["existed"]],
        "manifest": os.path.join(install_dir, "manifest.json"),
    }
    if dry_run:
        result["state"] = "dry-run"
        return result

    done: list[dict] = []
    try:
        for action in actions:
            if action["existed"]:
                _atomic_write(action["target"], action["restore_bytes"],
                              action["mode"])
            else:
                os.unlink(action["target"])
            done.append(action)
        manifest["state"] = "rolled_back"
        manifest["rolled_back_at"] = _now()
        _write_manifest(os.path.join(install_dir, "manifest.json"), manifest)
    except Exception as exc:
        # 回滚自身失败：尽量把已恢复的目标还原回回滚前内容。
        for action in reversed(done):
            try:
                _atomic_write(action["target"], action["previous_bytes"],
                              action["mode"])
            except OSError:
                pass
        if isinstance(exc, InstallRefused):
            raise
        raise InstallRefused(f"回滚失败：{exc}") from exc

    result["state"] = "rolled_back"
    result["backup_dir"] = install_dir
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m AgentOS.integrations.claude_code.user_host_install",
        description="安装用户级入口 / Skill / SessionStart 项目发现 hook（并清理旧版退休 hook 注册）。")
    parser.add_argument("action", nargs="?", choices=("install",),
                        help="安装动作（install；缺省也视为 install）")
    parser.add_argument("--home", default=DEFAULT_HOME,
                        help=f"用户级 HOME（默认 {DEFAULT_HOME}）")
    parser.add_argument("--source-root",
                        help="源仓根（首次安装必需；后续可从 manifest 复用）")
    parser.add_argument("--package-root",
                        help="AgentOS 包根（含 __init__.py，必须在 HOME 内）；"
                             f"默认依次 {PACKAGE_ENV}、<HOME>/{DEFAULT_PACKAGE_REL}、<HOME>")
    parser.add_argument("--adopt-launcher", action="store_true",
                        help="一次性：仅当既有 launcher 含 AgentOS 入口标记时允许替换")
    parser.add_argument("--expected-skill-sha256",
                        help="仅升级与此精确旧哈希一致的 Skill；保留安装备份与回退")
    parser.add_argument("--dry-run", action="store_true",
                        help="只做完整 preflight，零目标写（不建目录）")
    parser.add_argument("--rollback", metavar="INSTALL_ID",
                        help="只回滚本工具 manifest 登记的安装")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.rollback:
            result = rollback(args.home, args.rollback, dry_run=args.dry_run)
        else:
            # 宿主 CLI 可能保留或剥掉 install 子命令；两者都接受，
            # 但只有显式调用本入口才会写盘（导入/hook 不会自动安装）。
            result = install(args.home, source_root=args.source_root,
                             dry_run=args.dry_run,
                             package_root=args.package_root,
                             adopt_launcher=args.adopt_launcher,
                             expected_skill_sha256=args.expected_skill_sha256)
    except (InstallRefused, OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "tool": TOOL, "error": str(exc)},
                         ensure_ascii=False, sort_keys=True))
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    sys.exit(main())
