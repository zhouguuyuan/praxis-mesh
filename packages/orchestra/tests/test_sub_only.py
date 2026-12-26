"""严格叶子 Sub 契约与部署命令透传。"""
from types import SimpleNamespace

import pytest

from orchestra import cli
from orchestra.targets import ExecutionTarget


@pytest.fixture
def cfg():
    target = ExecutionTarget(
        "sub-a", "claude_code", "workbuddy", "model-a", "configured", "acct", "acct",
        ("messages",), "agentos-target-sub-a",
    )
    return SimpleNamespace(
        execution_targets={"sub-a": target},
        model_pools={"agentos-subordinate": ("sub-a",)},
        external_sub=None,
    )


def invoke(monkeypatch, cfg, *, model=None, status=False):
    import io

    monkeypatch.setattr(cli, "_load", lambda _: cfg)
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO("task body"))
    return SimpleNamespace(
        config=None, ledger=None, harness=None, host_channel=None, policy=None,
        dispatch_plan=False, allow_tool=[], status=status, model=model,
        cwd="/tmp/project", timeout=10, gateway_url=None, sub_only=True,
    )


def test_sub_only_rejects_empty_pool_without_fallback(monkeypatch, cfg, capsys):
    cfg.model_pools["agentos-subordinate"] = ()
    args = invoke(monkeypatch, cfg)
    assert cli.cmd_sub(args) == 2
    assert "canonical 池非空" in capsys.readouterr().err


@pytest.mark.parametrize("model", ["other-pool-target", "unknown"])
def test_sub_only_rejects_model_outside_canonical_pool(monkeypatch, cfg, capsys, model):
    args = invoke(monkeypatch, cfg, model=model)
    assert cli.cmd_sub(args) == 2
    assert "必须属于" in capsys.readouterr().err


@pytest.mark.parametrize("model", [None, "sub-a"])
def test_sub_only_executes_canonical_pool_with_or_without_model(monkeypatch, cfg, capsys, model):
    from orchestra import sub_executor, sub_pool

    calls = []
    monkeypatch.setattr(sub_pool, "run_pool", lambda _cfg, prompt, *_a, **_k: (
        calls.append(("pool", prompt)) or {"status": "success"}, 0, ""))
    monkeypatch.setattr(sub_executor, "run_target", lambda target, _ext, prompt, *_a: (
        calls.append((target.id, prompt)) or {"status": "success"}, 0, ""))
    args = invoke(monkeypatch, cfg, model=model)
    assert cli.cmd_sub(args) == 0
    assert calls[0][0] == ("pool" if model is None else "sub-a")
    assert "不得再派发" in calls[0][1]
    assert "不得扩大范围" in calls[0][1]
    capsys.readouterr()


def test_sub_only_rejects_unknown_target_referenced_by_pool(monkeypatch, cfg, capsys):
    cfg.model_pools["agentos-subordinate"] = ("not-registered",)
    args = invoke(monkeypatch, cfg)
    assert cli.cmd_sub(args) == 2
    assert "未知执行目标" in capsys.readouterr().err


def test_runtime_for_passes_sub_only_to_external_binding(monkeypatch, tmp_path):
    import sys
    from praxismesh.plugins import deployment, external_orchestra

    plugin = {
        "enabled": True,
        "compatible": True,
        "version": "0.1.28",
        "granted_permissions": sorted(deployment.REQUIRED_PERMISSIONS),
        "source": {"deployment": {
            "runtime": {"name": "orchestra", "module": "orchestra.cli", "arguments": ["sub"]},
            "external_orchestra": {"binding": "explicit", "python": sys.executable},
        }},
    }

    class Manager:
        def __init__(self, _home):
            pass

        def get(self, _name):
            return plugin

    monkeypatch.setattr("praxismesh.plugins.manager.PluginManager", Manager)
    captured = []
    monkeypatch.setattr(external_orchestra, "managed_command", lambda _binding, _request:
                        captured.append(True) or ["python", "-m", "orchestra.cli", "sub"])
    from praxismesh.runtime.process import RuntimeRequest

    runtime = deployment.runtime_for("orchestra", tmp_path, sub_only=True, harness="pi",
                                     host_channel="gateway", executor="pi")
    request = RuntimeRequest("run-1", "task", str(tmp_path), timeout=10)
    command = runtime.command(request)
    assert command[-7:] == ["--harness", "pi", "--host-channel", "gateway", "--executor", "pi", "--sub-only"]
    with pytest.raises(ValueError, match="executor"):
        deployment.runtime_for("orchestra", tmp_path, executor="--status")
    assert captured == [True]


def test_runtime_for_passes_sub_only_to_managed_deployment(monkeypatch, tmp_path):
    import sys
    from praxismesh.plugins import deployment

    config = tmp_path / "providers.yaml"
    config.write_text("providers: {}\\n")
    deployed = {
        "runtime": {"name": "orchestra", "module": "orchestra.cli",
                    "arguments": ["sub", "--config", "{config}", "--cwd", "{cwd}",
                                  "--timeout", "{timeout}", "--gateway-url", "{gateway_url}"]},
        "python": sys.executable,
        "config": str(config),
        "service_state": {"url": "http://127.0.0.1:19001"},
    }
    plugin = {"enabled": True, "compatible": True, "version": "0.1.28",
              "granted_permissions": sorted(deployment.REQUIRED_PERMISSIONS),
              "source": {"deployment": deployed}}

    class Manager:
        def __init__(self, _home):
            pass

        def get(self, _name):
            return plugin

    monkeypatch.setattr("praxismesh.plugins.manager.PluginManager", Manager)
    from praxismesh.runtime.process import RuntimeRequest

    runtime = deployment.runtime_for("orchestra", tmp_path, sub_only=True)
    request = RuntimeRequest("run-2", "task", str(tmp_path), timeout=10)
    command = runtime.command(request)
    assert command[-1] == "--sub-only"


def test_runtime_for_rejects_sub_only_for_non_orchestra(monkeypatch, tmp_path):
    from praxismesh.plugins import deployment

    class Manager:
        def __init__(self, _home):
            pass

        def get(self, _name):
            return {"enabled": True, "compatible": True,
                    "granted_permissions": sorted(deployment.REQUIRED_PERMISSIONS),
                    "source": {"deployment": {"runtime": {"name": "other", "module": "x", "arguments": []}}}}

    monkeypatch.setattr("praxismesh.plugins.manager.PluginManager", Manager)
    with pytest.raises(deployment.PluginError, match="仅适用于 Orchestra managed"):
        deployment.runtime_for("other", tmp_path, sub_only=True)
