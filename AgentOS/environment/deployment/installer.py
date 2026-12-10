"""部署：**把 staging 产物装进项目**，连同备份与可回滚清单。

⭐ 用户设计 §8：`environment deploy` 是显式动作，⛔ 不是编译的副作用。
规则：
1. 目标文件已存在且内容不同 ⇒ 默认**拒绝**（`--force` 才覆盖）——否则会静默吃掉别人的改动；
2. 覆盖前先备份到 `.agentos/environment/backups/<build_id>/`；
3. `merge_required`（`settings.json` 这类活配置）**不自动写入**，只报「需显式合并」；
4. 部署清单落盘，`rollback` 与 `drift` 只认它。

⛔ 只写编译产物路径；不会去改任何未在 manifest 中登记的文件。
"""
from __future__ import annotations

import os
import shutil
import tempfile

from AgentOS.core import persistence
from AgentOS.core.identity import now
from AgentOS.environment.compilation import manifest_builder

SCHEMA = "agentos.environment-deploy/2"


def _restore_changes(changed) -> list[str]:
    failures = []
    for target, backup in reversed(changed):
        try:
            if backup:
                shutil.copy2(backup, target)
            elif os.path.isfile(target):
                os.remove(target)
        except Exception as exc:
            failures.append(f"{target}: {exc}")
    return failures


def _failure_message(action: str, exc: Exception, failures: list[str]) -> str:
    if failures:
        return f"{action}失败；补偿还原不完整：{'；'.join(failures)}（原始错误：{exc}）"
    return f"{action}失败，已还原本次文件变更：{exc}"


def _build_dir(store_root: str, build_id: str) -> str:
    return os.path.join(persistence.store_root(store_root), "environment", "builds", build_id)


def _deployed_path(store_root: str) -> str:
    directory = os.path.join(persistence.store_root(store_root), "environment")
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, "deployed.json")


def _attempt_path(store_root: str) -> str:
    """未成功（当前是 CONFLICTS）的部署尝试另存，⛔ 不覆盖最后一次成功部署记录。"""
    directory = os.path.join(persistence.store_root(store_root), "environment")
    os.makedirs(directory, exist_ok=True)
    return os.path.join(directory, "last-attempt.json")


def _check_target(project_root: str, relative: str, target: str, *, stage: str) -> None:
    """部署目标的包含性 / 符号链接 / 文件类型复检。任一项不满足都 fail-closed。

    预检之后目标可能被换成指向项目外的符号链接（TOCTOU）⇒ 写入前必须再查一次；
    写盘本身也走「临时文件 + os.replace」，⛔ 不跟随最终分量符号链接。
    """
    absolute = os.path.abspath(target)
    if os.path.commonpath([project_root, absolute]) != project_root:
        raise ValueError(f"部署目标路径越界（{stage}）：{relative}")
    if os.path.realpath(absolute) != absolute:
        raise ValueError(f"部署目标路径包含符号链接（{stage}）：{relative}")
    if os.path.lexists(absolute) and not os.path.isfile(absolute):
        raise ValueError(f"部署目标不是普通文件（{stage}）：{relative}")


def resolve_manifest(store_root: str, build_id_or_path: str) -> tuple[dict, str]:
    if os.path.isfile(build_id_or_path):
        return manifest_builder.load_manifest(build_id_or_path), os.path.dirname(
            os.path.abspath(build_id_or_path))
    staging = _build_dir(store_root, build_id_or_path)
    path = os.path.join(staging, "manifest.json")
    if not os.path.isfile(path):
        raise ValueError(f"找不到编译清单：{path}")
    return manifest_builder.load_manifest(path), staging


def _expected_row(row: dict) -> dict:
    return {"path": row["path"], "sha256": row["sha256"],
            "capability": row.get("capability"), "kind": row.get("kind")}


def deploy(build_id_or_path: str, project_root: str, store_root: str = "",
           *, force: bool = False, by: str = "") -> dict:
    manifest, staging = resolve_manifest(store_root, build_id_or_path)
    project_root = os.path.realpath(os.path.abspath(project_root))
    backup_root = os.path.join(persistence.store_root(store_root), "environment", "backups",
                               manifest["build_id"])
    conflicts, already_current = [], []
    for row in manifest["files"]:
        relative = row["path"]
        if os.path.isabs(relative) or os.path.normpath(relative).startswith(".."):
            raise ValueError(f"manifest 目标路径无效：{relative}")
        source = os.path.abspath(os.path.join(staging, relative))
        target = os.path.abspath(os.path.join(project_root, relative))
        if (os.path.commonpath([os.path.realpath(staging), os.path.realpath(source)])
                != os.path.realpath(staging)):
            raise ValueError(f"manifest source 路径越界：{relative}")
        _check_target(project_root, relative, target, stage="预检")
        if not os.path.isfile(source):
            raise ValueError(f"编译产物缺失：{source}（manifest 与 staging 不一致）")
        if manifest_builder.sha256_file(source) != row["sha256"]:
            raise ValueError(f"编译产物被改动：{relative} ⇒ 重新编译（⛔ 不用手改产物）")
        if os.path.isfile(target):
            current = manifest_builder.sha256_file(target)
            if current == row["sha256"]:
                already_current.append({"path": relative, "reason": "already-current"})
            elif not force:
                conflicts.append({"path": relative, "current_sha256": current,
                                  "incoming_sha256": row["sha256"]})
    if conflicts:
        # ⛔ 冲突尝试不写 deployed.json：否则最后一次成功部署记录被空记录覆盖，
        # rollback 随后会「成功」空转并报 restored=[]。尝试记录单独落 last-attempt.json。
        attempt = {"schema": SCHEMA, "build_id": manifest["build_id"],
                   "target": manifest["target"], "project_root": project_root,
                   "source_revision": manifest["source_revision"],
                   "tracked": [_expected_row(row) for row in manifest["files"]],
                   "changed": [], "deployed": [],
                   "skipped": already_current, "conflicts": conflicts,
                   "merge_required": manifest.get("merge_required") or [],
                   "attempted_at": now(), "deployed_by": by, "status": "CONFLICTS"}
        persistence.atomic_write_json(_attempt_path(store_root), attempt)
        return {"schema": SCHEMA, "build_id": manifest["build_id"],
                "status": "CONFLICTS", "deployed": 0, "changed": 0,
                "tracked": len(manifest["files"]), "skipped": len(already_current),
                "conflicts": conflicts, "merge_required": attempt["merge_required"],
                "attempt_record": _attempt_path(store_root),
                "next": "解除冲突（人工核对或 --force）后重跑；被拒尝试见 attempt_record"}

    previous = last_deployment(store_root)
    previous_rows = {}
    if (previous and previous.get("status") == "DEPLOYED"
            and previous.get("project_root") == project_root):
        inherited = (previous.get("tracked") if "tracked" in previous
                     else previous.get("deployed")) or ()
        for row in inherited:
            if isinstance(row, dict) and isinstance(row.get("path"), str):
                previous_rows[row["path"]] = row

    deployed, skipped, written_paths, restore_steps = [], [], {}, []
    try:
        for row in manifest["files"]:
            relative = row["path"]
            source = os.path.abspath(os.path.join(staging, relative))
            target = os.path.abspath(os.path.join(project_root, relative))
            _check_target(project_root, relative, target, stage="写入前")
            if os.path.isfile(target) and manifest_builder.sha256_file(target) == row["sha256"]:
                skipped.append({"path": relative, "reason": "already-current"})
                continue
            had_original = os.path.isfile(target)
            backup = os.path.join(backup_root, relative) if had_original else None
            if backup:
                os.makedirs(os.path.dirname(backup), exist_ok=True)
                shutil.copy2(target, backup)
            restore_steps.append((target, backup))
            written_paths[relative] = had_original
            directory = os.path.dirname(target)
            os.makedirs(directory, exist_ok=True)
            handle, temporary = tempfile.mkstemp(dir=directory, prefix=".agentos-deploy-",
                                                suffix=".tmp")
            os.close(handle)
            try:
                shutil.copy2(source, temporary)
                if manifest_builder.sha256_file(temporary) != row["sha256"]:
                    raise ValueError(f"部署后哈希不一致：{relative}")
                # 预检之后目标可能被换成符号链接 ⇒ 落盘前再复检一次；os.replace
                # 替换目录项本身，⛔ 不跟随最终分量符号链接。
                _check_target(project_root, relative, target, stage="写入前")
                os.replace(temporary, target)
            finally:
                if os.path.lexists(temporary):
                    os.remove(temporary)
            if manifest_builder.sha256_file(target) != row["sha256"]:
                raise ValueError(f"部署后哈希不一致：{relative}")
            deployed.append({"path": relative, "sha256": row["sha256"],
                             "capability": row.get("capability"), "kind": row.get("kind"),
                             "had_original": had_original})
    except ValueError as exc:
        # 安全复检失败属于「拒绝执行」，不是部分写入故障：补偿后仍按 ValueError 报。
        failures = _restore_changes(restore_steps)
        if failures:
            raise RuntimeError(_failure_message("部署", exc, failures)) from exc
        raise
    except Exception as exc:
        failures = _restore_changes(restore_steps)
        raise RuntimeError(_failure_message("部署", exc, failures)) from exc

    # tracked = 清单全集（drift 比对集）；changed = 本轮真正写入/备份的文件。
    # 已当前而跳过的文件沿用上一次部署的回滚归属，否则 rollback 会在幂等重部署后失联。
    tracked = []
    for row in manifest["files"]:
        relative = row["path"]
        entry = _expected_row(row)
        if relative in written_paths:
            entry.update({"origin": "deployed", "had_original": written_paths[relative],
                          "backup_build_id": manifest["build_id"]})
        else:
            carried = previous_rows.get(relative) or {}
            origin = carried.get("origin")
            if origin == "pre-existing":
                entry["origin"] = "pre-existing"
            elif (origin in ("deployed", "carried")
                  and isinstance(carried.get("had_original"), bool)):
                entry.update({"origin": origin,
                              "had_original": carried["had_original"],
                              "backup_build_id": (carried.get("backup_build_id")
                                                  or previous.get("build_id"))})
            elif isinstance(carried.get("had_original"), bool):
                # 旧记录（无 tracked/origin）：其 deployed 行就是上次部署写入的文件。
                entry.update({"origin": "carried",
                              "had_original": carried["had_original"],
                              "backup_build_id": previous.get("build_id")})
            else:
                # 无法证明这个文件由部署写入 ⇒ 回滚既不得删除也不得还原它。
                entry["origin"] = "pre-existing"
        tracked.append(entry)

    record = {"schema": SCHEMA, "build_id": manifest["build_id"],
              "target": manifest["target"], "project_root": project_root,
              "source_revision": manifest["source_revision"],
              "tracked": tracked, "changed": deployed,
              "deployed": tracked, "skipped": skipped, "conflicts": [],
              "merge_required": manifest.get("merge_required") or [],
              "deployed_at": now(), "deployed_by": by, "status": "DEPLOYED"}
    try:
        persistence.atomic_write_json(_deployed_path(store_root), record)
    except Exception as exc:
        failures = _restore_changes(restore_steps)
        raise RuntimeError(_failure_message("部署清单写入", exc, failures)) from exc
    return {"schema": SCHEMA, "build_id": manifest["build_id"], "status": "DEPLOYED",
            "deployed": len(deployed), "changed": len(deployed),
            "tracked": len(tracked), "skipped": len(skipped),
            "conflicts": [],
            "merge_required": record["merge_required"],
            "next": "environment drift / validate 复核；settings 合并需显式完成"}


def last_deployment(store_root: str) -> dict | None:
    path = _deployed_path(store_root)
    if not os.path.isfile(path):
        return None
    return persistence.read_json(path)


def last_attempt(store_root: str) -> dict | None:
    """最近一次被拒绝的部署尝试（CONFLICTS）；成功部署不会改写它。"""
    path = _attempt_path(store_root)
    if not os.path.isfile(path):
        return None
    return persistence.read_json(path)
