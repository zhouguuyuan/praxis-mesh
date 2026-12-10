"""与 Provider、Runtime 实现和交互入口无关的核心数据。"""
from dataclasses import dataclass, field
from typing import Any, Literal

RunStatus = Literal["pending", "running", "succeeded", "failed", "blocked", "cancelled", "unknown"]
TERMINAL_RUN = frozenset({"succeeded", "failed", "blocked", "cancelled", "unknown"})
TERMINAL_TASK = frozenset({"succeeded", "failed", "cancelled"})


@dataclass(frozen=True)
class Capability:
    name: str
    supported: bool
    detail: str = ""


@dataclass(frozen=True)
class Agent:
    id: str
    runtime: str
    role: Literal["coordinator", "worker"] = "worker"
    model_requirement: str | None = None
    capabilities: tuple[Capability, ...] = ()


@dataclass(frozen=True)
class Workspace:
    id: str
    root: str
    kind: str
    status: str
    created_at: float
    touched_at: float
    external_policy: str = "deny"


@dataclass(frozen=True)
class Task:
    id: str
    workspace_id: str
    slice_id: str
    goal: str
    context: str
    constraints: tuple[str, ...]
    acceptance: tuple[str, ...]
    status: str
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class Run:
    id: str
    task_id: str
    runtime: str
    status: RunStatus
    session_id: str | None = None
    process_exit_code: int | None = None
    result: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Context:
    id: str
    scope: Literal["global", "workspace", "task", "session"]
    owner_id: str
    content: str
    source: str
    kind: str
    valid: bool = True
