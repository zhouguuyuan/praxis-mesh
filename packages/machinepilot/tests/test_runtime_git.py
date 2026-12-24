import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from machinepilot.config import ConfigError, default_policy
from machinepilot.plugins import git_review
from machinepilot.runtimes import run_runtime


ENTRY = Path(__file__).resolve().parents[1] / "machinepilot.py"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "Local Test")
    git(root, "config", "user.email", "test@localhost")
    (root / "code.py").write_text("value = 1\n")
    (root / ".env").write_text("SECRET=DO_NOT_SEND\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "initial")
    return root


def resource(root):
    return {"id": "code", "plugin": "git", "backend": "native", "path": str(root), "enabled": True,
            "authorization": {"trash": False, "ai": True}, "runtime": "fake", "policy": default_policy("git"),
            "schedule": {"owner": "machinepilot", "interval_hours": 6}, "source": None}


def fake(tmp_path, code=None):
    script = tmp_path / "fake.py"
    script.write_text(code or "import json,sys\nr=json.load(sys.stdin)\nprint(json.dumps({'output':{'summary':'只读结果','findings':[]}}))\n")
    return {"kind": "external", "argv": [sys.executable, "-I", str(script)], "timeout_seconds": 5}


def request():
    return {"task": "test", "context": {}, "output_schema": {"type": "object"}}


def test_external_runtime_unknown_usage(tmp_path):
    result = run_runtime(fake(tmp_path), request(), tmp_path / "workspace")
    assert result["output"]["summary"] == "只读结果"
    assert all(result[key] is None for key in ("model", "provider", "usage", "cost_usd"))


@pytest.mark.parametrize("payload", ["not-json", '{"output":[],"model":"fake"}', '{"output":{},"usage":7}',
                                     '{"output":{},"cost_usd":NaN}', '{"output":{},"permissions":true}'])
def test_runtime_rejects_invalid_envelope(tmp_path, payload):
    with pytest.raises(ValueError):
        run_runtime(fake(tmp_path, f"print({payload!r})"), request(), tmp_path / "workspace")


def test_runtime_error_and_timeout(tmp_path):
    with pytest.raises(RuntimeError, match="退出失败"):
        run_runtime(fake(tmp_path, "raise SystemExit(9)"), request(), tmp_path / "workspace")
    runtime = fake(tmp_path, "import time;time.sleep(60)")
    runtime["timeout_seconds"] = 0.1
    with pytest.raises(RuntimeError, match="超时"):
        run_runtime(runtime, request(), tmp_path / "workspace")


def test_claude_flags_without_model_call(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr("machinepilot.runtimes.shutil.which", lambda _: "/usr/bin/fake-claude")
    def invoke(argv, **kwargs):
        captured.update(argv=argv, **kwargs)
        return {"returncode": 0, "stdout": json.dumps({"subtype": "success", "is_error": False,
                "structured_output": {"answer": 1}, "usage": {"input_tokens": 10}}), "stderr": "", "truncated": False}
    monkeypatch.setattr("machinepilot.runtimes.run_process", invoke)
    output = run_runtime({"kind": "claude"}, request(), tmp_path / "work")
    assert captured["argv"][captured["argv"].index("--tools") + 1] == ""
    assert "--safe-mode" in captured["argv"] and "--bare" not in captured["argv"]
    assert "--dangerously-skip-permissions" not in captured["argv"]
    assert output["model"] is None and output["usage"] == {"input_tokens": 10}
    monkeypatch.setattr("machinepilot.runtimes.run_process", lambda *a, **k: {
        "returncode": 0, "stdout": '{"subtype":"success","is_error":false,"permission_denials":["Read"],"structured_output":{}}'})
    with pytest.raises(RuntimeError, match="权限拒绝"):
        run_runtime({"kind": "claude"}, request(), tmp_path / "work")


def test_review_is_readonly_excludes_secrets_and_caches(tmp_path):
    root = repo(tmp_path)
    (root / "code.py").write_text("value = 2\n")
    (root / "untracked.txt").write_text("不应审查")
    before = git(root, "status", "--porcelain")
    head = git(root, "rev-parse", "HEAD")
    captured = git_review.inspect(resource(root))
    assert captured["status"] == "ready"
    assert "DO_NOT_SEND" not in json.dumps(captured)
    assert captured["snapshot"]["untracked_reviewed"] is False
    result = git_review.review(resource(root), fake(tmp_path), tmp_path / "state")
    assert result["status"] == "reviewed" and result["publication_enabled"] is False
    assert git_review.review(resource(root), fake(tmp_path), tmp_path / "state", cache=result)["reason"] == "unchanged"
    assert git(root, "status", "--porcelain") == before and git(root, "rev-parse", "HEAD") == head
    assert not list((tmp_path / "state/runtime-workspaces").iterdir())


def test_staged_deletion_and_scope(tmp_path):
    root = repo(tmp_path)
    git(root, "rm", "code.py")
    result = git_review.inspect(resource(root))
    assert result["status"] == "ready"
    assert "deleted file" in result["snapshot"]["working_diff"]
    res = resource(root)
    res["policy"]["scope"] = [":(glob)**"]
    assert git_review.inspect(res)["status"] == "incomplete"


def test_last_commit_deletion_is_not_omitted(tmp_path):
    root = repo(tmp_path)
    (root / "keep.py").write_text("value = 0\n")
    git(root, "add", "keep.py")
    git(root, "commit", "-qm", "keep")
    git(root, "rm", "code.py")
    git(root, "commit", "-qm", "delete")
    result = git_review.inspect(resource(root))
    assert result["status"] == "ready"
    assert "deleted file" in result["snapshot"]["last_commit_diff"]


def test_review_detects_changes_during_runtime(tmp_path, monkeypatch):
    root = repo(tmp_path)
    def changed(*args, **kwargs):
        (root / "code.py").write_text("value = 99\n")
        return {"output": {"summary": "old", "findings": []}, "model": None, "usage": None}
    monkeypatch.setattr(git_review, "run_runtime", changed)
    assert git_review.review(resource(root), fake(tmp_path), tmp_path / "state")["status"] == "stale"


def test_review_budget_and_authorization(tmp_path):
    root = repo(tmp_path)
    res = resource(root)
    res["policy"]["max_bytes"] = 10
    assert git_review.inspect(res)["status"] == "incomplete"
    res["policy"] = default_policy("git")
    res["authorization"]["ai"] = False
    assert git_review.review(res, fake(tmp_path), tmp_path / "state")["status"] == "blocked"


def test_git_cli_review_cache_and_no_publication(tmp_path):
    root = repo(tmp_path)
    home = tmp_path / "control"
    config = tmp_path / "runtime.json"
    config.write_text(json.dumps(fake(tmp_path)))
    def cli(*args):
        result = subprocess.run([sys.executable, "-I", str(ENTRY), "--home", str(home), *args],
                                capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)
    cli("runtime", "add", "fake", "--config", str(config))
    cli("resource", "add", "git", "code", str(root), "--runtime", "fake")
    cli("resource", "authorize", "code", "--ai")
    cli("resource", "enable", "code")
    assert cli("run", "code", "--apply")["status"] == "reviewed"
    assert cli("run", "code", "--apply")["reason"] == "unchanged"
    failed = subprocess.run([sys.executable, "-I", str(ENTRY), "--home", str(home), "run", "code", "--push"], capture_output=True)
    assert failed.returncode != 0
