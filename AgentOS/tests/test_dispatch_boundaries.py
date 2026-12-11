"""原生权限与可选发现回归：只用注入执行器，不读取真实模型配置。"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.coop import runner, subordinate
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

    def fixture_settings(model, path, *args, **kwargs):
        # 满足当前配置 producer 的落盘契约，不读取真实模型配置。
        Path(path).write_text(json.dumps({"env": {}}), encoding="utf-8")
        return path

    # 不读取父会话的凭据或配置；不会启动任何真实子进程。
    monkeypatch.setattr(runner, "make_sanitized_env", lambda: {})
    monkeypatch.setattr(runner, "make_worker_settings", fixture_settings)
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


@pytest.mark.parametrize("role", ["super", "sub", "unknown"])
def test_discovery_context_keeps_native_authority_independent_of_role_labels(role):
    binding = {
        "home": "/fixture/host", "name": "fixture-project",
        "project_root": "/fixture/project", "state_root": "/fixture/state",
        "config_dir": "/fixture/config",
    }
    text = user_host_runtime._context_text(binding)
    assert user_host_runtime._context_text({**binding, "role": role}) == text
    for expected in (
        "可选项目发现，不接管生命周期", "原生协作", "任意会话都可按需协调",
        "消息仅用于协作，不授予业务执行权", "不同任务片仍不得读取私有上下文",
        "权限、额度与业务门禁遵循平台原生流程",
    ):
        assert expected in text
    for retired in ("仅一个 Sub 子任务", "小改不豁免", "前置任务实际 DONE", "可信角色绑定"):
        assert retired not in text
