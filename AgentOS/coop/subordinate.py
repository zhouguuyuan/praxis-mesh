"""Subordinate 单任务派发薄 CLI。

用法（项目根确定方式见下）：

    PYTHONPATH=<项目根> <根venv>/bin/python -m AgentOS.coop.subordinate \
        --task '目标' --owned 相对路径 --verify '聚焦验证命令' \
        [--project-root /业务/项目] [--state-root /用户/状态] [--project-id ID] \
        [--gateway http://127.0.0.1:18010] [--context PATH:START:END]

默认网关指向生产标准端点 http://127.0.0.1:8000；18010 仅为本任务临时隔离
实例的显式覆盖。生产 Sub 的实际可用性仍取决于真实 quota 与备用路径，本 CLI
不宣称已修复生产可用性。

路径解析（由高到低）：
- 项目根：`--project-root` → `AGENTOS_PROJECT_ROOT` → 模块位置推导的原 PROJECT_ROOT；
- 状态根：`--state-root` → `AGENTOS_ROOT` → 选中的项目根；
- project_id：`--project-id` → `AGENTOS_PROJECT_ID` → 由 Runner 从项目路径派生。
显式路径先做 realpath 并校验为目录；owned/上下文边界始终限制在选中的项目根，
指定 state-root 不会放宽写域。

职责边界：
- 只调用 `AutonomousRunner.execute_subordinate`，不平行造第二套运行器；
- 从参数自动生成 TaskSpec / 上下文 / 收据，不要求调用方填写 JSON 或签名；
- 只运行 `agentos-subordinate`，不提供升 Super 的入口；
- 输入路径限制在项目根内，符号链接逃逸一律拒绝。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from AgentOS.coop import protocol, runner
from AgentOS.core.errors import AgentOSError

PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
DEFAULT_GATEWAY = "http://127.0.0.1:8000"
DEFAULT_MISSION_ID = "MIS-SUB-DISPATCH"
DEFAULT_TIMEOUT_SECONDS = 300.0
VERIFICATION_TAIL_CHARS = 800


def resolve_dispatch_context(
    *,
    project_root: str = "",
    state_root: str = "",
    project_id: str = "",
    env: Optional[Dict[str, str]] = None,
) -> Tuple[str, str, str]:
    """解析本次派发的 (project_root, state_root, project_id)。

    显式参数优先；其次 `AGENTOS_PROJECT_ROOT` / `AGENTOS_ROOT` /
    `AGENTOS_PROJECT_ID`；项目根最后回落到模块位置推导的原 PROJECT_ROOT
    （既有 CLI 兼容）。状态根缺省回落到选中的项目根，保持旧 `root=` 双语义。
    显式路径先 realpath 并校验为真实目录；state_root 只影响状态/证据位置，
    不改变 owned/上下文必须位于 project_root 内的限制。
    """
    source = os.environ if env is None else env
    project_raw = (
        str(project_root or "").strip()
        or str(source.get("AGENTOS_PROJECT_ROOT", "") or "").strip()
        or PROJECT_ROOT
    )
    state_raw = (
        str(state_root or "").strip()
        or str(source.get("AGENTOS_ROOT", "") or "").strip()
        or project_raw
    )
    resolved_project = runner.normalize_root(project_raw, "项目根")
    resolved_state = runner.normalize_root(state_raw, "状态根")
    resolved_id = (
        str(project_id or "").strip()
        or str(source.get("AGENTOS_PROJECT_ID", "") or "").strip()
    )
    if resolved_id:
        # 坏值在构造 Runner/启动模型之前拒绝，绝不截断。
        resolved_id = runner.validate_request_context_value(
            "x-agentos-project-id", resolved_id
        )
    return resolved_project, resolved_state, resolved_id


def _normalize_owned_paths(root: str, owned: List[str]) -> List[str]:
    """校验 --owned 均位于项目根内，并转为相对路径。"""
    base = os.path.realpath(root)
    normalized: List[str] = []
    for raw in owned or []:
        for item in str(raw).split(","):
            item = item.strip()
            if not item:
                continue
            runner._reject_unsafe_permission_path(item)
            real = runner._confined_real_path(base, item)
            rel = os.path.relpath(real, base)
            if rel == "." or rel == ".." or rel.startswith(".." + os.sep):
                raise AgentOSError(f"独占路径必须指向项目内的具体文件: {item}")
            normalized.append(rel)
    return sorted(set(normalized))


def build_task_spec(
    *,
    task: str,
    owned: Optional[List[str]] = None,
    verify: str = "",
    root: str = PROJECT_ROOT,
    mission_id: str = DEFAULT_MISSION_ID,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    task_id: Optional[str] = None,
) -> protocol.TaskSpec:
    """从命令行参数生成 TaskSpec（不要求手填 JSON 表或签名）。"""
    task = (task or "").strip()
    if not task:
        raise AgentOSError("--task 不能为空")
    if timeout_seconds <= 0:
        raise AgentOSError(f"--timeout 必须 > 0，收到 {timeout_seconds}")
    owned_paths = _normalize_owned_paths(root, list(owned or []))
    verify_command = (verify or "").strip()
    first_line = next((line.strip() for line in task.splitlines() if line.strip()), task)
    title = first_line if len(first_line) <= 120 else first_line[:120]
    acceptance = (
        [f"验证命令退出码为 0: {verify_command}"]
        if verify_command
        else ["任务目标达成（未提供独立验证命令；不得视为已验收交付）"]
    )
    permission_rules = [f"Bash({verify_command})"] if verify_command else []
    return protocol.TaskSpec(
        task_id=task_id or f"TSK-SUB-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}",
        mission_id=mission_id,
        title=title,
        description=task,
        requirements=[],
        acceptance_criteria=acceptance,
        owned_files=owned_paths,
        # 工具可用名与显式权限规则分开：runner 只把前者放进 --tools，
        # 后者（本次验证命令的精确 Bash 规则）经 --allowedTools 追加。
        allowed_tools=["Read", "Edit", "Write", "Bash", *permission_rules],
        forbidden_actions=[
            "只修改 --owned 声明的独占文件，不得改动其他路径",
            "不得使用 --resume/--continue 或依赖旧对话",
            "不得执行 git push、部署、真钱操作或绕过平台权限",
        ],
        target_model_tier="subordinate",
        timeout_seconds=timeout_seconds,
    )


def _read_verification_tail(path: str) -> str:
    """只读取验证输出的尾部，避免把无界输出整体读入内存。"""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            if size > VERIFICATION_TAIL_CHARS * 4:
                handle.seek(size - VERIFICATION_TAIL_CHARS * 4)
            raw = handle.read()
    except OSError:
        return ""
    text = raw.decode("utf-8", errors="replace").strip()
    if len(text) > VERIFICATION_TAIL_CHARS:
        text = "…" + text[-VERIFICATION_TAIL_CHARS:]
    return text


def make_command_verifier(
    command: str,
    *,
    root: str = PROJECT_ROOT,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> Optional[Callable[[], Tuple[bool, str]]]:
    """把聚焦验证命令包装为独立验证门禁；空命令返回 None（不会被当成已验收）。"""
    command = (command or "").strip()
    if not command:
        return None
    verify_timeout = max(1.0, min(float(timeout_seconds), 120.0))

    def _verify() -> Tuple[bool, str]:
        # shell=True 会派生孙进程；让其进入本次专用进程组，超时/异常时整体清理。
        tmp_dir = os.path.join(root, "tmp")
        try:
            os.makedirs(tmp_dir, exist_ok=True)
            fd, output_path = tempfile.mkstemp(
                prefix="verify-", suffix=".log", dir=tmp_dir
            )
        except OSError as exc:
            return False, f"验证命令异常: 无法创建临时输出文件: {exc}"
        try:
            with os.fdopen(fd, "wb") as output_handle:
                try:
                    proc = subprocess.Popen(
                        command,
                        shell=True,
                        cwd=root,
                        stdin=subprocess.DEVNULL,
                        stdout=output_handle,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                except Exception as exc:  # 验证器自身异常不得被当成通过
                    return False, f"验证命令异常: {exc}"
                try:
                    returncode = proc.wait(timeout=verify_timeout)
                except subprocess.TimeoutExpired:
                    # 复用 runner 的进程组判据：只终止本次 start_new_session 创建的组；
                    # leader 已退出也清理仍存活的后代，绝不触碰其它组或服务。
                    runner._terminate_process_group(proc)
                    return False, f"验证命令超时({verify_timeout:g}s)"
                except Exception as exc:  # 验证器自身异常不得被当成通过
                    runner._terminate_process_group(proc)
                    return False, f"验证命令异常: {exc}"
                if runner._process_group_exists(proc.pid):
                    # leader 正常退出也可能留下后台后代；仍按同一判据清理。
                    runner._terminate_process_group(proc)
            output = _read_verification_tail(output_path)
            return returncode == 0, output or f"exit_code={returncode}"
        finally:
            try:
                os.unlink(output_path)
            except OSError:
                pass

    return _verify


def _load_receipt(evidence_paths: List[str]) -> Dict[str, Any]:
    for path in evidence_paths:
        if os.path.basename(path) == "dispatch_receipt.json" and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as handle:
                    data = json.load(handle)
                return data if isinstance(data, dict) else {}
            except (OSError, json.JSONDecodeError):
                return {}
    return {}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m AgentOS.coop.subordinate",
        description="把一条明确任务派发给 fresh subordinate CLI 会话（仅 agentos-subordinate）。",
    )
    parser.add_argument("--task", required=True, help="明确目标（必填）")
    parser.add_argument(
        "--owned",
        action="append",
        default=[],
        metavar="相对路径",
        help="独占写域，可重复或逗号分隔；必须位于项目根内",
    )
    parser.add_argument("--verify", default="", help="聚焦验证命令；缺省时不得视为已验收")
    parser.add_argument(
        "--project-root",
        default="",
        help="业务项目根（上下文/owned/cwd/verifier 边界）；缺省用 AGENTOS_PROJECT_ROOT 或原项目根",
    )
    parser.add_argument(
        "--state-root",
        default="",
        help="AgentOS 状态与证据根；缺省用 AGENTOS_ROOT 或选中的项目根",
    )
    parser.add_argument(
        "--project-id",
        default="",
        help="显式接入 project_id（1-128 ASCII 安全字符）；缺省用 AGENTOS_PROJECT_ID 或路径派生",
    )
    parser.add_argument(
        "--gateway",
        default=DEFAULT_GATEWAY,
        help=(
            "网关地址（默认生产标准端点 http://127.0.0.1:8000；"
            "18010 仅临时隔离实例时显式覆盖）"
        ),
    )
    parser.add_argument(
        "--context",
        action="append",
        default=[],
        metavar="PATH:START:END",
        help="调用方明确选择的上下文片段（1 基、闭区间），可重复",
    )
    parser.add_argument(
        "--context-budget-bytes",
        type=int,
        default=runner.DEFAULT_CONTEXT_BUDGET_BYTES,
        help=f"上下文片段总字节预算（默认 {runner.DEFAULT_CONTEXT_BUDGET_BYTES}）",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--max-turns", type=int, default=None, help="可选轮数预算；缺省继承平台")
    parser.add_argument("--max-attempts", type=int, default=2, help="可选重试次数")
    parser.add_argument("--mission-id", default=DEFAULT_MISSION_ID)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    # 薄 CLI 必须在任何 executor/worker 注册或 LLM 请求之前拒绝缺验证的派发：
    # 否则会先产生真实费用，再必然以 ACCEPTANCE_UNVERIFIED 失败。
    verify_command = (args.verify or "").strip()
    if not verify_command:
        print(
            json.dumps(
                {
                    "status": "ERROR",
                    "error": (
                        "缺少 --verify 独立验证命令，已在派发前终止；"
                        "下一步：补 --verify '<聚焦验证命令>' 后以全新会话重试。"
                    ),
                },
                ensure_ascii=False,
            )
        )
        return 2
    try:
        # 项目根决定 owned/上下文/CLI cwd/verifier cwd；状态根只决定状态与证据。
        project_root, state_root, project_id = resolve_dispatch_context(
            project_root=args.project_root,
            state_root=args.state_root,
            project_id=args.project_id,
        )
        spec = build_task_spec(
            task=args.task,
            owned=args.owned,
            verify=verify_command,
            root=project_root,
            mission_id=args.mission_id,
            timeout_seconds=args.timeout,
        )
        # verifier 必须在选中项目的 cwd 执行，不能落在 state_root 或安装目录。
        verification_fn = make_command_verifier(
            verify_command, root=project_root, timeout_seconds=args.timeout
        )
        auto_runner = runner.AutonomousRunner(
            project_root=project_root,
            state_root=state_root,
            project_id=project_id,
            gateway_url=args.gateway,
        )
        result, trace = auto_runner.execute_subordinate(
            spec,
            max_attempts=args.max_attempts,
            verification_fn=verification_fn,
            timeout_seconds=args.timeout,
            max_turns=args.max_turns,
            context_snippets=args.context,
            context_budget_bytes=args.context_budget_bytes,
        )
    except AgentOSError as exc:
        print(json.dumps({"status": "ERROR", "error": str(exc)}, ensure_ascii=False))
        return 2

    receipt = _load_receipt(result.evidence_paths)
    payload = {
        "task_id": result.task_id,
        "status": result.status,
        "exit_code": trace.exit_code,
        "worker_session_id": trace.session_id,
        "project_root": project_root,
        "state_root": state_root,
        # 未显式给 id 时显示 Runner 实际派生的值（receipt 已落盘同一身份）。
        "project_id": project_id or receipt.get("project_id", ""),
        "model_used": trace.model_used,
        "duration_seconds": trace.duration_seconds,
        "total_cost_usd": trace.total_cost_usd,
        "cost_basis": runner.COST_BASIS_UNKNOWN_CLI_ESTIMATE,
        "costBasis": "unknown",
        "summary": result.summary[:1000],
        "blockers": result.blockers,
        "acceptance": receipt.get("acceptance", {}),
        "selected_context": receipt.get("selected_context", {}),
        "cli_sessions": [
            {
                "attempt": item.get("attempt"),
                "session_id": item.get("cli_session_id"),
                "usage": item.get("usage"),
                "exit_code": item.get("exit_code"),
                "is_error": item.get("is_error"),
                "permission_denials": item.get("permission_denials"),
            }
            for item in receipt.get("attempts", [])
        ],
        "verification_readings": [reading[-VERIFICATION_TAIL_CHARS:] for reading in result.verification_readings],
        "evidence_paths": result.evidence_paths,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if result.status == "SUCCESS" else 1


if __name__ == "__main__":
    sys.exit(main())
