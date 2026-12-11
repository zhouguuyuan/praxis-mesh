"""AgentOS 2.0 结构化协作协议与消息信封。

实现版本化协议，包含：
- MessageEnvelope: 跨会话消息信封，带 ACK、幂等去重与因果关联
- TaskSpec: 优模型对次模型的结构化任务派发契约
- TaskResult: 次模型执行结果与可核验证据
- RunTrace: 运行轨迹、Token 与成本追踪
"""
from __future__ import annotations

import time
import uuid
from typing import Any, Dict, List, Optional

from AgentOS.core import schema
from AgentOS.core.errors import AgentOSError


class ProtocolValidationError(AgentOSError):
    """协议校验失败异常。"""
    pass


class StaleIncarnationError(AgentOSError):
    """代际过期或 Fencing Token 无效异常。"""
    pass


def generate_fencing_token(session_id: str, incarnation: int) -> str:
    """生成隔离屏障令牌 (Fencing Token)。"""
    return f"{session_id}:{incarnation}"


def validate_fencing_token(token: str, expected_session_id: str, current_incarnation: int) -> bool:
    """校验 Fencing Token 是否有效且与当前代际一致。"""
    if not token or ":" not in token:
        return False
    parts = token.split(":", 1)
    if parts[0] != expected_session_id:
        return False
    try:
        inc = int(parts[1])
        return inc == current_incarnation
    except ValueError:
        return False


class MessageEnvelope:
    """跨会话结构化消息信封。"""

    def __init__(
        self,
        *,
        message_id: Optional[str] = None,
        conversation_id: Optional[str] = None,
        sender: str,
        recipient: str,
        message_type: str,
        body: Dict[str, Any],
        task_id: str = "",
        created_at: Optional[float] = None,
        expires_at: Optional[float] = None,
        reply_to: Optional[str] = None,
        priority: str = "NORMAL",
        fencing_token: str = "",
        ack: bool = False,
    ):
        self.message_id = message_id or f"AGOS-MSG-{uuid.uuid4().hex[:12]}"
        self.conversation_id = conversation_id or f"conv-{uuid.uuid4().hex[:8]}"
        self.sender = sender
        self.recipient = recipient
        self.message_type = message_type.upper()
        self.body = body
        self.task_id = task_id
        self.created_at = created_at or time.time()
        self.expires_at = expires_at
        self.reply_to = reply_to
        self.priority = priority.upper()
        self.fencing_token = fencing_token
        self.ack = ack

    def to_dict(self) -> Dict[str, Any]:
        return {
            "message_id": self.message_id,
            "conversation_id": self.conversation_id,
            "sender": self.sender,
            "recipient": self.recipient,
            "message_type": self.message_type,
            "task_id": self.task_id,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "body": self.body,
            "reply_to": self.reply_to,
            "priority": self.priority,
            "fencing_token": self.fencing_token,
            "ack": self.ack,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> MessageEnvelope:
        schema_def = schema.load("message")
        errors = schema.validate(data, schema_def)
        if errors:
            raise ProtocolValidationError(f"MessageEnvelope 校验失败: {errors}")
        return cls(
            message_id=data["message_id"],
            conversation_id=data["conversation_id"],
            sender=data["sender"],
            recipient=data["recipient"],
            message_type=data["message_type"],
            task_id=data.get("task_id", ""),
            created_at=data.get("created_at"),
            expires_at=data.get("expires_at"),
            body=data["body"],
            reply_to=data.get("reply_to"),
            priority=data.get("priority", "NORMAL"),
            fencing_token=data.get("fencing_token", ""),
            ack=data.get("ack", False),
        )

    def is_expired(self, current_time: Optional[float] = None) -> bool:
        if self.expires_at is None:
            return False
        now = current_time or time.time()
        return now > self.expires_at

    def create_ack(self, sender: str) -> MessageEnvelope:
        """为当前消息创建对应的 ACK 回执信封。"""
        return MessageEnvelope(
            conversation_id=self.conversation_id,
            sender=sender,
            recipient=self.sender,
            message_type="ACK",
            task_id=self.task_id,
            reply_to=self.message_id,
            body={"acked_message_id": self.message_id, "timestamp": time.time()},
            priority=self.priority,
            fencing_token=self.fencing_token,
            ack=True,
        )


class TaskSpec:
    """优模型对次模型的任务规格契约。"""

    def __init__(
        self,
        *,
        task_id: str,
        mission_id: str,
        title: str,
        description: str,
        requirements: List[str],
        acceptance_criteria: List[str],
        context_summary: str = "",
        owned_files: Optional[List[str]] = None,
        allowed_tools: Optional[List[str]] = None,
        forbidden_actions: Optional[List[str]] = None,
        target_model_tier: str = "subordinate",
        timeout_seconds: float = 300.0,
        fencing_token: str = "",
        resource_request: Optional[Dict[str, Any]] = None,
        targets: list[dict[str, str]] | None = None,
    ):
        if resource_request is not None:
            import math
            if not isinstance(resource_request, dict):
                raise ProtocolValidationError("resource_request 必须是对象")
            allowed = {"cpu", "memory_mb", "wait_seconds", "kind"}
            if (set(resource_request) - allowed
                    or not {"cpu", "memory_mb"} <= resource_request.keys()):
                raise ProtocolValidationError("resource_request 要求cpu/memory_mb且不接受未知键")
            for key in ("cpu", "memory_mb"):
                value = resource_request[key]
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    raise ProtocolValidationError(f"resource_request.{key} 必须是正整数")
            wait = resource_request.get("wait_seconds", 0)
            if (isinstance(wait, bool) or not isinstance(wait, (int, float))
                    or not math.isfinite(wait) or not 0 <= wait <= 300):
                raise ProtocolValidationError("resource_request.wait_seconds 必须为0..300有限秒")
            if resource_request.get("kind", "cpu") not in ("cpu", "memory", "io", "gpu"):
                raise ProtocolValidationError("resource_request.kind 未定义")
        from AgentOS.coop.coordination import normalize_targets

        self.targets = normalize_targets(targets or [])
        self.resource_request = dict(resource_request) if resource_request is not None else None
        self.task_id = task_id
        self.mission_id = mission_id
        self.title = title
        self.description = description
        self.requirements = list(requirements)
        self.acceptance_criteria = list(acceptance_criteria)
        self.context_summary = context_summary
        self.owned_files = list(owned_files or [])
        self.allowed_tools = list(["Bash", "Read", "Edit", "Write"] if allowed_tools is None else allowed_tools)
        self.forbidden_actions = list(forbidden_actions or [])
        self.target_model_tier = target_model_tier.lower()
        self.timeout_seconds = timeout_seconds
        self.fencing_token = fencing_token

    def to_dict(self) -> Dict[str, Any]:
        return {
            **({"resource_request": dict(self.resource_request)} if self.resource_request is not None else {}),
            "task_id": self.task_id,
            "mission_id": self.mission_id,
            "title": self.title,
            "description": self.description,
            "context_summary": self.context_summary,
            "requirements": self.requirements,
            "acceptance_criteria": self.acceptance_criteria,
            "owned_files": self.owned_files,
            "targets": self.targets,
            "allowed_tools": self.allowed_tools,
            "forbidden_actions": self.forbidden_actions,
            "target_model_tier": self.target_model_tier,
            "timeout_seconds": self.timeout_seconds,
            "fencing_token": self.fencing_token,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> TaskSpec:
        schema_def = schema.load("task_spec")
        errors = schema.validate(data, schema_def)
        if errors:
            raise ProtocolValidationError(f"TaskSpec 校验失败: {errors}")
        return cls(
            task_id=data["task_id"],
            mission_id=data["mission_id"],
            title=data["title"],
            description=data["description"],
            requirements=data["requirements"],
            acceptance_criteria=data["acceptance_criteria"],
            context_summary=data.get("context_summary", ""),
            owned_files=data.get("owned_files"),
            allowed_tools=data.get("allowed_tools"),
            forbidden_actions=data.get("forbidden_actions"),
            target_model_tier=data.get("target_model_tier", "subordinate"),
            timeout_seconds=data.get("timeout_seconds", 300.0),
            fencing_token=data.get("fencing_token", ""),
            resource_request=data.get("resource_request"),
            targets=data.get("targets"),
        )


class TaskResult:
    """任务执行结果与可核验证据。"""

    def __init__(
        self,
        *,
        task_id: str,
        status: str,
        summary: str,
        modified_files: Optional[List[str]] = None,
        verification_commands: Optional[List[str]] = None,
        verification_readings: Optional[List[str]] = None,
        evidence_paths: Optional[List[str]] = None,
        token_usage: Optional[Dict[str, Any]] = None,
        blockers: Optional[List[str]] = None,
        fencing_token: str = "",
        knowledge_changes: list[dict[str, Any]] | None = None,
    ):
        self.knowledge_changes = knowledge_changes
        self.task_id = task_id
        self.status = status.upper()
        self.summary = summary
        self.modified_files = list(modified_files or [])
        self.verification_commands = list(verification_commands or [])
        self.verification_readings = list(verification_readings or [])
        self.evidence_paths = list(evidence_paths or [])
        self.token_usage = token_usage or {}
        self.blockers = list(blockers or [])
        self.fencing_token = fencing_token

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "status": self.status,
            "summary": self.summary,
            "modified_files": self.modified_files,
            **({"knowledge_changes": self.knowledge_changes}
               if self.knowledge_changes is not None else {}),
            "verification_commands": self.verification_commands,
            "verification_readings": self.verification_readings,
            "evidence_paths": self.evidence_paths,
            "token_usage": self.token_usage,
            "blockers": self.blockers,
            "fencing_token": self.fencing_token,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> TaskResult:
        schema_def = schema.load("task_result")
        errors = schema.validate(data, schema_def)
        if errors:
            raise ProtocolValidationError(f"TaskResult 校验失败: {errors}")
        return cls(
            task_id=data["task_id"],
            status=data["status"],
            summary=data["summary"],
            modified_files=data.get("modified_files"),
            verification_commands=data.get("verification_commands"),
            verification_readings=data.get("verification_readings"),
            evidence_paths=data.get("evidence_paths"),
            token_usage=data.get("token_usage"),
            blockers=data.get("blockers"),
            fencing_token=data.get("fencing_token", ""),
            knowledge_changes=data.get("knowledge_changes"),
        )


class RunTrace:
    """执行轨迹与成本审计。"""

    def __init__(
        self,
        *,
        run_id: str,
        session_id: str,
        incarnation: int,
        model_used: str,
        provider: str = "",
        turn_count: int = 1,
        duration_seconds: float = 0.0,
        total_cost_usd: float = 0.0,
        exit_code: int = 0,
        fencing_token: str = "",
    ):
        self.run_id = run_id
        self.session_id = session_id
        self.incarnation = incarnation
        self.model_used = model_used
        self.provider = provider
        self.turn_count = turn_count
        self.duration_seconds = duration_seconds
        self.total_cost_usd = total_cost_usd
        self.exit_code = exit_code
        self.fencing_token = fencing_token or generate_fencing_token(session_id, incarnation)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "incarnation": self.incarnation,
            "model_used": self.model_used,
            "provider": self.provider,
            "turn_count": self.turn_count,
            "duration_seconds": self.duration_seconds,
            "total_cost_usd": self.total_cost_usd,
            "exit_code": self.exit_code,
            "fencing_token": self.fencing_token,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> RunTrace:
        schema_def = schema.load("run_trace")
        errors = schema.validate(data, schema_def)
        if errors:
            raise ProtocolValidationError(f"RunTrace 校验失败: {errors}")
        return cls(
            run_id=data["run_id"],
            session_id=data["session_id"],
            incarnation=data["incarnation"],
            model_used=data["model_used"],
            provider=data.get("provider", ""),
            turn_count=data.get("turn_count", 1),
            duration_seconds=data.get("duration_seconds", 0.0),
            total_cost_usd=data.get("total_cost_usd", 0.0),
            exit_code=data.get("exit_code", 0),
            fencing_token=data.get("fencing_token", ""),
        )
