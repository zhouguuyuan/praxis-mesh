#!/usr/bin/env python3
"""AgentOS 命令行入口 —— **只做参数解析与派发**，业务逻辑全在各子系统里。

⛔ 这里不许出现 Mission 管理逻辑：否则 CLI 和将来的 API/Dashboard 会长出两套判断。
入口命令：`venv/bin/python -m AgentOS <子命令> ...`
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time

from AgentOS.core import persistence, state
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import now
from AgentOS.deliberation.challenges import dissent as dissent_mod
from AgentOS.deliberation.challenges import source_conflicts
from AgentOS.deliberation.decisions import decisions as decision_mod
from AgentOS.deliberation.experiments import experiments as experiments_mod
from AgentOS.deliberation.proposals import proposals as proposal_mod
from AgentOS.governance.policies import policies as policy_mod
from AgentOS.environment import config as environment_config
from AgentOS.environment import planning as environment_planning
from AgentOS.environment import profile as environment_profile
from AgentOS.environment.agents import agent_profile_registry
from AgentOS.environment.compilation import capability_compiler
from AgentOS.environment.deployment import drift_detector, installer, rollback as env_rollback
from AgentOS.environment.discovery import project_scanner
from AgentOS.environment.hooks import hook_registry
from AgentOS.environment.instructions import instruction_registry, migration as instruction_migration
from AgentOS.environment.maintenance import (capability_evolution, stale_capability_detector,
                                             usage_analyzer)
from AgentOS.environment.planning import capability_planner
from AgentOS.environment.profiling import project_profile
from AgentOS.environment.rules import rule_registry
from AgentOS.environment.skills import skill_evaluator, skill_registry
from AgentOS.environment.tools import tool_capability_registry
from AgentOS.environment.validation import (behavior_evaluator, load_validator,
                                            runtime_attestation)
from AgentOS.evolution import incidents as incidents_mod
from AgentOS.evolution.postmortems import postmortems as postmortem_mod
from AgentOS.evolution.regression_cases import regression_cases
from AgentOS.governance.autonomy import scope as autonomy
from AgentOS.integrations.git import adapter as git_adapter
from AgentOS.interfaces.api import api as agentos_api
from AgentOS.interfaces.dashboard import dashboard as dashboard_mod
from AgentOS.integrations.claude_code import adapter
from AgentOS.integrations.codex import adapter as codex_adapter
from AgentOS.integrations.github import adapter as github_adapter
from AgentOS.integrations.start import registry_reader as start_registry
from AgentOS.integrations.claude_code import session_brief as hooks
from AgentOS.integrations.coop import sessions as coop_sessions
from AgentOS.knowledge import context as knowledge_context
from AgentOS.knowledge.cap import cap as cap_mod
from AgentOS.knowledge.memory import memory as memory_mod
from AgentOS.knowledge.provenance import provenance as provenance_mod
from AgentOS.knowledge.retrieval import retrieval
from AgentOS.knowledge.sources import sources as sources_mod
from AgentOS.missions.controller import controller
from AgentOS.missions.decomposition import tasks as task_mod
from AgentOS.missions.dependencies import dependencies
from AgentOS.missions import edges as edge_mod
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.missions.ownership import ownership
from AgentOS.missions.planning import planner
from AgentOS.observability import metrics as metrics_mod
from AgentOS.observability import ownership as ownership_view
from AgentOS.observability import telemetry as telemetry_mod
from AgentOS.observability import tracing
from AgentOS.missions.specifications.spec import MissionSpec, parse_acceptance
from AgentOS.reality.discovery import discovery
from AgentOS.reality.dependency_graph.graph import build as build_graph
from AgentOS.reality.dependency_graph.graph import reachable
from AgentOS.reality.gap_analysis import gaps as gaps_mod
from AgentOS.reality.gap_analysis import repair as repair_mod
from AgentOS.reality.code_analysis.paths import add_required_path, audit_required_paths
from AgentOS.reality import snapshots
from AgentOS.reality.runtime_tracing import record_consumption_for
from AgentOS.reality.architecture import reader as architecture_reader
from AgentOS.verification.acceptance import acceptance
from AgentOS.verification.adversarial import cases as adversarial_cases
from AgentOS.verification.contracts import contracts as contract_mod
from AgentOS.verification.e2e import runner as e2e_runner
from AgentOS.verification.evidence import evidence as evidence_mod
from AgentOS.verification.static_checks import checks
from AgentOS.verification.requirements import requirements as requirements_mod
from AgentOS.governance.authority import approval as approval_mod
from AgentOS.governance.authority import permissions as permissions_mod
from AgentOS.governance.autonomy import escalation as escalation_mod
from AgentOS.deliberation.hypotheses import hypotheses as hypotheses_mod
from AgentOS.deliberation.alternatives import alternatives as alternatives_mod
from AgentOS.deliberation.impact_analysis import impact as impact_mod
from AgentOS.evolution.root_cause import root_cause as root_cause_mod
from AgentOS.evolution.lessons import lessons as lessons_mod
from AgentOS.evolution.improvements import improvements as improvements_mod
from AgentOS.evolution.protocol_evolution import protocol_evolution as protocol_evolution_mod
from AgentOS.coop import agents as coop_agents
from AgentOS.coop import communication as coop_comm
from AgentOS.coop import coordination as coop_coord
from AgentOS.coop import handoff as coop_handoff
from AgentOS.coop import scheduling as coop_sched
from AgentOS.coop import session_mgr as coop_session_mgr
from AgentOS.coop import teams as coop_teams
from AgentOS.coop import workspace as coop_wsp
from AgentOS.integrations.claude_code import pre_tool_use_hook


def _print(payload, as_json: bool) -> int:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    for key, value in payload.items():
        print(f"{key}: {value}")
    return 0


def _sub(sub, name, **kwargs):
    """子命令解析器；`--json` 在子命令前后都认（⛔ 不让人记 flag 位置）。"""
    parser = sub.add_parser(name, **kwargs)
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="结构化输出（也可写在子命令之前）")
    return parser


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentos", description="AgentOS —— 自治工程操作系统：Mission / Edge / Evidence")
    parser.add_argument("--root", default="",
                        help=f"状态存储根（缺省 {persistence.DEFAULT_ROOT}；环境变量 AGENTOS_ROOT 亦可）")
    parser.add_argument("--repo-root", default="",
                        help="锚点解析根（缺省 = 本仓根）")
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = _sub(sub, "new", help="创建 Mission")
    p.add_argument("--id", required=True)
    p.add_argument("--goal", required=True)
    p.add_argument("--owner", default="mission-owner")
    p.add_argument("--acceptance", action="append", help="`AC-1: 一句话验收`，可重复")
    p.add_argument("--scope", action="append")
    p.add_argument("--constraint", action="append")
    p.add_argument("--coop-task", action="append", help="关联的 coop 任务 id，可重复")
    p.add_argument("--by", default="")

    p = _sub(sub, "task", help="Mission 内的持久交付任务")
    tsub = p.add_subparsers(dest="task_cmd", required=True)
    p_add = _sub(tsub, "add")
    p_add.add_argument("mission_id")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--goal", required=True)
    p_add.add_argument("--owner-role", default="domain-engineer")
    p_add.add_argument("--depends-on", action="append", default=[])
    p_add.add_argument("--coop-task", default="", help="可选的 coop 执行任务 id")
    p_add.add_argument("--target", action="append", default=[], help="JSON {ref,scope,intent}，可重复")
    p_add.add_argument("--owned-file", action="append", default=[])
    p_related = _sub(tsub, "related", help="跨 Mission 公开目标候选；不读取私有会话")
    p_related.add_argument("--target", action="append", default=[])
    p_related.add_argument("--owned-file", action="append", default=[])
    p_acquire = _sub(tsub, "acquire", help="原子获取目标/文件执行租约；claim仅声明owner")
    p_acquire.add_argument("mission_id")
    p_acquire.add_argument("--id", required=True)
    p_acquire.add_argument("--agent", required=True)
    p_acquire.add_argument("--ttl-seconds", type=int, default=1800)
    p_publish = _sub(tsub, "publish", help="在租约内保存 TaskResult，不自动标DONE")
    p_publish.add_argument("mission_id")
    p_publish.add_argument("--id", required=True)
    p_publish.add_argument("--agent", required=True)
    p_publish.add_argument("--result-file", required=True, help="真实 TaskResult JSON 文件")
    p_publish.add_argument("--publication-id", default="", help="同一发布重试复用的标识；缺省由结果内容派生")
    p_add.add_argument("--source-ref", action="append", default=[],
                       help="显式 CAP source_id，可重复；不会自动视为已批准要求")
    p_add.add_argument("--by", default="")
    p_claim = _sub(tsub, "claim")
    p_claim.add_argument("mission_id")
    p_claim.add_argument("--id", required=True)
    p_claim.add_argument("--agent", default="")
    p_claim.add_argument("--by", default="")
    p_handoff = _sub(tsub, "handoff")
    p_handoff.add_argument("mission_id")
    p_handoff.add_argument("--id", required=True)
    p_handoff.add_argument("--to", required=True)
    p_handoff.add_argument("--by", default="")
    p_state = _sub(tsub, "state")
    p_state.add_argument("mission_id")
    p_state.add_argument("--id", required=True)
    p_state.add_argument("--set", required=True, dest="status",
                         choices=("OPEN", "BLOCKED", "DONE"))
    p_state.add_argument("--evidence", action="append", default=[])
    p_state.add_argument("--reason", default="")
    p_state.add_argument("--by", default="")
    p_list = _sub(tsub, "list")
    p_list.add_argument("mission_id")

    p = _sub(sub, "execution", help="显式启用持久任务循环；不修改默认客户端生命周期")
    esub = p.add_subparsers(dest="execution_cmd", required=True)
    e_config = _sub(esub, "configure", help="为已有任务声明输入范围与独立验收命令")
    e_config.add_argument("mission_id")
    e_config.add_argument("--task", required=True)
    e_config.add_argument("--input", action="append", required=True, dest="input_paths")
    e_config.add_argument("--verify-argv", required=True, help="JSON 字符串数组，不经过 shell")
    e_config.add_argument("--accept", action="append", default=[])
    e_config.add_argument("--by", default="")
    e_run = _sub(esub, "run", help="持续执行当前就绪队列；必须显式 --exec 或 --verify-only")
    e_run.add_argument("mission_id")
    e_mode = e_run.add_mutually_exclusive_group(required=True)
    e_mode.add_argument("--exec", action="store_true", dest="execute")
    e_mode.add_argument("--verify-only", action="store_true")
    e_run.add_argument("--max-attempts", type=int, default=3)
    e_run.add_argument("--max-steps", type=int, default=30)
    e_run.add_argument("--timeout", type=int, default=120)
    e_run.add_argument("--max-turns", type=int, default=12)
    e_run.add_argument("--owner", default="")
    e_view = _sub(esub, "view", help="只读执行快照")
    e_view.add_argument("mission_id")
    e_bind = _sub(esub, "bind-stop", help="显式绑定可选、有界 Stop 作用域；不安装 Hook")
    e_bind.add_argument("mission_id")
    e_bind.add_argument("--session-id", required=True)
    e_bind.add_argument("--max-continuations", type=int, default=2)
    e_settings = _sub(esub, "hook-settings", help="输出单会话 --settings 补丁；不写默认配置")
    e_settings.add_argument("--python", default=sys.executable)

    p = _sub(sub, "lookup", help="按现有身份查询项目知识或工作指针")
    p.add_argument("kind", choices=("subject", "algorithm", "work"))
    p.add_argument("query")
    p.add_argument("--scope", default="")
    p = _sub(sub, "context", help="构建带来源追溯的 Task Context Capsule")
    csub = p.add_subparsers(dest="context_cmd", required=True)
    p_build = _sub(csub, "build")
    p_build.add_argument("mission_id")
    p_build.add_argument("--task", required=True)
    p_build.add_argument("--budget-bytes", type=int, default=None, help="可选context预算4096..32768字节；不截断必需合同")
    p_build.add_argument("--max-hits", type=int, default=None, help="可选检索命中上限1..25")
    p_build.add_argument("--knowledge-socket", default="", help="显式复用固定域查询服务；不自动启动或载模型")

    p = _sub(sub, "requirement", help="需求追溯：来源 → 验收项（双向都要对得上）")
    rsub = p.add_subparsers(dest="requirement_cmd", required=True)
    p_add = _sub(rsub, "add")
    p_add.add_argument("mission_id")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--statement", required=True)
    p_add.add_argument("--source", required=True, help="CAP source id / 文件锚点 / 用户原文位置")
    p_add.add_argument("--acceptance", action="append", default=[])
    p_add.add_argument("--by", default="")
    p_amend = _sub(rsub, "amend", help="补齐/更正需求映射（保留旧值与原因）")
    p_amend.add_argument("mission_id")
    p_amend.add_argument("--id", required=True)
    p_amend.add_argument("--reason", required=True)
    p_amend.add_argument("--statement", default="")
    p_amend.add_argument("--source", default="")
    p_amend.add_argument("--acceptance", action="append", default=None)
    p_amend.add_argument("--by", default="")
    p_list = _sub(rsub, "list")
    p_list.add_argument("mission_id")
    p_audit = _sub(rsub, "audit")
    p_audit.add_argument("mission_id")

    p = _sub(sub, "edge", help="Edge（模块之间的连接）操作")
    esub = p.add_subparsers(dest="edge_cmd", required=True)
    p_add = _sub(esub, "add")
    p_add.add_argument("mission_id")
    p_add.add_argument("--edge", required=True)
    p_add.add_argument("--producer", required=True, help="`path::symbol`")
    p_add.add_argument("--consumer", required=True, help="`path::symbol`")
    p_add.add_argument("--contract", required=True)
    p_add.add_argument("--owner", required=True)
    p_add.add_argument("--why", required=True, help="它防的是什么故障")
    p_add.add_argument("--exit", dest="exit_condition", required=True, help="什么条件下可移除")
    p_add.add_argument("--by", default="", help="声明者会话（缺省 = 当前会话；与 --owner 分开记）")
    p_verify = _sub(esub, "verify")
    p_verify.add_argument("mission_id")
    p_verify.add_argument("--edge", required=True)
    p_verify.add_argument("--evidence", required=True)
    p_verify.add_argument("--runtime", action="store_true",
                          help="校验 Consumer 已记录的运行期消费事件；缺失或过期时拒绝")
    p_assign = _sub(esub, "assign", help="转移 Edge owner 并保留原因")
    p_assign.add_argument("mission_id")
    p_assign.add_argument("--edge", required=True)
    p_assign.add_argument("--to", required=True)
    p_assign.add_argument("--reason", required=True)
    p_assign.add_argument("--by", default="")
    p_contract = _sub(esub, "revise-contract", help="变更 Edge 契约并使旧运行证据失效")
    p_contract.add_argument("mission_id")
    p_contract.add_argument("--edge", required=True)
    p_contract.add_argument("--contract", required=True)
    p_contract.add_argument("--reason", required=True)
    p_contract.add_argument("--by", default="")
    p = _sub(sub, "evidence", help="证据操作")
    esub = p.add_subparsers(dest="evidence_cmd", required=True)
    p_add = _sub(esub, "add")
    p_add.add_argument("mission_id")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--kind", required=True, choices=evidence_mod.KINDS)
    p_add.add_argument("--ref", required=True, help="命令 + 读数 / 文件路径 / 审阅记录")
    p_add.add_argument("--accepts", action="append", default=[], help="覆盖的 acceptance id")
    p_add.add_argument("--source-path", action="append", default=[],
                       help="绑定显式输入闭包文件；重复传源码/测试/依赖/配置/政策/证据相对路径")
    p_add.add_argument("--outcome", choices=evidence_mod.OUTCOMES,
                       help="读数结果；带 --accepts 时必填（⛔ 有 id 指向 AC ≠ 那条读数通过）")
    p_amend = _sub(esub, "amend", help="改口：纠正写错的读数（原文逐字保留在 superseded）")
    p_amend.add_argument("mission_id")
    p_amend.add_argument("--id", required=True)
    p_amend.add_argument("--ref", required=True, help="订正后的命令 + 读数")
    p_amend.add_argument("--source-path", action="append", default=None,
                         help="新测量输入闭包；未给时保留已有闭包并重新绑定，禁止原读数仅改绑定")
    p_amend.add_argument("--outcome", choices=evidence_mod.OUTCOMES,
                         help="订正后的结果；覆盖验收项的证据必须给")

    p = _sub(sub, "depend", help="跨 Mission 依赖：B 未 DONE，A 不得 finalize")
    dsub = p.add_subparsers(dest="depend_cmd", required=True)
    p_add = _sub(dsub, "add")
    p_add.add_argument("mission_id")
    p_add.add_argument("--on", required=True, help="被依赖的 Mission id")
    p_add.add_argument("--why", required=True, help="这条依赖防什么")
    p_add.add_argument("--owner", required=True, help="谁负责推动解除该依赖")
    p_add.add_argument("--by", default="")
    p_del = _sub(dsub, "remove")
    p_del.add_argument("mission_id")
    p_del.add_argument("--on", required=True)
    p_del.add_argument("--by", default="")
    p_list = _sub(dsub, "list")
    p_list.add_argument("mission_id")

    p = _sub(sub, "verify", help="执行并登记端到端证据（读数由机器派生，⛔ 不手抄）")
    vsub = p.add_subparsers(dest="verify_cmd", required=True)
    p_e2e = _sub(vsub, "e2e")
    p_e2e.add_argument("mission_id")
    p_e2e.add_argument("--command", required=True, help="显式命令；按 argv 执行，不经 shell")
    p_e2e.add_argument("--accept", action="append", default=[], help="覆盖的 acceptance id")
    p_e2e.add_argument("--cwd", default="", help="工作目录（缺省 = 仓库根）")
    p_e2e.add_argument("--timeout", type=int, default=300)
    p_e2e.add_argument("--by", default="")
    _sub(vsub, "adversarial", help="对抗用例矩阵：已知缺陷形态必须被门禁拒绝")
    p_int = _sub(vsub, "integration", help="集成验收：每条 Edge 的六态判词（只读）")
    p_int.add_argument("mission_id")
    p_int.add_argument("--require-contract", action="store_true",
                       help="未登记契约不得判 VERIFIED")

    p = _sub(sub, "contract", help="数据契约：版本化字段集合 + payload 校验（⛔ 同版本不可改写）")
    csub = p.add_subparsers(dest="contract_cmd", required=True)
    c_def = _sub(csub, "define")
    c_def.add_argument("--name", required=True)
    c_def.add_argument("--version", type=int, required=True)
    c_def.add_argument("--field", action="append", required=True,
                       help="`name:type[?]`，type ∈ string/integer/number/boolean/array/object/any")
    c_def.add_argument("--owner", required=True)
    c_def.add_argument("--description", default="")
    c_def.add_argument("--by", default="")
    c_check = _sub(csub, "check")
    c_check.add_argument("--name", required=True)
    c_check.add_argument("--version", type=int, default=None)
    c_check.add_argument("--payload", required=True, help="JSON 字符串或 JSON 文件路径")
    c_show = _sub(csub, "show")
    c_show.add_argument("name")
    c_show.add_argument("--version", type=int, default=None)
    _sub(csub, "list")

    p = _sub(sub, "incident", help="事故台账：登记 → 归因 → 改进 → 回归 → 关闭（每步都要证据）")
    esub = p.add_subparsers(dest="incident_cmd", required=True)
    p_new = _sub(esub, "new")
    p_new.add_argument("--title", required=True)
    p_new.add_argument("--description", required=True)
    p_new.add_argument("--by", default="")
    _sub(esub, "list")
    p_show = _sub(esub, "show")
    p_show.add_argument("incident_id")
    p_assign = _sub(esub, "assign")
    p_assign.add_argument("incident_id")
    p_assign.add_argument("--owner", required=True)
    p_assign.add_argument("--by", default="")
    p_adv = _sub(esub, "advance")
    p_adv.add_argument("incident_id")
    p_adv.add_argument("--to", required=True, choices=incidents_mod.STATUSES)
    p_adv.add_argument("--root-cause", dest="root_cause", default="")
    p_adv.add_argument("--improvement", default="")
    p_adv.add_argument("--regression-path", default="")
    p_adv.add_argument("--regression-criterion", default="")
    p_adv.add_argument("--by", default="")

    p = _sub(sub, "postmortem", help="复盘：根因链 + 改进指向真实治理对象 + 经验")
    msub = p.add_subparsers(dest="postmortem_cmd", required=True)
    m_rec = _sub(msub, "record")
    m_rec.add_argument("incident_id")
    m_rec.add_argument("--timeline", action="append", default=[], help="按顺序发生的事")
    m_rec.add_argument("--cause", action="append", default=[], help="根因链（表象不算根因）")
    m_rec.add_argument("--improvement", action="append", default=[],
                       help="POL-0001 / AGOS-DEC-0001 / REG-0001")
    m_rec.add_argument("--lesson", action="append", default=[])
    m_rec.add_argument("--defect", action="append", default=[], help="系统性缺陷")
    m_rec.add_argument("--by", default="")
    m_show = _sub(msub, "show")
    m_show.add_argument("incident_id")
    _sub(msub, "list")
    _sub(msub, "audit")

    p = _sub(sub, "regression", help="回归案例：事故的可执行复现（⛔ 只写经验不算解决）")
    rsub = p.add_subparsers(dest="regression_cmd", required=True)
    r_add = _sub(rsub, "add")
    r_add.add_argument("incident_id")
    r_add.add_argument("--path", required=True)
    r_add.add_argument("--test", required=True, help="test_* 判据名")
    r_add.add_argument("--by", default="")
    r_stat = _sub(rsub, "status")
    r_stat.add_argument("case_id")
    r_run = _sub(rsub, "run")
    r_run.add_argument("case_id")
    r_run.add_argument("--timeout", type=int, default=120)
    _sub(rsub, "list")
    r_audit = _sub(rsub, "audit")
    r_audit.add_argument("--execute", action="store_true")
    r_audit.add_argument("--timeout", type=int, default=120)

    p = _sub(sub, "integrations", help="外部适配：git / github / codex / start（只读）")
    isub = p.add_subparsers(dest="integrations_cmd", required=True)
    i_git = _sub(isub, "git")
    igsub = i_git.add_subparsers(dest="integrations_git_cmd", required=True)
    _sub(igsub, "status")
    i_glog = _sub(igsub, "log")
    i_glog.add_argument("--limit", type=int, default=10)
    i_glog.add_argument("--path", default="")
    i_gblob = _sub(igsub, "blob")
    i_gblob.add_argument("--rev", required=True)
    i_gblob.add_argument("--path", required=True)
    i_gh = _sub(isub, "github")
    ihsub = i_gh.add_subparsers(dest="integrations_github_cmd", required=True)
    _sub(ihsub, "capabilities")
    for name in ("pr", "issue", "checks"):
        entry = _sub(ihsub, name)
        entry.add_argument("number", type=int)
    i_codex = _sub(isub, "codex")
    icsub = i_codex.add_subparsers(dest="integrations_codex_cmd", required=True)
    _sub(icsub, "capabilities")
    i_cneg = _sub(icsub, "negotiate")
    i_cneg.add_argument("--require", action="append", default=[])
    i_start = _sub(isub, "start")
    isub2 = i_start.add_subparsers(dest="integrations_start_cmd", required=True)
    _sub(isub2, "expected")

    p = _sub(sub, "observe", help="可观测性：报告 / 告警 / 遥测（只读，⛔ 不是验收判决）")
    osub = p.add_subparsers(dest="observe_cmd", required=True)
    _sub(osub, "report")
    _sub(osub, "alerts")
    o_tel = _sub(osub, "telemetry")
    o_tel.add_argument("--limit", type=int, default=50)
    o_spans = _sub(osub, "spans")
    o_spans.add_argument("--limit", type=int, default=50)

    p = _sub(sub, "metrics", help="覆盖度观测（只读；⛔ 不是验收判决、不是排名）")
    p.add_argument("mission_id")

    p = _sub(sub, "sessions", help="coop 会话存活判读（口径由 cooplib 判，⛔ 本层不另造 TTL）")
    p.add_argument("--ttl-min", dest="ttl_min", type=float, default=None)

    p = _sub(sub, "policy", help="治理规则：必须回答防什么 / 怎么验 / 何时可移除")
    psub = p.add_subparsers(dest="policy_cmd", required=True)
    p_new = _sub(psub, "new")
    p_new.add_argument("--statement", required=True)
    p_new.add_argument("--failure-prevented", dest="failure_prevented", required=True)
    p_new.add_argument("--verification", required=True)
    p_new.add_argument("--exit", dest="exit_condition", required=True)
    p_new.add_argument("--owner", required=True)
    p_new.add_argument("--by", default="")
    p_act = _sub(psub, "activate")
    p_act.add_argument("policy_id")
    p_act.add_argument("--by", default="")
    p_ret = _sub(psub, "retire")
    p_ret.add_argument("policy_id")
    p_ret.add_argument("--reason", required=True)
    p_ret.add_argument("--evidence", required=True)
    p_ret.add_argument("--by", default="")
    _sub(psub, "list")
    _sub(psub, "audit")

    p = _sub(sub, "decision", help="技术决策：替代方案 / 影响面 / L3 人类批准")
    dsub = p.add_subparsers(dest="decision_cmd", required=True)
    p_prop = _sub(dsub, "propose")
    p_prop.add_argument("--question", required=True)
    p_prop.add_argument("--target", required=True)
    p_prop.add_argument("--level", required=True, choices=decision_mod.LEVELS)
    p_prop.add_argument("--alternative", action="append", default=[])
    p_prop.add_argument("--impact", action="append", default=[])
    p_prop.add_argument("--evidence", required=True)
    p_prop.add_argument("--single-option-reason", dest="single_option_reason", default="")
    p_prop.add_argument("--mission", default="")
    p_prop.add_argument("--by", default="")
    p_acc = _sub(dsub, "accept")
    p_acc.add_argument("decision_id")
    p_acc.add_argument("--rationale", required=True)
    p_acc.add_argument("--decided-by", dest="decided_by", default="")
    p_acc.add_argument("--human-approval", dest="human_approval", default="")
    p_rej = _sub(dsub, "reject")
    p_rej.add_argument("decision_id")
    p_rej.add_argument("--reason", required=True)
    p_rej.add_argument("--by", default="")
    p_sup = _sub(dsub, "supersede")
    p_sup.add_argument("old_id")
    p_sup.add_argument("new_id")
    p_sup.add_argument("--reason", required=True)
    p_show = _sub(dsub, "show")
    p_show.add_argument("decision_id")
    _sub(dsub, "list")

    p = _sub(sub, "knowledge", help="知识：来源登记 / 检索 / 长期记忆 / 追溯（⛔ 检索不等于权威）")
    ksub = p.add_subparsers(dest="knowledge_cmd", required=True)
    p_revision = _sub(ksub, "revision", help="读取单个目标文档的 CAS revision")
    p_revision.add_argument("target_ref")
    p_validate = _sub(ksub, "validate", help="知识引用验证，不是正文或科研验收")
    p_validate.add_argument("--changes-file", required=True)
    p_update = _sub(ksub, "update", help="在当前任务租约内定向回写现役文档")
    p_update.add_argument("mission_id")
    p_update.add_argument("--task", required=True)
    p_update.add_argument("--agent", required=True)
    p_update.add_argument("--token", required=True)
    p_update.add_argument("--change-file", required=True,
                          help="JSON {target_ref,expected_revision,old_string,new_string}")
    k_source = _sub(ksub, "source")
    k_ssub = k_source.add_subparsers(dest="knowledge_source_cmd", required=True)
    k_add = _sub(k_ssub, "add")
    k_add.add_argument("--origin", required=True, help="它从哪来（文件出处 / 对话 id / URL）")
    k_add.add_argument("--kind", required=True, choices=sources_mod.KINDS)
    k_add.add_argument("--path", default="")
    k_add.add_argument("--text", default="")
    k_add.add_argument("--by", default="")
    _sub(k_ssub, "list")
    k_stat = _sub(k_ssub, "status")
    k_stat.add_argument("source_id")
    k_search = _sub(ksub, "search", help="跨来源/决策/政策/事故/记忆的词项检索")
    k_search.add_argument("query")
    k_search.add_argument("--limit", type=int, default=10)
    k_search.add_argument("--method", choices=("hybrid", "lexical", "vector", "graph", "semantic"),
                          default=None, help="项目缺省lexical；显式model缺省hybrid；旧来源查询保持hybrid")
    k_search.add_argument("--partition", action="append", default=None,
                          choices=("canonical", "source", "work", "experience", "archive"))
    k_search.add_argument("--scope", default="")
    k_search.add_argument("--project", action="store_true", help="显式查询项目派生索引；scope/partition/model也会启用")
    k_search.add_argument("--model", default="")
    k_search.add_argument("--model-cache", default="")
    k_search.add_argument("--socket", default="", help="复用固定启动域的本地检索服务，不在CLI加载模型")
    k_search.add_argument("--timeout-seconds", type=float, default=120.0,
                          help="仅共享查询：等待结果1..300秒；不得超过外层作业剩余预算，不自动重试")
    k_service = _sub(ksub, "service", help="显式管理单持有者本地检索服务，不自动启动")
    k_service_sub = k_service.add_subparsers(dest="knowledge_service_cmd", required=True)
    k_serve = _sub(k_service_sub, "serve")
    k_serve.add_argument("--socket", required=True)
    k_serve.add_argument("--scope", required=True)
    k_serve.add_argument("--partition", action="append", default=None,
                         choices=("canonical", "source", "work", "experience", "archive"))
    k_serve.add_argument("--method", choices=("lexical", "vector", "graph", "hybrid", "semantic"),
                         default="", help="启动固定策略；无模型缺省lexical，显式模型缺省hybrid")
    k_serve.add_argument("--model", default="")
    k_serve.add_argument("--model-cache", default="")
    k_serve.add_argument("--cpu-units", type=int, default=1)
    k_serve.add_argument("--memory-budget-mb", type=int, default=1024)
    for action in ("status", "shutdown"):
        service_action = _sub(k_service_sub, action)
        service_action.add_argument("--socket", required=True)
    k_index = _sub(ksub, "index", help="刷新允许范围内的可重建知识索引，不扫描历史快照")
    k_index.add_argument("--path", action="append", default=None)
    k_index.add_argument("--scope", default="")
    k_index.add_argument("--partition", action="append", default=None,
                         choices=("canonical", "source", "work", "experience", "archive"))
    k_expand = _sub(ksub, "expand", help="回源展开有权限的工程引用")
    k_expand.add_argument("ref")
    k_expand.add_argument("--scope", default="")
    k_expand.add_argument("--partition", action="append", default=None,
                          choices=("canonical", "source", "work", "experience", "archive"))
    k_related = _sub(ksub, "related", help="查询当前工程目标的公共关联，不读取私有会话")
    k_related.add_argument("query")
    k_related.add_argument("--scope", default="")
    k_related.add_argument("--limit", type=int, default=10)
    k_delta = _sub(ksub, "submit-delta", help="解析知识候选；仅显式--apply在任务租约内更新")
    k_delta.add_argument("--delta-file", required=True)
    k_delta.add_argument("--apply", action="store_true")
    k_delta.add_argument("--mission", default="")
    k_delta.add_argument("--task", default="")
    k_delta.add_argument("--agent", default="")
    k_delta.add_argument("--token", default="")
    k_mem = _sub(ksub, "memory")
    k_msub = k_mem.add_subparsers(dest="knowledge_memory_cmd", required=True)
    k_madd = _sub(k_msub, "add")
    k_madd.add_argument("--topic", required=True)
    k_madd.add_argument("--fact", required=True)
    k_madd.add_argument("--source", action="append", default=[],
                        help="`SRC-...`（已登记）或 `user:<原文位置>`")
    k_madd.add_argument("--by", default="")
    k_mrecall = _sub(k_msub, "recall")
    k_mrecall.add_argument("--topic", default="")
    k_msup = _sub(k_msub, "supersede")
    k_msup.add_argument("memory_id")
    k_msup.add_argument("--fact", required=True)
    k_msup.add_argument("--source", action="append", default=[])
    k_msup.add_argument("--reason", required=True)
    k_msup.add_argument("--by", default="")
    _sub(k_msub, "list")
    k_prov = _sub(ksub, "provenance", help="把引用解析回来源、哈希与当前状态")
    k_prov.add_argument("ref")
    k_cap = _sub(ksub, "cap")
    k_csub = k_cap.add_subparsers(dest="knowledge_cap_cmd", required=True)
    _sub(k_csub, "list")
    k_cchunk = _sub(k_csub, "chunk")
    k_cchunk.add_argument("source_id")
    k_cchunk.add_argument("chunk_id")
    k_csearch = _sub(k_csub, "search")
    k_csearch.add_argument("source_id")
    k_csearch.add_argument("query")
    k_csearch.add_argument("--limit", type=int, default=10)

    p = _sub(sub, "controller", help="推进视图：状态、合法转换与缺口归属（只读）")
    p.add_argument("mission_id")

    p = _sub(sub, "advance", help="受控状态转换；目标 DONE 必须先过验收缺口")
    p.add_argument("mission_id")
    p.add_argument("--to", required=True, choices=state.STATES)
    p.add_argument("--by", default="")

    p = _sub(sub, "proposal", help="变更提案：假设 / 替代方案 / 影响面 / 绑定正式决策")
    psub = p.add_subparsers(dest="proposal_cmd", required=True)
    p_prop = _sub(psub, "propose")
    p_prop.add_argument("--problem", required=True, help="现有方案哪里有问题")
    p_prop.add_argument("--hypothesis", required=True, help="可检验的假设")
    p_prop.add_argument("--target", required=True, help="被改进的对象（契约 / Edge / 模块）")
    p_prop.add_argument("--alternative", action="append", default=[])
    p_prop.add_argument("--impact", action="append", default=[],
                        help="`KIND:value`，KIND ∈ FILE/MODULE/CONTRACT/PERMISSION/DATA")
    p_prop.add_argument("--evidence", required=True)
    p_prop.add_argument("--single-option-reason", dest="single_option_reason", default="")
    p_prop.add_argument("--mission", default="")
    p_prop.add_argument("--by", default="")
    p_acc = _sub(psub, "accept", help="必须引用一条已 ACCEPTED 的决策")
    p_acc.add_argument("proposal_id")
    p_acc.add_argument("--decision", required=True)
    p_acc.add_argument("--by", default="")
    p_rej = _sub(psub, "reject")
    p_rej.add_argument("proposal_id")
    p_rej.add_argument("--reason", required=True)
    p_rej.add_argument("--by", default="")
    p_sup = _sub(psub, "supersede")
    p_sup.add_argument("old_id")
    p_sup.add_argument("new_id")
    p_sup.add_argument("--reason", required=True)
    p_sup.add_argument("--by", default="")
    p_show = _sub(psub, "show")
    p_show.add_argument("proposal_id")
    _sub(psub, "list")

    p = _sub(sub, "experiment", help="隔离实验：探索性读数（⛔ 不是验收证据、不覆盖验收项）")
    xsub = p.add_subparsers(dest="experiment_cmd", required=True)
    p_run = _sub(xsub, "run")
    p_run.add_argument("--question", required=True)
    p_run.add_argument("--command", required=True, help="显式命令；按 argv 执行，不经 shell")
    p_run.add_argument("--proposal", default="")
    p_run.add_argument("--cwd", default="")
    p_run.add_argument("--timeout", type=int, default=experiments_mod.DEFAULT_TIMEOUT)
    p_run.add_argument("--by", default="")
    p_show = _sub(xsub, "show")
    p_show.add_argument("experiment_id")
    _sub(xsub, "list")

    p = _sub(sub, "dissent", help="异议：质疑既有设计/连接，必须给证据与替代方案")
    esub = p.add_subparsers(dest="dissent_cmd", required=True)

    p_add = _sub(esub, "add")
    p_add.add_argument("mission_id")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--target", required=True, help="被质疑的对象（Edge id / acceptance id / 契约名）")
    p_add.add_argument("--claim", required=True, help="现有方案哪里有问题")
    p_add.add_argument("--evidence", required=True, help="证据（命令/读数/文件）")
    p_add.add_argument("--alternative", default="", help="可执行替代方案（空 = 只报缺陷）")
    p_add.add_argument("--severity", choices=dissent_mod.SEVERITIES, default="advisory")
    p_add.add_argument("--by", default="")
    p_res = _sub(esub, "resolve")
    p_res.add_argument("mission_id")
    p_res.add_argument("--id", required=True)
    p_res.add_argument("--resolution", required=True)
    p_res.add_argument("--by", default="")

    p_sources = _sub(esub, "sources", help="将指令来源审查接入 Dissent 与 Decision Proposal")
    p_sources.add_argument("mission_id")
    p_sources.add_argument("--source", action="append", required=True)
    p_sources.add_argument("--id", required=True, help="Dissent ID")
    p_sources.add_argument("--claim", required=True)
    p_sources.add_argument("--hypothesis", required=True)
    p_sources.add_argument("--alternative", action="append", required=True)
    p_sources.add_argument("--impact", action="append", required=True)
    p_sources.add_argument("--evidence", required=True)
    p_sources.add_argument("--severity", choices=dissent_mod.SEVERITIES, default="blocking")
    p_sources.add_argument("--by", default="")

    p = _sub(sub, "claim", help="认领（设置 owner.agent 并推进到 OWNED）")
    p.add_argument("mission_id")
    p.add_argument("--agent", default="", help="缺省取 Claude Code 会话标识")
    p.add_argument("--by", default="")

    p = _sub(sub, "handoff", help="交接：换 owner.agent 并留痕（⛔ 不丢责任）")
    p.add_argument("mission_id")
    p.add_argument("--to", required=True)
    p.add_argument("--checkpoint", default="")
    p.add_argument("--by", default="")

    p = _sub(sub, "status", help="推进状态")
    p.add_argument("mission_id")
    p.add_argument("--set", required=True, dest="status")
    p.add_argument("--by", default="")

    p = _sub(sub, "show", help="查看 Mission")
    p.add_argument("mission_id")

    p = _sub(sub, "finalize", help="完成门禁：不满足即非零退出并列结构化缺口")
    p.add_argument("mission_id")
    p.add_argument("--by", default="")

    p = _sub(sub, "plan", help="只读视图：现在能开工的任务与被什么挡着")
    p.add_argument("mission_id")

    p = _sub(sub, "check", help="记录结构自检：重复 id / 依赖成环 / 残缺行（⛔ 不判交付）")
    p.add_argument("mission_id")

    p = _sub(sub, "audit", help="反官僚审计：缺 why / exit_condition 的 Edge")
    p.add_argument("mission_id", nargs="?", default="")

    p = _sub(sub, "reality", help="项目现实读数")
    rsub = p.add_subparsers(dest="reality_cmd", required=True)
    _sub(rsub, "snapshot", help="记录 Git 与 Agent 指令文件基线")
    p_add = _sub(rsub, "path-add", help="声明 Mission 必须可达的端到端路径")
    p_add.add_argument("mission_id")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--nodes", nargs="+", required=True, help="按顺序排列的 `path::symbol` 节点")
    p_add.add_argument("--owner", required=True, help="缺失连接的 Integration Owner")
    p_add.add_argument("--contract", required=True, help="路径级契约标识")
    p_add.add_argument("--why", required=True)
    p_add.add_argument("--exit", dest="exit_condition", required=True)
    p_audit = _sub(rsub, "audit", help="核验已声明路径的节点与连接")
    p_audit.add_argument("mission_id")
    _sub(rsub, "discover", help="扫描仓库源文件与进程入口")
    _sub(rsub, "graph", help="构建仓库内静态 import 图")
    p_gaps = _sub(rsub, "gaps", help="列出无内部 import 方的模块（三态）")
    p_gaps.add_argument("--limit", type=int, default=200)
    p_audit_plan = _sub(rsub, "audit-plan", help="自动图审计与修复计划：生成缺口修补建议与测试桩生成计划")
    p_audit_plan.add_argument("--limit", type=int, default=50)
    p_stub = _sub(rsub, "stub", help="为孤儿模块生成可失败的测试骨架（⛔ 骨架不是消费证据，不关闭孤儿缺口）")
    p_stub.add_argument("--module", required=True)
    p_stub.add_argument("--path", required=True)
    p_struct = _sub(rsub, "structure",
                    help="图结构：构建期 import 环（SCC）与无向投影割点")
    p_struct.add_argument("--limit", type=int, default=20)
    p_route = _sub(rsub, "reachable", help="静态可达性：source 能否 import 到 target")
    p_route.add_argument("--from", dest="source", required=True)
    p_route.add_argument("--to", dest="target", required=True)
    p_arch = _sub(rsub, "architecture", help="登记（Expected）↔ 代码（Implemented）比较")
    p_arch.add_argument("--check", action="store_true", help="发现登记漂移即 rc=1")

    p = _sub(sub, "init", help="发现项目、保存画像并生成环境计划（不部署配置）")
    p.add_argument("project_root", nargs="?", default="")

    p = _sub(sub, "environment", help="项目 AI 开发环境管理")
    env_sub = p.add_subparsers(dest="environment_cmd", required=True)
    p_audit = _sub(env_sub, "audit", help="发现并保存项目 AI 配置画像")
    p_audit.add_argument("--project-root", default="", help="项目根目录（缺省取 --repo-root）")
    p_show = _sub(env_sub, "show", help="读取已保存的环境画像")
    p_show.add_argument("snapshot_id")
    p_plan = _sub(env_sub, "plan", help="根据画像生成无写入的最小验证计划")
    p_plan.add_argument("snapshot_id")
    p_verify = _sub(env_sub, "verify", help="检查已观测配置是否发生漂移")
    p_verify.add_argument("snapshot_id")
    _sub(env_sub, "scan", help="项目发现：语言/入口/测试/指令文件/配置面")
    _sub(env_sub, "profile", help="项目画像（能力五态 + 结构），并保存一份")
    _sub(env_sub, "inventory", help="能力清单四态：DECLARED/OBSERVED/VERIFIED/UNMANAGED/UNKNOWN")
    _sub(env_sub, "instructions", help="指令登记：层级/哈希/逐字重复段落")
    p_migration = _sub(env_sub, "migration", help="指令结构块迁移处置台账")
    msub = p_migration.add_subparsers(dest="migration_cmd", required=True)
    _sub(msub, "list", help="列出来源块、迁移处置与版本漂移")
    _sub(msub, "audit", help="未处置或来源已漂移时退出 1")
    _sub(msub, "seed", help="消费显式权威映射；编译产物先核 staging 哈希")
    p_supersede = _sub(msub, "supersede", help="将过期来源显式关联到已处置的新来源")
    p_supersede.add_argument("source_id")
    p_supersede.add_argument("--by", required=True, help="当前来源块 SourceID")
    p_supersede.add_argument("--reason", required=True)
    p_retire_stale = _sub(msub, "retire-stale", help="有理由地退休已删除来源并保留历史")
    p_retire_stale.add_argument("source_id")
    p_retire_stale.add_argument("--reason", required=True)
    p_mark = _sub(msub, "mark", help="记录 MAPPED / RETAINED / RETIRED 处置")
    p_mark.add_argument("source_id")
    p_mark.add_argument("--disposition", required=True,
                        choices=instruction_migration.DISPOSITIONS)
    p_mark.add_argument("--target", default="", help="迁移目标路径（MAPPED 必填）")
    p_mark.add_argument("--reason", required=True, help="处置依据")
    _sub(env_sub, "rules", help="Rules 作用域核验：死范围与重叠")
    _sub(env_sub, "skills", help="Skill 准入（PSEP）：字段/夹具/成本/失效")
    p_eval = _sub(env_sub, "evaluate", help="跑 Skill 正/负夹具（⛔ 不进 Mission 证据）")
    p_eval.add_argument("--timeout", type=int, default=120)
    _sub(env_sub, "agents", help="Agent 角色登记与部署漂移")
    _sub(env_sub, "hooks", help="Hooks 登记：缺脚本 / 绕过统一校验器")
    _sub(env_sub, "tools", help="工具与 MCP 服务可用性")
    _sub(env_sub, "capabilities", help="能力规划：特征 → 建议能力（先复用已有）")
    p_build = _sub(env_sub, "build", help="编译到 staging（⛔ 不部署）")
    p_build.add_argument("--target", default="claude_code",
                         choices=sorted(capability_compiler.TARGETS))
    p_deploy = _sub(env_sub, "deploy", help="部署 staging 产物（冲突默认拒绝）")
    p_deploy.add_argument("build_id")
    p_deploy.add_argument("--force", action="store_true")
    p_deploy.add_argument("--by", default="")
    p_rollback = _sub(env_sub, "rollback", help="回滚最近一次部署")
    p_rollback.add_argument("--reason", required=True)
    p_rollback.add_argument("--by", default="")
    _sub(env_sub, "drift", help="部署产物漂移（只比对部署清单）")
    _sub(env_sub, "validate", help="静态加载校验（运行时结论取自 attest 取证）")
    p_attest = _sub(env_sub, "attest",
                    help="运行时取证：读一次真实会话的 debug 日志（--log / --run）")
    p_attest.add_argument("--log", default="", help="已有 debug 日志路径（不启动客户端）")
    p_attest.add_argument("--run", action="store_true",
                          help="启动一次真实客户端会话取日志（⚠️ 会消耗一次极小模型调用）")
    p_attest.add_argument("--init-only", action="store_true",
                          help="配合 --run：仅跑原生 Setup/SessionStart 后退出，不启动模型对话")
    p_attest.add_argument("--settings", default="",
                          help="配合 --run：显式会话 settings JSON 文件，不改默认配置")
    p_attest.add_argument("--client", default="claude")
    p_attest.add_argument("--prompt", default="OK")
    p_attest.add_argument("--timeout", type=int, default=180)
    p_attest.add_argument("--project-root", default="")
    _sub(env_sub, "stale", help="依赖变化 ⇒ 要求重新验证")
    _sub(env_sub, "evolve", help="能力演进提案：聚合已有判据（只读，⛔ 不改配置）")
    _sub(env_sub, "usage", help="CLI 侧能力引用（⛔ 不等于没人用）")

    p = _sub(sub, "api", help="只读 API 入口（与 CLI 共用同一套业务实现）")
    p.add_argument("operation", choices=agentos_api.operations())
    p.add_argument("--mission", default="")
    p.add_argument("--project-root", default="")

    p = _sub(sub, "dashboard", help="只读 Dashboard：把 api 结果渲染成静态 HTML（⛔ 不重算判据）")
    dash_sub = p.add_subparsers(dest="dashboard_cmd", required=True)
    p_dash = _sub(dash_sub, "build", help="生成静态页；数据只取自 interfaces/api")
    p_dash.add_argument("--out", required=True, help="输出 HTML 路径")
    p_dash.add_argument("--mission", default="", help="可选：额外附上某 Mission 的推进视图")

    _sub(sub, "report", help="全局覆盖度报告")
    p = _sub(sub, "autonomy", help="这件事该自决还是该问人（返回 SOLO / ESCALATE）")
    p.add_argument("action", nargs="?", default="")

    p = _sub(sub, "authority", help="权限等级与越权判别 (L1/L2/L3)")
    asub = p.add_subparsers(dest="authority_cmd", required=True)
    p_chk = _sub(asub, "check", help="核验当前操作权限")
    p_chk.add_argument("action")
    p_chk.add_argument("--actor", default="")
    p_cls = _sub(asub, "classify", help="分类动作级别")
    p_cls.add_argument("action")

    p = _sub(sub, "approval", help="人类授权凭证 (AGOS-APP-xxxx) 管理")
    appsub = p.add_subparsers(dest="approval_cmd", required=True)
    p_rec = _sub(appsub, "record", help="记录人类授权凭证")
    p_rec.add_argument("--action", required=True)
    p_rec.add_argument("--approved-by", required=True)
    p_rec.add_argument("--reason", default="显式授权")
    p_rec.add_argument("--expires-in", type=int, default=3600)
    p_ver = _sub(appsub, "verify", help="验证授权凭证")
    p_ver.add_argument("action")
    p_rev = _sub(appsub, "revoke", help="吊销授权凭证")
    p_rev.add_argument("approval_id")
    p_rev.add_argument("--reason", default="")
    _sub(appsub, "list", help="列出有效授权凭证")

    p = _sub(sub, "escalation", help="越权或高风险操作上抛记录 (AGOS-ESC-xxxx)")
    esub = p.add_subparsers(dest="escalation_cmd", required=True)
    p_ecreate = _sub(esub, "create", help="创建上抛记录")
    p_ecreate.add_argument("--action", required=True)
    p_ecreate.add_argument("--reason", required=True)
    p_ecreate.add_argument("--actor", default="")
    p_ecreate.add_argument("--impact", default="")
    p_eres = _sub(esub, "resolve", help="裁定上抛记录")
    p_eres.add_argument("escalation_id")
    p_eres.add_argument("--status", required=True, choices=["APPROVED", "REJECTED"])
    p_eres.add_argument("--resolved-by", required=True)
    p_eres.add_argument("--reason", default="")
    _sub(esub, "list", help="列出上抛记录")

    p = _sub(sub, "hypothesis", help="可证伪假设检验系统 (AGOS-HYP-xxxx)")
    hysub = p.add_subparsers(dest="hypothesis_cmd", required=True)
    p_hnew = _sub(hysub, "create", help="创建可证伪假设")
    p_hnew.add_argument("--statement", required=True)
    p_hnew.add_argument("--criterion", required=True, help="可证伪判据")
    p_hnew.add_argument("--challenge", default="", help="关联挑战")
    p_hnew.add_argument("--by", default="")
    p_hup = _sub(hysub, "update", help="更新假设状态")
    p_hup.add_argument("hypothesis_id")
    p_hup.add_argument("--status", required=True, choices=["TESTING", "CONFIRMED", "FALSIFIED", "ABANDONED"])
    p_hup.add_argument("--evidence", default="", help="结果证明")
    p_hshow = _sub(hysub, "show", help="查看假设详情")
    p_hshow.add_argument("hypothesis_id")
    _sub(hysub, "list", help="列出假设")

    p = _sub(sub, "alternative", help="多方案比选系统 (AGOS-ALT-xxxx)")
    altsub = p.add_subparsers(dest="alternative_cmd", required=True)
    p_acomp = _sub(altsub, "compare", help="创建方案比选")
    p_acomp.add_argument("--title", required=True)
    p_acomp.add_argument("--problem", required=True)
    p_acomp.add_argument("--option", action="append", default=[], help="形如 opt_id:desc")
    p_acomp.add_argument("--single-reason", default="", help="单一方案例外理由")
    p_acomp.add_argument("--by", default="")
    p_asel = _sub(altsub, "select", help="选定方案")
    p_asel.add_argument("comparison_id")
    p_asel.add_argument("--option-id", required=True)
    p_asel.add_argument("--rationale", required=True)
    p_asel.add_argument("--by", default="")
    _sub(altsub, "list", help="列出方案比选")

    p = _sub(sub, "impact", help="多维影响面评估")
    impsub = p.add_subparsers(dest="impact_cmd", required=True)
    p_ian = _sub(impsub, "analyze", help="评估目标改动影响面")
    p_ian.add_argument("--target", required=True)
    p_ian.add_argument("--change", action="append", default=[], help="拟议改动")

    p = _sub(sub, "root-cause", help="事故多层根因链 (5-Whys) 分析")
    rcsub = p.add_subparsers(dest="root_cause_cmd", required=True)
    p_ran = _sub(rcsub, "analyze", help="记录事故根因链")
    p_ran.add_argument("--incident-id", required=True)
    p_ran.add_argument("--category", required=True)
    p_ran.add_argument("--why", action="append", required=True)
    p_ran.add_argument("--barrier", action="append", default=[])
    p_ran.add_argument("--by", default="")
    p_rsh = _sub(rcsub, "show", help="查看根因链")
    p_rsh.add_argument("incident_id")

    p = _sub(sub, "lesson", help="工程经验沉淀 (AGOS-LES-xxxx)")
    lessub = p.add_subparsers(dest="lesson_cmd", required=True)
    p_lrec = _sub(lessub, "record", help="记录工程经验")
    p_lrec.add_argument("--title", required=True)
    p_lrec.add_argument("--rule", required=True)
    p_lrec.add_argument("--why", required=True)
    p_lrec.add_argument("--domain", action="append", required=True)
    p_lrec.add_argument("--incident-id", default="")
    p_lrec.add_argument("--by", default="")
    p_lsup = _sub(lessub, "supersede", help="经验取代")
    p_lsup.add_argument("old_lesson_id")
    p_lsup.add_argument("--new-id", required=True)
    p_lsup.add_argument("--reason", required=True)
    _sub(lessub, "list", help="列出工程经验")

    p = _sub(sub, "improvement", help="治理改进项跟踪 (AGOS-IMP-xxxx)")
    imprsub = p.add_subparsers(dest="improvement_cmd", required=True)
    p_impreg = _sub(imprsub, "register", help="登记改进项")
    p_impreg.add_argument("--title", required=True)
    p_impreg.add_argument("--target-ref", required=True)
    p_impreg.add_argument("--incident-id", default="")
    p_impreg.add_argument("--owner", default="")
    p_impadv = _sub(imprsub, "advance", help="推进改进项状态")
    p_impadv.add_argument("improvement_id")
    p_impadv.add_argument("--status", required=True, choices=["ASSIGNED", "IMPLEMENTED", "VERIFIED", "CLOSED"])
    p_impadv.add_argument("--evidence", default="")
    _sub(imprsub, "list", help="列出改进项")
    _sub(imprsub, "audit", help="审计未关闭改进项")

    p = _sub(sub, "protocol-evolution", help="治理与协作协议版本演进追踪 (AGOS-EVL-xxxx)")
    evlsub = p.add_subparsers(dest="protocol_evolution_cmd", required=True)
    p_evlrec = _sub(evlsub, "record", help="记录协议演进")
    p_evlrec.add_argument("--name", required=True)
    p_evlrec.add_argument("--from-version", required=True)
    p_evlrec.add_argument("--to-version", required=True)
    p_evlrec.add_argument("--rationale", required=True)
    p_evlrec.add_argument("--check", required=True)
    p_evlrec.add_argument("--changes", default="")
    p_evlrec.add_argument("--by", default="")
    _sub(evlsub, "list", help="列出协议演进记录")

    p = _sub(sub, "coop", help="多 Agent 协作体系编排")
    cpsub = p.add_subparsers(dest="coop_cmd", required=True)
    p_cpa = _sub(cpsub, "agent", help="Agent 身份与职责")
    cpasub = p_cpa.add_subparsers(dest="coop_agent_cmd", required=True)
    p_cpa_reg = _sub(cpasub, "register")
    p_cpa_reg.add_argument("--name", required=True)
    p_cpa_reg.add_argument("--role", required=True, choices=coop_agents.ROLES)
    p_cpa_reg.add_argument("--capability", action="append", default=[])
    _sub(cpasub, "list")
    p_cpt = _sub(cpsub, "team", help="协同团队生命周期")
    cptsub = p_cpt.add_subparsers(dest="coop_team_cmd", required=True)
    p_cpt_cre = _sub(cptsub, "create")
    p_cpt_cre.add_argument("--name", required=True)
    p_cpt_cre.add_argument("--mission", required=True)
    p_cpt_cre.add_argument("--coordinator", required=True)
    p_cpt_dis = _sub(cptsub, "disband")
    p_cpt_dis.add_argument("team_id")
    p_cpt_dis.add_argument("--reason", default="")
    _sub(cptsub, "list")
    p_cpl = _sub(cpsub, "lock", help="资源所有权独占锁")
    cplsub = p_cpl.add_subparsers(dest="coop_lock_cmd", required=True)
    p_cpl_acq = _sub(cplsub, "acquire")
    p_cpl_acq.add_argument("--resource", required=True)
    p_cpl_acq.add_argument("--owner", required=True)
    p_cpl_acq.add_argument("--ttl", type=int, default=300)
    p_cpl_rel = _sub(cplsub, "release")
    p_cpl_rel.add_argument("lock_id")
    p_cpl_rel.add_argument("--owner", required=True)
    p_cph = _sub(cpsub, "handoff-doc", help="结构化交接凭单")
    cphsub = p_cph.add_subparsers(dest="coop_handoff_cmd", required=True)
    p_cph_cre = _sub(cphsub, "create")
    p_cph_cre.add_argument("--mission", required=True)
    p_cph_cre.add_argument("--from-session", required=True)
    p_cph_cre.add_argument("--completed", action="append", required=True)
    p_cph_cre.add_argument("--remaining", action="append", required=True)
    p_cph_cre.add_argument("--next-action", required=True)
    p_cph_cre.add_argument("--evidence", action="append", default=[])
    p_cph_res = _sub(cphsub, "resume")
    p_cph_res.add_argument("handoff_id")
    p_cph_res.add_argument("--session", required=True)
    _sub(cphsub, "list")

    p = _sub(sub, "resources", help="共享算力单元资源准入与有界命令执行")
    rsrcsub = p.add_subparsers(dest="resources_cmd", required=True)
    _sub(rsrcsub, "status", help="只读现读主机资源、单元与活动租约")
    p_rsrc_run = _sub(rsrcsub, "run", help="按资源预算执行一个不经 shell 的有界 argv 命令")
    p_rsrc_run.add_argument("--cpu-units", type=int, default=1,
                            help="CPU 单元数（1 单元 = 1 logicalcore）")
    p_rsrc_run.add_argument("--memory-mb", type=int, default=1024,
                            help="内存预算，按 256 MiB 向上量化")
    p_rsrc_run.add_argument("--minimum-memory-mb", type=int, default=None,
                            help="每租约最低内存，按256MiB向上取整，不超过memory-mb；默认动态回收")
    p_rsrc_run.add_argument("--timeout", type=float, default=120.0)
    p_rsrc_run.add_argument("--wait", type=float, default=0.0,
                            help="资源不足时最多等待秒数；默认不等待")
    p_rsrc_run.add_argument("--output-dir", default="",
                            help="保存 stdout.log、stderr.log 与 summary.json")
    p_rsrc_run.add_argument("--ram-floor", type=int, default=2048,
                            help="准入时保留的可用 RAM（MiB）")
    p_rsrc_run.add_argument("argv", nargs=argparse.REMAINDER,
                            help="`--` 后的不经 shell 命令 argv")

    p = _sub(sub, "hook", help="客户端 Hook 入口（只读、失败静默）")
    hsub = p.add_subparsers(dest="hook_cmd", required=True)
    _sub(hsub, "session-start", help="打印在飞 Mission 摘要；无 Mission 时静默空输出")
    p_pre = _sub(hsub, "pre-tool-use", help="PreToolUse 拦截：安全红线与 Class A 铁律守卫")
    p_pre.add_argument("--input", default="", help="工具调用 JSON（未传时从 stdin 读取）")
    return parser


def _store_root(args) -> str:
    if args.cmd == "init" and not args.root and not os.environ.get("AGENTOS_ROOT"):
        project_root = os.path.realpath(os.path.abspath(
            args.project_root or args.repo_root or persistence.REPO_ROOT))
        if project_root == os.path.realpath(persistence.REPO_ROOT):
            return persistence.store_root(os.path.join(project_root, ".agentos"))
        state_home = os.environ.get("XDG_STATE_HOME") or os.path.join(
            os.path.expanduser("~"), ".local", "state")
        project_key = hashlib.sha256(project_root.encode("utf-8")).hexdigest()[:16]
        return persistence.store_root(os.path.join(state_home, "agentos", "projects", project_key))
    return persistence.store_root(args.root)


def main(argv=None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    api_required = ()
    if args.cmd == "api":
        api_required = agentos_api.required_arguments(args.operation)
        missing = [f"--{name.replace('_', '-')}"
                   for name in api_required if not getattr(args, name, None)]
        if missing:
            parser.error(f"api {args.operation} requires {' '.join(missing)}")
    started = time.monotonic()
    root = _store_root(args)
    # 遥测/追踪只是观测：⛔ 任何失败都不得影响命令本身（Hook 边界同此理）。
    span = tracing.span("agentos.command", root=root, command=args.cmd)
    try:
        with span:
            try:
                rc = _dispatch(args)
            except (AgentOSError, ValueError, TypeError, OSError) as exc:
                if args.cmd != "execution":
                    raise
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
                rc = 2
            if api_required and rc in (0, 1):
                try:
                    record_consumption_for(
                        "AgentOS/interfaces/api/api.py::required_arguments",
                        "AgentOS/interfaces/cli/agentos.py::main",
                        {"operation": args.operation,
                         "required_arguments": list(api_required),
                         "values": {name: getattr(args, name, None)
                                    for name in api_required}},
                        root=root, repo_root=args.repo_root or persistence.REPO_ROOT,
                        run_id=span.span_id)
                except Exception:             # noqa: BLE001 — trace failure never changes API result
                    pass
    finally:
        try:
            telemetry_mod.record(event="agentos.command", root=root,
                                 command=" ".join(sys.argv[1:] or [args.cmd]),
                                 exit_code=locals().get("rc"),
                                 duration_seconds=time.monotonic() - started,
                                 span_id=span.span_id, trace_id=span.trace_id,
                                 attributes={"cmd": args.cmd})
        except Exception:                  # noqa: BLE001 — 观测失败不得改判命令结果
            pass
    return rc


def _dispatch(args) -> int:
    root = _store_root(args)
    repo_root = args.repo_root or persistence.REPO_ROOT
    if args.cmd == "execution":
        from AgentOS.coop import mission_executor
        from AgentOS.integrations.claude_code import execution_hooks, mission_execution
        if args.execution_cmd == "hook-settings":
            _print(execution_hooks.settings(python=args.python, root=root, repo_root=repo_root), True)
            return 0
        if args.execution_cmd == "bind-stop":
            _print(execution_hooks.bind(root=root, repo_root=repo_root,
                   mission_id=args.mission_id, session_id=args.session_id,
                   max_continuations=args.max_continuations), True)
            return 0
        mission = Mission.load(root, args.mission_id)
        if args.execution_cmd == "configure":
            row = mission_executor.configure(mission, args.task, input_paths=args.input_paths,
                verify_argv=json.loads(args.verify_argv), accepts=args.accept,
                repo_root=repo_root, by=args.by)
            mission.save(root)
            _print(row, True)
            return 0
        if args.execution_cmd == "view":
            _print(mission_executor.stop_snapshot(mission, root=root, repo_root=repo_root), True)
            return 0
        execute, verify = mission_execution.callbacks(root=root, mission_id=args.mission_id,
            repo_root=repo_root, verify_only=args.verify_only, timeout_seconds=args.timeout,
            max_turns=args.max_turns)
        result = mission_executor.run_mission(root, args.mission_id, repo_root, execute, verify,
            max_attempts=args.max_attempts, max_steps=args.max_steps,
            owner=args.owner or "execution-cli")
        _print(result, True)
        remaining = [row for row in Mission.load(root, args.mission_id).data.get("tasks", [])
                     if row.get("status") != "DONE"]
        return 1 if remaining or result.get("stale_acceptance") else 0
    if args.cmd == "hook":
        if args.hook_cmd == "pre-tool-use":
            raw_input = args.input if getattr(args, "input", None) else sys.stdin.read()
            return pre_tool_use_hook.run_pre_tool_use_hook(raw_input, root=root)
        # Hook 必须失败即静默：⛔ 任何异常都不得挡住客户端启动
        try:
            context = hooks.session_context(root)
        except Exception:                      # noqa: BLE001 — 见上：Hook 边界
            return 0
        text = hooks.render(context)
        if args.json:
            _print(context, True)
        elif text:
            print(text)
        return 0

    if args.cmd == "resources":
        from AgentOS.coop import resources
        try:
            if args.resources_cmd == "status":
                return _print(resources.status(), args.json)
            command = list(args.argv or ())
            if command[:1] == ["--"]:
                command = command[1:]
            rc, payload = resources.run(
                command,
                cpu_units=args.cpu_units,
                memory_mb=args.memory_mb,
                minimum_memory_mb=args.minimum_memory_mb,
                timeout=args.timeout,
                wait=args.wait,
                output_dir=args.output_dir,
                ram_floor=args.ram_floor,
            )
            _print(payload if args.json else resources.compact_result(payload), args.json)
            return rc
        except (OSError, ValueError, RuntimeError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
                  file=sys.stderr)
            return 2

    try:
        if args.cmd == "init":
            project_root = os.path.abspath(
                args.project_root or args.repo_root or persistence.REPO_ROOT)
            scan = project_scanner.scan(project_root)
            profile = environment_profile.create(project_root, root)
            plan = environment_planning.build(profile["profile"])
            result = {
                "project_root": project_root,
                "discovery": scan,
                "profile": profile,
                "environment_plan": plan,
                "deployment": "NOT_PERFORMED",
            }
            if args.json:
                _print(result, True)
            else:
                print(f"project_root: {project_root}")
                print(f"snapshot_id: {profile['profile']['snapshot_id']}")
                print(f"profile: {profile['path']}")
                print(f"environment_plan: {plan['status']}")
                print("deployment: NOT_PERFORMED")
            return 1 if plan["status"] == "STATIC_REPAIR_REQUIRED" else 0

        if args.cmd == "lookup":
            if args.kind == "work":
                from AgentOS.knowledge.work import lookup_work
                result = lookup_work(repo_root, args.query)
            else:
                from AgentOS.knowledge.project import lookup_project_knowledge
                result = lookup_project_knowledge(repo_root, args.query, args.scope)
            _print(result, args.json)
            return 1 if result.get("status") in ("UNKNOWN", "CONFLICT", "UNRESOLVED") else 0

        if args.cmd == "knowledge" and args.knowledge_cmd in ("revision", "validate", "update"):
            from pathlib import Path

            from AgentOS.knowledge import writeback

            if args.knowledge_cmd == "revision":
                result = {"target_ref": args.target_ref,
                          "revision": writeback.document_revision(repo_root, args.target_ref)}
            elif args.knowledge_cmd == "validate":
                changes = json.loads(Path(args.changes_file).read_text(encoding="utf-8"))
                result = writeback.validate_changes(repo_root, changes)
            else:
                from AgentOS.integrations.claude_code.mission_execution import (
                    update_task_document,
                )

                change = json.loads(Path(args.change_file).read_text(encoding="utf-8"))
                result = update_task_document(root=root, mission_id=args.mission_id,
                    task_id=args.task, owner=args.agent, repo_root=repo_root,
                    token=args.token, change=change)
            _print(result, args.json)
            return 1 if result.get("status") in ("UNKNOWN", "CONFLICT", "UNRESOLVED") else 0

        if args.cmd == "task" and args.task_cmd == "related":
            targets = [json.loads(value) for value in args.target]
            return _print(task_mod.related(root, targets=targets, owned_files=args.owned_file,
                                           repo_root=repo_root), args.json)

        if args.cmd == "context":
            mission = Mission.load(root, args.mission_id)
            task = task_mod.get(mission, args.task)
            options = {key: value for key, value in vars(args).items()
                       if key in ("budget_bytes", "max_hits", "knowledge_socket")
                       and value is not None and value != ""}
            try:
                result = knowledge_context.build_task_context(mission.data, task,
                                                              repo_root=repo_root,
                                                              store_root=root, **options)
            except ValueError as exc:
                raise AgentOSError(str(exc)) from exc
            return _print(result, args.json)

        if args.cmd == "environment":
            cmd = args.environment_cmd
            if cmd == "audit":
                result = environment_profile.create(args.project_root or repo_root, root)
                return _print(result, args.json)
            if cmd == "show":
                return _print(environment_profile.load(root, args.snapshot_id), args.json)
            if cmd == "plan":
                profile = environment_profile.load(root, args.snapshot_id)
                plan = environment_planning.build(profile)
                _print(plan, args.json)
                # 静态缺口是客观坏配置 ⇒ 非零；仅缺运行取证是建议项 ⇒ 0。
                return 1 if plan["status"] == "STATIC_REPAIR_REQUIRED" else 0
            if cmd == "verify":
                result = environment_profile.verify(root, args.snapshot_id)
                _print(result, args.json)
                return 0 if result["status"] == "CURRENT" else 1
            if cmd == "scan":
                return _print(project_scanner.scan(repo_root), args.json)
            if cmd == "profile":
                profile = project_profile.build(repo_root, root,
                                                declared=environment_config.capabilities())
                profile["path"] = project_profile.save(profile, root)
                return _print(profile, args.json)
            if cmd == "inventory":
                return _print(agentos_api.environment_inventory(repo_root, root), args.json)
            if cmd == "instructions":
                return _print(instruction_registry.scan(repo_root, root), args.json)
            if cmd == "migration":
                if args.migration_cmd == "seed":
                    return _print(instruction_migration.seed(repo_root, root), args.json)
                if args.migration_cmd == "supersede":
                    result = instruction_migration.supersede(
                        repo_root, root, args.source_id, args.by, reason=args.reason)
                    return _print(result, args.json)
                if args.migration_cmd == "retire-stale":
                    result = instruction_migration.retire_stale(
                        repo_root, root, args.source_id, reason=args.reason)
                    return _print(result, args.json)
                if args.migration_cmd == "mark":
                    result = instruction_migration.mark(
                        repo_root, root, args.source_id, args.disposition,
                        target=args.target, reason=args.reason)
                    return _print(result, args.json)
                result = instruction_migration.report(repo_root, root)
                _print(result, args.json)
                return (1 if args.migration_cmd == "audit" and not result["complete"]
                        else 0)
            if cmd == "rules":
                result = rule_registry.scan(repo_root)
                _print(result, args.json)
                return 1 if any(row["status"] in ("DEAD_SCOPE", "INVALID_FRONTMATTER")
                                for row in result["rules"]) else 0
            if cmd == "skills":
                result = skill_registry.evaluate(repo_root, root)
                _print(result, args.json)
                return 1 if result["counts"]["rejected"] else 0
            if cmd == "evaluate":
                result = behavior_evaluator.evaluate(repo_root, root,
                                                     timeout=args.timeout)
                _print(result, args.json)
                return 0 if result["status"] == "ALL_PASS" else 1
            if cmd == "agents":
                result = agent_profile_registry.report(repo_root)
                _print(result, args.json)
                return 1 if result["findings"] else 0
            if cmd == "hooks":
                result = hook_registry.scan(repo_root)
                _print(result, args.json)
                return 1 if result["counts"]["high"] else 0
            if cmd == "tools":
                result = tool_capability_registry.scan(repo_root)
                _print(result, args.json)
                return 1 if result["status"] == "GAPS" else 0
            if cmd == "capabilities":
                return _print(capability_planner.plan(repo_root, root), args.json)
            if cmd == "build":
                return _print(capability_compiler.build(repo_root, root,
                                                        target=args.target), args.json)
            if cmd == "deploy":
                try:
                    result = installer.deploy(args.build_id, repo_root, root,
                                              force=args.force, by=args.by)
                except (ValueError, RuntimeError) as exc:
                    # manifest/产物/路径复检被拒 ⇒ 统一错误出口，⛔ 不冒 traceback。
                    raise AgentOSError(str(exc)) from exc
                _print(result, args.json)
                return 0 if result["status"] == "DEPLOYED" else 1
            if cmd == "rollback":
                try:
                    result = env_rollback.rollback(repo_root, root, reason=args.reason,
                                                   by=args.by)
                except ValueError as exc:
                    # 拒绝回滚（无记录/非 DEPLOYED/空变更/路径不安全）走统一错误出口。
                    raise AgentOSError(str(exc)) from exc
                return _print(result, args.json)
            if cmd == "drift":
                result = drift_detector.detect(repo_root, root)
                _print(result, args.json)
                return 0 if result["status"] in ("CURRENT", "NOT_DEPLOYED") else 1
            if cmd == "validate":
                result = load_validator.validate(repo_root, root)
                _print(result, args.json)
                return 0 if result["status"] in ("STATIC_VALID_RUNTIME_UNKNOWN",
                                                 "NOT_DEPLOYED") else 1
            if cmd == "attest":
                project = os.path.abspath(args.project_root or repo_root)
                if ((args.run and args.log)
                        or ((args.init_only or args.settings) and (not args.run or args.log))):
                    _print({"status": "INVALID_ARGUMENTS",
                            "reason": "--run 与 --log 互斥；--init-only/--settings 只可配合 --run"}, args.json)
                    return 2
                if args.log:
                    result = runtime_attestation.record(project, root, args.log)
                elif args.run:
                    result = runtime_attestation.run_client(
                        project, root, client=args.client, prompt=args.prompt,
                        timeout=args.timeout, init_only=args.init_only,
                        settings_path=args.settings)
                else:
                    result = runtime_attestation.current(project, root)
                _print(result, args.json)
                # ⛔ 只有 ATTESTED 是绿：PARTIAL（证据不全/脏树）与 STALE 都不是。
                return 0 if result["status"] == runtime_attestation.ATTESTED else 1
            if cmd == "stale":
                result = stale_capability_detector.detect(repo_root, root)
                _print(result, args.json)
                return 0 if result["status"] in ("OK", "NEVER_VALIDATED") else 1
            if cmd == "evolve":
                # 只读：把已有判据聚合成提案；落地仍走 validate → build → deploy。
                result = capability_evolution.plan(repo_root, root)
                _print(result, args.json)
                return 0 if result["status"] == "CURRENT" else 1
            if cmd == "usage":
                return _print(usage_analyzer.analyze(root), args.json)
            raise AgentOSError(f"未实现的 environment 子命令：{cmd}")

        if args.cmd == "incident":
            if args.incident_cmd == "new":
                return _print(incidents_mod.create(args.title, args.description, root, args.by),
                              args.json)
            if args.incident_cmd == "list":
                return _print({"incidents": incidents_mod.list_incidents(root)}, args.json)
            if args.incident_cmd == "show":
                return _print(incidents_mod.get(args.incident_id, root), args.json)
            if args.incident_cmd == "assign":
                return _print(incidents_mod.assign(args.incident_id, args.owner, root, args.by),
                              args.json)
            regression = None
            if args.regression_path or args.regression_criterion:
                regression = {"path": args.regression_path,
                              "criterion": args.regression_criterion}
            return _print(incidents_mod.advance(
                args.incident_id, args.to, root, by=args.by, root_cause=args.root_cause,
                improvement=args.improvement, regression=regression), args.json)

        if args.cmd == "postmortem":
            if args.postmortem_cmd == "record":
                return _print(postmortem_mod.record(
                    incident_id=args.incident_id, timeline=args.timeline,
                    root_cause_chain=args.cause, improvements=args.improvement,
                    lessons=args.lesson, systemic_defects=args.defect,
                    root=root, by=args.by), args.json)
            if args.postmortem_cmd == "show":
                return _print(postmortem_mod.get(args.incident_id, root), args.json)
            if args.postmortem_cmd == "audit":
                gaps = postmortem_mod.audit(root)
                _print({"gaps": gaps}, args.json)
                return 1 if gaps else 0
            return _print({"postmortems": postmortem_mod.list_postmortems(root)}, args.json)

        if args.cmd == "regression":
            if args.regression_cmd == "add":
                return _print(regression_cases.register(
                    incident_id=args.incident_id, path=args.path, test=args.test,
                    root=root, by=args.by), args.json)
            if args.regression_cmd == "status":
                return _print(regression_cases.status(args.case_id, root), args.json)
            if args.regression_cmd == "run":
                result = regression_cases.execute(args.case_id, root, repo_root=repo_root,
                                                  timeout=args.timeout)
                _print(result, args.json)
                return 0 if result["passed"] else 1
            if args.regression_cmd == "audit":
                gaps = regression_cases.audit(
                    root, execute_tests=args.execute, repo_root=repo_root,
                    timeout=args.timeout)
                _print({"gaps": gaps}, args.json)
                return 1 if gaps else 0
            return _print({"cases": regression_cases.list_cases(root)}, args.json)

        if args.cmd == "integrations":
            if args.integrations_cmd == "git":
                if args.integrations_git_cmd == "status":
                    return _print(git_adapter.status(repo_root), args.json)
                if args.integrations_git_cmd == "log":
                    return _print({"commits": git_adapter.log(
                        repo_root, limit=args.limit, path=args.path)}, args.json)
                blob = git_adapter.blob_at(repo_root, args.rev, args.path)
                found = blob is not None
                _print({"rev": args.rev, "path": args.path, "found": found,
                        "content": blob if found else ""}, args.json)
                return 0 if found else 1
            if args.integrations_cmd == "github":
                if args.integrations_github_cmd == "capabilities":
                    return _print(github_adapter.capabilities(), args.json)
                handler = {"pr": github_adapter.pr_view,
                           "issue": github_adapter.issue_view,
                           "checks": github_adapter.pr_checks}[args.integrations_github_cmd]
                result = handler(repo_root, args.number)
                _print(result, args.json)
                return 0 if result["status"] == "OK" else 3
            if args.integrations_cmd == "codex":
                if args.integrations_codex_cmd == "capabilities":
                    return _print({"target": codex_adapter.TARGET,
                                   "state": codex_adapter.CAPABILITY_STATE,
                                   "supports": codex_adapter.SUPPORTS}, args.json)
                return _print(codex_adapter.negotiate(args.require), args.json)
            return _print(start_registry.expected(repo_root), args.json)

        if args.cmd == "api":
            op = args.operation
            if op == "mission-view":
                return _print(agentos_api.mission_view(root, args.mission), args.json)
            if op == "mission-controller":
                return _print(agentos_api.mission_controller(root, repo_root, args.mission),
                              args.json)
            if op == "integration-verify":
                result = agentos_api.integration_verify(root, repo_root, args.mission)
                _print(result, args.json)
                return 0 if result["status"] in ("ALL_VERIFIED", "NO_EDGES") else 1
            if op == "environment-inventory":
                return _print(agentos_api.environment_inventory(
                    args.project_root or repo_root, root), args.json)
            if op == "environment-attestation":
                result = agentos_api.environment_attestation(
                    args.project_root or repo_root, root)
                _print(result, args.json)
                return 0 if result["status"] == runtime_attestation.ATTESTED else 1
            if op == "alerts":
                result = agentos_api.alerts(root, repo_root)
                _print(result, args.json)
                return 1 if result["counts"]["HIGH"] else 0
            return _print(agentos_api.observability_report(root, repo_root), args.json)

        if args.cmd == "dashboard":
            # 判据与数据都在 api 里；本入口只决定写到哪个文件。
            return _print(dashboard_mod.write(root, repo_root, args.out, args.mission), args.json)

        if args.cmd == "observe":
            if args.observe_cmd == "report":
                return _print(agentos_api.observability_report(root, repo_root), args.json)
            if args.observe_cmd == "alerts":
                result = agentos_api.alerts(root, repo_root)
                _print(result, args.json)
                return 1 if result["counts"]["HIGH"] else 0
            if args.observe_cmd == "telemetry":
                return _print({"rows": telemetry_mod.tail(root, limit=args.limit),
                               "summary": telemetry_mod.summary(root)}, args.json)
            return _print({"spans": tracing.tail(root, limit=args.limit)}, args.json)

        if args.cmd == "metrics":
            return _print(metrics_mod.mission_metrics(
                Mission.load(root, args.mission_id), root=root, repo_root=repo_root), args.json)

        if args.cmd == "sessions":
            alive, why = coop_sessions.live_session_ids(ttl_min=args.ttl_min)
            # ⚠️ 拿不到判活能力时 `alive` 为空**不等于**「全部死亡」⇒ 必须把原因一并印出，
            #    调用方据此保持 UNKNOWN（⛔ 不许把空集读成「没有会话」）。
            _print({"live": sorted(alive), "unknown_reason": why}, args.json)
            return 0 if not why else 3

        if args.cmd == "policy":
            if args.policy_cmd == "new":
                return _print(policy_mod.create(
                    statement=args.statement, failure_prevented=args.failure_prevented,
                    verification=args.verification, exit_condition=args.exit_condition,
                    owner=args.owner, root=root, by=args.by), args.json)
            if args.policy_cmd == "activate":
                return _print(policy_mod.activate(args.policy_id, root, args.by), args.json)
            if args.policy_cmd == "retire":
                return _print(policy_mod.retire(args.policy_id, reason=args.reason,
                                                evidence=args.evidence, root=root,
                                                by=args.by), args.json)
            if args.policy_cmd == "audit":
                rows = policy_mod.audit(root)
                _print({"unaccountable": rows}, args.json)
                return 1 if rows else 0
            return _print({"policies": policy_mod.list_policies(root)}, args.json)

        if args.cmd == "decision":
            if args.decision_cmd == "propose":
                return _print(decision_mod.propose(
                    question=args.question, target=args.target, change_level=args.level,
                    alternatives=args.alternative, impact=args.impact,
                    evidence=args.evidence, single_option_reason=args.single_option_reason,
                    mission_id=args.mission, root=root, by=args.by), args.json)
            if args.decision_cmd == "accept":
                return _print(decision_mod.accept(
                    args.decision_id, rationale=args.rationale,
                    decided_by=args.decided_by or adapter.current_agent(),
                    human_approval=args.human_approval, root=root), args.json)
            if args.decision_cmd == "reject":
                return _print(decision_mod.reject(args.decision_id, reason=args.reason,
                                                  by=args.by, root=root), args.json)
            if args.decision_cmd == "supersede":
                decision_mod.supersede(args.old_id, args.new_id, reason=args.reason, root=root)
                return _print({"ok": True, "old": args.old_id, "new": args.new_id}, args.json)
            if args.decision_cmd == "show":
                return _print(decision_mod.get(args.decision_id, root), args.json)
            return _print({"decisions": decision_mod.list_decisions(root)}, args.json)

        if args.cmd == "knowledge":
            if args.knowledge_cmd == "source":
                if args.knowledge_source_cmd == "add":
                    return _print(sources_mod.register(
                        origin=args.origin, kind=args.kind, path=args.path, text=args.text,
                        root=root, repo_root=repo_root, by=args.by), args.json)
                if args.knowledge_source_cmd == "status":
                    return _print(sources_mod.status(root, args.source_id), args.json)
                return _print({"sources": sources_mod.list_sources(root)}, args.json)
            if args.knowledge_cmd == "index":
                from AgentOS.knowledge.retrieval import index
                return _print(index.sync(repo_root, root, paths=args.path,
                                         scope=args.scope, partitions=args.partition), args.json)
            if args.knowledge_cmd == "expand":
                from AgentOS.knowledge.retrieval import index
                result = index.expand(args.ref, repo_root, root, partitions=args.partition, scope=args.scope)
                _print(result, args.json)
                return 0 if result.get("status") in ("COMPLETE", "PARTIAL", "RESOLVED") else 1
            if args.knowledge_cmd == "related":
                from AgentOS.knowledge.code_graph import related
                targets = [{"ref": args.query, "scope": args.scope, "intent": "READ"}]
                return _print({"code": related(args.query, repo_root, limit=args.limit, scope=args.scope),
                               "tasks": task_mod.related(root, targets=targets, repo_root=repo_root)}, args.json)
            if args.knowledge_cmd == "submit-delta":
                from pathlib import Path
                from AgentOS.knowledge import compiler
                delta = json.loads(Path(args.delta_file).read_text(encoding="utf-8"))
                if args.apply:
                    if not all((args.mission, args.task, args.agent, args.token)):
                        raise AgentOSError("--apply 必须绑定实际 --mission/--task/--agent/--token")
                    result = compiler.apply(repo_root=repo_root, root=root, mission_id=args.mission,
                        task_id=args.task, owner=args.agent, token=args.token, delta=delta)
                else:
                    result = compiler.prepare(repo_root, delta)
                _print(result, args.json)
                return 0 if result.get("status") in ("PREPARED", "UPDATED", "ALREADY_APPLIED") else 1
            if args.knowledge_cmd == "service":
                from AgentOS.knowledge.retrieval import service
                if args.knowledge_service_cmd == "serve":
                    result = service.serve(args.socket, repo_root=repo_root, root=root,
                        scope=args.scope, partitions=args.partition, model_name=args.model,
                        model_cache=args.model_cache, cpu_units=args.cpu_units,
                        memory_budget_mb=args.memory_budget_mb, method=args.method)
                else:
                    result = service.request(args.socket, action=args.knowledge_service_cmd)
                _print(result, args.json)
                return 0 if result.get("status") in ("READY", "STOPPING", "STOPPED") else 1
            if args.knowledge_cmd == "search":
                if args.socket:
                    from AgentOS.knowledge.retrieval import service
                    if (args.scope or args.partition or args.model or args.model_cache
                            or args.project or args.method is not None):
                        raise AgentOSError("--socket 的查询域与模型由服务固定；不得同时覆盖scope/partition/model/method")
                    description = service.request(args.socket, action="status")
                    server_id = service.validate_binding(description, repo_root=repo_root, root=root,
                        scope=description.get("scope"), partitions=description.get("partitions"))
                    response = service.request(args.socket, args.query, limit=args.limit,
                        expected_server_id=server_id, timeout_seconds=args.timeout_seconds)
                    if response.get("status") != "OK":
                        _print(response, args.json)
                        return 1
                    return _print({**response["result"], "service": {
                        key: value for key, value in response.items() if key != "result"}}, args.json)
                if args.timeout_seconds != 120.0:
                    raise AgentOSError("--timeout-seconds仅用于显式--socket共享查询")
                project_query = args.project or args.scope or args.partition or args.model or args.method == "semantic"
                method = args.method or ("hybrid" if args.model or not project_query else "lexical")
                if args.model and method not in ("hybrid", "semantic"):
                    raise AgentOSError("显式模型只用于--method hybrid/semantic；纯lexical不加载模型")
                return _print(retrieval.search(args.query, root, limit=args.limit,
                    method=method, repo_root=repo_root if project_query else None,
                    partitions=args.partition, scope=args.scope,
                    model_name=args.model, model_cache=args.model_cache), args.json)
            if args.knowledge_cmd == "memory":
                if args.knowledge_memory_cmd == "add":
                    return _print(memory_mod.remember(
                        topic=args.topic, fact=args.fact, sources=args.source,
                        root=root, by=args.by), args.json)
                if args.knowledge_memory_cmd == "supersede":
                    return _print(memory_mod.supersede(
                        args.memory_id, fact=args.fact, sources=args.source,
                        reason=args.reason, root=root, by=args.by), args.json)
                if args.knowledge_memory_cmd == "recall":
                    return _print({"memories": memory_mod.recall(root, topic=args.topic)},
                                  args.json)
                return _print({"memories": memory_mod.list_memories(root)}, args.json)
            if args.knowledge_cmd == "provenance":
                return _print(provenance_mod.resolve(args.ref, root=root,
                                                     repo_root=repo_root), args.json)
            if args.knowledge_cmd == "cap":
                if args.knowledge_cap_cmd == "chunk":
                    return _print(cap_mod.read_chunk(repo_root, args.source_id,
                                                     args.chunk_id), args.json)
                if args.knowledge_cap_cmd == "search":
                    return _print(cap_mod.search(repo_root, args.source_id, args.query,
                                                 limit=args.limit), args.json)
                return _print(cap_mod.registry(repo_root), args.json)

        if args.cmd == "proposal":
            if args.proposal_cmd == "propose":
                return _print(proposal_mod.propose(
                    problem=args.problem, hypothesis=args.hypothesis, target=args.target,
                    alternatives=args.alternative, impact=args.impact,
                    evidence=args.evidence, single_option_reason=args.single_option_reason,
                    mission_id=args.mission, root=root, by=args.by), args.json)
            if args.proposal_cmd == "accept":
                return _print(proposal_mod.accept(args.proposal_id, decision_id=args.decision,
                                                  root=root, by=args.by), args.json)
            if args.proposal_cmd == "reject":
                return _print(proposal_mod.reject(args.proposal_id, reason=args.reason,
                                                  root=root, by=args.by), args.json)
            if args.proposal_cmd == "supersede":
                proposal_mod.supersede(args.old_id, args.new_id, reason=args.reason,
                                       root=root, by=args.by)
                return _print({"ok": True, "old": args.old_id, "new": args.new_id}, args.json)
            if args.proposal_cmd == "show":
                return _print(proposal_mod.get(args.proposal_id, root), args.json)
            return _print({"proposals": proposal_mod.list_proposals(root)}, args.json)

        if args.cmd == "experiment":
            if args.experiment_cmd == "run":
                result = experiments_mod.run(
                    question=args.question, command=args.command, root=root,
                    repo_root=repo_root, proposal_id=args.proposal, cwd=args.cwd,
                    timeout=args.timeout, by=args.by)
                _print(result, args.json)
                return 0 if result["record"]["passed"] else 1
            if args.experiment_cmd == "show":
                return _print(experiments_mod.get(args.experiment_id, root), args.json)
            return _print({"experiments": experiments_mod.list_experiments(root)}, args.json)

        if args.cmd == "new":
            spec = MissionSpec(mission_id=args.id, goal=args.goal,
                               acceptance=parse_acceptance(args.acceptance),
                               scope=tuple(args.scope or ()),
                               constraints=tuple(args.constraint or ()),
                               coop_tasks=tuple(args.coop_task or ()),
                               owner_role=args.owner)
            mission = Mission.create(root, spec, by=args.by or adapter.current_agent())
            return _print({"ok": True, "mission_id": mission.mission_id,
                           "path": persistence.mission_path(root, mission.mission_id)}, args.json)

        if args.cmd == "autonomy":
            if args.action:
                verdict = autonomy.decide(args.action)
                _print(verdict, args.json)
                # ⭐ `UNKNOWN` 不是绿灯：未列入闭集的动作必须让调用方看见非零。
                return 1 if verdict["verdict"] == "UNKNOWN" else 0
            return _print({"table": autonomy.table()}, args.json)

        if args.cmd == "authority":
            if args.authority_cmd == "check":
                return _print(permissions_mod.check_permission(args.action, actor=args.actor, root=root), args.json)
            if args.authority_cmd == "classify":
                return _print(permissions_mod.classify_level(args.action), args.json)

        if args.cmd == "approval":
            if args.approval_cmd == "record":
                row = approval_mod.record_approval(
                    action=args.action, approver=args.approved_by,
                    reason=args.reason or "CLI 显式授权",
                    expires_seconds=args.expires_in, root=root)
                return _print(row, args.json)
            if args.approval_cmd == "verify":
                row = approval_mod.verify_approval(args.action, root=root)
                return _print(row, args.json)
            if args.approval_cmd == "revoke":
                row = approval_mod.revoke_approval(args.approval_id, reason=args.reason, root=root)
                return _print(row, args.json)
            if args.approval_cmd == "list":
                rows = approval_mod.list_approvals(root=root)
                return _print(rows, True) if args.json else _print({"count": len(rows), "approvals": rows}, False)

        if args.cmd == "escalation":
            if args.escalation_cmd == "create":
                row = escalation_mod.create_escalation(
                    action=args.action, reason=args.reason, actor=args.actor,
                    impact_summary=args.impact, root=root)
                return _print(row, args.json)
            if args.escalation_cmd == "resolve":
                row = escalation_mod.resolve_escalation(
                    args.escalation_id, resolution=args.status, resolved_by=args.resolved_by,
                    notes=args.reason, root=root)
                return _print(row, args.json)
            if args.escalation_cmd == "list":
                rows = escalation_mod.list_escalations(root=root)
                return _print(rows, True) if args.json else _print({"count": len(rows), "escalations": rows}, False)

        if args.cmd == "hypothesis":
            if args.hypothesis_cmd == "create":
                row = hypotheses_mod.create_hypothesis(
                    statement=args.statement, falsifiable_criterion=args.criterion,
                    challenge_id=args.challenge, by=args.by, root=root)
                return _print(row, args.json)
            if args.hypothesis_cmd == "update":
                row = hypotheses_mod.update_status(
                    args.hypothesis_id, status=args.status,
                    outcome_evidence=args.evidence, root=root)
                return _print(row, args.json)
            if args.hypothesis_cmd == "show":
                row = hypotheses_mod.get_hypothesis(args.hypothesis_id, root=root)
                return _print(row, args.json)
            if args.hypothesis_cmd == "list":
                rows = hypotheses_mod.list_hypotheses(root=root)
                return _print(rows, True) if args.json else _print({"count": len(rows), "hypotheses": rows}, False)

        if args.cmd == "alternative":
            if args.alternative_cmd == "compare":
                opts = []
                for o in args.option:
                    p_id, _, desc = o.partition(":")
                    opts.append({"name": p_id.strip(), "description": desc.strip() or p_id.strip()})
                row = alternatives_mod.create_comparison(
                    problem=f"{args.title}: {args.problem}" if args.title else args.problem,
                    options=opts,
                    single_option_reason=args.single_reason, by=args.by, root=root)
                return _print(row, args.json)
            if args.alternative_cmd == "select":
                row = alternatives_mod.select_option(
                    args.comparison_id, selected_option=args.option_id,
                    reason=args.rationale, root=root)
                return _print(row, args.json)
            if args.alternative_cmd == "list":
                rows = alternatives_mod.list_comparisons(root=root)
                return _print(rows, True) if args.json else _print({"count": len(rows), "comparisons": rows}, False)

        if args.cmd == "impact":
            if args.impact_cmd == "analyze":
                res = impact_mod.analyze_impact(target=args.target, changes=args.change, repo_root=repo_root)
                return _print(res, args.json)

        if args.cmd == "root-cause":
            if args.root_cause_cmd == "analyze":
                row = root_cause_mod.analyze_root_cause(
                    incident_id=args.incident_id, why_chain=args.why,
                    primary_defect_category=args.category, barrier_failures=args.barrier,
                    by=args.by, root=root)
                return _print(row, args.json)
            if args.root_cause_cmd == "show":
                row = root_cause_mod.get_root_cause(args.incident_id, root=root)
                return _print(row, args.json)

        if args.cmd == "lesson":
            if args.lesson_cmd == "record":
                row = lessons_mod.record_lesson(
                    title=args.title, rule_summary=args.rule, why=args.why,
                    applicable_domains=args.domain, source_incident_id=args.incident_id,
                    by=args.by, root=root)
                return _print(row, args.json)
            if args.lesson_cmd == "supersede":
                row = lessons_mod.supersede_lesson(
                    args.old_lesson_id, new_lesson_id=args.new_id, reason=args.reason, root=root)
                return _print(row, args.json)
            if args.lesson_cmd == "list":
                rows = lessons_mod.list_lessons(root=root)
                return _print(rows, True) if args.json else _print({"count": len(rows), "lessons": rows}, False)

        if args.cmd == "improvement":
            if args.improvement_cmd == "register":
                row = improvements_mod.register_improvement(
                    title=args.title, target_ref=args.target_ref,
                    incident_id=args.incident_id, owner=args.owner, root=root)
                return _print(row, args.json)
            if args.improvement_cmd == "advance":
                row = improvements_mod.advance_status(
                    args.improvement_id, status=args.status, evidence=args.evidence, root=root)
                return _print(row, args.json)
            if args.improvement_cmd == "list":
                rows = improvements_mod.list_improvements(root=root)
                return _print(rows, True) if args.json else _print({"count": len(rows), "improvements": rows}, False)
            if args.improvement_cmd == "audit":
                unclosed = improvements_mod.audit_improvements(root=root)
                return _print({"unclosed_count": len(unclosed), "unclosed": unclosed}, args.json)

        if args.cmd == "protocol-evolution":
            if args.protocol_evolution_cmd == "record":
                row = protocol_evolution_mod.record_evolution(
                    protocol_name=args.name, version_from=args.from_version,
                    version_to=args.to_version, rationale=args.rationale,
                    changes_summary=args.changes, falsifiable_check=args.check,
                    by=args.by, root=root)
                return _print(row, args.json)
            if args.protocol_evolution_cmd == "list":
                rows = protocol_evolution_mod.list_evolutions(root=root)
                return _print(rows, True) if args.json else _print({"count": len(rows), "evolutions": rows}, False)

        if args.cmd == "coop":
            if args.coop_cmd == "agent":
                if args.coop_agent_cmd == "register":
                    row = coop_agents.register_agent(
                        name=args.name, role=args.role, capabilities=args.capability, root=root)
                    return _print(row, args.json)
                if args.coop_agent_cmd == "list":
                    rows = coop_agents.list_agents(root=root)
                    return _print(rows, True) if args.json else _print({"count": len(rows), "agents": rows}, False)
            if args.coop_cmd == "team":
                if args.coop_team_cmd == "create":
                    row = coop_teams.create_team(
                        name=args.name, mission_id=args.mission,
                        coordinator=args.coordinator, root=root)
                    return _print(row, args.json)
                if args.coop_team_cmd == "disband":
                    row = coop_teams.disband_team(args.team_id, reason=args.reason, root=root)
                    return _print(row, args.json)
                if args.coop_team_cmd == "list":
                    rows = coop_teams.list_teams(root=root)
                    return _print(rows, True) if args.json else _print({"count": len(rows), "teams": rows}, False)
            if args.coop_cmd == "lock":
                if args.coop_lock_cmd == "acquire":
                    row = coop_coord.acquire_lock(
                        resource_id=args.resource, owner=args.owner, ttl_seconds=args.ttl, root=root)
                    return _print(row, args.json)
                if args.coop_lock_cmd == "release":
                    row = coop_coord.release_lock(lock_id=args.lock_id, owner=args.owner, root=root)
                    return _print(row, args.json)
            if args.coop_cmd == "handoff-doc":
                if args.coop_handoff_cmd == "create":
                    row = coop_handoff.create_handoff(
                        mission_id=args.mission, from_session=args.from_session,
                        completed=args.completed, remaining=args.remaining,
                        next_action=args.next_action, evidence_ids=args.evidence, root=root)
                    return _print(row, args.json)
                if args.coop_handoff_cmd == "resume":
                    row = coop_handoff.resume_handoff(args.handoff_id, receiving_session=args.session, root=root)
                    return _print(row, args.json)
                if args.coop_handoff_cmd == "list":
                    rows = coop_handoff.list_handoffs(root=root)
                    return _print(rows, True) if args.json else _print({"count": len(rows), "handoffs": rows}, False)

        if args.cmd == "contract":
            if args.contract_cmd == "define":
                return _print(contract_mod.define(
                    name=args.name, version=args.version, fields=args.field,
                    owner=args.owner, description=args.description, root=root,
                    by=args.by), args.json)
            if args.contract_cmd == "check":
                if os.path.isfile(args.payload):
                    with open(args.payload, encoding="utf-8") as handle:
                        payload = json.load(handle)
                else:
                    payload = json.loads(args.payload)
                result = contract_mod.check(payload, name=args.name,
                                            version=args.version, root=root)
                _print(result, args.json)
                return 0 if result["ok"] else 1
            if args.contract_cmd == "show":
                return _print(contract_mod.get(args.name, args.version, root), args.json)
            return _print({"contracts": contract_mod.list_contracts(root)}, args.json)

        if args.cmd == "verify" and args.verify_cmd == "adversarial":
            result = adversarial_cases.run()
            _print(result, args.json)
            return 0 if result["status"] == "ALL_CASES_HONOURED" else 1

        if args.cmd == "reality" and args.reality_cmd == "snapshot":
            return _print(snapshots.create(repo_root, root), args.json)

        if args.cmd == "reality" and args.reality_cmd in ("discover", "graph", "gaps",
                                                          "reachable", "structure",
                                                          "audit-plan", "stub"):
            if args.reality_cmd == "discover":
                return _print(discovery.scan(repo_root), args.json)
            if args.reality_cmd == "audit-plan":
                return _print(repair_mod.audit_and_plan(repo_root, limit=max(0, args.limit)), args.json)
            if args.reality_cmd == "stub":
                result = repair_mod.generate_missing_test_stub(repo_root, args.module, args.path)
                _print(result, args.json)
                return 0 if result["success"] else 1
            graph = build_graph(repo_root)
            if args.reality_cmd == "graph":
                return _print(graph, args.json)
            if args.reality_cmd == "gaps":
                return _print(gaps_mod.orphans(graph, limit=max(0, args.limit)), args.json)
            if args.reality_cmd == "structure":
                return _print({"cycles": gaps_mod.cycles(graph, limit=max(0, args.limit)),
                               "blockers": gaps_mod.blockers(graph, limit=max(0, args.limit))},
                              args.json)
            found, path = reachable(graph, args.source, args.target)
            return _print({"source": args.source, "target": args.target,
                           "reachable": found, "path": path}, args.json)

        if args.cmd == "reality" and args.reality_cmd == "architecture":
            result = architecture_reader.compare(repo_root)
            _print(result, args.json)
            return 1 if (args.check and result["status"] != "CONSISTENT") else 0

        if args.cmd in ("audit", "report") and not getattr(args, "mission_id", ""):
            rows = []
            live_ids, live_note = coop_sessions.live_session_ids()
            for mission_id in persistence.list_missions(root):
                mission = Mission.load(root, mission_id)
                edges = mission.edges
                if args.cmd == "audit":
                    rows.append({"mission_id": mission.mission_id, "status": mission.status,
                                 "gaps": acceptance.audit_text(mission)})
                else:
                    tasks = mission.data.get("tasks") or ()
                    # ⭐ 与 `api observability-report` 同一判据：覆盖计数旁边必须给出
                    #    `finalize_gaps` 的缺口，⛔ 否则「覆盖率 100%」与「判不了 DONE」并列而不冲突。
                    gaps = acceptance.finalize_gaps(mission, repo_root, runtime_root=root)
                    rows.append({
                        "mission_id": mission.mission_id, "status": mission.status,
                        "owner": (mission.data.get("owner") or {}).get("agent", ""),
                        "gaps": len(gaps),
                        "gap_kinds": sorted({gap.get("kind", "") for gap in gaps}),
                        "edges_total": len(edges),
                        "edges_verified": sum(1 for e in edges if e.get("status") == "VERIFIED"),
                        "edges_runtime": sum(1 for e in edges if e.get("runtime_verified")),
                        "tasks_total": len(tasks),
                        "tasks_done": sum(1 for task in tasks if task.get("status") == "DONE"),
                        "tasks_blocked": sum(1 for task in tasks if task.get("status") == "BLOCKED"),
                        "tasks_unowned": sum(1 for task in tasks
                                              if not (task.get("owner") or {}).get("agent")),
                        "dissents_open": sum(1 for d in mission.dissents if d.get("status") == "OPEN"),
                        "owner_liveness": ownership_view.owner_liveness(
                            mission.data, live_ids, available=not live_note, note=live_note),
                    })
            _print({"missions": rows}, args.json)
            # 反官僚审计与其他 `* audit` 同口径：有欠账 ⇒ rc=1，⛔ 不做恒 0 的装饰。
            if args.cmd == "audit" and any(row["gaps"] for row in rows):
                return 1
            return 0

        mission = Mission.load(root, args.mission_id)
        agent = getattr(args, "by", "") or adapter.current_agent()

        if args.cmd == "reality":
            if args.reality_cmd == "path-add":
                row = add_required_path(
                    mission, path_id=args.id, nodes=args.nodes, owner=args.owner,
                    contract=args.contract, why=args.why,
                    exit_condition=args.exit_condition, root=root)
                mission.save(root)
                return _print({"ok": True, "required_path": row}, args.json)
            gaps = audit_required_paths(mission, repo_root, runtime_root=root)
            _print({"mission_id": mission.mission_id, "gaps": gaps}, args.json)
            return 1 if gaps else 0

        if args.cmd == "requirement":
            if args.requirement_cmd == "add":
                row = requirements_mod.add(mission, requirement_id=args.id,
                                           statement=args.statement, source=args.source,
                                           acceptance_ids=args.acceptance, by=args.by or agent)
                mission.save(root)
                return _print({"ok": True, "requirement": row}, args.json)
            if args.requirement_cmd == "amend":
                row = requirements_mod.amend(
                    mission, requirement_id=args.id, reason=args.reason,
                    statement=args.statement, source=args.source,
                    acceptance_ids=args.acceptance, by=args.by or agent)
                mission.save(root)
                return _print({"ok": True, "requirement": row}, args.json)
            if args.requirement_cmd == "audit":
                rows = requirements_mod.gaps(mission)
                _print({"mission_id": mission.mission_id, "gaps": rows}, args.json)
                return 1 if rows else 0
            return _print({"mission_id": mission.mission_id,
                           "requirements": requirements_mod.rows(mission)}, args.json)

        if args.cmd == "task":
            if args.task_cmd == "add":
                targets = [json.loads(value) for value in args.target]
                result = task_mod.create_or_reuse(root, args.mission_id,
                    task_id=args.id, goal=args.goal, owner_role=args.owner_role,
                    depends_on=args.depends_on, coop_task=args.coop_task,
                    source_refs=args.source_ref, by=args.by or agent,
                    targets=targets, owned_files=args.owned_file)
                result["related"] = task_mod.related(root, targets=targets,
                                                     owned_files=args.owned_file)
                return _print(result, args.json)
            elif args.task_cmd in ("acquire", "publish"):
                from AgentOS.integrations.claude_code import mission_execution
                if args.task_cmd == "acquire":
                    result = mission_execution.acquire_task(root=root,
                        mission_id=args.mission_id, task_id=args.id, owner=args.agent,
                        repo_root=repo_root, ttl_seconds=args.ttl_seconds)
                else:
                    from pathlib import Path
                    payload = json.loads(Path(args.result_file).read_text(encoding="utf-8"))
                    result = mission_execution.publish_result(root=root,
                        mission_id=args.mission_id, task_id=args.id, owner=args.agent,
                        repo_root=repo_root, payload=payload, publication_id=args.publication_id)
                return _print(result, args.json)
            elif args.task_cmd == "claim":
                row = task_mod.claim(mission, args.id, args.agent or agent,
                                     by=args.by or agent, repo_root=repo_root)
            elif args.task_cmd == "handoff":
                row = task_mod.handoff(mission, args.id, args.to,
                                       by=args.by or agent, repo_root=repo_root)
            elif args.task_cmd == "state":
                row = task_mod.set_state(mission, args.id, args.status,
                                         evidence=args.evidence, reason=args.reason,
                                         by=args.by or agent, repo_root=repo_root)
            else:
                return _print({"mission_id": mission.mission_id, "tasks": task_mod.task_rows(mission)},
                              args.json)
            mission.save(root)
            return _print({"ok": True, "task": row}, args.json)

        if args.cmd == "dissent":
            if args.dissent_cmd == "sources":
                result = source_conflicts.propose(
                    mission, project_root=repo_root, store_root=root,
                    source_ids=args.source, dissent_id=args.id, claim=args.claim,
                    hypothesis=args.hypothesis, alternatives=args.alternative,
                    impact=args.impact, evidence=args.evidence,
                    severity=args.severity, by=args.by or agent)
                return _print(result, args.json)
            if args.dissent_cmd == "add":
                dissent_mod.add(mission, dissent_id=args.id, target=args.target,
                                claim=args.claim, evidence=args.evidence,
                                alternative=args.alternative, severity=args.severity,
                                by=args.by or agent)
            else:
                source_conflicts.resolve(mission, dissent_id=args.id,
                                         resolution=args.resolution, store_root=root,
                                         project_root=repo_root, by=args.by or agent)
            mission.save(root)
            return _print({"ok": True, "dissent": args.id}, args.json)

        if args.cmd == "edge":
            if args.edge_cmd == "add":
                row = edge_mod.declare(
                    mission, edge_id=args.edge, producer=args.producer,
                    consumer=args.consumer, contract=args.contract, owner=args.owner,
                    why=args.why, exit_condition=args.exit_condition, by=args.by or agent)
            elif args.edge_cmd == "assign":
                row = edge_mod.assign_owner(
                    mission, edge_id=args.edge, owner=args.to, reason=args.reason,
                    by=args.by or agent)
            elif args.edge_cmd == "revise-contract":
                row = edge_mod.revise_contract(
                    mission, edge_id=args.edge, contract=args.contract,
                    reason=args.reason, root=root, by=args.by or agent)
            else:
                row = edge_mod.verify(
                    mission, edge_id=args.edge, evidence_id=args.evidence, root=root,
                    repo_root=repo_root, runtime=args.runtime, by=agent)
            mission.save(root)
            return _print({"ok": True, "mission_id": mission.mission_id,
                           "edge": row}, args.json)

        if args.cmd == "evidence":
            if args.evidence_cmd == "add":
                evidence_mod.add(mission, evidence_id=args.id, kind=args.kind,
                                 ref=args.ref, accepts=args.accepts,
                                 repo_root=repo_root, outcome=args.outcome or "",
                                 source_paths=args.source_path)
                mission.save(root)
                return _print({"ok": True, "evidence_id": args.id}, args.json)
            row = evidence_mod.amend(mission, evidence_id=args.id, ref=args.ref,
                                     repo_root=repo_root, outcome=args.outcome or "",
                                     source_paths=args.source_path)
            mission.save(root)
            return _print({"ok": True, "evidence_id": args.id,
                           "superseded": len(row.get("superseded") or ())}, args.json)

        if args.cmd == "depend":
            if args.depend_cmd == "list":
                return _print({"mission_id": mission.mission_id,
                               "dependencies": dependencies.rows(mission),
                               "gaps": dependencies.gaps(mission, root)}, args.json)
            if args.depend_cmd == "add":
                row = dependencies.add(mission, on=args.on, why=args.why,
                                       owner=args.owner, by=args.by or agent)
                mission.save(root)
                return _print({"ok": True, "dependency": row}, args.json)
            row = dependencies.remove(mission, on=args.on, by=args.by or agent)
            mission.save(root)
            return _print({"ok": True, "removed": row}, args.json)

        if args.cmd == "verify" and args.verify_cmd == "integration":
            result = agentos_api.integration_verify(root, repo_root, args.mission_id,
                                                    require_contract=args.require_contract)
            _print(result, args.json)
            return 0 if result["status"] in ("ALL_VERIFIED", "NO_EDGES") else 1

        if args.cmd == "verify":
            result = e2e_runner.run(mission, command=args.command,
                                    acceptance_ids=args.accept, root=root,
                                    repo_root=repo_root, cwd=args.cwd,
                                    timeout=args.timeout, by=args.by or agent)
            mission.save(root)
            _print(result, args.json)
            return 0 if result["ok"] else 1

        if args.cmd == "claim":
            ownership.claim(mission, args.agent or agent, by=args.by or agent)
            mission.save(root)
            return _print({"ok": True, "owner": mission.data["owner"]["agent"],
                           "status": mission.status}, args.json)

        if args.cmd == "handoff":
            ownership.handoff(mission, args.to, checkpoint=args.checkpoint,
                              by=args.by or agent)
            mission.save(root)
            return _print({"ok": True, "to": args.to}, args.json)

        if args.cmd == "finalize" or (args.cmd == "status" and args.status == "DONE"):
            previous = mission.status
            result = controller.advance(mission, "DONE", root=root, repo_root=repo_root,
                                        by=args.by or agent)
            gaps = result.get("gaps", [])
            payload = {"ok": result["ok"], "mission_id": mission.mission_id,
                       "status": mission.status,
                       "verdict": "DONE" if result["ok"] else "NOT_COMPLETE",
                       "blocked": not result["ok"],
                       "blocking_owners": sorted({str(gap.get("owner") or "")
                                                  for gap in gaps if gap.get("owner")}),
                       "gaps": gaps}
            if result["ok"] and mission.status != previous:
                mission.save(root)
            print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
                  file=sys.stdout if result["ok"] else sys.stderr)
            return 0 if result["ok"] else 1

        if args.cmd == "status":
            mission.set_status(args.status, args.by or agent)
            mission.save(root)
            return _print({"ok": True, "status": mission.status}, args.json)

        if args.cmd == "show":
            return _print(agentos_api.mission_view(root, args.mission_id), args.json)

        if args.cmd == "plan":
            return _print(planner.plan(mission, root=root), args.json)

        if args.cmd == "controller":
            return _print(agentos_api.mission_controller(root, repo_root, args.mission_id),
                          args.json)

        if args.cmd == "advance":
            previous = mission.status
            result = controller.advance(mission, args.to, root=root, repo_root=repo_root,
                                        by=args.by or agent)
            if result["ok"] and mission.status != previous:
                mission.save(root)
            _print(result, args.json)
            return 0 if result["ok"] else 1

        if args.cmd == "check":
            report = checks.check(mission)
            _print(report, args.json)
            return 0 if report["status"] == "OK" else 1

        if args.cmd == "audit":
            return _print({"mission_id": mission.mission_id,
                           "gaps": acceptance.audit_text(mission)}, args.json)

    except (AgentOSError, OSError, ValueError, TypeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
