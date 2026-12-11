"""AgentOS 2.0 Supervisor 与执行生命周期管理器。

管理 Worker 运行状态机、真实进程探活、心跳守护与故障自愈恢复：
- 状态机：ACTIVE -> SUSPECT -> DEAD -> CLOSED
- 进程探活：通过 OS PID (kill -0) 与心跳时间戳双重判定，严禁由 LLM 对话谎报
- 代际失效防护：确认 DEAD 后立即提升代际 (bump_incarnation)，杜绝旧僵尸进程脏提交
- 检查点自愈：崩溃后核验检查点、租约与工作区状态，安全恢复未完成任务
- 资源保护纪律：严禁普通 Worker 擅自删除他人，清理前必须归档证据与消息
"""
from __future__ import annotations

import fcntl
import math
import os
import signal
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

from AgentOS.coop import protocol, workspace, workspace_mgr
from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError

VALID_STATUSES = ("ACTIVE", "SUSPECT", "DEAD", "CLOSED")
_EXECUTION_STATES = {"LEASED", "RUNNING", "SUCCEEDED", "FAILED", "EXPIRED"}


def _process_info(pid: Optional[int]) -> Optional[tuple[int, str]]:
    """进程不存在才返回None；不可读或格式损坏不是死亡证据。"""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as stream:
            fields = stream.read().rsplit(")", 1)[1].split()
        return int(fields[19]), fields[0]
    except (FileNotFoundError, ProcessLookupError):
        return None
    except (OSError, ValueError, IndexError) as exc:
        raise AgentOSError(f"进程 {pid} 身份不可判定") from exc


def _proc_starttime(pid: Optional[int]) -> Optional[int]:
    info = _process_info(pid)
    return info[0] if info is not None else None


@contextmanager
def _execution_lock(root: str):
    """串行化容量检查、工作区登记和执行心跳发布。"""
    directory = workspace_mgr._workspaces_dir(root)
    handle = open(os.path.join(directory, ".execution.lock"), "a+b")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


class Supervisor:
    """AgentOS Worker 监督与生命周期守护服务。"""

    def __init__(
        self,
        *,
        ws_mgr: Optional[workspace_mgr.WorkspaceManager] = None,
        heartbeat_ttl: float = 30.0,
        suspect_timeout: float = 60.0,
        root: str = "",
    ):
        self.ws_mgr = ws_mgr or workspace_mgr.WorkspaceManager(root=root)
        self.root = root or self.ws_mgr.root
        self.heartbeat_ttl = heartbeat_ttl
        self.suspect_timeout = suspect_timeout

    def _heartbeat_path(self, session_id: str) -> str:
        ws = self.ws_mgr.get_workspace(session_id)
        return os.path.join(ws.dir_path, "heartbeat.json")

    def _release_execution_claims(self, session_id: str) -> None:
        """仅释放已确定会话的声明，不删除工作目录或其他会话租约。"""
        for claim in workspace.list_workspaces(active_only=True, root=self.root):
            if claim.get("session_id") == session_id:
                workspace.release_workspace(claim["workspace_id"], root=self.root)

    def _execution_pid_alive(self, hb: Dict[str, Any]) -> bool:
        pid = hb.get("pid")
        if pid is None:
            return False
        recorded = hb.get("pid_starttime")
        if not isinstance(recorded, int) or isinstance(recorded, bool):
            raise AgentOSError("执行进程缺少可核验启动身份")
        info = _process_info(pid)
        return info is not None and info[0] == recorded and info[1] not in {"Z", "X"}

    def _controller_alive(self, hb: Dict[str, Any]) -> bool:
        if (not isinstance(hb.get("controller_pid"), int) or isinstance(hb.get("controller_pid"), bool)
                or hb["controller_pid"] < 1 or not isinstance(hb.get("controller_start"), int)
                or isinstance(hb.get("controller_start"), bool)):
            raise AgentOSError("执行控制进程身份缺失，不能据此回收")
        return self._execution_pid_alive({
            "pid": hb.get("controller_pid"), "pid_starttime": hb.get("controller_start"),
        })

    def _expire_execution(self, ws, hb: Dict[str, Any], terminal: str) -> None:
        """调用方持有执行锁与会话锁；先落失败，再撤销本代并释放声明。"""
        now = time.time()
        hb.update(execution_state=terminal, terminal_state=terminal,
                  completed_at=now, timestamp=now)
        persistence.atomic_write_json(os.path.join(ws.dir_path, "heartbeat.json"), hb)
        ws.incarnation += 1
        ws.status = "CLOSED"
        ws.last_heartbeat = now
        persistence.atomic_write_json(os.path.join(ws.dir_path, "meta.json"), ws.to_dict())
        self._release_execution_claims(ws.session_id)

    def _managed_heartbeat(self, ws, *, fencing_token: Optional[str] = None) -> dict:
        hb = persistence.read_json(os.path.join(ws.dir_path, "heartbeat.json"))
        if not isinstance(hb, dict) or hb.get("execution_state") not in _EXECUTION_STATES:
            raise AgentOSError("执行状态缺失或损坏")
        try:
            stamp = float(hb["timestamp"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AgentOSError("执行心跳时间损坏") from exc
        if not math.isfinite(stamp):
            raise AgentOSError("执行心跳时间不是有限值")
        if fencing_token is not None:
            self.ws_mgr.verify_fencing(ws.session_id, fencing_token)
            if hb.get("fencing_token") != fencing_token:
                raise protocol.StaleIncarnationError("执行预约 token 已失效")
        return hb

    def _execution_records(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """调用方持有执行锁；只读运行元信息并回收可证失效的声明。"""
        now = time.time() if now is None else now
        records = []
        root_dir = workspace_mgr._workspaces_dir(self.root)
        for name in os.listdir(root_dir):
            if name.startswith("."):
                continue
            s_dir = os.path.join(root_dir, name)
            meta_path = os.path.join(s_dir, "meta.json")
            hb_path = os.path.join(s_dir, "heartbeat.json")
            if not os.path.isfile(meta_path) or not os.path.isfile(hb_path):
                continue
            with workspace_mgr._lock_session(s_dir):
                ws = self.ws_mgr.get_workspace(name)
                hb = persistence.read_json(hb_path)
                if not isinstance(hb, dict):
                    raise AgentOSError(f"会话 {name} 心跳损坏，拒绝分配")
                if "execution_state" not in hb:
                    continue  # 人工/旧协作工作区不是计算任务执行计数。
                state = hb.get("execution_state")
                if state not in _EXECUTION_STATES:
                    raise AgentOSError(f"会话 {name} 执行状态未知")
                if state in {"SUCCEEDED", "FAILED", "EXPIRED"}:
                    if ws.status != "CLOSED":
                        ws.status = "CLOSED"
                        persistence.atomic_write_json(meta_path, ws.to_dict())
                    self._release_execution_claims(name)
                    continue
                if (not isinstance(hb.get("worker_id"), str) or not hb.get("worker_id")
                        or not isinstance(hb.get("task_key"), str) or not hb.get("task_key")
                        or isinstance(hb.get("capacity"), bool)
                        or not isinstance(hb.get("capacity"), int) or hb["capacity"] < 1):
                    raise AgentOSError(f"会话 {name} 执行容量声明损坏")
                if hb.get("fencing_token") != ws.fencing_token or ws.status == "CLOSED":
                    raise AgentOSError(f"会话 {name} 的执行身份与工作区不一致")
                try:
                    stamp = float(hb["timestamp"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise AgentOSError(f"会话 {name} 缺少有效心跳时间") from exc
                if not math.isfinite(stamp):
                    raise AgentOSError(f"会话 {name} 心跳时间不是有限值")
                if state == "LEASED" and now - stamp > self.heartbeat_ttl:
                    self._expire_execution(ws, hb, "EXPIRED")
                    continue
                controller_alive = self._controller_alive(hb)
                child_alive = self._execution_pid_alive(hb)
                if not controller_alive and not child_alive:
                    self._expire_execution(ws, hb, "FAILED")
                    continue
                records.append({**hb, "session_id": name})
        return records

    def lease_worker(
        self, *, session_id: str, worker_id: str, capacity: int = 1, task_key: str,
        run_id: Optional[str] = None, model_class: str = "subordinate",
        task_id: str = "", owned_files: Optional[List[str]] = None,
    ) -> workspace_mgr.SessionWorkspace:
        """同一短事务检查容量与任务去重，再预约；无槽不创建工作区。"""
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise AgentOSError("worker_id 必须是非空字符串")
        if not isinstance(task_key, str) or not task_key.strip():
            raise AgentOSError("task_key 必须是非空字符串")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise AgentOSError("capacity 必须是正整数")
        controller_start = _proc_starttime(os.getpid())
        if controller_start is None:
            raise AgentOSError("无法核验执行控制进程身份")
        files = workspace.normalize_owned_files(owned_files or [])
        with _execution_lock(self.root):
            records = self._execution_records()
            if any(row["session_id"] == session_id for row in records):
                raise AgentOSError(f"会话 {session_id} 仍有有效执行声明")
            if any(row["task_key"] == task_key for row in records):
                raise AgentOSError(f"任务 {task_key!r} 已有有效执行声明")
            own = [row for row in records if row["worker_id"] == worker_id]
            if any(row["capacity"] != capacity for row in own):
                raise AgentOSError("同一 worker_id 的 capacity 声明冲突")
            if len(own) >= capacity:
                raise AgentOSError("worker 执行槽已满")
            meta_path = os.path.join(workspace_mgr._session_dir(session_id, self.root), "meta.json")
            if os.path.exists(meta_path):
                raise AgentOSError(f"会话 {session_id} 已登记；使用新session_id，恢复走显式恢复入口")
            ws = None
            registered = False
            try:
                ws = self.ws_mgr.init_workspace(
                    session_id=session_id, run_id=run_id, model_class=model_class,
                    task_id=task_id, owned_files=files,
                )
                registered = True
                hb = {"session_id": session_id, "pid": None, "timestamp": time.time(),
                      "fencing_token": ws.fencing_token, "execution_state": "LEASED",
                      "worker_id": worker_id, "capacity": capacity, "task_key": task_key,
                      "controller_pid": os.getpid(), "controller_start": controller_start}
                persistence.atomic_write_json(os.path.join(ws.dir_path, "heartbeat.json"), hb)
                return ws
            except BaseException:
                # 初始化失败也只清理本次成功建立的会话，不动已存在的活动会话。
                if registered and ws is not None:
                    ws.status = "CLOSED"
                    try:
                        persistence.atomic_write_json(meta_path, ws.to_dict())
                    finally:
                        self._release_execution_claims(session_id)
                raise

    def confirm_started(self, session_id: str, *, pid: int, fencing_token: str) -> Dict[str, Any]:
        """Popen已返回才登记RUNNING；与新认领共用锁，旧预约不能迟到提交。"""
        if isinstance(pid, bool) or not isinstance(pid, int) or pid < 1:
            raise AgentOSError("pid 必须是正整数")
        ws = self.ws_mgr.get_workspace(session_id)
        with _execution_lock(self.root), workspace_mgr._lock_session(ws.dir_path):
            ws = self.ws_mgr.get_workspace(session_id)
            hb = self._managed_heartbeat(ws, fencing_token=fencing_token)
            state = hb["execution_state"]
            if ws.status == "CLOSED" or state not in {"LEASED", "RUNNING"}:
                raise AgentOSError("已关闭或终止的执行不得确认启动")
            if state == "LEASED" and time.time() - float(hb["timestamp"]) > self.heartbeat_ttl:
                self._expire_execution(ws, hb, "EXPIRED")
                raise AgentOSError("执行预约已过期")
            if state == "RUNNING" and hb.get("pid") != pid and self._execution_pid_alive(hb):
                raise AgentOSError("已有执行进程仍存活，拒绝覆盖启动身份")
            info = _process_info(pid)
            if info is None:
                raise AgentOSError(f"真实进程 {pid} 不存在")
            # 极短子进程可已成为未回收僵尸；Popen确实启动过，仍保留启动证据。
            now = time.time()
            hb.update(execution_state="RUNNING", pid=pid, pid_starttime=info[0],
                      started_at=hb.get("started_at", now), timestamp=now)
            persistence.atomic_write_json(os.path.join(ws.dir_path, "heartbeat.json"), hb)
            return hb

    def register_worker(
        self,
        *,
        session_id: str,
        pid: int,
        run_id: Optional[str] = None,
        model_class: str = "subordinate",
        task_id: str = "",
        owned_files: Optional[List[str]] = None,
    ) -> workspace_mgr.SessionWorkspace:
        """登记启动一个新的 Worker 进程并初始化运行空间。"""
        ws = self.ws_mgr.init_workspace(
            session_id=session_id,
            run_id=run_id,
            model_class=model_class,
            task_id=task_id,
            owned_files=owned_files,
        )
        self.record_heartbeat(session_id, pid=pid)
        return ws

    def record_heartbeat(
        self, session_id: str, pid: Optional[int] = None, *,
        fencing_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        """续期不构成启动；托管执行必须显式提交本代token。"""
        ws = self.ws_mgr.get_workspace(session_id)
        with _execution_lock(self.root), workspace_mgr._lock_session(ws.dir_path):
            ws = self.ws_mgr.get_workspace(session_id)
            hb_path = os.path.join(ws.dir_path, "heartbeat.json")
            existing = persistence.read_json(hb_path) if os.path.exists(hb_path) else {}
            now = time.time()
            if "execution_state" in existing:
                if fencing_token is None:
                    raise AgentOSError("执行心跳必须显式提供 fencing_token")
                existing = self._managed_heartbeat(ws, fencing_token=fencing_token)
                if ws.status == "CLOSED" or existing["execution_state"] not in {"LEASED", "RUNNING"}:
                    raise AgentOSError("已关闭执行不得续期")
                if (existing["execution_state"] == "LEASED"
                        and now - float(existing["timestamp"]) > self.heartbeat_ttl):
                    self._expire_execution(ws, existing, "EXPIRED")
                    raise AgentOSError("执行预约已过期")
                if pid is not None and pid != existing.get("pid"):
                    raise AgentOSError("变更执行PID必须使用confirm_started")
                existing["timestamp"] = now
                persistence.atomic_write_json(hb_path, existing)
                return existing
            payload = {"session_id": session_id, "pid": pid if pid is not None else existing.get("pid"),
                       "timestamp": now, "fencing_token": ws.fencing_token}
            persistence.atomic_write_json(hb_path, payload)
            ws.status = "ACTIVE"
            ws.last_heartbeat = now
            persistence.atomic_write_json(os.path.join(ws.dir_path, "meta.json"), ws.to_dict())
            return payload

    def is_process_alive(self, pid: Optional[int]) -> bool:
        """通过 OS 信号机制检查进程是否真实存活。"""
        if not pid or pid <= 0:
            return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            # 进程存在但无权限发送信号
            return True

    def probe_worker(self, session_id: str) -> str:
        """探活指定 Worker，根据真实进程状态与心跳时间戳流转状态机。"""
        ws = self.ws_mgr.get_workspace(session_id)
        if ws.status == "CLOSED":
            return "CLOSED"

        hb_path = os.path.join(ws.dir_path, "heartbeat.json")
        if not os.path.exists(hb_path):
            new_status = "DEAD"
            self.ws_mgr.update_status(session_id, new_status)
            return new_status

        hb = persistence.read_json(hb_path)
        if "execution_state" in hb:
            with _execution_lock(self.root), workspace_mgr._lock_session(ws.dir_path):
                ws = self.ws_mgr.get_workspace(session_id)
                hb = self._managed_heartbeat(ws)
                state = hb["execution_state"]
                if state not in {"LEASED", "RUNNING"}:
                    return "CLOSED"
                elapsed = time.time() - float(hb["timestamp"])
                if state == "LEASED" and elapsed > self.heartbeat_ttl:
                    self._expire_execution(ws, hb, "EXPIRED")
                    return "CLOSED"
                if not self._controller_alive(hb) and not self._execution_pid_alive(hb):
                    self._expire_execution(ws, hb, "FAILED")
                    return "CLOSED"
                new_status = "ACTIVE" if elapsed <= self.heartbeat_ttl else "SUSPECT"
                if ws.status != new_status:
                    ws.status = new_status
                    persistence.atomic_write_json(os.path.join(ws.dir_path, "meta.json"), ws.to_dict())
                return new_status

        pid = hb.get("pid")
        last_time = hb.get("timestamp", 0.0)
        now = time.time()
        elapsed = now - last_time

        pid_alive = self.is_process_alive(pid)

        if pid_alive:
            if elapsed <= self.heartbeat_ttl:
                new_status = "ACTIVE"
            elif elapsed <= self.suspect_timeout:
                new_status = "SUSPECT"
            else:
                # 进程存在但心跳长时间未更新，可能处于深度计算阻塞或假死
                new_status = "SUSPECT"
        else:
            # 进程已死亡
            if elapsed > self.suspect_timeout or not pid:
                new_status = "DEAD"
            else:
                new_status = "DEAD"

        if new_status != ws.status:
            self.ws_mgr.update_status(session_id, new_status)
            if new_status == "DEAD":
                # 确认死亡后立即作废旧实例执行资格
                self.ws_mgr.bump_incarnation(session_id)

        return new_status

    def recover_session(
        self, session_id: str, *, requester: Optional[str] = None,
    ) -> Dict[str, Any]:
        """以真实请求者身份恢复会话；邮箱鉴权失败不得改变目标代际。"""
        pending_messages = self.ws_mgr.fetch_inbox(
            session_id, unread_only=True, requester_id=requester,
        )
        updated_ws, latest_ckpt = self.ws_mgr.recover_checkpoint(session_id)

        return {
            "session_id": session_id,
            "new_incarnation": updated_ws.incarnation,
            "new_fencing_token": updated_ws.fencing_token,
            "latest_checkpoint": latest_ckpt,
            "pending_messages_count": len(pending_messages),
            "recovered_at": time.time(),
        }

    def close_session(
        self, session_id: str, reason: str = "COMPLETED", *,
        fencing_token: Optional[str] = None,
    ) -> None:
        """幂等关闭本代；没有真实启动的预约不能计为SUCCEEDED。"""
        ws = self.ws_mgr.get_workspace(session_id)
        with _execution_lock(self.root), workspace_mgr._lock_session(ws.dir_path):
            ws = self.ws_mgr.get_workspace(session_id)
            hb_path = os.path.join(ws.dir_path, "heartbeat.json")
            hb = persistence.read_json(hb_path) if os.path.exists(hb_path) else {}
            if "execution_state" in hb:
                if fencing_token is None:
                    raise AgentOSError("执行关闭必须显式提供 fencing_token")
                hb = self._managed_heartbeat(ws, fencing_token=fencing_token)
                if hb["execution_state"] in {"LEASED", "RUNNING"}:
                    if hb.get("pid") != hb.get("controller_pid") and self._execution_pid_alive(hb):
                        raise AgentOSError("子进程仍存活，不能提前释放执行槽")
                    success = (hb["execution_state"] == "RUNNING" and hb.get("started_at") is not None
                               and str(reason).upper() in {"SUCCESS", "COMPLETED"})
                    terminal = "SUCCEEDED" if success else "FAILED"
                    now = time.time()
                    hb.update(execution_state=terminal, terminal_state=terminal,
                              completed_at=now, timestamp=now, close_reason=str(reason))
                    persistence.atomic_write_json(hb_path, hb)
            ws.status = "CLOSED"
            ws.last_heartbeat = time.time()
            persistence.atomic_write_json(os.path.join(ws.dir_path, "meta.json"), ws.to_dict())
            self._release_execution_claims(session_id)

    def cancel_worker(self, identifier: str) -> Dict[str, Any]:
        """取消指定的 Worker 进程并标记为 CANCELLED。"""
        ws = self.ws_mgr.find_workspace(identifier)
        if not ws:
            raise AgentOSError(f"未找到 run_id 或 session_id 为 {identifier} 的运行空间")
        hb_path = os.path.join(ws.dir_path, "heartbeat.json")
        pid = None
        if os.path.exists(hb_path):
            hb = persistence.read_json(hb_path)
            pid = hb.get("pid")

        killed = False
        if pid and self.is_process_alive(pid) and pid != os.getpid():
            try:
                os.kill(pid, signal.SIGTERM)
                time.sleep(0.5)
                if self.is_process_alive(pid):
                    os.kill(pid, signal.SIGKILL)
                killed = True
            except OSError:
                pass

        self.close_session(ws.session_id, reason="CANCELLED", fencing_token=ws.fencing_token)
        ckpt_data = {
            "task_id": ws.task_id,
            "status": "CANCELLED",
            "cancelled_at": time.time(),
            "reason": "Cancelled by operator or supervisor",
        }
        self.ws_mgr.save_checkpoint(ws.session_id, ckpt_data, ws.fencing_token)
        return {
            "session_id": ws.session_id,
            "run_id": ws.run_id,
            "pid": pid,
            "killed": killed,
            "status": "CANCELLED",
        }

    def query_worker(self, identifier: str) -> Dict[str, Any]:
        """查询指定的 Worker 状态与最新心跳/检查点。"""
        ws = self.ws_mgr.find_workspace(identifier)
        if not ws:
            raise AgentOSError(f"未找到 run_id 或 session_id 为 {identifier} 的运行空间")
        current_status = self.probe_worker(ws.session_id)
        ws = self.ws_mgr.get_workspace(ws.session_id)
        hb_path = os.path.join(ws.dir_path, "heartbeat.json")
        hb_data = {}
        if os.path.exists(hb_path):
            hb_data = persistence.read_json(hb_path)

        latest_ckpt = self.ws_mgr.get_latest_checkpoint(ws.session_id)
        return {
            "session_id": ws.session_id,
            "run_id": ws.run_id,
            "incarnation": ws.incarnation,
            "model_class": ws.model_class,
            "task_id": ws.task_id,
            "status": current_status,
            "fencing_token": ws.fencing_token,
            "pid": hb_data.get("pid"),
            "last_heartbeat": hb_data.get("timestamp"),
            "latest_checkpoint": latest_ckpt,
            "execution_state": hb_data.get("execution_state"),
            "worker_id": hb_data.get("worker_id"),
            "capacity": hb_data.get("capacity"),
            "task_key": hb_data.get("task_key"),
            "started_at": hb_data.get("started_at"),
            "completed_at": hb_data.get("completed_at"),
        }
