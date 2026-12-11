"""AgentOS 2.0 会话运行空间与代际屏障隔离管理器。

管理会话运行空间（Session Workspace）：
- 唯一运行身份：session_id, run_id, incarnation, model_class, task_id
- 代际屏障令牌（Fencing Token）：防止失联复活的旧进程踩踏新实例状态
- 结构化会话目录：inbox, outbox, checkpoints, scratch, artifacts
- 原子操作与锁保护：严防并发覆盖
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import time
import uuid
from typing import Any, Dict, List, Optional

from AgentOS.coop import protocol, workspace
from AgentOS.core import identity, persistence
from AgentOS.core.errors import AgentOSError


def _workspaces_dir(root: str = "") -> str:
    path = os.path.join(persistence.store_root(root), "coop", "workspaces")
    os.makedirs(path, exist_ok=True)
    return path


def _session_dir(session_id: str, root: str = "") -> str:
    return os.path.join(_workspaces_dir(root), session_id)


def _lock_session(s_dir: str):
    lock_file = os.path.join(s_dir, ".lock")
    handle = open(lock_file, "a+b")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    return handle


def _slice_registry(root: str):
    from AgentOS.coop.task_slices import SliceRegistry

    path = os.path.join(persistence.store_root(root), "coop", "task_slices.json")
    return SliceRegistry(path)


def _authorize_pair(root: str, sender_id: str, recipient_id: str) -> None:
    registry = _slice_registry(root)
    try:
        registry.resolve(sender_id)
        registry.resolve(recipient_id)
    except AgentOSError as exc:
        raise AgentOSError(
            f"消息端点未绑定可信任务片：{sender_id!r} -> {recipient_id!r}"
        ) from exc
    if not registry.allow(sender_id, recipient_id):
        raise AgentOSError(
            f"拒绝跨任务片或无效消息端点：{sender_id!r} -> {recipient_id!r}"
        )


def _authorize_requester(root: str, session_id: str, requester_id: str | None) -> None:
    if requester_id is None:
        raise AgentOSError("请求者必须提供可信任务片身份")
    registry = _slice_registry(root)
    try:
        target = registry.resolve(session_id)
        requester = registry.resolve(requester_id)
    except AgentOSError as exc:
        raise AgentOSError(
            f"请求者或目标会话未绑定可信任务片：{requester_id!r} -> {session_id!r}"
        ) from exc
    if requester["task_slice_id"] != target["task_slice_id"]:
        raise AgentOSError(
            f"拒绝跨任务片读取会话 {session_id!r}：请求者 {requester_id!r}"
        )


def _authorize_message_data(
    root: str, data: Dict[str, Any], expected_recipient: str | None = None
) -> None:
    if not isinstance(data, dict):
        raise AgentOSError("历史消息不是对象，默认隔离")
    sender = data.get("sender")
    recipient = data.get("recipient")
    if expected_recipient is not None and recipient != expected_recipient:
        raise AgentOSError("历史消息接收者与收件箱目标不一致，默认隔离")
    _authorize_pair(root, sender, recipient)


class SessionWorkspace:
    """单个会话的运行空间实例。"""

    def __init__(
        self,
        *,
        session_id: str,
        run_id: str,
        incarnation: int,
        model_class: str,
        task_id: str = "",
        owned_files: Optional[List[str]] = None,
        status: str = "ACTIVE",
        created_at: Optional[float] = None,
        last_heartbeat: Optional[float] = None,
        root: str = "",
    ):
        self.session_id = session_id
        self.run_id = run_id
        self.incarnation = incarnation
        self.model_class = model_class
        self.task_id = task_id
        self.owned_files = list(owned_files or [])
        self.status = status.upper()
        self.created_at = created_at or time.time()
        self.last_heartbeat = last_heartbeat or time.time()
        self.root = root

    @property
    def fencing_token(self) -> str:
        return protocol.generate_fencing_token(self.session_id, self.incarnation)

    @property
    def dir_path(self) -> str:
        return _session_dir(self.session_id, self.root)

    @property
    def inbox_dir(self) -> str:
        return os.path.join(self.dir_path, "inbox")

    @property
    def archive_dir(self) -> str:
        return os.path.join(self.dir_path, "archive")

    @property
    def checkpoints_dir(self) -> str:
        return os.path.join(self.dir_path, "checkpoints")

    @property
    def scratch_dir(self) -> str:
        return os.path.join(self.dir_path, "scratch")

    @property
    def artifacts_dir(self) -> str:
        return os.path.join(self.dir_path, "artifacts")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "run_id": self.run_id,
            "incarnation": self.incarnation,
            "model_class": self.model_class,
            "task_id": self.task_id,
            "owned_files": self.owned_files,
            "status": self.status,
            "fencing_token": self.fencing_token,
            "created_at": self.created_at,
            "last_heartbeat": self.last_heartbeat,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any], root: str = "") -> SessionWorkspace:
        return cls(
            session_id=data["session_id"],
            run_id=data["run_id"],
            incarnation=data.get("incarnation", 1),
            model_class=data.get("model_class", "subordinate"),
            task_id=data.get("task_id", ""),
            owned_files=data.get("owned_files"),
            status=data.get("status", "ACTIVE"),
            created_at=data.get("created_at"),
            last_heartbeat=data.get("last_heartbeat"),
            root=root,
        )


class WorkspaceManager:
    """运行空间全生命周期管理器。"""

    def __init__(self, root: str = ""):
        self.root = root

    def init_workspace(
        self,
        *,
        session_id: Optional[str] = None,
        run_id: Optional[str] = None,
        model_class: str = "subordinate",
        task_id: str = "",
        owned_files: Optional[List[str]] = None,
    ) -> SessionWorkspace:
        """初始化一个新会话运行空间并声明独占文件。"""
        s_id = session_id or str(uuid.uuid4())
        r_id = run_id or f"run-{uuid.uuid4().hex[:8]}"
        files = sorted(set(str(f).strip() for f in (owned_files or []) if str(f).strip()))

        # 校验文件冲突 (复用现有 AgentOS workspace 冲突检查机制)
        if files:
            conflicts = workspace.check_conflict(proposed_files=files, current_session_id=s_id, root=self.root)
            if conflicts:
                conf_info = ", ".join(f"{c['file']} (held by {c['held_by_session']})" for c in conflicts)
                raise AgentOSError(f"工作区文件所有权冲突: {conf_info}")
            # 登记入既有 workspace 体系
            workspace.claim_workspace(
                session_id=s_id,
                owned_files=files,
                scratch_dir=_session_dir(s_id, self.root),
                root=self.root
            )

        ws = SessionWorkspace(
            session_id=s_id,
            run_id=r_id,
            incarnation=1,
            model_class=model_class,
            task_id=task_id,
            owned_files=files,
            root=self.root,
        )

        s_dir = ws.dir_path
        os.makedirs(ws.inbox_dir, exist_ok=True)
        os.makedirs(ws.archive_dir, exist_ok=True)
        os.makedirs(ws.checkpoints_dir, exist_ok=True)
        os.makedirs(ws.scratch_dir, exist_ok=True)
        os.makedirs(ws.artifacts_dir, exist_ok=True)

        meta_path = os.path.join(s_dir, "meta.json")
        persistence.atomic_write_json(meta_path, ws.to_dict())
        return ws

    def get_workspace(self, session_id: str) -> SessionWorkspace:
        s_dir = _session_dir(session_id, self.root)
        meta_path = os.path.join(s_dir, "meta.json")
        if not os.path.exists(meta_path):
            raise AgentOSError(f"未找到 session_id 为 {session_id} 的运行空间")
        data = persistence.read_json(meta_path)
        return SessionWorkspace.from_dict(data, root=self.root)

    def bump_incarnation(self, session_id: str) -> SessionWorkspace:
        """提升会话代际，立即使旧实例的 Fencing Token 作废。"""
        s_dir = _session_dir(session_id, self.root)
        with _lock_session(s_dir):
            ws = self.get_workspace(session_id)
            ws.incarnation += 1
            ws.last_heartbeat = time.time()
            meta_path = os.path.join(s_dir, "meta.json")
            persistence.atomic_write_json(meta_path, ws.to_dict())
            return ws

    def verify_fencing(self, session_id: str, fencing_token: str) -> None:
        """核验证验屏障令牌是否匹配最新代际。"""
        ws = self.get_workspace(session_id)
        if not protocol.validate_fencing_token(fencing_token, session_id, ws.incarnation):
            raise protocol.StaleIncarnationError(
                f"Fencing Token 已失效: 收到 {fencing_token}, 当前期望代际为 {ws.fencing_token}"
            )

    def send_message(
        self,
        envelope: protocol.MessageEnvelope,
        *,
        sender_id: str | None = None,
    ) -> None:
        """由可信当前会话向目标投递消息；信封身份不能替代调用方身份。"""
        if sender_id is None:
            raise AgentOSError("发送者必须提供可信当前会话身份")
        if sender_id != envelope.sender:
            raise AgentOSError(
                f"调用方 {sender_id!r} 与信封 sender {envelope.sender!r} 不一致"
            )
        _authorize_pair(self.root, sender_id, envelope.recipient)
        recipient_dir = _session_dir(envelope.recipient, self.root)
        if not os.path.exists(recipient_dir):
            raise AgentOSError(f"目标接收者运行空间不存在: {envelope.recipient}")

        with _lock_session(recipient_dir):
            inbox_dir = os.path.join(recipient_dir, "inbox")
            os.makedirs(inbox_dir, exist_ok=True)
            msg_path = os.path.join(inbox_dir, f"{envelope.message_id}.json")
            persistence.atomic_write_json(msg_path, envelope.to_dict())

    def fetch_inbox(
        self,
        session_id: str,
        *,
        unread_only: bool = True,
        mark_as_read: bool = False,
        requester_id: str | None = None,
    ) -> List[protocol.MessageEnvelope]:
        """增量读取收件箱；未知、伪造或跨片历史消息留在原地并隔离。"""
        _authorize_requester(self.root, session_id, requester_id)
        ws = self.get_workspace(session_id)
        s_dir = ws.dir_path
        with _lock_session(s_dir):
            inbox_dir = ws.inbox_dir
            if not os.path.exists(inbox_dir):
                return []
            envelopes = []
            for fname in sorted(os.listdir(inbox_dir)):
                if fname.endswith(".json") and not fname.startswith("."):
                    fpath = os.path.join(inbox_dir, fname)
                    try:
                        data = persistence.read_json(fpath)
                        _authorize_message_data(self.root, data, session_id)
                        env = protocol.MessageEnvelope.from_dict(data)
                    except (AgentOSError, OSError, ValueError):
                        continue
                    if unread_only and env.ack:
                        continue
                    envelopes.append(env)
                    if mark_as_read and not env.ack:
                        env.ack = True
                        persistence.atomic_write_json(fpath, env.to_dict())
            return envelopes

    def ack_message(
        self,
        session_id: str,
        message_id: str,
        *,
        requester_id: str | None = None,
    ) -> protocol.MessageEnvelope:
        """确认可信同片消息，并移入归档区；隔离历史消息不作改动。"""
        _authorize_requester(self.root, session_id, requester_id)
        ws = self.get_workspace(session_id)
        s_dir = ws.dir_path
        with _lock_session(s_dir):
            msg_path = os.path.join(ws.inbox_dir, f"{message_id}.json")
            if not os.path.exists(msg_path):
                raise AgentOSError(f"收件箱中未找到消息: {message_id}")
            try:
                data = persistence.read_json(msg_path)
                _authorize_message_data(self.root, data, session_id)
                env = protocol.MessageEnvelope.from_dict(data)
            except (AgentOSError, OSError, ValueError) as exc:
                raise AgentOSError(
                    f"消息 {message_id} 未通过可信任务片校验，保持隔离"
                ) from exc
            env.ack = True
            # 移动到 archive
            archive_path = os.path.join(ws.archive_dir, f"{message_id}.json")
            persistence.atomic_write_json(archive_path, env.to_dict())
            os.remove(msg_path)
            return env

    def save_checkpoint(
        self,
        session_id: str,
        checkpoint_data: Dict[str, Any],
        fencing_token: str,
    ) -> str:
        """在屏障令牌保护下保存执行检查点。"""
        self.verify_fencing(session_id, fencing_token)
        ws = self.get_workspace(session_id)
        s_dir = ws.dir_path
        with _lock_session(s_dir):
            ckpt_id = f"ckpt-{int(time.time()*1000)}"
            record = {
                "checkpoint_id": ckpt_id,
                "session_id": session_id,
                "fencing_token": fencing_token,
                "timestamp": time.time(),
                "data": checkpoint_data,
            }
            ckpt_path = os.path.join(ws.checkpoints_dir, f"{ckpt_id}.json")
            persistence.atomic_write_json(ckpt_path, record)
            # 同时更新 latest 指针
            latest_path = os.path.join(ws.checkpoints_dir, "latest.json")
            persistence.atomic_write_json(latest_path, record)
            return ckpt_id

    def get_latest_checkpoint(self, session_id: str) -> Optional[Dict[str, Any]]:
        ws = self.get_workspace(session_id)
        latest_path = os.path.join(ws.checkpoints_dir, "latest.json")
        if not os.path.exists(latest_path):
            return None
        return persistence.read_json(latest_path)

    def store_artifact(
        self,
        session_id: str,
        artifact_name: str,
        content: str,
        fencing_token: str,
    ) -> str:
        """存储执行成果与核验证据。"""
        self.verify_fencing(session_id, fencing_token)
        ws = self.get_workspace(session_id)
        s_dir = ws.dir_path
        with _lock_session(s_dir):
            clean_name = os.path.basename(artifact_name)
            art_path = os.path.join(ws.artifacts_dir, clean_name)
            with open(art_path, "w", encoding="utf-8") as f:
                f.write(content)
            return art_path

    def update_status(self, session_id: str, status: str) -> SessionWorkspace:
        s_dir = _session_dir(session_id, self.root)
        with _lock_session(s_dir):
            ws = self.get_workspace(session_id)
            ws.status = status.upper()
            ws.last_heartbeat = time.time()
            meta_path = os.path.join(s_dir, "meta.json")
            persistence.atomic_write_json(meta_path, ws.to_dict())
            return ws

    def find_workspace(self, identifier: str) -> Optional[SessionWorkspace]:
        """按 session_id 或 run_id 检索运行空间。"""
        # 1. 尝试直接以 session_id 解析
        s_dir = _session_dir(identifier, self.root)
        meta_path = os.path.join(s_dir, "meta.json")
        if os.path.exists(meta_path):
            try:
                data = persistence.read_json(meta_path)
                return SessionWorkspace.from_dict(data, root=self.root)
            except Exception:
                pass
        # 2. 遍历扫描所有运行空间
        ws_root = _workspaces_dir(self.root)
        if not os.path.exists(ws_root):
            return None
        for s_name in os.listdir(ws_root):
            m_path = os.path.join(ws_root, s_name, "meta.json")
            if os.path.isfile(m_path):
                try:
                    data = persistence.read_json(m_path)
                    if data.get("run_id") == identifier or data.get("session_id") == identifier:
                        return SessionWorkspace.from_dict(data, root=self.root)
                except Exception:
                    continue
        return None

    def list_workspaces(self) -> List[SessionWorkspace]:
        """列出所有已存在的会话空间。"""
        ws_root = _workspaces_dir(self.root)
        if not os.path.exists(ws_root):
            return []
        workspaces = []
        for s_name in sorted(os.listdir(ws_root)):
            m_path = os.path.join(ws_root, s_name, "meta.json")
            if os.path.isfile(m_path):
                try:
                    data = persistence.read_json(m_path)
                    workspaces.append(SessionWorkspace.from_dict(data, root=self.root))
                except Exception:
                    continue
        return workspaces
