"""用户级 AgentOS 源码生产部署：**从源仓工作树部署到用户级包目录**。

共享框架源码由独立上游仓库维护；本仓使用 `legacy/AgentOS/`，兼容旧
`tools/agentos/` 与仓根 `AgentOS/` 布局。本模块始终接收仓库根作为
`source_root`，不会把独立的 `llm_gateway/` 或其他源码根改成 legacy 子目录。
本模块流式枚举源码、写入源仓 staging，再交给既有 `installer.deploy` 落到
`--home` 指定的包目录；新安装使用 `<宿主根>/shared/AgentOS`；
⛔ 不手工复制文件、⛔ 不另造部署判据、⛔ 不维护第二份「用户级真源」。

边界：
- **默认只计划**：写源仓 `.agentos/environment/builds/<build_id>/`（证据目录），
  ⛔ 不创建/修改目标 `HOME`（连目录都不建）。
- `--apply` 才调用 `installer.deploy`；差异默认拒绝，`--force` 才覆盖且覆盖前备份。
- `--rollback BUILD_ID` 只接受**当前 deployed 清单**，先做漂移检测；
  目标在部署后被编辑 ⇒ 拒绝回滚，⛔ 不吃掉后改内容。
- 部署存储独立在 `HOME/.deployment`（`deployed.json` / `backups/`），
  ⛔ 不写源仓的部署记录，也不触碰目标里的网关、`.git`、venv、DB、密钥。
- ⛔ 不修改 `settings.json`、不注册项目、不启动服务、不调用 LLM。

纳入部署的范围（见 `_kind`）：
- `AgentOS/**/*.py`（排除 `test*.py`、`conftest.py` 与 `tests/`）；
- `AgentOS/schemas/**/*.json`（schema 资源）；
- 任意 `USER-HOST*.md`（用户级操作说明）；迁移源仓额外映射正式
  `AgentOS/docs/USER-HOST*.md`，不递归扩展为其它文档或代码。
排除目录（任一层同名即整棵跳过）：`llm_gateway/`、`tests/`、
`configs/`（项目绑定，⛔ 不全局复制）、`examples/`、`__pycache__/`、
`venv/`、`.venv/`、`node_modules/`，以及所有 `.` 开头的隐藏目录/文件（`.git`、`.agentos` …）。
`coop/` 只纳入运行时源码 `.py`（根目录 + `tools/`、`agentos/` 子目录）；
其下的 handoffs/checkpoints/artifact-*/SESSION.log 等**分组与运行状态产物**不搬。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import sys
import tempfile

from AgentOS.core import persistence, schema as package_schema
from AgentOS.core.identity import now
from AgentOS.environment.compilation import manifest_builder
from AgentOS.environment.deployment import drift_detector, installer
from AgentOS.environment.deployment import rollback as rollback_module

SCHEMA = "agentos.user-host-deployment/1"
SOURCE_SCHEMA = "agentos.user-host-deployment/1/source"
TARGET = "AgentOS"
PACKAGE_INIT = "__init__.py"
STAGING_PARTS = (".agentos", "environment", "builds")
STORE_DIRNAME = ".deployment"
HOST_INSTALL_COMMAND = (
    "python3 -m AgentOS.integrations.claude_code.user_host "
    "--home {home} install --source-root {source_root}"
)
CHUNK = 1024 * 1024

#: 任一层目录同名即整棵跳过：网关、测试、项目绑定配置、样例、缓存/虚拟环境。
EXCLUDED_DIRS = frozenset({
    "llm_gateway", "tests", "configs", "examples",
    "__pycache__", "venv", ".venv", "node_modules",
})
#: `coop/` 下只有这些子目录是运行时源码；其余是分组产物/运行状态，⛔ 不搬。
COOP_SOURCE_DIRS = frozenset({"tools", "agentos"})


class DeploymentRefused(ValueError):
    """前置条件不满足或现场不安全：具名拒绝，⛔ 不猜测、不静默覆盖。"""


def _abspath(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def _is_within(root: str, path: str) -> bool:
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:  # 不同盘符/根域：视为越界
        return False


# ---------------------------------------------------------------------------
# 路径与现场校验
# ---------------------------------------------------------------------------

def _source_package_root(source_root: str) -> str:
    """按布局优先级选择源码包根；调用方随后统一做信任边界校验。

    `source_root` 始终是仓库根：`legacy/AgentOS` 只是旧框架的源码包，不能
    通过把整个 source root 改成 `legacy` 来绕开仓内其它资源的路径合同。
    """
    candidates = (
        os.path.join(source_root, "legacy", TARGET),
        os.path.join(source_root, "tools", "agentos"),
        os.path.join(source_root, TARGET),
    )
    for candidate in candidates:
        if os.path.lexists(candidate):
            return candidate
    # 保留原有缺失包根的具名错误，而不是猜测另一个 source root。
    return candidates[0]


def resolve_source(source_root: str) -> str:
    """校验真实源码包根；⛔ 不跟随包根符号链接或兼容 facade。"""
    source_root = _abspath(source_root)
    if not os.path.isdir(source_root):
        raise DeploymentRefused(f"源仓根不是目录：{source_root}")
    package_root = _source_package_root(source_root)
    if os.path.islink(package_root):
        raise DeploymentRefused(f"源包根是符号链接，拒绝部署：{package_root}")
    if not os.path.isdir(package_root):
        raise DeploymentRefused(f"源仓缺少 {TARGET}/ 包根：{package_root}")
    real_source = os.path.realpath(source_root)
    real_package = os.path.realpath(package_root)
    if not _is_within(real_source, real_package):
        raise DeploymentRefused(f"源包根越出源仓根：{package_root}")
    return source_root


def resolve_home(home: str) -> dict:
    """校验用户级 HOME 与部署存储根。

    HOME 末级目录必须叫 `AgentOS`（否则 `HOME.parent` 上无法形成唯一的 import 名），
    且 HOME 自身不得是符号链接；父目录允许经符号链接解析，但存储根与写入根都用
    解析后的真实路径，⛔ 不在两条路径上各写一份。

    HOME 已存在时还必须是**框架包**（自身含普通文件 `__init__.py`）：宿主根
    （如 `~/.claude/AgentOS`，注册表 + 入口所在层）⛔ 不是部署 HOME，否则整个包
    会被平铺写回宿主根。HOME 不存在时不做此判别（首次部署由本工具创建包目录，
    此时无判别材料，⛔ 不猜父目录、⛔ 不静默换成别的 HOME）。
    """
    home_abs = _abspath(home)
    if os.path.basename(home_abs) != TARGET:
        raise DeploymentRefused(
            f"HOME 末级目录必须是 {TARGET!r}（当前 {os.path.basename(home_abs)!r}）："
            f"{home_abs}；否则 HOME.parent 上会出现 import 名歧义")
    if os.path.islink(home_abs):
        raise DeploymentRefused(f"HOME 是符号链接，拒绝部署：{home_abs}")
    parent = os.path.dirname(home_abs)
    if not os.path.isdir(parent):
        raise DeploymentRefused(f"HOME.parent 不存在或不是目录：{parent}")
    project_root = os.path.realpath(parent)
    home_real = os.path.join(project_root, TARGET)
    if os.path.lexists(home_real):
        if os.path.islink(home_real) or not os.path.isdir(home_real):
            raise DeploymentRefused(f"HOME 已存在但不是普通目录：{home_real}")
        init = os.path.join(home_real, PACKAGE_INIT)
        if os.path.islink(init) or not os.path.isfile(init):
            raise DeploymentRefused(
                f"HOME 已存在但不是框架包（缺少普通文件 {PACKAGE_INIT}）：{home_real}；"
                f"宿主根不是部署 HOME，⛔ 照此写入会把整个包平铺回宿主根。"
                f"正确形态是 <宿主根>/shared/AgentOS，"
                f"例如 ~/.claude/AgentOS/shared/AgentOS；"
                f"请把 --home 换成该包目录后重试（本工具不会猜测或自动改写 HOME）")
    return {"home": home_abs, "home_real": home_real,
            "project_root": project_root,
            "store_root": os.path.join(home_real, STORE_DIRNAME)}


def resolve_paths(source_root: str, home: str) -> dict:
    paths = resolve_home(home)
    paths["source_root"] = resolve_source(source_root)
    paths["package_root"] = _source_package_root(paths["source_root"])
    return paths


def _installer_home(prepared: dict) -> str:
    """宿主安装器的 HOME 是**宿主根**，不是部署 HOME。

    新布局：部署 HOME = `<宿主根>/<项目>/AgentOS` ⇒ 宿主根 = `project_root` 的父目录；
    旧布局（包目录即宿主根）：父目录不叫 `AgentOS` ⇒ 回退部署 HOME 本身。
    """
    candidate = os.path.dirname(prepared["project_root"])
    return candidate if os.path.basename(candidate) == TARGET else prepared["home_real"]


# ---------------------------------------------------------------------------
# 源枚举与哈希
# ---------------------------------------------------------------------------

def _kind(parts: tuple[str, ...], name: str) -> str | None:
    if name.endswith(".py"):
        if name.startswith("test") or name == "conftest.py":
            return None
        return "runtime-python"
    if parts and parts[0] == "schemas" and name.endswith(".json"):
        return "schema"
    if name.startswith("USER-HOST") and name.endswith(".md"):
        return "user-host-doc"
    return None


def _should_descend(child_parts: tuple[str, ...]) -> bool:
    """`coop/` 只下探源码子目录；其余子目录是协作分组产物/运行状态，⛔ 不搬。"""
    if len(child_parts) >= 2 and child_parts[0] == "coop":
        return child_parts[1] in COOP_SOURCE_DIRS
    return True


def enumerate_source(package_root: str) -> list[dict]:
    """流式枚举框架运行必需文件并逐文件哈希。

    ⛔ 不跟随、也不容忍源树里的任何符号链接：链接可能指向仓外或运行状态，
    把它当源码部署会制造第二个真源。任何非普通文件同样具名拒绝。
    """
    real_package = os.path.realpath(package_root)
    rows: list[dict] = []

    def walk(directory: str, parts: tuple[str, ...], allowed_root: str) -> None:
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError as exc:
            raise DeploymentRefused(f"无法读取源目录：{directory}：{exc}") from exc
        for entry in entries:
            name = entry.name
            if name.startswith(".") or name in EXCLUDED_DIRS:
                continue
            child_parts = parts + (name,)
            relative = "/".join(child_parts)
            if entry.is_symlink():
                raise DeploymentRefused(
                    f"源树包含符号链接，拒绝部署：AgentOS/{relative}")
            if entry.is_dir(follow_symlinks=False):
                if _should_descend(child_parts):
                    walk(entry.path, child_parts, allowed_root)
                continue
            if not entry.is_file(follow_symlinks=False):
                raise DeploymentRefused(
                    f"源树包含非普通文件，拒绝部署：AgentOS/{relative}")
            kind = _kind(child_parts, name)
            if kind is None:
                continue
            absolute = os.path.abspath(entry.path)
            if not _is_within(allowed_root, os.path.realpath(absolute)):
                raise DeploymentRefused(
                    f"源文件越出包根，拒绝部署：AgentOS/{relative}")
            rows.append({"path": f"{TARGET}/{relative}",
                         "sha256": manifest_builder.sha256_file(absolute),
                         "kind": kind, "_source": absolute})

    walk(package_root, (), real_package)
    resource_root = package_schema._schema_dir(os.path.abspath(package_root))
    if os.path.normpath(resource_root) != os.path.join(os.path.abspath(package_root), "schemas"):
        # 仅借同一解析器声明的资源宿主，不扫描或跟随旧Python兼容facade。
        source_root = os.path.dirname(os.path.dirname(os.path.abspath(package_root)))
        for directory in (os.path.dirname(resource_root), resource_root):
            if os.path.islink(directory):
                raise DeploymentRefused(f"Schema资源目录是符号链接：{directory}")
        if os.path.lexists(resource_root):
            if (not os.path.isdir(resource_root)
                    or not _is_within(os.path.realpath(source_root), os.path.realpath(resource_root))):
                raise DeploymentRefused(f"Schema资源宿主非法或越界：{resource_root}")
            walk(resource_root, ("schemas",), os.path.realpath(resource_root))
    package_abs = os.path.abspath(package_root)
    tools_root = os.path.dirname(package_abs)
    source_root = os.path.dirname(tools_root)
    if (os.path.basename(package_abs) == "agentos"
            and os.path.basename(tools_root) == "tools"
            and os.path.isfile(os.path.join(source_root, "pyproject.toml"))):
        # 正式说明仍维护在原资源宿主，只补既有 USER-HOST 文档合同，不扫描全部 Markdown。
        resource_host = os.path.join(source_root, TARGET)
        docs_root = os.path.join(resource_host, "docs")
        for directory in (resource_host, docs_root):
            if os.path.islink(directory):
                raise DeploymentRefused(f"USER-HOST资源目录是符号链接：{directory}")
            if os.path.lexists(directory) and not os.path.isdir(directory):
                raise DeploymentRefused(f"USER-HOST资源宿主不是目录：{directory}")
        if os.path.lexists(docs_root):
            if (not os.path.isdir(docs_root)
                    or not _is_within(os.path.realpath(source_root), os.path.realpath(docs_root))):
                raise DeploymentRefused(f"USER-HOST资源宿主非法或越界：{docs_root}")
            with os.scandir(docs_root) as entries:
                for entry in sorted(entries, key=lambda entry: entry.name):
                    kind = _kind(("docs", entry.name), entry.name)
                    if kind != "user-host-doc":
                        continue
                    if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                        raise DeploymentRefused(f"USER-HOST资源不是普通文件或是符号链接：{entry.path}")
                    absolute = os.path.abspath(entry.path)
                    if not _is_within(os.path.realpath(docs_root), os.path.realpath(absolute)):
                        raise DeploymentRefused(f"USER-HOST资源越出文档宿主：{entry.path}")
                    rows.append({"path": f"{TARGET}/docs/{entry.name}",
                                 "sha256": manifest_builder.sha256_file(absolute),
                                 "kind": kind, "_source": absolute})
    seen = set()
    for row in rows:
        if row["path"] in seen:
            raise DeploymentRefused(f"同一逻辑发行路径有多个来源：{row['path']}")
        seen.add(row["path"])
    rows.sort(key=lambda row: row["path"])
    if not rows:
        raise DeploymentRefused(f"源树没有可部署文件：{package_root}")
    return rows


def source_revision(rows: list[dict]) -> str:
    """绑定**工作树实际内容**的聚合 SHA，⛔ 不用 HEAD 冒充真实源。"""
    digest = hashlib.sha256()
    for row in sorted(rows, key=lambda item: item["path"]):
        digest.update(f"{row['path']}:{row['sha256']}\n".encode("utf-8"))
    return "worktree-sha256:" + digest.hexdigest()


def build_source_manifest(source_root: str, *, include_paths=None) -> tuple[list[dict], dict]:
    package_root = _source_package_root(source_root)
    rows = enumerate_source(package_root)
    if include_paths is not None:
        if (not isinstance(include_paths, (list, tuple)) or not include_paths
                or any(not isinstance(path, str) or not path for path in include_paths)):
            raise DeploymentRefused("include_paths必须为非空发行路径列表")
        if len(set(include_paths)) != len(include_paths):
            raise DeploymentRefused("include_paths包含重复发行路径")
        unknown = sorted(set(include_paths) - {row["path"] for row in rows})
        if unknown:
            raise DeploymentRefused(f"include_paths含未知或越界发行路径：{unknown}")
        selected = set(include_paths)
        rows = [row for row in rows if row["path"] in selected]
    revision = source_revision(rows)
    files = [{"path": row["path"], "sha256": row["sha256"], "kind": row["kind"]}
             for row in rows]
    manifest = manifest_builder.build_manifest(
        target=TARGET, source_revision=revision, files=files,
        unsupported=[], merge_required=[])
    return rows, manifest


# ---------------------------------------------------------------------------
# staging（源仓证据目录）
# ---------------------------------------------------------------------------

def staging_root(source_root: str, build_id: str) -> str:
    return os.path.join(source_root, *STAGING_PARTS, build_id)


def _ensure_staging_dir(source_root: str, build_id: str) -> str:
    root = _abspath(source_root)
    current = root
    for part in STAGING_PARTS + (build_id,):
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise DeploymentRefused(f"staging 路径包含符号链接：{current}")
        if os.path.lexists(current) and not os.path.isdir(current):
            raise DeploymentRefused(f"staging 路径不是目录：{current}")
    os.makedirs(current, exist_ok=True)
    if not _is_within(os.path.realpath(root), os.path.realpath(current)):
        raise DeploymentRefused(f"staging 越出源仓：{current}")
    return current


def _atomic_copy(source: str, destination: str, expected_sha256: str,
                 relative: str) -> None:
    directory = os.path.dirname(destination)
    os.makedirs(directory, exist_ok=True)
    if os.path.islink(directory):
        raise DeploymentRefused(f"staging 目录是符号链接：{directory}")
    handle, temporary = tempfile.mkstemp(dir=directory, prefix=".agentos-stage-",
                                         suffix=".tmp")
    try:
        with open(source, "rb") as reader, os.fdopen(handle, "wb") as writer:
            shutil.copyfileobj(reader, writer, CHUNK)
            writer.flush()
            os.fsync(writer.fileno())
        if manifest_builder.sha256_file(temporary) != expected_sha256:
            raise DeploymentRefused(
                f"源文件在枚举与 staging 之间发生变化，请重跑：{relative}")
        os.replace(temporary, destination)
    finally:
        if os.path.lexists(temporary):
            os.remove(temporary)


def stage_build(source_root: str, rows: list[dict], manifest: dict) -> dict:
    """把已哈希的源文件写入源仓 staging；同 build_id 幂等复用，⛔ 不手改证据。"""
    staging = _ensure_staging_dir(source_root, manifest["build_id"])
    manifest_path = os.path.join(staging, "manifest.json")
    reused = os.path.isfile(manifest_path)
    if reused:
        existing = manifest_builder.load_manifest(manifest_path)
        if existing != manifest:
            raise DeploymentRefused(
                f"staging 清单与当前源不一致（证据被改动）：{manifest_path}")
        for row in rows:
            destination = os.path.join(staging, row["path"])
            if os.path.islink(destination) or not os.path.isfile(destination):
                raise DeploymentRefused(
                    f"staging 产物缺失或不是普通文件：{destination}")
            if manifest_builder.sha256_file(destination) != row["sha256"]:
                raise DeploymentRefused(
                    f"staging 产物被改动：{destination}；⛔ 不手改部署证据")
    else:
        for row in rows:
            destination = os.path.join(staging, row["path"])
            if os.path.lexists(destination):
                if (os.path.islink(destination) or not os.path.isfile(destination)
                        or manifest_builder.sha256_file(destination) != row["sha256"]):
                    raise DeploymentRefused(
                        f"不完整 staging 中出现冲突产物：{destination}")
                continue
            _atomic_copy(row["_source"], destination, row["sha256"], row["path"])

    evidence = {
        "schema": SOURCE_SCHEMA,
        "source_root": _abspath(source_root),
        "build_id": manifest["build_id"],
        "source_revision": manifest["source_revision"],
        "aggregate_sha256": manifest["source_revision"].split(":", 1)[-1],
        "files": len(rows),
        "excluded_dirs": sorted(EXCLUDED_DIRS),
        "selection": {
            "include": [row["path"] for row in rows],
            "exclude": ["隐藏目录/文件", *sorted(EXCLUDED_DIRS),
                        "coop 下非 tools/agentos 的分组产物与运行状态"],
        },
        "note": ("source_revision = 工作树实际文件聚合 SHA-256；"
                 "⛔ 不用 git HEAD 冒充真实源（脏工作树才是本轮源）"),
        "recorded_at": now(),
    }
    persistence.atomic_write_json(os.path.join(staging, "source.json"), evidence)
    persistence.atomic_write_json(manifest_path, manifest)
    return {"staging": staging, "manifest": manifest_path, "reused": reused}


# ---------------------------------------------------------------------------
# 目标检查（计划阶段只读）
# ---------------------------------------------------------------------------

def _check_target_parents(project_root: str, relative: str) -> None:
    current = project_root
    for part in relative.split("/")[:-1]:
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise DeploymentRefused(
                f"目标路径包含符号链接，拒绝部署：{relative}（{current}）")
        if os.path.lexists(current) and not os.path.isdir(current):
            raise DeploymentRefused(
                f"目标路径的父级不是目录，拒绝部署：{relative}（{current}）")


def inspect_target(project_root: str, files: list[dict]) -> dict:
    """只读比对目标；⛔ 不创建目录、不写文件。"""
    project_root = os.path.realpath(_abspath(project_root))
    would_write, already_current, conflicts = [], [], []
    for row in files:
        relative = row["path"]
        if os.path.isabs(relative) or os.path.normpath(relative).startswith(".."):
            raise DeploymentRefused(f"清单目标路径无效：{relative}")
        target = os.path.abspath(os.path.join(project_root, relative))
        if not _is_within(project_root, target):
            raise DeploymentRefused(f"清单目标路径越界：{relative}")
        _check_target_parents(project_root, relative)
        if not os.path.lexists(target):
            would_write.append({"path": relative, "reason": "missing"})
            continue
        if (os.path.islink(target) or not os.path.isfile(target)
                or os.path.realpath(target) != target):
            raise DeploymentRefused(f"目标不是普通文件或包含符号链接：{relative}")
        current = manifest_builder.sha256_file(target)
        if current == row["sha256"]:
            already_current.append({"path": relative, "reason": "already-current"})
        else:
            conflicts.append({"path": relative, "current_sha256": current,
                              "incoming_sha256": row["sha256"]})
            would_write.append({"path": relative, "reason": "different"})
    return {"would_write": would_write, "already_current": already_current,
            "conflicts": conflicts, "project_root": project_root}


def _read_deployment(store_root: str) -> tuple[dict | None, str]:
    """只读部署记录；⛔ 不调用会创建存储目录的 installer 辅助函数。"""
    path = os.path.join(store_root, "environment", "deployed.json")
    if not os.path.isfile(path):
        return None, path
    return persistence.read_json(path), path


# ---------------------------------------------------------------------------
# 计划 / 部署
# ---------------------------------------------------------------------------

def _prepare(source_root: str, home: str, *, include_paths=None) -> dict:
    paths = resolve_paths(source_root, home)
    rows, manifest = build_source_manifest(paths["source_root"], include_paths=include_paths)
    staged = stage_build(paths["source_root"], rows, manifest)
    inspection = inspect_target(paths["project_root"], manifest["files"])
    previous, record_path = _read_deployment(paths["store_root"])
    return {**paths, "rows": rows, "manifest": manifest, "staged": staged,
            "inspection": inspection, "previous": previous,
            "record_path": record_path}


def _summary(prepared: dict) -> dict:
    manifest = prepared["manifest"]
    inspection = prepared["inspection"]
    previous = prepared.get("previous") or {}
    return {
        "build_id": manifest["build_id"],
        "source_revision": manifest["source_revision"],
        "manifest": prepared["staged"]["manifest"],
        "staging": prepared["staged"]["staging"],
        "staging_reused": prepared["staged"]["reused"],
        "home": prepared["home_real"],
        "project_root": prepared["project_root"],
        "deployment_store": prepared["store_root"],
        "deployed_record": prepared["record_path"],
        "previous_deployment": ({"build_id": previous.get("build_id"),
                                 "status": previous.get("status")}
                                if previous else None),
        "counts": {"files": len(manifest["files"]),
                   "would_write": len(inspection["would_write"]),
                   "already_current": len(inspection["already_current"]),
                   "conflicts": len(inspection["conflicts"])},
        "conflicts": inspection["conflicts"],
        "already_current": inspection["already_current"],
    }


def plan_deployment(source_root: str, home: str, *, force: bool = False,
                    include_paths=None) -> dict:
    """生成/复用 staging 并报告目标差异；⛔ 不写目标 HOME（连目录都不建）。"""
    prepared = _prepare(source_root, home, include_paths=include_paths)
    summary = _summary(prepared)
    blocked = summary["counts"]["conflicts"] > 0 and not force
    return {
        "schema": SCHEMA,
        "mode": "plan",
        "status": "PLAN_CONFLICTS" if blocked else "PLAN_READY",
        **summary,
        "force": bool(force),
        "next": ("默认拒绝覆盖：人工核对冲突后加 --force（覆盖前自动备份）"
                 if blocked else
                 "运行同一命令加 --apply 才会写入 HOME；"
                 "apply 不改 settings、不注册项目、不启动服务、不调用 LLM"),
        "boundary": "计划只写源仓 staging 证据目录；⛔ 未 apply ≠ 已经部署。",
    }


def apply_deployment(source_root: str, home: str, *, force: bool = False,
                     by: str = "", include_paths=None) -> dict:
    """显式部署：复用 `installer.deploy`（冲突默认拒绝、覆盖前备份、可回滚）。"""
    prepared = _prepare(source_root, home, include_paths=include_paths)
    manifest = prepared["manifest"]
    result = installer.deploy(prepared["staged"]["manifest"],
                              prepared["project_root"], prepared["store_root"],
                              force=force, by=by)
    payload = {
        "schema": SCHEMA,
        "mode": "apply",
        "status": result["status"],
        **_summary(prepared),
        "force": bool(force),
        "manifest_build_id": manifest["build_id"],
        "changed_count": result.get("changed", 0),
        "deployed_count": result.get("deployed", 0),
        "skipped_count": result.get("skipped", 0),
        "merge_required": result.get("merge_required") or [],
        "next_host_install": HOST_INSTALL_COMMAND.format(
            home=shlex.quote(_installer_home(prepared)),
            source_root=shlex.quote(prepared["source_root"])),
        "boundary": ("本工具只部署源码文件；不改 settings、不注册项目、"
                     "不启动服务、不调用 LLM。"),
    }
    if result["status"] == "DEPLOYED":
        payload["deployed_record"] = prepared["record_path"]
        payload["next"] = ("部署完成。宿主侧登记/skills/hooks 需显式执行 next_host_install；"
                           "本命令不自动执行它。")
    else:
        payload["attempt_record"] = result.get("attempt_record")
        payload["next"] = ("差异默认拒绝；人工核对后用 --force 显式覆盖"
                           "（覆盖前备份），⛔ 不合并猜测。")
    return payload


def rollback_deployment(home: str, build_id: str, *, reason: str = "",
                        by: str = "") -> dict:
    """只回退**当前 deployed 清单**；先检测漂移，⛔ 不吃掉部署后的编辑。"""
    paths = resolve_home(home)
    record, record_path = _read_deployment(paths["store_root"])
    if not record:
        raise DeploymentRefused(f"没有可回滚的部署记录：{record_path}")
    if record.get("status") != "DEPLOYED":
        raise DeploymentRefused(
            f"最近一次部署记录状态为 {record.get('status')!r}"
            f"（build {record.get('build_id')}），只有 DEPLOYED 可回滚")
    if record.get("build_id") != build_id:
        raise DeploymentRefused(
            f"只允许回退当前部署清单 {record.get('build_id')!r}；"
            f"收到 {build_id!r}（⛔ 不接受历史/未知 build）")
    recorded_root = os.path.realpath(os.path.abspath(record.get("project_root") or ""))
    if recorded_root != paths["project_root"]:
        raise DeploymentRefused(
            f"部署记录属于其他 project_root：{recorded_root}；"
            f"请求回退 {paths['project_root']}")

    drift = drift_detector.detect(paths["project_root"], paths["store_root"])
    if drift.get("status") != "CURRENT":
        drifted = [row.get("path") for row in drift.get("drifted") or ()
                   if isinstance(row, dict)]
        raise DeploymentRefused(
            f"部署后目标已漂移（{drift.get('status')}），拒绝回滚以免吃掉后改内容："
            + ("、".join(str(item) for item in drifted) if drifted else drift.get("reason", "")))

    result = rollback_module.rollback(
        paths["project_root"], paths["store_root"],
        reason=reason or f"user-host rollback {build_id}", by=by)
    return {
        "schema": SCHEMA,
        "mode": "rollback",
        "status": result["status"],
        "build_id": result["build_id"],
        "home": paths["home_real"],
        "project_root": paths["project_root"],
        "deployed_record": record_path,
        "restored": result.get("restored") or [],
        "removed": result.get("removed") or [],
        "missing": result.get("missing") or [],
        "untouched": result.get("untouched") or [],
        "next": "回滚只还原当前清单登记的文件；备份仍留在 HOME/.deployment/environment/backups/ 供审计。",
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m AgentOS.environment.deployment.user_host",
        description="用户级 AgentOS 源码部署：默认只生成/报告 staging 计划，不写 HOME。")
    parser.add_argument("--source-root", help="仓库根（优先 legacy/AgentOS/，兼容 tools/agentos/ 与仓根 AgentOS/）")
    parser.add_argument("--home", required=True,
                        help="部署 HOME＝框架包目录，末级目录必须是 AgentOS 且已存在时"
                             "须含 __init__.py（如 ~/.claude/AgentOS/shared/AgentOS）；"
                             "⛔ 不是宿主根 ~/.claude/AgentOS")
    parser.add_argument("--include-path", action="append", dest="include_paths",
                        help="只发布此精确发行路径，可重复；如AgentOS/coop/resources.py")
    parser.add_argument("--apply", action="store_true",
                        help="显式部署到 HOME.parent；缺省只计划")
    parser.add_argument("--force", action="store_true",
                        help="显式覆盖目标差异（覆盖前仍会备份）")
    parser.add_argument("--rollback", metavar="BUILD_ID",
                        help="只回退当前 deployed 清单对应的 BUILD_ID")
    parser.add_argument("--reason", default="", help="回滚原因（审计）")
    parser.add_argument("--by", default="", help="操作者标识（审计）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.rollback:
            if args.apply or args.force or args.include_paths is not None:
                raise DeploymentRefused("--rollback 不接受 --apply/--force/--include-path")
            result = rollback_deployment(args.home, args.rollback,
                                         reason=args.reason, by=args.by)
        else:
            if not args.source_root:
                raise DeploymentRefused("非回滚模式必须提供 --source-root")
            if args.apply:
                result = apply_deployment(args.source_root, args.home,
                                          force=args.force, by=args.by, include_paths=args.include_paths)
            else:
                result = plan_deployment(args.source_root, args.home,
                                         force=args.force, include_paths=args.include_paths)
    except (ValueError, RuntimeError, OSError) as exc:
        print(json.dumps({"schema": SCHEMA, "status": "REFUSED", "error": str(exc)},
                         ensure_ascii=False, indent=2, sort_keys=True))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    if result["status"] in ("PLAN_CONFLICTS", "CONFLICTS"):
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - 入口
    sys.exit(main())
