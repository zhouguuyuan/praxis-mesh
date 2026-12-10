"""Claude Code 用户宿主：项目登记 registry 的最小切片。

本模块只实现：

- 项目登记：``<home>/<name>/project.json``（schema ``agentos.project/1``）
- 只读解析：``resolve_project()`` / ``project_environment()``
- CLI：``status`` / ``enable`` / ``disable``；``exec`` / ``hook`` /
  ``install`` 只薄转调 :mod:`user_host_runtime`。

约定：

- 默认 ``home`` 为 ``~/.claude/AgentOS``（可用 ``--home`` / ``AGENTOS_HOME`` 覆盖）。
- 登记中的 ``project_root`` / ``state_root`` / ``config_dir`` 一律 realpath 落盘。
- ``enable`` 只在必要时生成最小配置骨架，**不创建 state 本体**。
- ``status`` / ``resolve_project`` 绝对零写。
- 坏登记一律抛出具名 ``ValueError``，不静默忽略。

⛔ 本模块不实现 exec / hook / install 本体，只负责登记与转调。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any

from AgentOS.core.persistence import atomic_write_json

SCHEMA = "agentos.project/1"
CAPABILITIES_SCHEMA = "agentos.capabilities/1"

DEFAULT_HOME = os.path.join(os.path.expanduser("~"), ".claude", "AgentOS")

_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

#: 框架源码目录名，禁止用作项目名。``llm_gateway`` 是既有业务目录，刻意不在此列。
RESERVED_PROJECT_NAMES = frozenset(
    {
        ".deployment",
        "__pycache__",
        "bin",
        "capabilities",
        "configs",
        "coop",
        "core",
        "deliberation",
        "docs",
        "environment",
        "events",
        "evidence",
        "evolution",
        "examples",
        "governance",
        "integrations",
        "knowledge",
        "lib",
        "logs",
        "missions",
        "observability",
        "reality",
        "runtime",
        "schemas",
        "scripts",
        "state",
        "tests",
        "tools",
        "verification",
        "workflow",
        "workspaces",
    }
)

__all__ = [
    "CAPABILITIES_SCHEMA",
    "DEFAULT_HOME",
    "RESERVED_PROJECT_NAMES",
    "SCHEMA",
    "disable_project",
    "enable_project",
    "main",
    "project_environment",
    "resolve_project",
]


# ---------------------------------------------------------------------------
# 基础路径与校验
# ---------------------------------------------------------------------------


def _resolve_home(home: str | os.PathLike[str] | None) -> str:
    raw = home or os.environ.get("AGENTOS_HOME") or DEFAULT_HOME
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(raw))))


def _validate_project_name(name: Any) -> str:
    if not isinstance(name, str) or not name:
        raise ValueError("project name must be a non-empty string")
    if len(name) > 128:
        raise ValueError(
            f"project name too long ({len(name)} > 128 characters): {name!r}"
        )
    if name in (".", "..") or _NAME_RE.fullmatch(name) is None:
        raise ValueError(f"invalid project name: {name!r}")
    if name in RESERVED_PROJECT_NAMES:
        raise ValueError(
            f"project name {name!r} is reserved for framework source directories"
        )
    return name


def _registration_path(home_dir: str, name: str) -> str:
    return os.path.join(home_dir, name, "project.json")


def _load_registration(path: str, dir_name: str) -> dict:
    """读取并严格校验一份登记；任何问题都以具名 ``ValueError`` 抛出。"""
    try:
        with open(path, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"bad project registration '{dir_name}': {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError(
            f"bad project registration '{dir_name}': expected a JSON object"
        )
    if raw.get("schema") != SCHEMA:
        raise ValueError(
            f"bad project registration '{dir_name}': schema must be {SCHEMA!r}"
        )

    name = raw.get("name")
    try:
        _validate_project_name(name)
    except ValueError as exc:
        raise ValueError(f"bad project registration '{dir_name}': {exc}") from exc
    if name != dir_name:
        raise ValueError(
            f"bad project registration '{dir_name}': name {name!r} does not match directory"
        )

    for field in ("project_root", "state_root", "config_dir"):
        value = raw.get(field)
        if not isinstance(value, str) or not value or not os.path.isabs(value):
            raise ValueError(
                f"bad project registration '{dir_name}': "
                f"{field} must be a non-empty absolute path"
            )

    if not isinstance(raw.get("enabled"), bool):
        raise ValueError(
            f"bad project registration '{dir_name}': enabled must be a boolean"
        )
    return raw


def _scan_registrations(home_dir: str) -> list[dict]:
    """只扫描 ``home`` 一级子目录下的 ``project.json``；坏登记不忽略。"""
    if not os.path.isdir(home_dir):
        return []
    with os.scandir(home_dir) as iterator:
        entries = sorted(iterator, key=lambda entry: entry.name)
    registrations: list[dict] = []
    for entry in entries:
        if entry.is_symlink():
            # 符号链接的登记目录会让读写逃出 ``home``；一律拒绝。
            if entry.is_dir():
                raise ValueError(
                    f"bad project registration '{entry.name}': "
                    "registration directory is a symlink"
                )
            continue
        if not entry.is_dir():
            continue
        path = os.path.join(entry.path, "project.json")
        if not os.path.lexists(path):
            continue
        if os.path.islink(path):
            raise ValueError(
                f"bad project registration '{entry.name}': project.json is a symlink"
            )
        if not os.path.isfile(path):
            raise ValueError(
                f"bad project registration '{entry.name}': project.json is not a file"
            )
        registrations.append(_load_registration(path, entry.name))
    return registrations


# ---------------------------------------------------------------------------
# 路径匹配
# ---------------------------------------------------------------------------


def _is_ancestor_or_same(parent: str, child: str) -> bool:
    try:
        return os.path.commonpath([parent, child]) == parent
    except ValueError:
        return False


def _nearest_git_root(path: str) -> str | None:
    """从 ``path`` 向上找最近的 ``.git`` 根（目录或 worktree 文件）。"""
    current = path
    while True:
        if os.path.lexists(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent


def _nearest_registration(
    project: str | os.PathLike[str] | None,
    home: str | os.PathLike[str] | None,
) -> dict | None:
    """返回离 ``project`` 最近的登记，**包含 disabled 条目**。

    匹配规则与 :func:`resolve_project` 一致（最近祖先 + 不得跨越嵌套 git 根），
    但不过滤 ``enabled``，因此可用于 ``disable --name`` 缺省时的幂等定位。
    """
    home_dir = _resolve_home(home)
    project_path = os.path.realpath(
        os.path.abspath(os.path.expanduser(project or os.getcwd()))
    )
    registrations = _scan_registrations(home_dir)
    git_root = _nearest_git_root(project_path)

    best: dict | None = None
    best_root = ""
    for raw in registrations:
        root = os.path.realpath(raw["project_root"])
        if not _is_ancestor_or_same(root, project_path):
            continue
        if git_root is not None and not _is_ancestor_or_same(git_root, root):
            continue
        if len(root) > len(best_root):
            best = raw
            best_root = root
    return best


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------


def resolve_project(
    project: str | os.PathLike[str] | None = None,
    home: str | os.PathLike[str] | None = None,
) -> dict | None:
    """解析 ``project`` 所属的已启用项目登记，未登记/未启用返回 ``None``。

    规则：

    - 只扫描 ``home`` 一级子目录中的 ``project.json``。
    - 取最近的已登记祖先；disabled 的最近登记会遮蔽父登记。
    - 从 ``project`` 向上找最近 ``.git`` 根；未登记的嵌套 git 项目不得继承
      父项目登记。
    - 绝对零写。
    """
    home_dir = _resolve_home(home)
    project_path = os.path.realpath(
        os.path.abspath(os.path.expanduser(project or os.getcwd()))
    )
    registrations = _scan_registrations(home_dir)
    git_root = _nearest_git_root(project_path)

    best: dict | None = None
    best_root = ""
    for raw in registrations:
        root = os.path.realpath(raw["project_root"])
        if not _is_ancestor_or_same(root, project_path):
            continue
        if git_root is not None and not _is_ancestor_or_same(git_root, root):
            # 登记根位于一个介入的 .git 根之上 ⇒ 不允许继承。
            continue
        if len(root) > len(best_root):
            best = raw
            best_root = root

    if best is None or not best["enabled"]:
        return None

    return {
        "schema": SCHEMA,
        "name": best["name"],
        "project_root": os.path.realpath(best["project_root"]),
        "state_root": os.path.realpath(best["state_root"]),
        "config_dir": os.path.realpath(best["config_dir"]),
        "enabled": True,
        "home": home_dir,
    }


def project_environment(binding: dict) -> dict:
    """基于 ``binding`` 生成子进程环境，覆盖父进程的项目身份。"""
    if not isinstance(binding, dict):
        raise ValueError("binding must be a dict")
    required = ("name", "project_root", "state_root", "config_dir")
    for field in required:
        value = binding.get(field)
        if not isinstance(value, str) or not value:
            raise ValueError(f"binding missing required field: {field}")

    env = dict(os.environ)
    env["AGENTOS_HOME"] = binding.get("home") or _resolve_home(None)
    env["AGENTOS_PROJECT_ROOT"] = binding["project_root"]
    env["AGENTOS_ROOT"] = binding["state_root"]
    env["AGENTOS_CONFIG_DIR"] = binding["config_dir"]
    env["AGENTOS_PROJECT_ID"] = binding["name"]
    return env


def enable_project(
    name: str,
    *,
    home: str | os.PathLike[str] | None = None,
    project: str | os.PathLike[str] | None = None,
    state_root: str | os.PathLike[str] | None = None,
    config_dir: str | os.PathLike[str] | None = None,
) -> dict:
    """登记（或幂等重登记）一个项目，返回落盘的登记内容。"""
    _validate_project_name(name)
    home_dir = _resolve_home(home)
    registration_dir = os.path.join(home_dir, name)
    registration_path = _registration_path(home_dir, name)
    # 登记目录 / project.json 若是符号链接，读写会逃出 ``home``。
    if os.path.islink(registration_dir):
        raise ValueError(
            f"registration directory is a symlink: {registration_dir}"
        )
    if os.path.islink(registration_path):
        raise ValueError(f"project.json is a symlink: {registration_path}")
    project_root = os.path.realpath(
        os.path.abspath(os.path.expanduser(project or os.getcwd()))
    )
    if not os.path.isdir(project_root):
        raise ValueError(f"project root is not a directory: {project_root}")

    if state_root:
        state = os.path.realpath(
            os.path.abspath(os.path.expanduser(str(state_root)))
        )
    else:
        legacy_state = os.path.join(project_root, ".agentos")
        if os.path.isdir(legacy_state):
            state = os.path.realpath(legacy_state)
        else:
            state = os.path.realpath(os.path.join(home_dir, name, ".agentos"))

    generated_config = False
    if config_dir:
        config = os.path.realpath(
            os.path.abspath(os.path.expanduser(str(config_dir)))
        )
    else:
        existing_config = os.path.join(project_root, "AgentOS", "configs")
        if os.path.isdir(existing_config):
            config = os.path.realpath(existing_config)
        else:
            config = os.path.realpath(os.path.join(home_dir, name, "configs"))
            generated_config = True

    registrations = _scan_registrations(home_dir)
    for raw in registrations:
        registered_root = os.path.realpath(raw["project_root"])
        registered_state = os.path.realpath(raw["state_root"])
        registered_config = os.path.realpath(raw["config_dir"])

        if raw["name"] == name:
            if registered_root != project_root:
                raise ValueError(
                    f"project name {name!r} is already registered with a "
                    f"different project_root ({registered_root})"
                )
            if registered_state != state or registered_config != config:
                raise ValueError(
                    f"project name {name!r} is already registered with a "
                    "different identity"
                )
            continue

        if registered_root == project_root:
            raise ValueError(
                f"project_root {project_root!r} is already registered as "
                f"{raw['name']!r}"
            )
        if registered_state == state:
            raise ValueError(
                f"state_root {state!r} is already registered to project "
                f"{raw['name']!r}"
            )

    registration_dir = os.path.join(home_dir, name)
    if os.path.exists(registration_dir) and not os.path.isdir(registration_dir):
        raise ValueError(
            f"registration path is not a directory: {registration_dir}"
        )

    payload = {
        "schema": SCHEMA,
        "name": name,
        "project_root": project_root,
        "state_root": state,
        "config_dir": config,
        "enabled": True,
    }
    if generated_config:
        _generate_config(config, name)
    atomic_write_json(_registration_path(home_dir, name), payload)
    return dict(payload)


def disable_project(
    name: str,
    *,
    home: str | os.PathLike[str] | None = None,
) -> dict:
    """保留原登记、仅把 ``enabled`` 切换为 ``false``。"""
    _validate_project_name(name)
    home_dir = _resolve_home(home)
    path = _registration_path(home_dir, name)
    if not os.path.isfile(path):
        raise ValueError(f"unknown project: {name!r}")

    # 先完整校验所有登记（坏登记不忽略），再改写目标记录。
    _scan_registrations(home_dir)
    raw = _load_registration(path, name)
    payload = dict(raw)
    payload["enabled"] = False
    atomic_write_json(path, payload)
    return payload


# ---------------------------------------------------------------------------
# 配置骨架
# ---------------------------------------------------------------------------


def _write_text_if_missing(path: str, content: str) -> None:
    if os.path.exists(path):
        return
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)


def _generate_config(config_dir: str, name: str) -> None:
    """生成最小项目配置；已有文件不覆盖。"""
    os.makedirs(config_dir, exist_ok=True)
    _write_text_if_missing(
        os.path.join(config_dir, "project.yaml"),
        f'schema: {SCHEMA}\nproject_id: "{name}"\ntargets:\n  - claude_code\n',
    )
    _write_text_if_missing(
        os.path.join(config_dir, "capabilities.yaml"),
        (
            f"schema: {CAPABILITIES_SCHEMA}\n"
            "required_tools: []\n"
            "skills: []\n"
            "agents: []\n"
            "rules: []\n"
            "hooks: []\n"
        ),
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _json_line(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


_RUNTIME_ACTIONS = frozenset({"exec", "hook", "install"})
_GLOBAL_VALUE_FLAGS = ("--home", "--project")


def _split_runtime_action(
    argv: list[str],
) -> tuple[list[str], str, list[str]] | None:
    """在 argparse 前切出 runtime action 及其余参。

    只消费 action 之前的全局 ``--home`` / ``--project``（含 ``=`` 形式）；
    首个非全局 token 若不是 runtime action，则整体交回本地 parser。
    这样 ``--task`` / ``--event`` 等未知 flag 不会进入本地 argparse，
    后缀（含下游 ``--help`` / ``--`` 分隔符）保持原样。
    """
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in _GLOBAL_VALUE_FLAGS:
            index += 2
            continue
        if token.startswith(("--home=", "--project=")):
            index += 1
            continue
        if token in _RUNTIME_ACTIONS:
            return argv[:index], token, argv[index + 1 :]
        return None
    return None


def _runtime_main(action: str, rest: list[str], argv_prefix: list[str]) -> int:
    """仅解析前缀里的全局 flag，把 ``[action, *rest]`` 原样交给 runtime。"""
    prefix_parser = argparse.ArgumentParser(add_help=False)
    prefix_parser.add_argument("--home", default=None)
    prefix_parser.add_argument("--project", default=None)
    try:
        prefix = prefix_parser.parse_args(argv_prefix)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 2

    from AgentOS.integrations.claude_code import user_host_runtime

    return user_host_runtime.main(
        [action, *rest], home=prefix.home, project=prefix.project
    )


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：``status`` / ``enable`` / ``disable`` 与 runtime 三 action。

    - runtime 的 ``exec`` / ``hook`` / ``install`` 只做薄转调。
    - 成功返回 ``0``（包括 status 未启用）。
    - 操作错误向 stderr 输出短 JSON 并返回 ``2``。
    """
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    split = _split_runtime_action(raw_argv)
    if split is not None:
        prefix, action, rest = split
        return _runtime_main(action, rest, prefix)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--home", default=argparse.SUPPRESS)
    common.add_argument("--project", default=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        prog="agentos-user-host",
        description="AgentOS Claude Code user host (project registry only)",
    )
    parser.add_argument("--home", default=None)
    parser.add_argument("--project", default=None)
    subparsers = parser.add_subparsers(dest="action", required=True)

    subparsers.add_parser("status", parents=[common], help="show resolved project")

    enable_parser = subparsers.add_parser(
        "enable", parents=[common], help="register a project"
    )
    enable_parser.add_argument("--name", required=True)
    enable_parser.add_argument("--state-root", dest="state_root", default=None)
    enable_parser.add_argument("--config-dir", dest="config_dir", default=None)

    disable_parser = subparsers.add_parser(
        "disable", parents=[common], help="disable a registered project"
    )
    disable_parser.add_argument(
        "--name",
        default=None,
        help="project name; defaults to the nearest registration for --project",
    )

    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else 2

    home = getattr(args, "home", None)
    project = getattr(args, "project", None)

    try:
        if args.action == "status":
            binding = resolve_project(project=project, home=home)
            _emit(binding if binding is not None else {"enabled": False})
            return 0
        if args.action == "enable":
            payload = enable_project(
                args.name,
                home=home,
                project=project,
                state_root=args.state_root,
                config_dir=args.config_dir,
            )
            _emit(payload)
            return 0
        if args.action == "disable":
            name = args.name
            if name is None:
                registration = _nearest_registration(project, home)
                if registration is None:
                    raise ValueError(
                        "no project registration found for disable; "
                        "pass --name or run inside a registered project"
                    )
                name = registration["name"]
            payload = disable_project(name, home=home)
            _emit(payload)
            return 0
        raise ValueError(f"unknown action: {args.action}")
    except (ValueError, OSError) as exc:
        print(_json_line({"error": str(exc)}), file=sys.stderr)
        return 2


def _emit(payload: Any) -> None:
    print(_json_line(payload))


if __name__ == "__main__":
    raise SystemExit(main())
