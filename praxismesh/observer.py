"""减量观察者：周期读取项目地图与平台状态，只产出有上限的删减提案。

复用 AutomationService 的 interval job、Platform.scan 增量地图和 program 记录，不另建调度器、
扫描器或守护进程。观察者不删除源码、成果、任务或日志，不调用模型；提案由人或明确授权的
Agent 采纳。输入与结论未变时复用上次观察的 Task/Run，自身不制造记录增量。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath

from .core.models import TERMINAL_TASK
from .intelligence import _module_names

CALLBACK = "project_observer"
RUNTIME = "deterministic:" + CALLBACK
SCHEMA = "praxismesh.observer/1"
DEFAULTS = {"max_proposals": 10, "stale_after_days": 14, "min_duplicate_bytes": 256}
_BOUNDS = {"max_proposals": (1, 50), "stale_after_days": (1, 365), "min_duplicate_bytes": (1, 1 << 20)}
_CODE = {"python", "javascript", "typescript"}
_ENTRY_FILES = {"__init__.py", "__main__.py", "conftest.py", "setup.py", "manage.py"}
_REPORT_SCHEMA = """
CREATE TABLE IF NOT EXISTS observer_reports (
 workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id),
 task_id TEXT NOT NULL REFERENCES tasks(id), run_id TEXT NOT NULL REFERENCES runs(id),
 report_json TEXT NOT NULL, updated_at REAL NOT NULL
)
"""
_CLAIM_SCHEMA = """
CREATE TABLE IF NOT EXISTS observer_claims (
 workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id),
 task_id TEXT REFERENCES tasks(id), run_id TEXT REFERENCES runs(id),
 state TEXT NOT NULL, updated_at REAL NOT NULL
)
"""


def _ensure_report_table(api):
    tables = {row[0] for row in api.store.connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('observer_reports','observer_claims')")}
    if len(tables) != 2:
        with api.store.schema_transaction() as db:
            if "observer_reports" not in tables:
                db.execute(_REPORT_SCHEMA)
            if "observer_claims" not in tables:
                db.execute(_CLAIM_SCHEMA)


def config(values):
    if not isinstance(values, dict) or set(values) - set(DEFAULTS):
        raise ValueError("project_observer 仅接受 max_proposals、stale_after_days、min_duplicate_bytes")
    result = {**DEFAULTS, **values}
    for key, (low, high) in _BOUNDS.items():
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f"{key} 必须是 {low}–{high} 的整数")
    return result


def _duplicates(files, minimum):
    groups = {}
    for row in files:
        if row["revision"].startswith("content:") and row["size"] >= minimum:
            groups.setdefault(row["revision"], []).append(row)
    for rows in groups.values():
        if len(rows) > 1:
            paths = [row["path"] for row in rows]
            yield {"kind": "duplicate_files", "targets": paths, "confidence": "static_candidate",
                   "reclaim": {"files": len(rows) - 1, "bytes": rows[0]["size"] * (len(rows) - 1)},
                   "reason": f"{len(rows)} 个文件内容完全相同；路径用途和外部消费者未验证",
                   "action": "人工核查入口、测试、包路径和外部调用后再决定是否合并；观察者不删除"}


def _orphans(document, skip):
    files = document["physical"]["files"]
    imported = {edge["target_path"] for edge in document["semantic"]["dependencies"]}
    entries = document["operational"]["entries"]
    commands = " ".join(str(entry.get("command", "")) for entry in entries)
    scripted = {entry["target"].split(":")[0] for entry in entries if isinstance(entry.get("target"), str)}
    parsers = document["semantic"].get("language_parsers", {})
    for row in files:
        path = PurePosixPath(row["path"])
        if (row["language"] not in _CODE or parsers.get(row["language"], "unavailable") == "unavailable"
                or row["test"] or row["path"] in imported or row["path"] in skip
                or row["analysis"].get("status") not in {"analyzed"}
                or row["analysis"].get("entrypoint") or path.name in _ENTRY_FILES
                or path.stem in {"main", "index"} or ".config." in path.name or path.name.endswith(".d.ts")
                or row["path"] in commands or scripted & set(_module_names(row["path"]))):
            continue
        yield {"kind": "orphan_module", "targets": [row["path"]], "confidence": "static_candidate",
               "reclaim": {"files": 1, "bytes": row["size"]},
               "reason": "没有静态导入、入口或脚本引用；动态加载与外部调用未知",
               "action": "人工确认无动态或外部使用后再决定删除或并入；观察者不删除"}


def _task_contract(task):
    return (" ".join(task.goal.split()), task.context, tuple(task.constraints), tuple(task.acceptance),
            task.slice_id, task.owner_role_id)


def _tasks(tasks, now, stale_after):
    # 只观察 pending；awaiting_acceptance、blocked、unknown 可能包含合法成果或待人工决定。
    open_tasks = [task for task in tasks if task.status == "pending"]
    groups, seen = {}, set()
    for task in sorted(open_tasks, key=lambda task: task.created_at):
        groups.setdefault(_task_contract(task), []).append(task)
    for rows in groups.values():
        if len(rows) > 1:
            seen.update(task.id for task in rows)
            yield {"kind": "duplicate_task", "targets": [task.id for task in rows], "confidence": "exact",
                   "reclaim": {"tasks": len(rows) - 1}, "reason": f"{len(rows)} 个 pending 任务完整契约相同：{rows[0].goal[:80]}",
                   "action": f"人工确认后保留最早的 {rows[0].id}，再取消其余 pending 任务"}
    for task in open_tasks:
        if task.id not in seen and now - task.updated_at > stale_after:
            yield {"kind": "stale_task", "targets": [task.id], "confidence": "exact", "reclaim": {"tasks": 1},
                   "reason": f"pending 已 {int((now - task.updated_at) // 86400)} 天无变化：{task.goal[:80]}",
                   "action": "人工确认后验收、补充输入或取消；观察者不自动关闭"}


def _failing_jobs(db, workspace_id):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='automation_jobs'").fetchone():
        return
    for (job_id,) in db.execute("SELECT id FROM automation_jobs WHERE workspace_id=? AND enabled=1 ORDER BY id",
                                (workspace_id,)).fetchall():
        states = [row[0] for row in db.execute("SELECT state FROM automation_triggers WHERE job_id=? "
                                               "ORDER BY created_at DESC,id DESC LIMIT 3", (job_id,))]
        if len(states) == 3 and set(states) == {"failed"}:
            yield {"kind": "failing_job", "targets": [job_id], "confidence": "exact", "reclaim": {"jobs": 1},
                   "reason": "最近 3 次触发全部失败", "action": "停用该计划，修复原因后再启用"}


def _claim(api, workspace_id, now):
    _ensure_report_table(api)
    with api.store.transaction() as db:
        db.execute("INSERT OR IGNORE INTO observer_claims(workspace_id,state,updated_at) VALUES(?,?,?)",
                   (workspace_id, "ready", now))
        row = db.execute("SELECT task_id,run_id,state FROM observer_claims WHERE workspace_id=?", (workspace_id,)).fetchone()
        if row[2] != "ready":
            raise ValueError("观察者已有在途或失败 claim；不会并发或自动重放")
        task_id, run_id = row[0], row[1]
        if not task_id or not run_id:
            prior = db.execute("SELECT task_id,run_id FROM observer_reports WHERE workspace_id=?", (workspace_id,)).fetchone()
            if prior:
                task_id, run_id = prior[0], prior[1]
        db.execute("UPDATE observer_claims SET task_id=?,run_id=?,state='running',updated_at=? "
                   "WHERE workspace_id=? AND state='ready'", (task_id, run_id, now, workspace_id))
        return task_id, run_id


def _finish_claim(api, workspace_id, task_id, run_id, now, state="ready"):
    with api.store.transaction() as db:
        db.execute("UPDATE observer_claims SET task_id=?,run_id=?,state=?,updated_at=? WHERE workspace_id=?",
                   (task_id, run_id, state, now, workspace_id))


def previous(api, workspace_id):
    _ensure_report_table(api)
    row = api.store.connection.execute("SELECT task_id,run_id,report_json FROM observer_reports WHERE workspace_id=?",
                                      (workspace_id,)).fetchone()
    if row:
        return {"run_id": row[1], "task_id": row[0], "report": json.loads(row[2])}
    # 兼容在表加入前已经成功的首轮观察；首次新报告会收敛到单行状态。
    row = api.store.connection.execute("SELECT r.id,r.task_id,r.result_json FROM runs r JOIN tasks t ON t.id=r.task_id "
                     "WHERE t.workspace_id=? AND r.runtime=? AND r.status='succeeded' "
                     "ORDER BY r.created_at DESC,r.id DESC LIMIT 1", (workspace_id, RUNTIME)).fetchone()
    if not row:
        return None
    return {"run_id": row[0], "task_id": row[1], "report": json.loads(row[2]).get("output")}


def _save_report(api, workspace_id, task_id, run_id, report, now):
    _ensure_report_table(api)
    with api.store.transaction() as db:
        db.execute("INSERT INTO observer_reports(workspace_id,task_id,run_id,report_json,updated_at) VALUES(?,?,?,?,?) "
                   "ON CONFLICT(workspace_id) DO UPDATE SET task_id=excluded.task_id,run_id=excluded.run_id,"
                   "report_json=excluded.report_json,updated_at=excluded.updated_at",
                   (workspace_id, task_id, run_id, json.dumps(report, ensure_ascii=False), now))


def observe(api, workspace_id, options, now):
    """只读计算报告；唯一写入是 scan 维护的派生地图。"""
    document = api.scan(workspace_id)
    files = document["physical"]["files"]
    tasks = api.tasks.list(workspace_id)
    db = api.store.connection
    unknown = []
    inventory_complete = (document["status"] == "complete"
                          and document.get("discovery", {}).get("inventory_complete") is True)
    proposals = []
    if inventory_complete:
        proposals.extend(_duplicates(files, options["min_duplicate_bytes"]))
        duplicated = {path for proposal in proposals for path in proposal["targets"]}
        proposals.extend(_orphans(document, duplicated))
    else:
        unknown.append("地图为 partial 或清单不完整，未判断重复文件和孤立模块")
    proposals.extend(_tasks(tasks, now, options["stale_after_days"] * 86400))
    proposals.extend(_failing_jobs(db, workspace_id))
    proposals.sort(key=lambda item: (item["confidence"] != "exact", -item["reclaim"].get("bytes", 0),
                                     -sum(item["reclaim"].values()), item["targets"]))
    shown = proposals[:options["max_proposals"]]
    omitted = {}
    for item in proposals[options["max_proposals"]:]:
        omitted[item["kind"]] = omitted.get(item["kind"], 0) + 1
    counts = {"files": len(files), "bytes": sum(row["size"] for row in files),
              "code_files": sum(row["language"] in _CODE and not row["test"] for row in files),
              "open_tasks": sum(task.status not in TERMINAL_TASK for task in tasks)}
    last = previous(api, workspace_id)
    before = (last or {}).get("report") or {}
    delta = ({key: value - before["counts"][key] for key, value in counts.items()}
             if inventory_complete and "counts" in before else None)
    if not inventory_complete:
        unknown.append("清单不完整，counts 与上次报告不可比较")
    body = {"schema": SCHEMA, "workspace_id": workspace_id, "map_status": document["status"], "counts": counts,
            "delta": delta, "growing": sorted(key for key, value in (delta or {}).items() if value > 0),
            "proposals": shown, "omitted": omitted, "unknown": unknown}
    fingerprint = hashlib.blake2b(json.dumps(body, sort_keys=True, ensure_ascii=False).encode(),
                                  digest_size=16).hexdigest()
    report = {**body, "fingerprint": fingerprint, "observed_at": now, "mode": "propose_only", "applied": [],
              "previous_run_id": last and last["run_id"], "model_calls": 0, "source_deleted": False}
    return report, last


def register(service, clock):
    from .automation import DispatchResult

    def project_observer(api, event):
        options = config(event.config)
        claimed_task, claimed_run = _claim(api, event.workspace_id, clock())
        try:
            report, _ = observe(api, event.workspace_id, options, clock())
            if claimed_task and claimed_run:
                # 无论结论是否变化，都只更新一个 Workspace 的最新报告行，不新增 Task/Run。
                _save_report(api, event.workspace_id, claimed_task, claimed_run, report, clock())
                _finish_claim(api, event.workspace_id, claimed_task, claimed_run, clock())
                return DispatchResult(claimed_task, claimed_run)
            criterion = "报告只列删减提案，未修改源码、任务或计划"
            task = api.tasks.create(event.workspace_id, "观察项目增长并提出删减建议", acceptance=[criterion],
                                    touch_workspace=False)
            run = api.program(task.id, CALLBACK, lambda: report, touch_workspace=False)
            from .core.store import encode
            api.tasks.complete(task.id, {criterion: encode({"proposals": len(report["proposals"]),
                                                            "applied": [], "model_calls": 0})})
            _save_report(api, event.workspace_id, task.id, run.id, report, clock())
            _finish_claim(api, event.workspace_id, task.id, run.id, clock())
            return DispatchResult(task.id, run.id)
        except BaseException:
            _finish_claim(api, event.workspace_id, claimed_task, claimed_run, clock(), state="failed")
            raise

    service.register(CALLBACK, project_observer)


def schedule(platform, workspace_id, *, interval_seconds=86400, enabled=False, **values):
    if type(enabled) is not bool:
        raise ValueError("enabled 必须是显式 bool")
    if platform.workspaces.get(workspace_id).status == "recycled":
        raise ValueError("工作空间已回收；先重新 attach 项目，再明确恢复观察计划")
    scheduler = platform.automation()
    job_id = "project-observer-" + workspace_id
    # 首次到期即为现在：启用后的下一次 tick 就给出基线，之后按间隔观察。
    scheduler.create_job(job_id, workspace_id=workspace_id, callback=CALLBACK, trigger="interval",
                         interval_seconds=interval_seconds, next_due_at=scheduler.clock(), config=config(values))
    if enabled:
        scheduler.set_enabled(job_id, True)
    return scheduler.job(job_id)


def status(platform, workspace_id):
    platform.workspaces.get(workspace_id)
    jobs = [job for job in platform.automation().jobs(workspace_id) if job["callback"] == CALLBACK]
    last = previous(platform, workspace_id)
    return {"workspace_id": workspace_id, "jobs": jobs, "report": last and last["report"],
            "task_id": last and last["task_id"], "run_id": last and last["run_id"], "applies_changes": False}
