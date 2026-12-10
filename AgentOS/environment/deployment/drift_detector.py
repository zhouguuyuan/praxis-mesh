"""漂移检测：部署之后**项目里的产物还是不是当初那份**。

⭐ 与 `environment/profile.py::verify` 的分工：
- `profile.verify` 看的是**指令文件快照**（全量发现，包含别人新增的文件）；
- 本模块看的是**部署清单**（只回答「我部署的那些文件有没有被改/被删」）。

两件事都必须有，但 ⛔ 不能互相替代：只查清单会漏掉新增的野配置，只查快照无法回答
「这份配置是谁部署的」。

比对集是记录的 `tracked`（清单全集）；⛔ 不用 `changed`（本轮写入）——幂等重部署的
`changed` 为空，用它会把「没有可比对项」误判成 `CURRENT`（假绿）。

逐项状态闭集：`CURRENT / CHANGED / MISSING / UNSAFE`
（`UNSAFE` = 目标是符号链接或非普通文件，⛔ 不跟随链接去比对内容）。
整体状态闭集：`CURRENT / DRIFT / NOTHING_TO_COMPARE / LEGACY_UNTRACKED /
NOT_DEPLOYED / UNKNOWN`，或部署记录自身状态（`CONFLICTS` / `ROLLED_BACK` 等）。
只有「比对集非空、全部 CURRENT，且记录是带 `tracked` 的新格式」才是 `CURRENT`；
旧记录缺 `tracked` 时最多给 `LEGACY_UNTRACKED`（非绿），空比对集给
`NOTHING_TO_COMPARE`（非绿）。
"""
from __future__ import annotations

import os

from AgentOS.environment.compilation import manifest_builder
from AgentOS.environment.deployment import installer

SCHEMA = "agentos.environment-drift/1"
CHECK_STATES = ("CURRENT", "CHANGED", "MISSING", "UNSAFE")


def _target_state(project_root: str, relative: str, expected_sha256: str) -> tuple[str, str]:
    target = os.path.abspath(os.path.join(project_root, relative))
    if os.path.commonpath([project_root, target]) != project_root:
        raise ValueError(f"部署记录路径越界：{relative}")
    if not os.path.lexists(target):
        return "MISSING", ""
    # ⛔ 不跟随符号链接：同内容链接也算 UNSAFE，链接可能指向项目外。
    if os.path.islink(target) or os.path.realpath(target) != target:
        return "UNSAFE", ""
    if not os.path.isfile(target):
        return "UNSAFE", ""
    actual = manifest_builder.sha256_file(target)
    return ("CURRENT" if actual == expected_sha256 else "CHANGED"), actual


def detect(project_root: str, store_root: str = "") -> dict:
    record = installer.last_deployment(store_root)
    if not record:
        return {"schema": SCHEMA, "status": "NOT_DEPLOYED", "checks": [],
                "reason": "还没有任何 AgentOS 部署记录"}
    if record.get("status") != "DEPLOYED":
        return {"schema": SCHEMA, "status": record.get("status") or "UNKNOWN",
                "build_id": record.get("build_id"), "checks": [],
                "reason": "最近一次成功部署记录不是 DEPLOYED（冲突尝试另存 last-attempt）"}
    project_root = os.path.realpath(os.path.abspath(project_root))

    legacy = "tracked" not in record
    rows = record.get("tracked") if not legacy else record.get("deployed")
    if not isinstance(rows, list):
        raise ValueError(f"部署记录的{'deployed（旧格式）' if legacy else 'tracked'}字段无效")
    if not rows:
        return {"schema": SCHEMA, "build_id": record.get("build_id"),
                "status": "NOTHING_TO_COMPARE", "checks": [], "drifted": [],
                "merge_required": record.get("merge_required") or [],
                "reason": "部署记录的比对集为空 ⇒ ⛔ 不得判 CURRENT",
                "next": "重新 build/deploy 以写入 tracked 比对集"}

    checks = []
    for row in rows:
        relative = row["path"]
        state, actual = _target_state(project_root, relative, row["sha256"])
        checks.append({"path": relative, "status": state,
                       "expected_sha256": row["sha256"], "actual_sha256": actual})
    drifted = [row for row in checks if row["status"] != "CURRENT"]
    if drifted:
        status = "DRIFT"
    elif legacy:
        # 旧记录的比对集只是当初写入过的文件（可能缺项）⇒ 只能证明「没看到漂移」。
        status = "LEGACY_UNTRACKED"
    else:
        status = "CURRENT"
    return {"schema": SCHEMA,
            "build_id": record.get("build_id"),
            "status": status,
            "checks": checks,
            "drifted": drifted,
            "tracked_count": len(checks),
            "legacy_record": legacy,
            "merge_required": record.get("merge_required") or [],
            "next": ("无漂移" if status == "CURRENT" else
                     "重新 deploy 升级为带 tracked 的记录后再判漂移" if status == "LEGACY_UNTRACKED"
                     else "回滚（environment rollback）或重新编译部署；⛔ 不要手改部署产物"),
            "boundary": "只比对部署清单里的文件；新增的野配置由 environment audit/verify 发现。"}
