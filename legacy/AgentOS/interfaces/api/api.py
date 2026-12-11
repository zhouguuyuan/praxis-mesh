"""对外 API：**与 CLI/Hook/CI 共用同一套业务实现**。

⭐ 用户设计 §4.3 / §8（DEE）：⛔ 不允许 CLI 能做、Dashboard 走另一套判断。
本模块只做「组合调用」——每个函数都转调对应领域模块，⛔ 不在这里写第二份判据。

第一版只暴露**只读**操作（写操作仍走 CLI 的显式命令）。加 Dashboard 时直接调这些函数，
判据不会分叉。
"""
from __future__ import annotations

from AgentOS.environment.profiling import capability_inventory
from AgentOS.environment.validation import runtime_attestation
from AgentOS.integrations.coop import sessions as coop_sessions
from AgentOS.missions.controller import controller
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.observability import alerts as alerts_mod
from AgentOS.observability import reporting as reporting_mod
from AgentOS.verification.integration import integration

SCHEMA = "agentos.api/1"


def mission_view(root: str, mission_id: str) -> dict:
    return Mission.load(root, mission_id).data


def mission_controller(root: str, repo_root: str, mission_id: str) -> dict:
    return controller.view(Mission.load(root, mission_id), root=root, repo_root=repo_root)


def integration_verify(root: str, repo_root: str, mission_id: str, *,
                       require_contract: bool = False) -> dict:
    return integration.verify(Mission.load(root, mission_id), root=root,
                              repo_root=repo_root, require_contract=require_contract)


def environment_inventory(project_root: str, root: str = "") -> dict:
    return capability_inventory.build(project_root, root)


def environment_attestation(project_root: str, root: str = "") -> dict:
    """运行时取证的**只读**视图；取证本身（跑客户端/读日志）仍走 `environment attest`。"""
    return runtime_attestation.current(project_root, root)


def alerts(root: str, repo_root: str) -> dict:
    live_ids, live_note = coop_sessions.live_session_ids()
    return alerts_mod.collect(root, repo_root, live_ids=live_ids, live_note=live_note)


def observability_report(root: str, repo_root: str) -> dict:
    live_ids, live_note = coop_sessions.live_session_ids()
    return reporting_mod.report(root, repo_root, live_ids=live_ids, live_note=live_note)


def operations() -> list[str]:
    """可被外部入口调用的操作名（Dashboard/CI 用 `agentos api <op>` 走同一份实现）。"""
    return ["mission-view", "mission-controller", "integration-verify",
            "environment-inventory", "environment-attestation", "alerts", "report"]


def required_arguments(operation: str) -> tuple[str, ...]:
    """入口解析所需的参数；CLI 复用它以免缺参时进入业务层。"""
    if operation in ("mission-view", "mission-controller", "integration-verify"):
        return ("mission",)
    return ()
