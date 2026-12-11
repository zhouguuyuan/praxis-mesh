"""浅层发现项目工作包；只返回原宿主指针，不拥有任务状态或知识正文。"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from AgentOS.core.errors import AgentOSError

AUDIT_ROOT = Path("docs/05-证据/审计")
MAX_PACKAGES = 4096
MAX_FRONTMATTER_BYTES = 16 * 1024
MAX_MATCHES = 100


class _MetadataLoader(yaml.SafeLoader):
    """重复键必须显式处理，不能让后写键悄悄改变入口。"""


def _mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str) or key in result:
            raise ValueError("工作包元数据键必须为唯一字符串")
        result[key] = loader.construct_object(value_node)
    return result


_MetadataLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def _safe_path(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative.strip():
        raise ValueError("入口必须是非空相对路径")
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or "\\" in relative or ":" in relative:
        raise ValueError(f"拒绝绝对路径、逃逸或不明确入口：{relative!r}")
    current = root
    for part in path.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"入口不得穿过符号链接：{relative!r}")
    if not current.resolve().is_relative_to(root):
        raise ValueError(f"入口越界：{relative!r}")
    return current


def _frontmatter(path: Path) -> dict | None:
    """仅读取包根README的front matter，不读取历史正文或子树。"""
    with path.open("rb") as handle:
        first = handle.readline(MAX_FRONTMATTER_BYTES + 1)
        if first.rstrip(b"\r\n") != b"---":
            return None
        data = bytearray()
        while True:
            remaining = MAX_FRONTMATTER_BYTES - len(data)
            line = handle.readline(remaining + 1)
            if not line:
                raise ValueError("README front matter 缺少结束分隔符")
            if len(line) > remaining:
                raise ValueError("README front matter 超出16KiB预算")
            if line.rstrip(b"\r\n") == b"---":
                break
            data.extend(line)
    metadata = yaml.load(data.decode("utf-8"), Loader=_MetadataLoader)
    if not isinstance(metadata, dict):
        raise TypeError("README front matter 必须是对象")
    return metadata


def _strings(metadata: dict, name: str) -> list[str]:
    values = metadata.get(name, [])
    if not isinstance(values, list) or any(not isinstance(value, str) or not value.strip()
                                         for value in values):
        raise ValueError(f"{name} 必须是非空字符串数组")
    return values


def _entry(root: Path, package: Path, name: str, relative: str) -> dict:
    path = _safe_path(package, relative)
    return {"name": name, "ref": str(path.relative_to(root)),
            "status": "RESOLVED" if path.is_file() else "MISSING"}


def _metadata_view(root: Path, package: Path, metadata: dict) -> dict:
    for key in ("work_id", "system"):
        if not isinstance(metadata.get(key), str) or not metadata[key].strip():
            raise ValueError(f"工作包缺少非空 {key}")
    subjects = _strings(metadata, "subjects")
    task_refs = _strings(metadata, "task_refs")
    raw_entries = metadata.get("entrypoints", {})
    if not isinstance(raw_entries, dict):
        raise TypeError("entrypoints 必须为名称到包内相对路径的对象")
    entries = []
    for name, relative in raw_entries.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("entrypoints 名称必须为非空字符串")
        entries.append(_entry(root, package, name, relative))
    return {"work_id": metadata["work_id"], "system": metadata["system"],
            "subjects": subjects, "task_refs": task_refs, "metadata_status": "DECLARED",
            "ref": str(package.relative_to(root)),
            "metadata_ref": str((package / "README.md").relative_to(root)), "entrypoints": entries}


def lookup_work(repo_root: str | Path, query: str) -> dict[str, Any]:
    """按工作ID/工程主题/Task精确查询，历史包仅支持目录名精确发现。

    不返回实时任务状态；元数据自述不证明当前算法、已验收或已完成。
    不递归审计子树，不把失败快照内部文件加入知识上下文。
    """
    if not isinstance(query, str) or not query.strip() or len(query) > 4096:
        raise AgentOSError("工作包查询必须为1～4096字符的非空身份")
    root = Path(repo_root).resolve()
    query = query.strip()
    result: dict[str, Any] = {"schema": "agentos/work-lookup/v1", "query": query,
        "status": "UNKNOWN", "matches": [], "problems": [],
        "source_scan": {"root": str(AUDIT_ROOT), "recursive": False, "scanned_packages": 0,
                        "legacy_packages": 0, "status": "UNKNOWN"},
        "boundary": "只读工作包元数据与现有入口指针；任务实时状态及技术权威仍在原宿主。"}
    try:
        audit = _safe_path(root, str(AUDIT_ROOT))
        if not audit.is_dir():
            result["problems"].append({"kind": "AUDIT_ROOT_MISSING", "ref": str(AUDIT_ROOT)})
            return result
        # 仅枚举直接子目录，既不遍历快照也不跟随目录别名。
        with os.scandir(audit) as scan:
            packages = []
            for entry in scan:
                if entry.is_symlink():
                    result["problems"].append({"kind": "SYMLINK_SKIPPED", "ref": str(AUDIT_ROOT / entry.name)})
                elif entry.is_dir(follow_symlinks=False):
                    packages.append(Path(entry.path))
                    if len(packages) > MAX_PACKAGES:
                        raise ValueError(f"审计直接子目录超出{MAX_PACKAGES}预算；缩小工作宿主")
        for package in sorted(packages):
            result["source_scan"]["scanned_packages"] += 1
            try:
                readme = _safe_path(package, "README.md")
                metadata = _frontmatter(readme) if readme.is_file() else None
                if metadata is None:
                    result["source_scan"]["legacy_packages"] += 1
                    # 未登记历史材料不猜主题，不因全文相似而当作当前工作。
                    if query != package.name:
                        continue
                    entries = []
                    for name, filename in (("handoff", "HANDOFF.md"), ("readme", "README.md")):
                        candidate = _entry(root, package, name, filename)
                        if candidate["status"] == "RESOLVED":
                            entries.append(candidate)
                    view = {"work_id": package.name, "system": "UNKNOWN", "subjects": [],
                            "task_refs": [], "ref": str(package.relative_to(root)),
                            "metadata_status": "UNREGISTERED", "entrypoints": entries}
                else:
                    view = _metadata_view(root, package, metadata)
                    names = [package.name, view["work_id"], *view["subjects"], *view["task_refs"]]
                    if query not in names:
                        continue
                result["matches"].append(view)
                for entrypoint in view["entrypoints"]:
                    if entrypoint["status"] == "MISSING":
                        result["problems"].append({"kind": "ENTRYPOINT_MISSING", "ref": entrypoint["ref"]})
            except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
                result["problems"].append({"kind": "PACKAGE_UNRESOLVED", "ref": str(package.relative_to(root)),
                                           "detail": str(exc)})
        result["source_scan"]["status"] = "COMPLETE"
        total = len(result["matches"])
        result["total_matches"] = total
        if total > MAX_MATCHES:
            result["matches"] = result["matches"][:MAX_MATCHES]
            result["source_scan"]["status"] = "RESULT_LIMIT"
            result["problems"].append({"kind": "MATCH_LIMIT", "limit": MAX_MATCHES, "total": total})
        result["status"] = ("PARTIAL" if result["problems"] else "RESOLVED") if total else (
            "UNKNOWN" if result["problems"] else "NOT_FOUND")
    except (OSError, ValueError) as exc:
        result["problems"].append({"kind": "SCAN_UNRESOLVED", "detail": str(exc)})
        result["source_scan"]["status"] = "INCOMPLETE"
    return result
