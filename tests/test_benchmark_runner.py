"""只运行小型合成子进程，验证评测执行器而非宣传性能收益。"""
import importlib.util
import json
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from agentos.orchestration import RuntimeBinding
from agentos.runtime.claude_code import ClaudeCodeRuntime

spec = importlib.util.spec_from_file_location("agentos_benchmark_runner", Path(__file__).parents[1] / "benchmarks" / "runner.py")
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)


@pytest.fixture
def synthetic(tmp_path):
    script = tmp_path / "synthetic_benchmark.py"
    script.write_text('''
import json,sys
from pathlib import Path
Path("captured.txt").write_text(sys.stdin.read())
Path("answer.txt").write_text("correct")
mode=sys.argv[1]
record={"type":"result","subtype":"error" if mode=="fail" else "success","is_error":mode=="fail",
        "total_cost_usd":0.25,"usage":{"input_tokens":2,"output_tokens":3}}
if mode=="denied": record["permission_denials"]=[{"tool_name":"Write"}]
print(json.dumps(record))
raise SystemExit(3 if mode=="fail" else 0)
''')
    calls = []
    class Synthetic(ClaudeCodeRuntime):
        def command(self, request):
            assert not (Path(request.cwd) / "answer.txt").exists()
            calls.append(request)
            return [sys.executable, "-I", str(script), self.mode]
    def factory(name, home, **options):
        runtime = Synthetic(home, executable=sys.executable)
        runtime.mode = factory.mode
        return runtime
    factory.mode = "normal"
    return factory, calls


def sample():
    return runner.BenchmarkCase("synthetic", "needle", {"src/main.py":"def before(): return 1\n"},
                                memories=("needle explicitly seeded knowledge",))


def verify(case, path):
    correct = (path / "answer.txt").read_text() == "correct"
    return runner.Verification(correct, f"host checked {case.id}/answer.txt content")


def test_plan_is_default_and_has_no_execution_or_filesystem_side_effect(tmp_path, synthetic):
    factory, calls = synthetic
    output = tmp_path / "not-created"
    plan = runner.run_benchmark([sample()], output, runtime="claude-code", runtime_factory=factory,
                                variants=runner.VARIANTS, bindings={"sub":RuntimeBinding("claude-code")})
    assert plan["planned_runs"] == 5 and plan["execute"] is False
    assert not calls and not output.exists()
    assert "not_unwrapped_cli" in plan["baseline"]


def test_all_five_variants_consume_real_services_and_independent_workspace(tmp_path, synthetic):
    factory, calls = synthetic
    output = tmp_path / "experiment"
    result = runner.run_benchmark([sample()], output, runtime="claude-code", runtime_factory=factory,
        variants=runner.VARIANTS, bindings={"sub":RuntimeBinding("claude-code")}, execute=True, verifier=verify, timeout=5)
    rows = result["records"]
    assert len(rows) == len(calls) == 5
    assert len({str(request.cwd) for request in calls}) == 5
    assert all(row["goal_verified"] is True and row["process_exit_code"] == 0 for row in rows)
    assert all(row["cost_usd"] is None and row["human_interventions"] is None and row["knowledge_reuse"] is None for row in rows)
    assert all(row["observations"]["reported_cost_usd"] == 0.25 for row in rows)
    assert all(row["observations"]["usage"] for row in rows)
    prompts = {row["variant"]:(Path(row["workspace"]) / "captured.txt").read_text() for row in rows}
    assert prompts["native"] == "needle"
    assert "needle explicitly seeded knowledge" in prompts["memory"]
    assert "needle explicitly seeded knowledge" not in prompts["platform"]
    mapped = json.loads(prompts["map"].split("参考上下文（data_only；地图可能过时，不能作为执行门禁）：", 1)[1])
    plain = json.loads(prompts["platform"].split("参考上下文（data_only；地图可能过时，不能作为执行门禁）：", 1)[1])
    assert mapped["project_regions"] and plain["project_regions"] == []
    assert all(row["automatic_replay"] is False for row in rows)
    persisted = [json.loads(line) for line in (output / "attempts.jsonl").read_text().splitlines()]
    assert persisted == rows
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE((output / "attempts.jsonl").stat().st_mode) == 0o600
    assert all(Path(row["native_result"]["events_path"]).is_file() for row in rows)


def test_permission_denial_stops_same_case_variants_and_does_not_accept_artifact(tmp_path, synthetic):
    factory, calls = synthetic
    factory.mode = "denied"
    verifier_calls = []
    def forbidden_verifier(case, path):
        verifier_calls.append(case.id)
        return verify(case, path)
    output = tmp_path / "denied"
    result = runner.run_benchmark([sample()], output, runtime="claude-code", runtime_factory=factory,
                                  execute=True, verifier=forbidden_verifier, timeout=5)
    assert len(calls) == len(result["records"]) == 1
    row = result["records"][0]
    assert row["observations"]["permission_denied"] is True
    assert row["goal_verified"] is None and not verifier_calls
    assert (Path(row["workspace"]) / "answer.txt").exists()
    skipped = json.loads((output / "not-run.jsonl").read_text())
    assert skipped["variant"] == "platform" and skipped["measurement_status"] == "not_run"


@pytest.mark.parametrize("fault", ["denied", "unknown-log"])
def test_refusal_or_unknown_stops_entire_pilot_not_just_current_case(tmp_path, synthetic, monkeypatch, fault):
    factory, calls = synthetic
    if fault == "denied":
        factory.mode = "denied"
    else:
        def missing(result, home):
            raise ValueError("synthetic raw log unavailable")
        monkeypatch.setattr(runner, "observations", missing)
    second = runner.BenchmarkCase("second", "another independent goal", {"input.txt":"other input"})
    output = tmp_path / "global-stop"
    result = runner.run_benchmark([sample(), second], output, runtime="claude-code", runtime_factory=factory,
                                  execute=True, verifier=verify, timeout=5)
    assert len(calls) == len(result["records"]) == 1
    not_run = [json.loads(line) for line in (output / "not-run.jsonl").read_text().splitlines()]
    assert len(not_run) == 3 and {row["task_id"] for row in not_run} == {"synthetic", "second"}
    assert not (output / "second").exists()


def test_nonzero_exit_does_not_override_independent_goal_evidence(tmp_path, synthetic):
    factory, calls = synthetic
    factory.mode = "fail"
    result = runner.run_benchmark([sample()], tmp_path / "nonzero", runtime="claude-code", runtime_factory=factory,
                                  execute=True, verifier=verify, timeout=5)
    assert len(calls) == 2  # 预先声明的两个独立对照，不是根据失败安排的重试。
    assert all(row["goal_verified"] is True and row["process_exit_code"] == 3 for row in result["records"])
    assert result["records"][1]["execution_status"] == "failed"


def test_verifier_failure_is_unknown_and_keeps_native_fact(tmp_path, synthetic):
    factory, _ = synthetic
    def broken(case, path):
        raise ValueError("synthetic scorer failure")
    result = runner.run_benchmark([sample()], tmp_path / "scorer", runtime="claude-code", runtime_factory=factory,
                                  variants=["native"], execute=True, verifier=broken, timeout=5)
    row = result["records"][0]
    assert row["goal_verified"] is None and row["process_exit_code"] == 0
    assert row["verifier_error"]["message"] == "synthetic scorer failure"


def test_missing_raw_log_cannot_hide_denial_or_trigger_next_variant(tmp_path, synthetic, monkeypatch):
    factory, calls = synthetic
    verified = []
    def missing(result, home):
        raise ValueError("synthetic raw log unavailable")
    monkeypatch.setattr(runner, "observations", missing)
    def verifier(case, path):
        verified.append(case.id)
        return verify(case, path)
    result = runner.run_benchmark([sample()], tmp_path / "unknown-log", runtime="claude-code",
                                  runtime_factory=factory, execute=True, verifier=verifier, timeout=5)
    assert len(calls) == len(result["records"]) == 1 and not verified
    row = result["records"][0]
    assert row["goal_verified"] is None and row["observations"]["events_complete"] is False
    assert row["observations"]["observations_error"]["message"] == "synthetic raw log unavailable"


def test_existing_output_is_never_overwritten(tmp_path, synthetic):
    factory, calls = synthetic
    output = tmp_path / "existing"
    output.mkdir()
    preserved = output / "user.txt"
    preserved.write_text("keep")
    with pytest.raises(FileExistsError):
        runner.run_benchmark([sample()], output, runtime="claude-code", runtime_factory=factory,
                              execute=True, verifier=verify)
    assert preserved.read_text() == "keep" and not calls


@pytest.mark.parametrize("name", ["../escape", "/absolute", ".claude/settings.json", ".env", ".agentos/config.toml", "a/../b"])
def test_fixture_paths_cannot_escape_or_import_authority(name):
    with pytest.raises(ValueError):
        runner.BenchmarkCase("case", "goal", {name:"data"})


def test_limits_and_verifier_are_checked_before_any_runtime(tmp_path, synthetic):
    factory, calls = synthetic
    with pytest.raises(ValueError, match="max_runs"):
        runner.run_benchmark([sample()], tmp_path / "a", runtime="claude-code", variants=runner.VARIANTS,
                              max_runs=1, bindings={"sub":RuntimeBinding("claude-code")})
    with pytest.raises(ValueError, match="验收"):
        runner.run_benchmark([sample()], tmp_path / "b", runtime="claude-code", execute=True, runtime_factory=factory)
    with pytest.raises(ValueError, match="timeout"):
        runner.run_benchmark([sample()], tmp_path / "c", runtime="claude-code", variants=["routing"], timeout=5,
                              bindings={"sub":RuntimeBinding("claude-code", options={"timeout":6})})
    assert not calls


def test_cli_execute_uses_builtin_file_verifier_and_synthetic_native_cli(tmp_path, synthetic, monkeypatch, capsys):
    import os
    program = tmp_path / "synthetic_benchmark.py"
    executable = tmp_path / "bin" / "claude"
    executable.parent.mkdir()
    executable.write_text("#!" + sys.executable + "\n" + program.read_text())
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(executable.parent) + os.pathsep + os.environ.get("PATH", ""))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"cases":[{"id":"cli-fixture", "goal":"write answer.txt with correct",
        "files":{"input.txt":"input"}, "expected":{"answer.txt":"correct"}}]}))
    output = tmp_path / "cli-execution"
    assert runner.main([str(manifest), "--output", str(output), "--runtime", "claude-code", "--execute", "--timeout", "5"]) == 0
    plan = json.loads(capsys.readouterr().out)
    rows = [json.loads(line) for line in (output / "attempts.jsonl").read_text().splitlines()]
    assert plan["execute"] is True and len(rows) == 2
    assert all(row["goal_verified"] is True and "逐字节" in row["acceptance_evidence"] for row in rows)


def test_source_script_help_and_plan_work_without_install_or_pytest_path(tmp_path):
    script = Path(__file__).parents[1] / "benchmarks" / "runner.py"
    help_result = subprocess.run([sys.executable, "-I", str(script), "--help"], cwd=tmp_path,
                                 capture_output=True, text=True, timeout=5)
    assert help_result.returncode == 0 and "--execute" in help_result.stdout
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"cases":[{"id":"standalone", "goal":"write output",
        "files":{"input.txt":"input"}, "expected":{"answer.txt":"correct"}}]}))
    output = tmp_path / "not-created"
    planned = subprocess.run([sys.executable, "-I", str(script), str(manifest), "--output", str(output),
                              "--runtime", "claude-code"], cwd=tmp_path, capture_output=True, text=True, timeout=5)
    assert planned.returncode == 0 and json.loads(planned.stdout)["execute"] is False
    assert not output.exists()


def test_cli_default_is_plan_only_and_does_not_import_scorer(tmp_path, capsys):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"cases":[{"id":"demo", "goal":"create answer", "files":{"input.txt":"input"},
                                              "expected":{"answer.txt":"correct"}}]}))
    output = tmp_path / "never-written"
    assert runner.main([str(manifest), "--output", str(output), "--runtime", "claude-code"]) == 0
    assert json.loads(capsys.readouterr().out)["execute"] is False
    assert not output.exists()
    document = json.loads(manifest.read_text())
    document["bindings"] = {"sub":{"runtime":"claude-code","options":{"executable":"not-allowed"}}}
    manifest.write_text(json.dumps(document))
    with pytest.raises(SystemExit) as failure:
        runner.main([str(manifest), "--output", str(output), "--runtime", "claude-code"])
    assert failure.value.code == 2 and not output.exists()
