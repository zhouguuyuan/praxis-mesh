"""知识来源登记：**原始材料 → 内容寻址 blob → 可复核的追溯关系**。

⭐ 用户设计 §3.6：`knowledge/` 不是向量库，它要覆盖「原始信息 → 知识提取 → 检索 → 上下文装配」。
本模块只负责第一段：把来源按内容哈希登记下来，⛔ 不做语义理解、⛔ 不把登记当成批准。

边界：
- 内容寻址（`SRC-<sha 前 12 位>`）⇒ 同内容重复登记是幂等的，不同内容不可能撞同一个 id；
- 原文写入 `.agentos/knowledge/blobs/<sha256>`，记录里只留指针 ⇒ 登记表不会膨胀成正文库；
- `status` 现读路径哈希：文件被改过 ⇒ `STALE`，⛔ 不沿用旧哈希冒充当前内容。
"""
from __future__ import annotations

import hashlib
import os

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now, require_text
from AgentOS.reality import workspace

SCHEMA = "agentos.knowledge-source/1"
KINDS = ("DOCUMENT", "CONVERSATION", "CODE", "REPORT", "DECISION", "USER_INSTRUCTION")
MAX_BYTES = 8 * 1024 * 1024


def _dir(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "knowledge", "sources")
    os.makedirs(path, exist_ok=True)
    return path


def _blob_dir(root: str) -> str:
    path = os.path.join(persistence.store_root(root), "knowledge", "blobs")
    os.makedirs(path, exist_ok=True)
    return path


def _path(root: str, source_id: str) -> str:
    return os.path.join(_dir(root), f"{source_id}.json")


def _load_payload(*, path: str, text: str) -> tuple[bytes, str]:
    if bool(path) == bool(text):
        raise AgentOSError("来源必须且只能给其中一个：--path（文件）或 --text（内联文本）")
    if path:
        full = os.path.abspath(path)
        if not os.path.isfile(full):
            raise AgentOSError(f"来源文件不存在：{path}")
        if os.path.getsize(full) > MAX_BYTES:
            raise AgentOSError(f"来源文件超过 {MAX_BYTES} 字节上限：{path}")
        with open(full, "rb") as handle:
            return handle.read(), full
    data = text.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise AgentOSError(f"内联文本超过 {MAX_BYTES} 字节上限")
    return data, ""


def register(*, origin: str, kind: str, path: str = "", text: str = "", root: str = "",
             repo_root: str = "", by: str = "") -> dict:
    origin = require_text(origin, "--origin")
    if kind not in KINDS:
        raise AgentOSError(f"来源种类 {kind!r} 不在闭集 {KINDS}")
    data, full = _load_payload(path=path, text=text)
    digest = hashlib.sha256(data).hexdigest()
    source_id = f"SRC-{digest[:12]}"
    blob = os.path.join(_blob_dir(root), digest)
    record_path = _path(root, source_id)
    if not os.path.isfile(blob):
        with open(blob, "wb") as handle:
            handle.write(data)
    existing = persistence.read_json(record_path) if os.path.isfile(record_path) else None
    if existing is not None:
        if existing.get("sha256") != digest:
            raise AgentOSError(f"{source_id} 已登记但内容哈希不符 ⇒ 拒绝覆盖")
        return {**existing, "existing": True}
    record = {
        "schema": SCHEMA, "source_id": source_id, "kind": kind, "origin": origin,
        "path": full, "blob": blob, "sha256": digest, "bytes": len(data),
        "source_revision": workspace.revision(repo_root or persistence.REPO_ROOT),
        "observed_at": now(), "registered_by": by, "existing": False,
    }
    persistence.atomic_write_json(record_path, record)
    return record


def get(source_id: str, root: str = "") -> dict:
    source_id = require_text(source_id, "source_id")
    path = _path(root, source_id)
    if not os.path.isfile(path):
        raise AgentOSError(f"知识来源未登记：{source_id}")
    return persistence.read_json(path)


def list_sources(root: str = "") -> list[dict]:
    return [persistence.read_json(os.path.join(_dir(root), name))
            for name in sorted(os.listdir(_dir(root))) if name.endswith(".json")]


def _blob_digest(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def status(root: str, source_id: str) -> dict:
    """现读来源是否仍等于登记时的内容。⛔ 读不到就报不可测量，不报 CURRENT。"""
    record = get(source_id, root)
    blob = record.get("blob", "")
    if not os.path.isfile(blob):
        return {"source_id": source_id, "status": "BLOB_MISSING",
                "detail": "内容寻址 blob 缺失 ⇒ 无法重放原文"}
    # ⭐ 内联来源（无外部路径）同样必须可证伪：blob 被改写时 `CURRENT` 不能永远为真。
    actual = _blob_digest(blob)
    if actual != record.get("sha256"):
        return {"source_id": source_id, "status": "BLOB_CORRUPT", "actual_sha256": actual,
                "detail": "blob 内容与登记哈希不符 ⇒ 原文已被改写，⛔ 不得当作证据引用"}
    if not record.get("path"):
        return {"source_id": source_id, "status": "CURRENT", "detail": "内联来源无外部路径可漂移"}
    if not os.path.isfile(record["path"]):
        return {"source_id": source_id, "status": "MISSING", "detail": "登记的文件已不存在"}
    actual = _blob_digest(record["path"])
    if actual != record["sha256"]:
        return {"source_id": source_id, "status": "STALE", "actual_sha256": actual,
                "detail": "文件内容已变 ⇒ 旧登记不再代表当前来源"}
    return {"source_id": source_id, "status": "CURRENT", "detail": ""}


def read_text(source_id: str, root: str = "", *, limit: int = 0) -> str:
    """读回登记时的原文（内容寻址），可截断；⛔ 不读外部路径（那会绕过哈希）。"""
    record = get(source_id, root)
    blob = record.get("blob", "")
    if not os.path.isfile(blob):
        raise AgentOSError(f"{source_id} 的 blob 缺失 ⇒ 原文不可重放")
    with open(blob, "rb") as handle:
        data = handle.read()
    if hashlib.sha256(data).hexdigest() != record.get("sha256"):
        raise AgentOSError(
            f"{source_id} 的 blob 内容与登记哈希不符（BLOB_CORRUPT）⇒ ⛔ 不得把改写后的文本"
            "当原文引用；用 `api knowledge-status` 复核并重新登记该来源")
    return data[:limit or None].decode("utf-8", "replace")
