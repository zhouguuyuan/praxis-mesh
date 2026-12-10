"""执行角色隔离的离线纯策略原型，不是认证、授权服务或安全边界。

SUPER/SUB/VERIFIER 是执行职责，与模型、提示词、请求头及五类工程职责分离。
本模块不读取 JSON、环境变量、transcript、时钟、文件、网络或平台配置；
不提供 from_dict、角色推断、令牌签发、Hook 输出或真实派发入口。

调用方须在模块之外建立信任，并分别提供会话持有的 ExecutionBinding、控制器
当前 ControllerSnapshot、平台裁决和可信当前时间。Python 对象可被同进程代码
任意构造：类型与 frozen 只用于检查契约，绝不证明它们来自可信控制器。
若从任意 JSON/请求头直接构造这些对象，其可信前提不成立，不能部署为安全边界。

正向结果仅表示输入快照满足纯策略，不授予平台权限，不代表派发/写入成功。
调用方仍须保证 Action 与真实工具副作用一致；本模块不分类工具、不解析脚本。
派发只检查授权目标，不签发子任务绑定，也不继承父任务写域或执行租约。
本原型没有可信控制器、隔离运行时或实际 Hook 接入；符号链接边界、DAG 启动前
重验及原子派发仍未完成。快照检查与实际执行之间也没有消除 TOCTOU。
READ 没有路径白名单，只校验路径词法，不证明读取范围受限。
拒绝不跨调用记忆：后续结果只取决于新输入，不能据此洗白先前平台拒绝；
真实执行层仍须提供权威拒绝记录与禁止绕道的执行机制。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
import posixpath


PROTOTYPE_BOUNDARY = (
    "离线纯策略原型：没有可信控制器、隔离运行时或实际 Hook 接入；"
    "符号链接边界、DAG 启动前重验与原子派发仍未完成；eligible 不授予平台权限。"
)


class ExecutionRole(Enum):
    SUPER = "SUPER"
    SUB = "SUB"
    VERIFIER = "VERIFIER"


class Action(Enum):
    READ = "READ"
    WRITE = "WRITE"
    DISPATCH = "DISPATCH"


class PlatformVerdict(Enum):
    ALLOW = "ALLOW"
    DENY = "DENY"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class DispatchTarget:
    """拟派发的目标，不是会话身份；只能引用同项目内显式批准的子任务。"""

    project_id: str
    task_id: str
    role: ExecutionRole


@dataclass(frozen=True)
class ExecutionScope:
    """明确的文件与子任务白名单，无 glob 或隐式目录递归授权。

    write_paths 是项目相对的精确文件路径；目录名不授权其子路径。
    空元组表示没有对应能力，而不是全项目授权。
    """

    write_paths: tuple[str, ...] = ()
    dispatch_targets: tuple[DispatchTarget, ...] = ()


@dataclass(frozen=True)
class ExecutionBinding:
    """由调用方可信通道提供的会话绑定；本类本身不是不可伪造凭据。"""

    project_id: str
    session_id: str
    task_id: str
    plan_id: str
    plan_version: int
    lease_generation: int
    role: ExecutionRole
    scope: ExecutionScope
    expires_at: float


@dataclass(frozen=True)
class ControllerSnapshot:
    """当前权威快照及平台裁决的显式输入；本模块不生产或验证其来源。"""

    current_binding: ExecutionBinding
    platform_verdict: PlatformVerdict


@dataclass(frozen=True)
class Operation:
    """动作意图：不接受调用者自报的执行角色、模型名或权限覆盖开关。"""

    project_id: str
    session_id: str
    task_id: str
    plan_id: str
    plan_version: int
    lease_generation: int
    action: Action
    paths: tuple[str, ...] = ()
    target: DispatchTarget | None = None


@dataclass(frozen=True)
class PolicyDecision:
    """eligible 仅是策略条件满足；它不是平台 allow，也不是执行收据。"""

    eligible: bool
    code: str
    reason: str
    boundary: str = PROTOTYPE_BOUNDARY

    def __bool__(self) -> bool:
        """禁止将结构化结果当成权限布尔值，包括 eligible=True 的结果。"""
        raise TypeError("PolicyDecision 不支持布尔判断；请显式检查 decision.eligible")


def _deny(code: str, reason: str) -> PolicyDecision:
    return PolicyDecision(False, code, reason)


def _text(value) -> bool:
    return (isinstance(value, str) and bool(value) and value == value.strip()
            and not any(ord(char) < 32 or ord(char) == 127 for char in value))


def _positive_int(value) -> bool:
    return type(value) is int and value > 0


def _finite_time(value) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _path(value) -> str | None:
    """只作词法检查，不读文件或解析符号链接；拒绝歧义而非猜测实际目标。"""
    if (not _text(value) or value.startswith("/") or chr(92) in value
            or any(char in value for char in "*?[]:{}")
            or ".." in value.split("/")):
        return None
    normalized = posixpath.normpath(value)
    return None if normalized == "." else normalized


def _target_valid(target) -> bool:
    return (type(target) is DispatchTarget and _text(target.project_id)
            and _text(target.task_id) and type(target.role) is ExecutionRole)


def _identity_valid(value) -> bool:
    return (all(_text(getattr(value, name)) for name in
                ("project_id", "session_id", "task_id", "plan_id"))
            and _positive_int(value.plan_version) and _positive_int(value.lease_generation))


def _binding_valid(binding) -> bool:
    if (type(binding) is not ExecutionBinding or not _identity_valid(binding)
            or type(binding.role) is not ExecutionRole or not _finite_time(binding.expires_at)
            or type(binding.scope) is not ExecutionScope):
        return False
    scope = binding.scope
    return (type(scope.write_paths) is tuple and all(_path(path) is not None for path in scope.write_paths)
            and type(scope.dispatch_targets) is tuple
            and all(_target_valid(target) and target.project_id == binding.project_id
                    for target in scope.dispatch_targets))


def evaluate(operation: Operation, *, binding: ExecutionBinding | None = None,
             controller: ControllerSnapshot | None = None,
             now: float | None = None) -> PolicyDecision:
    """只比较显式输入，无 I/O、全局状态、权限提升或自动重试。

    所有动作均要求有效绑定；对写入/派发尤其不允许缺失或过期时降级放行。
    平台 DENY 优先于任何角色/范围，UNKNOWN 或非枚举值也不视为已授权。
    SUPER 只读/派发 SUB 或 VERIFIER；SUB 只读/范围内写入，不递归派发；
    VERIFIER 只读。本原型刻意不提供 SUPER 文档写入或 VERIFIER 证据写入豁免。
    """
    if type(controller) is not ControllerSnapshot:
        return _deny("CONTROLLER_MISSING", "缺少明确的控制器快照；自报 JSON 不是可信上下文")
    if controller.platform_verdict is PlatformVerdict.DENY:
        return _deny("PLATFORM_DENIED", "平台拒绝不能被角色、范围或本策略覆盖；不得绕道派发")
    if controller.platform_verdict is not PlatformVerdict.ALLOW:
        return _deny("PLATFORM_UNCONFIRMED", "平台权限未知或格式不合法，不把未知视为允许")
    if not _finite_time(now):
        return _deny("TIME_INVALID", "必须显式提供有限的可信当前时间")
    current = controller.current_binding
    if not _binding_valid(binding) or not _binding_valid(current):
        return _deny("BINDING_INVALID", "绑定缺失或结构不合法；字符串角色、JSON 和模型名不构成绑定")
    if binding.expires_at <= now or current.expires_at <= now:
        return _deny("BINDING_EXPIRED", "会话绑定或控制器当前绑定已到期")
    for name in ("project_id", "session_id", "task_id", "plan_id", "plan_version",
                 "lease_generation", "role", "scope", "expires_at"):
        if getattr(binding, name) != getattr(current, name):
            return _deny("BINDING_MISMATCH", f"会话绑定与控制器当前快照不一致：{name}")
    if (type(operation) is not Operation or not _identity_valid(operation)
            or type(operation.action) is not Action or type(operation.paths) is not tuple):
        return _deny("OPERATION_INVALID", "动作必须符合显式类型契约，不从任意 payload 推断语义或角色")
    for name in ("project_id", "session_id", "task_id", "plan_id", "plan_version", "lease_generation"):
        if getattr(operation, name) != getattr(current, name):
            return _deny("OPERATION_MISMATCH", f"动作与控制器当前绑定不一致：{name}")
    paths = tuple(_path(path) for path in operation.paths)
    if any(path is None for path in paths):
        return _deny("PATH_INVALID", "路径必须是明确的项目相对路径；不解析符号链接或扩大到项目外")

    if operation.action is Action.DISPATCH:
        if current.role is not ExecutionRole.SUPER:
            return _deny("DISPATCH_ROLE_DENIED", "仅 SUPER 可提出派发；SUB 不得递归转派，VERIFIER 不得派发")
        target = operation.target
        if operation.paths or not _target_valid(target):
            return _deny("DISPATCH_INVALID", "派发须指定单个明确目标，不能混入文件写入")
        if target.project_id != current.project_id:
            return _deny("TARGET_PROJECT_MISMATCH", "不得跨项目派发")
        if target.task_id == current.task_id or target.role is ExecutionRole.SUPER:
            return _deny("TARGET_ROLE_DENIED", "不得向自身任务或另一个 SUPER 递归派发")
        if target not in current.scope.dispatch_targets:
            return _deny("TARGET_OUT_OF_SCOPE", "子任务及其执行角色不在控制器明确授权的派发范围内")
    elif operation.target is not None:
        return _deny("OPERATION_INVALID", "只读/写入动作不得携带派发目标")
    elif operation.action is Action.WRITE:
        if current.role is not ExecutionRole.SUB:
            return _deny("WRITE_ROLE_DENIED", "只有 SUB 可实施写入；SUPER/VERIFIER 无写入豁免")
        allowed = {_path(path) for path in current.scope.write_paths}
        if not paths or any(path not in allowed for path in paths):
            return _deny("WRITE_OUT_OF_SCOPE", "每个写入路径都必须在控制器明确授权的精确文件范围内")

    return PolicyDecision(True, "POLICY_ELIGIBLE", "仅输入快照满足纯策略；未执行动作、未授予平台权限")
