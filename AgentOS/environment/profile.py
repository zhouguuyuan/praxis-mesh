"""将 Reality 快照投影为项目 AI 开发环境画像。"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now
from AgentOS.environment.validation import runtime_attestation
from AgentOS.reality import snapshots

SCHEMA = "agentos.environment-profile.v1"


def _classify(path: str) -> tuple[str, str]:
    parts = path.split("/")
    name = parts[-1]
    if name == "AGENTS.md":
        return "tool_neutral_instructions", "project" if len(parts) == 1 else "module"
    if name == "CLAUDE.md":
        return "claude_instructions", "project" if len(parts) == 1 else "module"
    if path in (".claude/settings.json", ".claude/settings.local.json"):
        return "claude_settings", "project"
    if len(parts) >= 3 and parts[:2] == [".claude", "rules"]:
        return "claude_rule", "declared_path_scope"
    if len(parts) >= 4 and parts[:2] == [".claude", "skills"] and name == "SKILL.md":
        return "claude_skill", "project"
    if len(parts) >= 3 and parts[:2] == [".claude", "agents"] and name.endswith(".md"):
        return "claude_agent", "project"
    return "other_instruction", "unknown"


def _validate_artifact(project_root: str, path: str, kind: str) -> tuple[str, str]:
    if kind != "claude_settings":
        return "OBSERVED", "NOT_CHECKED"
    try:
        with open(os.path.join(project_root, path), encoding="utf-8") as source:
            json.load(source)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return "INVALID", "INVALID_JSON"
    return "OBSERVED", "VALID_JSON"


def _profile_path(store_root: str, snapshot_id: str) -> str:
    return os.path.join(store_root, "state", "environment", f"{snapshot_id}.json")


def create(project_root: str, store_root: str) -> dict:
    """记录环境画像并引用 Reality 的同次源码/配置快照。"""
    snapshot_ref = snapshots.create(project_root, store_root)
    snapshot = persistence.read_json(snapshot_ref["path"])
    artifacts = []
    for item in snapshot["instructions"]:
        kind, scope = _classify(item["path"])
        status, validation = _validate_artifact(snapshot["repo_root"], item["path"], kind)
        artifacts.append({
            "path": item["path"], "sha256": item["sha256"],
            "kind": kind, "scope": scope, "status": status,
            "static_validation": validation,
        })
    counts = Counter(item["kind"] for item in artifacts)
    validation_counts = Counter(item["static_validation"] for item in artifacts)
    profile = {
        "schema": SCHEMA,
        "snapshot_id": snapshot["snapshot_id"],
        "project_root": snapshot["repo_root"],
        "source_revision": snapshot["git_head"],
        "observed_at": now(),
        "status": "DISCOVERED",
        "artifacts": artifacts,
        "capability_counts": dict(sorted(counts.items())),
        "static_validation_counts": dict(sorted(validation_counts.items())),
        # 运行时是否加载只能由真实会话取证（`environment attest`），⛔ 不从快照推断
        "runtime_validation": runtime_attestation.current(snapshot["repo_root"], store_root),
        "source_snapshot": snapshot_ref["path"],
    }
    path = _profile_path(store_root, profile["snapshot_id"])
    persistence.atomic_write_json(path, profile)
    return {"profile": profile, "path": path}


def load(store_root: str, snapshot_id: str) -> dict:
    if not isinstance(snapshot_id, str) or not re.fullmatch(r"REAL-[0-9a-f]{16}", snapshot_id):
        raise AgentOSError(f"环境画像 id 格式无效：{snapshot_id!r}")
    path = _profile_path(store_root, snapshot_id)
    try:
        profile = persistence.read_json(path)
    except (AgentOSError, json.JSONDecodeError, OSError) as exc:
        raise AgentOSError(f"环境画像不存在或无法读取：{path}；请先运行 `agentos environment audit`") from exc
    if not isinstance(profile, dict) or profile.get("schema") != SCHEMA:
        raise AgentOSError(f"环境画像格式不受支持：{path}")
    return profile


def verify(store_root: str, snapshot_id: str) -> dict:
    """Compare observed instruction hashes with current files; never claims runtime effect."""
    profile = load(store_root, snapshot_id)
    if not isinstance(profile.get("project_root"), str):
        raise AgentOSError("环境画像缺少有效 project_root")
    artifacts = profile.get("artifacts", ())
    if not isinstance(artifacts, list):
        raise AgentOSError("环境画像 artifacts 格式无效")
    project_root = os.path.realpath(profile["project_root"])
    current_paths = set(snapshots.instruction_paths(project_root, include_unsafe=True))
    checks = []
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise AgentOSError("环境画像包含无效 artifact")
        relative = artifact.get("path", "")
        expected = artifact.get("sha256", "")
        if (not isinstance(relative, str) or not relative or os.path.isabs(relative)
                or ".." in relative.split("/") or not isinstance(expected, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected)):
            raise AgentOSError(f"环境画像含无效路径或 SHA-256：{relative!r}")
        path = os.path.join(project_root, relative)
        components = relative.split("/")
        current = project_root
        unsafe = False
        for component in components:
            current = os.path.join(current, component)
            unsafe = unsafe or os.path.islink(current)
        if unsafe:
            state, actual = "UNSAFE", ""
        elif not os.path.isfile(path):
            state, actual = "MISSING", ""
        else:
            resolved = os.path.realpath(path)
            try:
                inside_project = os.path.commonpath((project_root, resolved)) == project_root
            except ValueError:
                inside_project = False
            if not inside_project:
                raise AgentOSError(f"环境画像路径越出项目根：{relative!r}")
            digest = hashlib.sha256()
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            actual = digest.hexdigest()
            state = "CURRENT" if actual == expected else "CHANGED"
            if state == "CURRENT" and artifact.get("status") == "INVALID":
                state = "INVALID"
        checks.append({"path": relative, "status": state,
                       "expected_sha256": artifact.get("sha256", ""),
                       "actual_sha256": actual})
    observed_paths = {row["path"] for row in checks}
    for relative in sorted(current_paths - observed_paths):
        path = os.path.join(project_root, relative)
        if os.path.islink(path):
            state, actual = "UNSAFE", ""
        else:
            digest = hashlib.sha256()
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            state, actual = "ADDED", digest.hexdigest()
        checks.append({"path": relative, "status": state,
                       "expected_sha256": "", "actual_sha256": actual})
    if not checks:
        status = "NO_OBSERVED_ARTIFACTS"
    else:
        status = "CURRENT" if all(row["status"] == "CURRENT" for row in checks) else "REVALIDATION_REQUIRED"
    return {"snapshot_id": snapshot_id, "status": status, "checks": checks,
            "runtime_validation": profile.get("runtime_validation", {"status": "UNKNOWN"})}
