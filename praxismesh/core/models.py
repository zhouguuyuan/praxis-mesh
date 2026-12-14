"""Core data independent of Provider/Runtime implementations and interaction entry points."""
from dataclasses import dataclass, field
from typing import Any, Literal

RunStatus = Literal["pending", "running", "succeeded", "failed", "blocked", "cancelled", "unknown"]
TERMINAL_RUN = frozenset({"succeeded", "failed", "blocked", "cancelled", "unknown"})
TERMINAL_TASK = frozenset({"succeeded", "done", "failed", "cancelled"})


@dataclass(frozen=True)
class Capability:
    name: str
    supported: bool
    detail: str = ""


@dataclass(frozen=True)
class Agent:
    id: str
    runtime: str
    organization_id: str
    workspace_id: str
    model: str | None = None
    lifecycle: str = "alive"
    work_status: str = "idle"
    heartbeat_at: float = 0
    incarnation: int = 1
    capabilities: tuple[str, ...] = ()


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
    owner_role_id: str | None = None
    priority: int = 0
    progress: dict[str, Any] = field(default_factory=dict)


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
