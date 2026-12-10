"""回滚：**把上一次部署还原**，并保留为什么回滚。

⭐ 与 `installer` 共用同一份 deployed 清单（⛔ 不回滚「磁盘上看起来像我们的」文件）。
- **只回滚 `status == "DEPLOYED"` 的记录**；冲突尝试与已回滚记录没有可还原的变更，
  具名拒绝（⛔ 不「成功」空转并返回 `restored=[]`）；
- 有备份 ⇒ 还原备份；没有备份且记录说原文件不存在 ⇒ 删除该文件；
- `origin == "pre-existing"` 的文件不是部署写的 ⇒ 不删也不还原（列入 `untouched`）；
- 幂等重部署会沿用上一次部署的回滚归属（`backup_build_id`），因此回滚不会失联；
- deployed 记录**不删**，改写状态并追加历史（划去不删）。
- 执行中任一步失败时，使用回滚前快照补偿；补偿不完整会具名报错并保留快照目录。
"""
from __future__ import annotations

import os
import shutil
import tempfile

from AgentOS.core import persistence
from AgentOS.core.identity import now
from AgentOS.environment.deployment import installer


def _safe_build_id(value) -> str:
    if (not isinstance(value, str) or not value or value in (".", "..")
            or os.path.basename(value) != value or "/" in value or "\\" in value):
        raise ValueError(f"部署记录的备份 build id 无效：{value!r}；拒绝回滚")
    return value


def rollback(project_root: str, store_root: str = "", *, reason: str = "",
             by: str = "") -> dict:
    record = installer.last_deployment(store_root)
    if not record:
        raise ValueError("没有可回滚的部署记录")
    status = record.get("status")
    if status != "DEPLOYED":
        raise ValueError(
            f"最近一次部署记录状态为 {status!r}（build {record.get('build_id')}），"
            "只有 DEPLOYED 记录可回滚；冲突尝试与已回滚记录都没有可还原的变更")
    project_root = os.path.realpath(os.path.abspath(project_root))
    record_root = os.path.realpath(os.path.abspath(record.get("project_root", "")))
    if project_root != record_root:
        raise ValueError(f"部署记录属于其他项目：{record_root}（请求回滚 {project_root}）")

    environment_root = os.path.join(persistence.store_root(store_root), "environment")
    legacy_record = "tracked" not in record
    rows = record.get("deployed") if legacy_record else record.get("tracked")
    if not isinstance(rows, list):
        raise ValueError(
            f"部署记录的{'deployed（旧格式）' if legacy_record else 'tracked'}字段无效；"
            "拒绝回滚")
    if not rows:
        raise ValueError("部署记录没有可还原的变更；拒绝空转回滚")
    paths, untouched, seen = [], [], set()
    for row in rows:
        relative = row.get("path") if isinstance(row, dict) else None
        if (not isinstance(relative, str) or not relative or os.path.isabs(relative)
                or os.path.normpath(relative).startswith("..") or relative in seen):
            raise ValueError(f"部署记录包含无效或重复路径：{relative!r}；拒绝回滚")
        seen.add(relative)
        target = os.path.abspath(os.path.join(project_root, relative))
        if (os.path.commonpath((project_root, target)) != project_root
                or os.path.realpath(target) != target):
            raise ValueError(f"部署记录路径越界或包含符号链接：{relative}；拒绝回滚")
        if os.path.lexists(target) and not os.path.isfile(target):
            raise ValueError(f"回滚目标不是普通文件：{target}；拒绝回滚")
        origin = row.get("origin")
        if origin not in (None, "deployed", "carried", "pre-existing"):
            raise ValueError(f"部署记录的 origin 无效：{origin!r}；拒绝回滚")
        if origin == "pre-existing":
            # 这个文件从未被部署写入 ⇒ 回滚既不得删除也不得还原它。
            untouched.append(relative)
            continue
        backup_root = os.path.realpath(os.path.abspath(os.path.join(
            environment_root, "backups",
            _safe_build_id(row.get("backup_build_id") or record.get("build_id")))))
        backup = os.path.abspath(os.path.join(backup_root, relative))
        if (os.path.commonpath((backup_root, backup)) != backup_root
                or os.path.realpath(backup) != backup):
            raise ValueError(f"部署记录路径越界或包含符号链接：{relative}；拒绝回滚")
        had_original = row.get("had_original")
        if not isinstance(had_original, bool):
            if not legacy_record:
                raise ValueError(f"部署记录无法证明 {relative} 是否原已存在；拒绝回滚")
            if not os.path.isfile(backup):
                raise ValueError(f"旧部署记录无法证明 {relative} 是否原已存在；拒绝回滚")
            had_original = True
        if had_original and not os.path.isfile(backup):
            raise ValueError(f"原文件备份缺失：{backup}；拒绝删除目标文件")
        paths.append((relative, target, backup, had_original))

    os.makedirs(environment_root, exist_ok=True)
    snapshot_root = tempfile.mkdtemp(prefix=f".rollback-{record['build_id']}-",
                                    dir=environment_root)
    snapshot_changes = []
    try:
        for relative, target, _backup, _had_original in paths:
            if os.path.isfile(target):
                snapshot = os.path.join(snapshot_root, relative)
                os.makedirs(os.path.dirname(snapshot), exist_ok=True)
                shutil.copy2(target, snapshot)
            else:
                snapshot = None
            snapshot_changes.append((target, snapshot))

        restored, removed, missing = [], [], []
        for relative, target, backup, had_original in paths:
            if had_original:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(backup, target)
                restored.append(relative)
            elif os.path.isfile(target):
                os.remove(target)
                removed.append(relative)
            else:
                missing.append(relative)
        history = list(record.get("history") or ())
        history.append({"at": now(), "event": "rolled-back", "by": by, "reason": reason,
                        "restored": len(restored), "removed": len(removed)})
        record.update({"status": "ROLLED_BACK", "history": history,
                       "rolled_back_at": now(), "rolled_back_reason": reason})
        persistence.atomic_write_json(installer._deployed_path(store_root), record)
    except Exception as exc:
        failures = installer._restore_changes(snapshot_changes)
        if failures:
            detail = (installer._failure_message("回滚", exc, failures)
                      + f"；回滚前快照保留于 {snapshot_root}")
        else:
            shutil.rmtree(snapshot_root, ignore_errors=True)
            detail = installer._failure_message("回滚", exc, [])
        raise RuntimeError(detail) from exc
    shutil.rmtree(snapshot_root, ignore_errors=True)
    return {"status": "ROLLED_BACK", "build_id": record["build_id"],
            "restored": restored, "removed": removed, "missing": missing,
            "untouched": untouched,
            "note": "已删除部署记录里的新建文件；备份仍留在 backups/ 供审计"}
