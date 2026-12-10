"""派发与角色边界回归：只用注入执行器，不运行 CLI、不读取真实模型配置。"""
from __future__ import annotations

import io
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.coop import runner, subordinate
from AgentOS.integrations.claude_code import hierarchy_guard as guard
from AgentOS.integrations.claude_code import user_host_runtime


def test_platform_denial_is_failure_without_retry_or_parent_verification(tmp_path, monkeypatch):
    calls, verification_calls = [], []

    def fake_executor(argv, env):
        calls.append(list(argv))
        # 即使退出码为 0 且结果文本自报成功，真实拒绝字段仍须决定失败。
        return 0, json.dumps({
            "type": "result", "subtype": "success", "is_error": False,
            "result": "声称已完成", "session_id": "fixture-session",
            "permission_denials": [{"tool_name": "Write", "tool_input": {"file_path": "a.py"}}],
        }), ""

    def verifier():
        verification_calls.append(True)
        return True, "不应执行"

    # 不读取父会话的凭据或配置；不会启动任何真实子进程。
    monkeypatch.setattr(runner, "make_sanitized_env", lambda: {})
    monkeypatch.setattr(runner, "make_worker_settings", lambda model, path, *args, **kwargs: path)
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("不得启动命令"))
    spec = subordinate.build_task_spec(
        task="一个轻量子任务", owned=["a.py"], verify="fixture-verification",
        root=str(tmp_path), mission_id="AGOS-MIS-0001", task_id="AGOS-TSK-0001",
    )
    auto_runner = runner.AutonomousRunner(root=str(tmp_path), project_id="fixture-project")
    result, trace = auto_runner.execute_subordinate(
        spec, executor_fn=fake_executor, verification_fn=verifier, max_attempts=3,
    )
    assert result.status == "FAILED"
    assert trace.exit_code != 0
    assert len(calls) == 1
    assert verification_calls == []
    assert any("PERMISSION_DENIED" in blocker for blocker in result.blockers)
    assert calls[0][calls[0].index("--model") + 1] == "agentos-subordinate"
    assert "--bare" not in calls[0]
    assert "--permission-mode" not in calls[0]
    receipt_path = next(Path(path) for path in result.evidence_paths if Path(path).name == "dispatch_receipt.json")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["final_status"] == "FAILED"
    assert receipt["execution_ok"] is False
    assert receipt["acceptance"]["verified"] is False
    assert len(receipt["attempts"]) == 1


@pytest.mark.parametrize("role,expected", [(guard.ROLE_SUPER, "deny"), (guard.ROLE_SUB, "allow")])
def test_small_source_change_has_no_super_exemption(role, expected):
    decision = guard.evaluate_tool({
        "tool_name": "Edit", "tool_input": {
            "file_path": "AgentOS/example.py", "old_string": "1", "new_string": "2",
        },
    }, role)
    assert decision.decision == expected


@pytest.mark.parametrize("role", [guard.ROLE_SUB, guard.ROLE_SUPER])
def test_hook_read_allow_never_overrides_platform_permission(role, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"tool_name": "Read", "tool_input": {}})))
    monkeypatch.setattr(guard, "resolve_role", lambda *args: guard.RoleResolution(role, "夹具角色，非身份认证"))
    assert guard.main(["--project-root", "."]) == 0
    assert capsys.readouterr().out == ""


def test_missing_role_evidence_is_not_replaced_by_self_report():
    resolution = guard.resolve_role({"role": "sub", "model": "fixture-model"})
    assert resolution.role == guard.ROLE_UNKNOWN
    decision = guard.evaluate_tool({
        "tool_name": "Write", "tool_input": {"file_path": "a.py", "content": "x"},
    }, resolution)
    assert decision.decision == "unknown"


def test_discovery_context_allows_single_child_but_does_not_claim_trusted_binding():
    text = user_host_runtime._context_text({
        "home": "/fixture/host", "name": "fixture-project",
        "project_root": "/fixture/project", "state_root": "/fixture/state", "config_dir": "/fixture/config",
    })
    for expected in ("仅一个 Sub 子任务", "小改不豁免", "前置任务实际 DONE", "独占路径重叠不得并发",
                     "PLANNED 不等于已派发或成功", "平台拒绝后停止", "不等于可信角色绑定"):
        assert expected in text
