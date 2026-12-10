"""编译产物清单：**每个文件从哪条能力来、属于哪个 build**。

⭐ 用户设计 §5（PSEP）的 `manifest_builder`：部署、回滚、漂移检测都只认这份清单，
⛔ 不从磁盘反推（反推会把别人的改动当成「我部署的」）。

清单字段固定：`build_id / target / source_revision / files[{path,sha256,capability,kind}] /
unsupported[{capability,feature,alternative}] / merge_required[]`；目标路径必须是安全相对路径且规范化后唯一。
"""
from __future__ import annotations

import hashlib
import os

SCHEMA = "agentos.capability-build/1"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def new_build_id(target: str, revision: str, files: list[dict]) -> str:
    seed = "|".join([target, revision] + sorted(f"{row['path']}:{row['sha256']}"
                                               for row in files))
    return "BUILD-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:12]


def _validate_unique_paths(files) -> None:
    if not isinstance(files, list):
        raise ValueError("编译清单 files 必须是列表")
    paths = set()
    for row in files:
        path = row.get("path") if isinstance(row, dict) else None
        if not isinstance(path, str) or not path:
            raise ValueError(f"文件清单路径无效：{path!r}")
        if os.path.isabs(path) or ".." in path.split("/"):
            raise ValueError(f"文件清单路径必须是安全的相对路径：{path!r}")
        normalized = os.path.normcase(os.path.normpath(path))
        if normalized in paths:
            raise ValueError(f"编译清单目标路径重复：{path}")
        paths.add(normalized)


def build_manifest(*, target: str, source_revision: str, files: list[dict],
                   unsupported: list[dict], merge_required: list[dict],
                   skipped: list[dict] | None = None) -> dict:
    _validate_unique_paths(files)
    for row in files:
        if not row.get("path") or not row.get("sha256") or not row.get("kind"):
            raise ValueError(f"文件清单条目缺字段：{row}")
        if os.path.isabs(row["path"]) or ".." in row["path"].split("/"):
            raise ValueError(f"文件清单不得含绝对路径或 ..：{row['path']}")
    build_id = new_build_id(target, source_revision, files)
    return {"schema": SCHEMA, "build_id": build_id, "target": target,
            "source_revision": source_revision, "files": sorted(
                files, key=lambda row: row["path"]),
            "unsupported": unsupported, "merge_required": merge_required,
            "skipped": list(skipped or []),
            "counts": {"files": len(files), "unsupported": len(unsupported),
                       "merge_required": len(merge_required),
                       "skipped": len(skipped or [])},
            "boundary": ("编译产物只是候选；部署是另一个显式动作，"
                         "⛔ 未部署 ≠ 已经生效。")}


def load_manifest(path: str) -> dict:
    import json

    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError(f"不是 AgentOS 编译清单：{path}")
    for key in ("build_id", "target", "source_revision", "files"):
        if key not in data:
            raise ValueError(f"编译清单缺字段 {key}：{path}")
    _validate_unique_paths(data["files"])
    return data
