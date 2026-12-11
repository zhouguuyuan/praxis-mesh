"""持久任务循环到现有 Headless Runner 与独立命令验收的薄适配。"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import time
import uuid
from pathlib import Path

from AgentOS.coop import coordination, mission_executor, protocol, runner
from AgentOS.core import identity, persistence, process_output
from AgentOS.core.errors import AgentOSError
from AgentOS.governance.enforcement.policy_engine import PolicyEngine
from AgentOS.integrations.claude_code.pre_tool_use_hook import _infer_action
from AgentOS.knowledge import writeback
from AgentOS.knowledge.context import build_task_context
from AgentOS.missions.decomposition import tasks
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.reality import workspace


def _tail(path: Path) -> str:
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - 2000))
        return handle.read(2000).decode("utf-8", "replace")


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def acquire_task(*, root: str, mission_id: str, task_id: str, owner: str,
                 repo_root: str, ttl_seconds: int = 1800) -> dict:
    """显式申请工程目标租约；owner 声明不等于执行权，失败保留原任务。"""
    mission = Mission.load(root, mission_id)
    row = tasks.claim(mission, task_id, owner, by=owner, repo_root=repo_root)
    lease = coordination.acquire_task_lease(
        task_ref=f"mission:{mission_id}:task:{task_id}", owner=owner,
        targets=row.get("targets", []), owned_files=row.get("owned_files", []),
        ttl_seconds=ttl_seconds, root=root, repo_root=repo_root)
    try:
        with coordination.task_lease_guard(lock_id=lease["lock_id"], owner=owner, root=root):
            execution = row.setdefault("execution", {})
            generation = execution.get("generation", 0) + 1
            execution.update(lease_id=lease["lock_id"], lease_owner=owner,
                             generation=generation,
                             fencing_token=f"{lease['lock_id']}:{generation}")
            mission.save(root)
        return {"lease": lease, "fencing_token": execution["fencing_token"],
                "mission_id": mission_id, "task_id": task_id}
    except Exception:
        coordination.release_lock(lock_id=lease["lock_id"], owner=owner, root=root)
        raise


def _task_publication(mission, task_id: str, owner: str, token: str) -> tuple[dict, str]:
    row = tasks.get(mission, task_id)
    execution = row.get("execution") or {}
    if (row.get("status") == "DONE" or row.get("owner", {}).get("agent") != owner
            or execution.get("lease_owner") != owner
            or not token or execution.get("fencing_token") != token
            or not execution.get("lease_id")):
        raise AgentOSError("任务、owner 或 fencing token 不匹配；重新认领并读取当前租约")
    return row, execution["lease_id"]


def _result_digest(payload: dict) -> str:
    """局部幂等键，不建立全仓完整性清单。"""
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def publish_result(*, root: str, mission_id: str, task_id: str, owner: str,
                   repo_root: str, payload: dict, publication_id: str = "") -> dict:
    """租约内幂等发布真实结果；索引失败不撤销结果，不自动推进 DONE。"""
    result = protocol.TaskResult.from_dict(payload)
    if result.task_id != task_id:
        raise AgentOSError("TaskResult.task_id 与当前任务不匹配")
    digest = _result_digest(result.to_dict())
    if not isinstance(publication_id, str) or len(publication_id) > 256:
        raise AgentOSError("publication_id 必须是至多256字符的字符串")
    publication_id = publication_id.strip() or digest
    mission = Mission.load(root, mission_id)
    _, lease_id = _task_publication(mission, task_id, owner, result.fencing_token)
    replayed = False
    with coordination.task_lease_guard(lock_id=lease_id, owner=owner, root=root) as lease:
        if lease.get("task_ref") != f"mission:{mission_id}:task:{task_id}":
            raise AgentOSError("不能借用另一任务的有效租约发布")
        mission = Mission.load(root, mission_id)
        row, current_lease = _task_publication(mission, task_id, owner, result.fencing_token)
        if current_lease != lease_id:
            raise AgentOSError("发布前租约已换代")
        previous = next((entry for entry in row["history"]
                         if entry.get("event") == "result published"
                         and entry.get("publication_id") == publication_id), None)
        if previous and previous.get("result_digest") != digest:
            raise AgentOSError("publication_id 已绑定不同结果；拒绝冲突重放")
        validation = writeback.validate_changes(repo_root, result.knowledge_changes)
        from AgentOS.knowledge import compiler
        task_ref = f"mission:{mission_id}:task:{task_id}"
        try:
            compilation = compiler.compile_result(repo_root, result.to_dict(), task_ref=task_ref)
        except (AgentOSError, OSError, ValueError, AttributeError) as exc:
            # 编译是可重建投影；故障不能吞掉真实结果，且明确保留失败而非伪称候选成功。
            compilation = {"status": "UNKNOWN", "source_task_ref": task_ref, "events": [],
                           "deltas": [], "published": False, "content_verified": False,
                           "problems": [{"kind": "COMPILER_UNAVAILABLE",
                                         "detail": f"{type(exc).__name__}: {exc}"}]}
        if previous is None:
            row["execution"]["last_result"] = {
                "result": result.to_dict(), "knowledge_writeback": validation,
                "knowledge_compilation": compilation,
                "publication_id": publication_id, "result_digest": digest}
            row["history"].append({"at": identity.now(), "event": "result published", "by": owner,
                                   "publication_id": publication_id, "result_digest": digest})
            mission.save(root)
        else:
            replayed = True
            latest = row["execution"].get("last_result") or {}
            if (latest.get("publication_id") == publication_id and latest.get("result_digest") == digest
                    and latest.get("knowledge_compilation") != compilation):
                # 只修复同一最新结果的派生投影；旧结果重放不能回滚较新结果或追加发布事件。
                latest["knowledge_compilation"] = compilation
                mission.save(root)
    # 原结果先持久化。刷新失败只影响可重建投影，重放可恢复刷新。
    paths = list(dict.fromkeys(change["target_ref"] for change in result.knowledge_changes or []))
    index_status = {"status": "NOT_REQUIRED"}
    if paths and validation["status"] == "REFERENCES_VALID":
        index_status = compiler.refresh(repo_root, root, paths=paths)
    return {"mission_id": mission_id, "task_id": task_id, "task_status": row["status"],
            "result": result.to_dict(), "knowledge_writeback": validation,
            "knowledge_compilation": compilation,
            "publication_id": publication_id, "replayed": replayed, "index": index_status,
            "boundary": "结果保存不证明知识正文改变、验收通过或任务完成。"}


def update_task_document(*, root: str, mission_id: str, task_id: str, owner: str,
                         repo_root: str, token: str, change: dict) -> dict:
    """在当前任务租约内执行目标文档 CAS，不接受跨任务或超写域回写。"""
    mission = Mission.load(root, mission_id)
    _, lease_id = _task_publication(mission, task_id, owner, token)
    with coordination.task_lease_guard(lock_id=lease_id, owner=owner, root=root) as lease:
        if lease.get("task_ref") != f"mission:{mission_id}:task:{task_id}":
            raise AgentOSError("文档回写租约不属于当前任务")
        mission = Mission.load(root, mission_id)
        row, current_lease = _task_publication(mission, task_id, owner, token)
        if current_lease != lease_id:
            raise AgentOSError("文档回写前租约已换代")
        target = change.get("target_ref", "")
        from AgentOS.coop.workspace import paths_overlap
        if not any(paths_overlap(path, target) for path in row.get("owned_files", [])):
            raise AgentOSError("目标文档不在任务 owned_files 中；先协调修改范围")
        expected = change.get("expected_revision", "")
        old, new = change.get("old_string", ""), change.get("new_string", "")
        operation_id = _result_digest({"token": token, "target": target,
                                       "expected": expected, "old": old, "new": new})
        receipts = row["execution"].setdefault("document_updates", {})
        pending = receipts.get(operation_id)
        if pending is None:
            # 仅检查现行文档，不能在记录意图时先读取任意仓内文件。
            if not writeback._is_current_document(repo_root, target):
                raise AgentOSError(f"不是唯一现行文档权威：{target}")
            from AgentOS.knowledge.project import reference_path
            path = reference_path(repo_root, target)
            if path != Path(repo_root).resolve() / target or path.suffix.lower() not in (".md", ".txt"):
                raise AgentOSError("回写意图只接受无符号链接的现行Markdown/TXT文档")
            raw = writeback._read_document(path)
            if (not isinstance(expected, str) or len(expected) != 64
                    or not isinstance(old, str) or not old or not isinstance(new, str) or old == new):
                raise AgentOSError("回写需要真实revision及不同的old_string/new_string")
            current = hashlib.sha256(raw).hexdigest()
            if current != expected:
                return {"status": "CONFLICT", "target_ref": target,
                        "expected_revision": expected, "current_revision": current}
            text = raw.decode("utf-8")
            if text.count(old) != 1:
                raise AgentOSError("old_string 必须唯一匹配当前文档；重读后定向合并")
            updated = text.replace(old, new, 1).encode("utf-8")
            if len(updated) > writeback.MAX_DOCUMENT_BYTES:
                raise AgentOSError("回写后文档超过 1 MiB UTF-8 预算")
            if len(receipts) >= 128:
                raise AgentOSError("单任务已保留128项回写收据；拆分实际后继任务")
            pending = {"target_ref": target, "previous_revision": expected,
                       "current_revision": hashlib.sha256(updated).hexdigest(), "status": "PENDING"}
            receipts[operation_id] = pending
            mission.save(root)
        receipt = writeback.update_document(repo_root, target, expected, old, new)
        if receipt["status"] == "CONFLICT" and receipt["current_revision"] == pending["current_revision"]:
            # 只有原任务持久化意图的确切结果版本可恢复，不能凭一个正文子串认领他人修改。
            receipt = {**pending, "status": "ALREADY_APPLIED", "content_verified": True,
                       "scope": "single_document"}
        if receipt["status"] in ("UPDATED", "ALREADY_APPLIED"):
            receipts[operation_id] = {**receipt, "operation_id": operation_id}
            mission.save(root)
        return receipt


def callbacks(*, root: str, mission_id: str, repo_root: str,
              verify_only: bool = False, timeout_seconds: int = 120,
              max_turns: int = 12, output_budget_bytes: int = process_output.DEFAULT_OUTPUT_LIMIT_BYTES):
    """不变更模型池/平台权限；verify_only 不启动任何模型或生产服务。"""
    if (not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool)
            or not 1 <= timeout_seconds <= 600
            or not isinstance(max_turns, int) or isinstance(max_turns, bool)
            or not 1 <= max_turns <= 100):
        raise AgentOSError("timeout_seconds 须为 1..600，max_turns 须为 1..100")
    try:
        process_output.validate_output_limit(output_budget_bytes)
    except ValueError as exc:
        raise AgentOSError("output_budget_bytes 必须是有限正整数字节数") from exc
    root = persistence.store_root(root)

    def save_isolation(row, fields, checkpoint, *, clear=()):
        """执行器注入同一 Mission 的 checkpoint；直接调用只在现有任务锁内回写。"""
        config = row["execution"]
        if checkpoint is not None:
            for key in clear:
                config.pop(key, None)
            config.update(fields)
            checkpoint()
            return
        active = coordination.get_active_lock(
            resource_id=f"mission:{mission_id}:task:{row['task_id']}", root=root)
        if not active or active["lock_id"] != config.get("lease_id"):
            raise AgentOSError("隔离阶段保存前任务租约已失效；保留候选")
        with coordination.task_lease_guard(lock_id=active["lock_id"], owner=active["owner"], root=root):
            current = Mission.load(root, mission_id)
            target = tasks.get(current, row["task_id"])
            execution = target.get("execution") or {}
            if (execution.get("fencing_token") != config.get("fencing_token")
                    or execution.get("lease_id") != config.get("lease_id")):
                raise AgentOSError("隔离阶段保存前fencing代际变化；拒绝旧执行覆盖")
            for key in clear:
                execution.pop(key, None)
            execution.update(fields)
            target["execution"] = execution
            current.save(root)
        for key in clear:
            config.pop(key, None)
        config.update(fields)

    def waiting_isolation(reason, intent):
        return {"status": "WAITING_EVENT", "execution_ok": False,
                "kind": "ISOLATED_RECOVERY_REQUIRED", "reason": reason,
                "summary": reason, "workspace_path": intent.get("workspace_path", ""),
                "release_condition": "核对原候选和真实执行收据后继续；不自动重派模型或清理工作区"}

    def execute(row, _repo_root, *, checkpoint=None):
        config = row.get("execution") or {}
        if not config.get("input_paths") or not config.get("verify_argv"):
            raise AgentOSError("任务尚未配置输入闭包与独立验收命令；先 execution configure")
        if verify_only:
            return {"execution_ok": True, "producer": "existing-artifact",
                    "summary": "只验收已存在产物；没有模型调用"}
        owned = row.get("owned_files") or config.get("owned_files") or []
        if not owned:
            raise AgentOSError("代码执行需声明 owned_files，禁止隐式全仓写入授权")
        execution_root = repo_root
        outcome = None
        intent = None
        if config.get("strategy") == "isolated":
            from AgentOS.coop.git_workspace import prepare_git_workspace

            intent = config.get("isolation_intent")
            last = config.get("last_result")
            completed = (isinstance(intent, dict) and isinstance(last, dict)
                         and last.get("isolated_attempt_id") == intent.get("attempt_id"))
            if not isinstance(intent, dict) or completed:
                parent = Path(root) / "evidence" / "isolated"
                parent.mkdir(parents=True, exist_ok=True)
                intent = {"attempt_id": uuid.uuid4().hex, "workspace_path": str(parent / uuid.uuid4().hex),
                          "source_revision": workspace.revision(repo_root),
                          "input_binding": workspace.content_binding(repo_root, config["input_paths"]),
                          "owned_files": list(owned), "input_paths": list(config["input_paths"]),
                          "producer_token": config.get("fencing_token", "")}
                # 在创建目录/派发模型前保存目标位置；断点保留在原 Task.execution。
                save_isolation(row, {"isolation_intent": intent}, checkpoint,
                               clear=("isolated_workspace", "isolated_outcome", "isolated_verification",
                                      "isolated_application", "isolated_dispatch_intent"))
            if intent.get("owned_files") != list(owned) or intent.get("input_paths") != list(config["input_paths"]):
                return waiting_isolation("隔离尝试的输入或写域已变化；原候选保留", intent)
            isolation = config.get("isolated_workspace")
            if isolation is None:
                target = Path(intent["workspace_path"])
                if target.exists() or target.is_symlink():
                    return waiting_isolation("目标已存在但缺少完整准备收据；不能猜测其输入版本", intent)
                if (workspace.revision(repo_root) != intent["source_revision"]
                        or workspace.content_binding(repo_root, config["input_paths"]) != intent["input_binding"]):
                    return waiting_isolation("准备中断后源输入变化；不能静默重建隔离基准", intent)
                isolation = prepare_git_workspace(
                    repo_root=repo_root, target_path=target,
                    owner=(row.get("owner") or {}).get("agent", ""),
                    owned_files=owned, input_paths=config["input_paths"])
                save_isolation(row, {"isolated_workspace": isolation}, checkpoint)
            execution_root = isolation["workspace_path"]
            prior = config.get("isolated_outcome")
            if isinstance(prior, dict):
                outcome = dict(prior)
            elif config.get("isolated_dispatch_intent") == intent["attempt_id"]:
                return waiting_isolation("原worker派发意图已保存但无完成结果；启动状态未知，禁止自动重派模型", intent)
        if outcome is None:
            mission = Mission.load(root, mission_id)
            capsule = build_task_context(mission.data, row, repo_root=execution_root, store_root=root)
            spec = protocol.TaskSpec(
                task_id=row["task_id"], mission_id=mission_id, title=row["goal"],
                description=row["goal"], requirements=[row["goal"]],
                acceptance_criteria=["独立验收命令：" + shlex.join(config["verify_argv"])],
                context_summary=(f"先前反馈：{row.get('last_feedback', '')}\n"
                                 f"当前修复策略：{config.get('strategy', 'default')}\n"
                                 "修改授权文件并完成实际修复，不以问题报告替代产物。\n"
                                 "当前任务上下文（引用有效不等于验收通过）：\n"
                                 + json.dumps(capsule, ensure_ascii=False, sort_keys=True)),
                owned_files=owned, targets=row.get("targets"),
                fencing_token=config.get("fencing_token", ""),
                allowed_tools=["Read", "Edit", "Write", f"Bash({shlex.join(config['verify_argv'])})"],
                forbidden_actions=["不得绕过权限拒绝", "不得实盘交易、资金划转或生产部署"],
                timeout_seconds=timeout_seconds)
            engine = runner.AutonomousRunner(project_root=execution_root, state_root=root)
            if intent is not None:
                save_isolation(row, {"isolated_dispatch_intent": intent["attempt_id"]}, checkpoint)
            result, trace = engine.execute_task(spec, max_attempts=1,
                timeout_seconds=timeout_seconds, max_turns=max_turns,
                require_verification=False)
            artifact = trace.to_dict()
            receipt_path = next((path for path in result.evidence_paths
                                 if Path(path).name == "dispatch_receipt.json"), None)
            durable = persistence.read_json(receipt_path) if receipt_path else {}
            outcome = {"execution_ok": durable.get("execution_ok", False),
                       "failure_class": durable.get("failure_class", ""),
                       "producer": durable.get("worker_session_id") or "headless-worker",
                       "summary": result.summary, "blockers": result.blockers,
                       "trace": artifact, "result": result.to_dict()}
            if intent is not None:
                outcome["isolated_attempt_id"] = intent["attempt_id"]
                save_isolation(row, {"isolated_outcome": outcome}, checkpoint)
        if execution_root != repo_root and outcome["execution_ok"]:
            from AgentOS.coop.git_workspace import apply_git_workspace

            candidate = config.get("isolated_verification")
            if (not isinstance(candidate, dict) or candidate.get("status") != "PASS"
                    or candidate.get("argv") != config["verify_argv"]
                    or candidate.get("source_binding") != workspace.content_binding(
                        execution_root, config["input_paths"])):
                candidate = verify_in(row, outcome, execution_root)
                save_isolation(row, {"isolated_verification": candidate}, checkpoint)
            if candidate["status"] != "PASS":
                return {**outcome, **candidate, "execution_ok": False,
                        "summary": candidate["reason"], "candidate_verification": candidate}
            active = coordination.get_active_lock(
                resource_id=f"mission:{mission_id}:task:{row['task_id']}", root=root)
            if not active or active["lock_id"] != config.get("lease_id"):
                raise AgentOSError("隔离产物回源前任务租约已失效；保留候选，不覆盖源文件")
            with coordination.task_lease_guard(
                    lock_id=active["lock_id"], owner=active["owner"], root=root):
                current = tasks.get(Mission.load(root, mission_id), row["task_id"])
                if ((current.get("execution") or {}).get("fencing_token")
                        != config.get("fencing_token")):
                    raise AgentOSError("隔离产物回源前fencing代际变化；保留候选")
                applied = apply_git_workspace(receipt=config["isolated_workspace"],
                                              owned_files=owned, repo_root=repo_root)
            save_isolation(row, {"isolated_application": applied}, checkpoint)
            if applied["status"] != "APPLIED":
                return {**outcome, "status": "WAITING_EVENT", "kind": "WORKSPACE_CONFLICT",
                        "reason": "隔离候选已验收，但源文件并发修改；候选保留，未覆盖冲突文件",
                        "release_condition": "原owner合并候选与当前源文件后，用verify-only验收",
                        "workspace_application": applied}
        return outcome

    def verify_in(row, execution_result, working_root):
        if execution_result.get("status") in ("WAITING_APPROVAL", "WAITING_EVENT"):
            return {key: execution_result[key] for key in
                    ("status", "kind", "reason", "release_condition") if key in execution_result}
        failure = execution_result.get("failure_class", "")
        if failure == "permission_denied":
            return {"status": "WAITING_APPROVAL", "kind": "PLATFORM_DENIAL",
                    "reason": f"平台实际拒绝：{execution_result.get('blockers')}；不得换工具或模型绕过",
                    "classification": "NEEDS_APPROVAL", "retry_allowed": False,
                    "release_condition": "仅由原权限所有者明确调整授权，禁止自动重试"}
        if failure in ("budget_exhausted", "external_wait"):
            return {"status": "WAITING_EVENT", "kind": failure.upper(),
                    "reason": f"{failure}: {execution_result.get('blockers')}",
                    "classification": "EXTERNAL_BLOCKER", "retry_allowed": False,
                    "release_condition": "等待预算重置或所需外部事件的真实证据"}
        if not execution_result.get("execution_ok"):
            return {"status": "FAIL", "reason": f"执行未完成：{execution_result.get('summary')}",
                    "classification": "TECHNICAL_FAILURE"}
        config = row["execution"]
        argv = config["verify_argv"]
        action, context = _infer_action("Bash", {"command": shlex.join(argv)})
        verdict = PolicyEngine.evaluate(action, context=context, root=root)
        if verdict.get("verdict") != "ALLOW":
            return {"status": "WAITING_APPROVAL", "reason": verdict.get("reason", "需要审批"),
                    "classification": "NEEDS_APPROVAL", "policy": verdict}
        before = workspace.content_binding(working_root, config["input_paths"])
        mission = Mission.load(root, mission_id)
        bound = mission_executor._input_fingerprint(row, mission, repo_root)
        run_id = uuid.uuid4().hex
        directory = Path(root) / "evidence" / "execution" / run_id
        directory.mkdir(parents=True, exist_ok=False)
        stdout, stderr = directory / "stdout.log", directory / "stderr.log"
        timed_out = False
        descendants_at_exit = False
        process, capture = None, None
        capture_error, output_capture = "", None
        with stdout.open("xb") as out, stderr.open("xb") as err:
            try:
                process = subprocess.Popen(argv, cwd=working_root, stdin=subprocess.DEVNULL,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           bufsize=0, start_new_session=True,
                                           env={**os.environ, "OPENBLAS_NUM_THREADS": "1",
                                                "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"})
                capture = process_output.OutputCapture(process, stdout_sink=out, stderr_sink=err,
                                        limit_bytes=output_budget_bytes)
                deadline = time.monotonic() + timeout_seconds
                while not capture.failed:
                    capture.pump()
                    if capture.failed or process.poll() is not None:
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        break
                    time.sleep(0.005)
            except (OSError, ValueError, TypeError, RuntimeError) as exc:
                capture_error = f"{type(exc).__name__}: {exc}"
            finally:
                # leader退出不等于管道已EOF；只回收本次owned group，再有界排空尾部。
                if process is not None:
                    try:
                        descendants_at_exit = (process.poll() is not None
                                               and runner._process_group_exists(process.pid))
                        runner._terminate_process_group(process)
                    except (OSError, ValueError, TypeError, RuntimeError) as exc:
                        capture_error = f"{type(exc).__name__}: {exc}"
                if capture is not None:
                    try:
                        drain_deadline = time.monotonic() + 1.0
                        while (not capture_error and not capture.done and not capture.failed
                               and time.monotonic() < drain_deadline):
                            capture.pump()
                            if not capture.done and not capture.failed:
                                time.sleep(0.005)
                    except (OSError, ValueError, TypeError, RuntimeError) as exc:
                        capture_error = f"{type(exc).__name__}: {exc}"
                    finally:
                        try:
                            capture.close()
                            output_capture = capture.receipt()
                        except (OSError, ValueError, TypeError, RuntimeError) as exc:
                            capture_error = f"{type(exc).__name__}: {exc}"
                elif process is not None:
                    for pipe in (process.stdout, process.stderr):
                        if pipe is not None:
                            pipe.close()
        if output_capture is None:
            output_capture = {"budget_bytes": output_budget_bytes,
                              "captured_bytes": stdout.stat().st_size + stderr.stat().st_size,
                              "observed_bytes": None, "streams": {}, "complete": False,
                              "status": "CAPTURE_ERROR", "error": capture_error}
        if capture_error:
            output_capture.update(status="CAPTURE_ERROR", error=capture_error, complete=False)
        output_problem = (output_capture["status"] if output_capture["status"] in (
            "OUTPUT_LIMIT", "CAPTURE_ERROR") else "CAPTURE_ERROR" if not output_capture["complete"] else "")
        exit_code = process.returncode if process is not None else None
        after = workspace.content_binding(working_root, config["input_paths"])
        passed = (exit_code == 0 and not timed_out and not output_problem
                  and not descendants_at_exit and before == after)
        receipt = {"status": "PASS" if passed else "FAIL", "command": shlex.join(argv),
                   "argv": argv, "exit_code": exit_code, "timed_out": timed_out,
                   "descendants_at_exit": descendants_at_exit,
                   "reading": (f"exit {exit_code}; retained_stdout_sha256={_sha(stdout)}; "
                               f"retained_stderr_sha256={_sha(stderr)}; "
                               f"logs_complete={output_capture['complete']}"),
                   "output_capture": output_capture,
                   "reason": (f"{output_problem}: {output_capture['error']}" if output_problem
                              else "验收进程退出后仍有同组后代；已尝试回收，不计验收通过"
                              if descendants_at_exit
                              else "" if passed else "验收失败、超时或验收期间输入发生变化"),
                   "input_fingerprint": bound, "source_binding": after,
                   "producer": execution_result.get("producer", "existing-artifact"),
                   "reviewer": f"independent-command:{run_id}",
                   "stdout_tail": _tail(stdout), "stderr_tail": _tail(stderr),
                   "observed_at": identity.now(), "accepts": config.get("accepts", []),
                   "artifact": str(directory / "receipt.json")}
        if output_problem:
            receipt["kind"] = output_problem
        elif descendants_at_exit:
            receipt["kind"] = "PROCESS_GROUP_REMAINED"
        persistence.atomic_write_json(receipt["artifact"], receipt, exclusive=True)
        return receipt

    def verify(row, execution_result, _repo_root):
        # 隔离候选已在execute中单独验收并CAS回源；最终PASS只绑定真实源文件。
        return verify_in(row, execution_result, repo_root)

    return execute, verify
