"""知识变更引用验证与单文件 CAS；项目权威与任务结果仍留在原宿主。"""
from __future__ import annotations

import fcntl
import hashlib
import os
import re
import stat
import tempfile
from datetime import datetime
from pathlib import Path

from AgentOS.knowledge.project import (
    lookup_project_knowledge,
    reference_path,
    reference_state,
)

from AgentOS.core.errors import AgentOSError
from AgentOS.integrations.start import registry_reader

MAX_CHANGES = 32
MAX_DOCUMENT_BYTES = 1024 * 1024


def _read_document(path: Path) -> bytes:
    with path.open("rb") as handle:
        raw = handle.read(MAX_DOCUMENT_BYTES + 1)
    if len(raw) > MAX_DOCUMENT_BYTES:
        raise AgentOSError("文档超过单文件回写的 1 MiB 预算；使用定向 Git 修改/合并")
    return raw


def document_revision(repo_root: str | Path, target_ref: str) -> str:
    """只对即将更新的目标文件生成 CAS revision，不扫描全仓。"""
    path = reference_path(repo_root, target_ref)
    return hashlib.sha256(_read_document(path)).hexdigest()


def validate_delta_metadata(change: dict) -> None:
    """可选知识增量字段也需要校验；旧 TaskResult 无这些字段仍可消费。"""
    for key in ("statement", "source_task_ref"):
        if key in change and (not isinstance(change[key], str) or not change[key].strip()
                              or len(change[key].encode("utf-8")) > 16384):
            raise AgentOSError(f"{key} 必须是非空且至多16 KiB的字符串")
    for key in ("expected_revision", "result_revision"):
        if key in change and (not isinstance(change[key], str) or not
                              re.fullmatch(r"[a-f0-9]{64}", change[key])):
            raise AgentOSError(f"{key} 必须是实际文档的64位revision")
    dates = {}
    for key in ("recorded_at", "valid_from", "valid_to"):
        value = change.get(key)
        if value is None and key != "recorded_at":
            continue
        if key not in change:
            continue
        if not isinstance(value, str):
            raise AgentOSError(f"{key} 必须是带时区的ISO-8601时间")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise AgentOSError(f"{key} 时间无效") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise AgentOSError(f"{key} 时间必须带时区")
        dates[key] = parsed
    if dates.get("valid_from") and dates.get("valid_to") and dates["valid_from"] > dates["valid_to"]:
        raise AgentOSError("valid_from 不得晚于 valid_to")


def validate_changes(repo_root: str | Path, changes: list[dict] | None) -> dict:
    """验证实际引用；声明 UPDATE 不证明文档已经更新或科学结论已采用。"""
    if changes is None:
        return {"status": "UNKNOWN", "changes": [],
                "problems": [{"kind": "NOT_DECLARED"}], "content_verified": False}
    if not isinstance(changes, list) or len(changes) > MAX_CHANGES:
        raise AgentOSError(f"knowledge_changes 必须是至多 {MAX_CHANGES} 项的数组")
    if not changes:
        return {"status": "NO_DURABLE_CHANGE", "changes": [], "problems": [],
                "content_verified": False}
    rows, problems = [], []
    for change in changes:
        if not isinstance(change, dict):
            raise AgentOSError("knowledge_changes 条目必须是对象")
        required = ("subject_ref", "fact_type", "scope", "operation", "target_ref")
        if any(not isinstance(change.get(key), str) or not change[key].strip() for key in required):
            raise AgentOSError("knowledge_changes 缺少非空 subject_ref/fact_type/scope/operation/target_ref")
        if change["operation"] not in ("update", "reference", "unchanged"):
            raise AgentOSError("knowledge_changes.operation 必须是 update/reference/unchanged")
        validate_delta_metadata(change)
        evidence = change.get("evidence_refs", [])
        if not isinstance(evidence, list) or any(not isinstance(ref, str) or not ref.strip()
                                                 for ref in evidence):
            raise AgentOSError("knowledge_changes.evidence_refs 必须是非空字符串数组")
        knowledge = lookup_project_knowledge(repo_root, change["subject_ref"], change["scope"])
        row = {**change, "status": "UNVERIFIED", "content_verified": False,
               "reference": reference_state(repo_root, change["target_ref"])}
        local = []
        if not knowledge["subjects"]:
            local.append({"kind": "SUBJECT_UNRESOLVED", "ref": change["subject_ref"]})
        if knowledge["conflicts"]:
            local.extend(knowledge["conflicts"])
        authorities = [binding for binding in knowledge["authorities"]
                       if binding["fact_type"] == change["fact_type"]]
        if change["operation"] != "reference" and not any(
                binding["target_ref"] == change["target_ref"] for binding in authorities):
            local.append({"kind": "NOT_CURRENT_AUTHORITY", "ref": change["target_ref"]})
        if row["reference"]["status"] != "RESOLVED":
            local.append({"kind": "TARGET_UNRESOLVED", **row["reference"]})
        for ref in evidence:
            state = reference_state(repo_root, ref)
            if state["status"] != "RESOLVED":
                local.append({"kind": "EVIDENCE_UNRESOLVED", **state})
        if not local:
            row["status"] = "REFERENCES_VALID"
        row["problems"] = local
        problems.extend(local)
        rows.append(row)
    return {"status": "UNRESOLVED" if problems else "REFERENCES_VALID", "changes": rows,
            "problems": problems, "content_verified": False,
            "boundary": "引用可读不证明修改已发布、测试通过、研究采用或任务完成。"}


def _is_current_document(repo_root: str | Path, target_ref: str) -> bool:
    for block in registry_reader.blocks(str(repo_root)):
        metadata = block.get("knowledge") or {}
        if not isinstance(metadata, dict):
            continue
        bindings = metadata.get("bindings") or []
        if not isinstance(bindings, list) or not any(
                isinstance(binding, dict) and binding.get("target_ref") == target_ref
                for binding in bindings):
            continue
        knowledge = lookup_project_knowledge(repo_root, block["id"])
        if any(binding["target_ref"] == target_ref for binding in knowledge["authorities"]):
            return True
    return False


def update_document(repo_root: str | Path, target_ref: str, expected_revision: str,
                    old_string: str, new_string: str) -> dict:
    """锁内验证目标 revision 后原子替换；调用者另负责租约/集成权限。

    锁只串行化合作调用者，不能约束任意直接文件写入。原子替换隔离旧硬链接，
    不修改历史快照 inode。此接口不会接受符号链接或片段级写入。
    """
    root = Path(repo_root).resolve()
    path = reference_path(root, target_ref)
    raw_path = root / target_ref
    if "::" in target_ref or "#" in target_ref or raw_path != path:
        raise AgentOSError("文档更新只接受无符号链接的正式文件路径")
    if not _is_current_document(root, target_ref):
        raise AgentOSError(f"不是唯一现行文档权威：{target_ref}")
    if not isinstance(expected_revision, str) or len(expected_revision) != 64:
        raise AgentOSError("expected_revision 必须是目标文件的 document_revision")
    if not isinstance(old_string, str) or not old_string or not isinstance(new_string, str):
        raise AgentOSError("文档变更必须包含非空 old_string 和字符串 new_string")
    if old_string == new_string:
        raise AgentOSError("新旧文档内容相同；无需回写")
    if path.suffix.lower() not in (".md", ".txt"):
        raise AgentOSError("此回写接口只修改 Markdown/TXT 文档，不修改代码或机器配置")
    lock_path = path.with_name(path.name + ".knowledge.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if path.is_symlink() or not path.is_file() or raw_path.resolve() != path:
            raise AgentOSError("正式文档路径在更新前发生变化")
        if not _is_current_document(root, target_ref):
            raise AgentOSError("权威绑定在等待文档锁期间变化；重新解析后合并")
        raw = _read_document(path)
        revision = hashlib.sha256(raw).hexdigest()
        if revision != expected_revision:
            return {"status": "CONFLICT", "target_ref": target_ref,
                    "expected_revision": expected_revision, "current_revision": revision}
        text = raw.decode("utf-8")
        if text.count(old_string) != 1:
            raise AgentOSError("old_string 必须唯一匹配当前文档；重读后定向合并")
        updated = text.replace(old_string, new_string, 1).encode("utf-8")
        if len(updated) > MAX_DOCUMENT_BYTES:
            raise AgentOSError("回写后文档超过 1 MiB UTF-8 预算；使用定向 Git 修改/合并")
        temporary = None
        try:
            temp_fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
            with os.fdopen(temp_fd, "wb") as handle:
                handle.write(updated)
                os.fchmod(handle.fileno(), stat.S_IMODE(path.stat().st_mode))
                handle.flush()
                os.fsync(handle.fileno())
            if _read_document(path) != raw:
                return {"status": "CONFLICT", "target_ref": target_ref,
                        "detail": "未使用本接口的写入者修改了文档；保留当前内容"}
            os.replace(temporary, path)
            temporary = None
            directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if temporary is not None:
                os.unlink(temporary)
        return {"status": "UPDATED", "target_ref": target_ref, "previous_revision": revision,
                "current_revision": hashlib.sha256(updated).hexdigest(),
                "content_verified": True, "scope": "single_document"}
    finally:
        os.close(fd)
