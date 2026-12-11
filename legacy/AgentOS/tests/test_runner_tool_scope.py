"""旧执行器的显式工具约束；只观察离线 argv，不执行原生客户端。"""
from __future__ import annotations

import os

import pytest

from AgentOS.coop import protocol, runner


class CommandCaptured(BaseException):
    """在已公开的 executor_fn 接缝停止，不伪造模型或任务成功。"""


def spec(**kwargs):
    return protocol.TaskSpec(
        task_id="fixture-task", mission_id="fixture-mission", title="本次合成任务",
        description="只核对工具参数", requirements=[], acceptance_criteria=["参数准确"],
        **kwargs,
    )


def test_explicit_empty_tools_survive_constructor_and_roundtrip():
    task = spec(allowed_tools=[])
    assert task.allowed_tools == [], "显式空集合不能变成四个默认工具"
    assert protocol.TaskSpec.from_dict(task.to_dict()).allowed_tools == []


def test_omitted_tools_keep_legacy_defaults():
    assert spec().allowed_tools == ["Bash", "Read", "Edit", "Write"]
    assert spec(allowed_tools=None).allowed_tools == ["Bash", "Read", "Edit", "Write"]


@pytest.mark.parametrize("tier", ["subordinate", "superior"])
@pytest.mark.parametrize("tools", [[], ["Read"], None], ids=["explicit-empty", "read-only", "default"])
def test_runner_argv_preserves_explicit_tool_surface(tmp_path, monkeypatch, tier, tools):
    project = tmp_path / "project"
    state = tmp_path / "state"
    project.mkdir()
    state.mkdir()
    private_temp = tmp_path / "tmp"
    private_temp.mkdir()
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "")
    monkeypatch.setattr(runner, "temporary_environment", lambda env, **kwargs: {
        **env, "CLAUDE_CODE_TMPDIR": str(private_temp), "TMPDIR": str(private_temp),
    })
    monkeypatch.setattr(runner, "make_sanitized_env", lambda: {"PATH": os.defpath})

    def forbidden(*args, **kwargs):
        pytest.fail("离线 argv 测试不得执行官方客户端或子进程")

    monkeypatch.setattr(runner.subprocess, "Popen", forbidden)
    task = spec(allowed_tools=tools)
    if tools == []:
        # 独立复现 Runner 层：不让已知构造器放宽问题遮蔽第二层回退。
        task.allowed_tools = []
    captured = []

    def execute(command, env):
        captured.append(command)
        raise CommandCaptured()

    engine = runner.AutonomousRunner(project_root=str(project), state_root=str(state))
    with pytest.raises(CommandCaptured):
        engine._execute(task, model_tier=tier, max_attempts=1, executor_fn=execute)
    assert len(captured) == 1
    command = captured[0]
    expected = ",".join(["Bash", "Read", "Edit", "Write"] if tools is None else tools)
    assert "--tools" in command, "空列表也须显式发送，不能恢复 CLI 默认工具面"
    assert command[command.index("--tools") + 1] == expected
    if tools == []:
        assert "--allowedTools" not in command, "无内置工具时不派生无用的自动审批规则"
        assert command[command.index("--disallowedTools") + 1] == "mcp__*", "空工具集合不能留下 MCP 工具"
    assert "--bare" not in command and "--dangerously-skip-permissions" not in command


@pytest.mark.parametrize("present", [True, False])
def test_environment_preserves_native_nesting_guard(monkeypatch, present):
    monkeypatch.setattr(runner, "temporary_environment", lambda env, **kwargs: dict(env))
    parent = {"PATH": os.defpath}
    if present:
        parent["CLAUDECODE"] = "synthetic-native-guard"
    monkeypatch.setattr(runner.os, "environ", parent)
    environment = runner.make_sanitized_env()
    if present:
        assert environment["CLAUDECODE"] == "synthetic-native-guard"
    else:
        assert "CLAUDECODE" not in environment, "未提供原生标志时不主动写空值"
