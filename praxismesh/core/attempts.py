"""在 Run 的写事务内追加执行事实；旧 Run 没有 Attempt，不回填。"""
import time

from .protocol import EvidenceClass, Observation, Receipt
from .store import Store, encode


def observe(db, attempt_id, kind, payload, evidence: EvidenceClass = "observed"):
    cursor = db.execute("SELECT coalesce(max(cursor),0)+1 FROM protocol_observations WHERE attempt_id=?",
                        (attempt_id,)).fetchone()[0]
    obs = Observation(attempt_id, kind, payload, evidence, cursor)
    db.execute("INSERT INTO protocol_observations VALUES(?,?,?,?,?,?,?)",
               (obs.observation_id, attempt_id, kind, evidence, cursor, encode(obs.payload), obs.created_at))
    return obs


def project_run(db, run, workspace_id):
    row = db.execute(
        "SELECT a.id, a.task_id FROM run_attempts a "
        "JOIN runs r ON r.id=a.run_id AND r.task_id=a.task_id "
        "WHERE a.run_id=?", (run.id,)).fetchone()
    mismatched = db.execute(
        "SELECT 1 FROM run_attempts WHERE run_id=? AND task_id<>? LIMIT 1",
        (run.id, run.task_id),
    ).fetchone()
    if mismatched:
        raise ValueError("RunAttempt 与兼容 Run 的 Task 不一致")
    if row is None:
        return
    identity = row[0]
    result = run.result
    reason = None
    if run.status == "unknown":
        reason = ((result.get("classification") or {}).get("reason") or result.get("reason")
                  or (result.get("error") or {}).get("message") or "原生结果未知")
        reason = str(reason)[:2000].strip() or "原生结果未知"
    if db.execute("UPDATE run_attempts SET status=?,unknown_reason=?,updated_at=? "
                  "WHERE id=? AND status IN ('pending','running')",
                  (run.status, reason, time.time(), identity)).rowcount != 1:
        raise ValueError("Attempt 已终结，禁止覆盖")
    payload = {"run_id": run.id, "status": run.status}
    kind = "attempt.started"
    if run.status != "running":
        kind = "attempt.finished"
        native = result.get("receipt")
        # 只有 Coordinator 明确标记本次已启动原生 Runtime，收据才可归属于 Runtime；
        # 任意兼容投影或宿主传入的非空 dict 不能升级为原生 authority。
        authority = "runtime" if result.get("native_started") is True and isinstance(native, dict) and native else "platform"
        # 完整原文保留在 Run，超预算或非标准收据仅保存引用。
        body = native if authority == "runtime" else {"run_id": run.id, "native_receipt": "unknown"}
        try:
            receipt = Receipt(identity, run.status, body, run.process_exit_code, run.session_id, authority)
        except ValueError:
            receipt = Receipt(identity, run.status, {"run_id": run.id, "source": "result_json"},
                              run.process_exit_code, authority="platform")
        db.execute("INSERT INTO protocol_receipts VALUES(?,?,?,?,?,?,?,?)",
                   (receipt.receipt_id, identity, run.status, receipt.native_exit_code, receipt.session_id,
                    receipt.authority, encode(receipt.payload), receipt.created_at))
        payload.update(receipt_id=receipt.receipt_id, process_exit_code=run.process_exit_code)
    observe(db, identity, kind, payload, "unknown" if reason else "observed")
    Store.emit(db, kind, workspace_id=workspace_id, task_id=run.task_id, run_id=run.id,
               payload={"attempt_id": identity, **payload})
