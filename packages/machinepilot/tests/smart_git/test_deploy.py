"""deploy.py 单元测试：基于临时状态目录与 mock gh/执行器验证绑定 merge SHA 的部署适配。"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = (Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_git')
DEPLOY_PATH = ROOT / "integration" / "deploy.py"


def _load_deploy_module():
    spec = importlib.util.spec_from_file_location("deploy_under_test", DEPLOY_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载模块: {DEPLOY_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


deploy = _load_deploy_module()

SHA_OK = "a" * 40
SHA_STALE = "b" * 40


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.temporary.name) / "state" / "repos" / "owner" / "repo"
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.temporary.cleanup()

    def test_missing_or_unapproved_config_never_executes(self):
        calls = []

        def fake_runner(argv, **kwargs):
            calls.append(argv)
            return {"returncode": 0, "stdout": b"{}", "stderr": b"", "timed_out": False, "truncated": False}

        # 未配置部署时返回 not_configured，不执行外部命令
        res = deploy.reconcile("owner/repo", SHA_OK, None, self.state_dir, runner=fake_runner)
        self.assertEqual(res["status"], "not_configured")
        self.assertEqual(calls, [])

        res_empty = deploy.reconcile("owner/repo", SHA_OK, {}, self.state_dir, runner=fake_runner)
        self.assertEqual(res_empty["status"], "not_configured")
        self.assertEqual(calls, [])

        # 明确 none -> none（不视为 healthy）
        res_none = deploy.reconcile("owner/repo", SHA_OK, {"type": "none"}, self.state_dir, runner=fake_runner)
        self.assertEqual(res_none["status"], "none")
        self.assertEqual(calls, [])

        # crypto 等人工门禁 -> blocked
        res_gate = deploy.reconcile("owner/repo", SHA_OK, {"type": "command", "manual_gate": True}, self.state_dir, runner=fake_runner)
        self.assertEqual(res_gate["status"], "blocked")
        self.assertEqual(calls, [])

        # command 未明确 approved=True -> blocked
        res_unapproved = deploy.reconcile(
            "owner/repo",
            SHA_OK,
            {"type": "command", "approved": False, "target": "prod", "argv": ["/usr/bin/true"], "health_argv": ["/usr/bin/true"]},
            self.state_dir,
            runner=fake_runner,
        )
        self.assertEqual(res_unapproved["status"], "blocked")
        self.assertEqual(calls, [])

        # 缺少 target / argv / health_argv -> not_configured
        res_incomplete = deploy.reconcile(
            "owner/repo",
            SHA_OK,
            {"type": "command", "approved": True, "target": "prod", "argv": ["/usr/bin/true"]},
            self.state_dir,
            runner=fake_runner,
        )
        self.assertEqual(res_incomplete["status"], "not_configured")
        self.assertEqual(calls, [])

        # 禁止 shell 可执行入口
        res_shell = deploy.reconcile(
            "owner/repo",
            SHA_OK,
            {"type": "command", "approved": True, "target": "prod", "argv": ["bash", "-c", "echo hi"], "health_argv": ["/usr/bin/true"]},
            self.state_dir,
            runner=fake_runner,
        )
        self.assertEqual(res_shell["status"], "blocked")
        self.assertEqual(calls, [])

    def test_github_observer_preserves_proxy_without_leaking_unrelated_environment(self):
        environments = []
        def fake_gh(argv, **kwargs):
            environments.append(kwargs["env"])
            payload = [] if "/deployments?" in argv[2] else {"workflow_runs": []}
            return {"returncode": 0, "stdout": json.dumps(payload).encode(), "stderr": b""}
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:7890", "NO_PROXY": "127.0.0.1,localhost",
                                     "UNRELATED_HOST_SECRET": "fixture-only"}):
            result = deploy.reconcile("owner/repo", SHA_OK, {"type": "github", "workflow": "deploy.yml", "environment": "prod"},
                                      self.state_dir, runner=fake_gh)
        self.assertEqual(result["status"], "waiting")
        for env in environments:
            self.assertEqual(env.get("HTTPS_PROXY"), "http://127.0.0.1:7890")
            self.assertEqual(env.get("NO_PROXY"), "127.0.0.1,localhost")
            self.assertNotIn("UNRELATED_HOST_SECRET", env)

    def test_github_healthy_only_when_exact_sha_and_environment_deployment_succeeds(self):
        calls = []
        log_url = ["https://github.com/owner/repo/actions/runs/77/job/123"]

        def fake_gh(argv, **kwargs):
            calls.append(argv)
            endpoint = argv[2]
            if f"repos/owner/repo/deployments?sha={SHA_OK}&environment=production" in endpoint:
                payload = [{"id": 101, "sha": SHA_OK, "environment": "production", "created_at": "2026-12-06T10:00:00Z"}]
            elif "repos/owner/repo/deployments/101/statuses" in endpoint:
                payload = [{"state": "success", "log_url": log_url[0]}]
            elif "/actions/workflows/deploy.yml/runs" in endpoint:
                payload = {"workflow_runs": [{"id": 77, "head_sha": SHA_OK, "status": "completed", "conclusion": "success"}]}
            else:
                raise AssertionError(f"未预期 gh endpoint: {endpoint}")
            return {"returncode": 0, "stdout": json.dumps(payload).encode(), "stderr": b"", "timed_out": False, "truncated": False}

        policy = {"type": "github", "workflow": "deploy.yml", "environment": "production"}
        res = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_gh)
        self.assertEqual(res["status"], "healthy")
        self.assertEqual(res["deployment_id"], 101)
        self.assertTrue(all(argv[:2] == ["gh", "api"] for argv in calls))
        for unrelated in ("", "https://github.com/owner/repo/actions/runs/999/job/123"):
            log_url[0] = unrelated
            unknown = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_gh)
            self.assertEqual(unknown["status"], "unknown")
            self.assertEqual(unknown["reason"], "deployment_workflow_link_unverified")

    def test_github_stale_sha_and_workflow_success_without_deployment_are_not_healthy(self):
        # 1) 返回了旧 SHA 的 deployment，必须不接受
        def fake_gh_stale(argv, **kwargs):
            endpoint = argv[2]
            if "/deployments?" in endpoint:
                payload = [{"id": 88, "sha": SHA_STALE, "environment": "production", "created_at": "2026-12-06T09:00:00Z"}]
            elif "/actions/workflows/deploy.yml/runs" in endpoint:
                payload = {"workflow_runs": [{"id": 77, "head_sha": SHA_STALE, "status": "completed", "conclusion": "success"}]}
            else:
                payload = []
            return {"returncode": 0, "stdout": json.dumps(payload).encode(), "stderr": b"", "timed_out": False, "truncated": False}

        policy = {"type": "github", "workflow": "deploy.yml", "environment": "production"}
        res_stale = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_gh_stale)
        self.assertEqual(res_stale["status"], "failed")
        self.assertEqual(res_stale["reason"], "stale_deployment")

        # 2) 同 SHA workflow 成功，但无真实 deployment status success -> 不能算 healthy
        def fake_gh_workflow_only(argv, **kwargs):
            endpoint = argv[2]
            if "/deployments?" in endpoint:
                payload = []
            elif "/actions/workflows/deploy.yml/runs" in endpoint:
                payload = {"workflow_runs": [{"id": 99, "head_sha": SHA_OK, "status": "completed", "conclusion": "success"}]}
            else:
                payload = []
            return {"returncode": 0, "stdout": json.dumps(payload).encode(), "stderr": b"", "timed_out": False, "truncated": False}

        res_wf = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_gh_workflow_only)
        self.assertEqual(res_wf["status"], "failed")
        self.assertEqual(res_wf["reason"], "deployment_missing_after_workflow_success")

    def test_github_deployment_failure_and_pending(self):
        policy = {"type": "github", "workflow": "deploy.yml", "environment": "production"}

        def fake_gh_failure(argv, **kwargs):
            endpoint = argv[2]
            if "/deployments?" in endpoint:
                payload = [{"id": 201, "sha": SHA_OK, "environment": "production", "created_at": "2026-12-06T10:00:00Z"}]
            else:
                payload = [{"state": "failure"}]
            return {"returncode": 0, "stdout": json.dumps(payload).encode(), "stderr": b"", "timed_out": False, "truncated": False}

        res_fail = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_gh_failure)
        self.assertEqual(res_fail["status"], "failed")

        def fake_gh_pending(argv, **kwargs):
            endpoint = argv[2]
            if "/deployments?" in endpoint:
                payload = [{"id": 202, "sha": SHA_OK, "environment": "production", "created_at": "2026-12-06T10:00:00Z"}]
            else:
                payload = [{"state": "in_progress"}]
            return {"returncode": 0, "stdout": json.dumps(payload).encode(), "stderr": b"", "timed_out": False, "truncated": False}

        res_wait = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_gh_pending)
        self.assertEqual(res_wait["status"], "waiting")

    def test_command_success_env_sanitization_and_sha_substitution(self):
        observed = []

        def fake_exec(argv, *, env=None, timeout=60.0, max_output_bytes=0):
            observed.append((argv, env))
            if argv[0] == "/usr/local/bin/deploy-app":
                return {"returncode": 0, "stdout": b"deployed\n", "stderr": b"", "timed_out": False, "truncated": False}
            if argv[0] == "/usr/local/bin/check-health":
                return {"returncode": 0, "stdout": json.dumps({"sha": SHA_OK, "healthy": True}).encode(), "stderr": b"", "timed_out": False, "truncated": False}
            raise AssertionError(f"未知命令: {argv}")

        policy = {
            "type": "command",
            "approved": True,
            "target": "prod-host",
            "argv": ["/usr/local/bin/deploy-app", "--sha", "{sha}"],
            "health_argv": ["/usr/local/bin/check-health", "--expected", "{sha}"],
            "env_keys": ["DEPLOY_TOKEN"],
        }
        with patch.dict(os.environ, {"PATH": "/usr/bin:/bin", "HOME": "/tmp/home", "LANG": "C.UTF-8", "DEPLOY_TOKEN": "tok-123", "UNRELATED_SECRET": "must-not-leak"}, clear=True):
            res = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_exec)

        self.assertEqual(res["status"], "healthy")
        self.assertEqual(observed[0][0], ["/usr/local/bin/deploy-app", "--sha", SHA_OK])
        self.assertEqual(observed[1][0], ["/usr/local/bin/check-health", "--expected", SHA_OK])
        self.assertEqual(observed[0][1].get("DEPLOY_TOKEN"), "tok-123")
        self.assertNotIn("UNRELATED_SECRET", observed[0][1])

        receipt = json.loads((self.state_dir / f"deploy-{SHA_OK}.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["status"], "healthy")
        self.assertNotIn("tok-123", json.dumps(receipt))

    def test_command_exit0_but_health_wrong_sha_is_failed(self):
        def fake_exec(argv, **kwargs):
            if argv[0] == "/usr/local/bin/deploy-app":
                return {"returncode": 0, "stdout": b"ok\n", "stderr": b"", "timed_out": False, "truncated": False}
            return {"returncode": 0, "stdout": json.dumps({"sha": SHA_STALE, "healthy": True}).encode(), "stderr": b"", "timed_out": False, "truncated": False}

        policy = {
            "type": "command",
            "approved": True,
            "target": "prod-host",
            "argv": ["/usr/local/bin/deploy-app", "{sha}"],
            "health_argv": ["/usr/local/bin/check-health"],
        }
        res = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_exec)
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["reason"], "health_sha_mismatch")

    def test_command_failure_does_not_repeat_deploy(self):
        deploy_calls = 0

        def fake_exec(argv, **kwargs):
            nonlocal deploy_calls
            deploy_calls += 1
            return {"returncode": 2, "stdout": b"", "stderr": b"boom", "timed_out": False, "truncated": False}

        policy = {
            "type": "command",
            "approved": True,
            "target": "prod-host",
            "argv": ["/usr/local/bin/deploy-app", "{sha}"],
            "health_argv": ["/usr/local/bin/check-health"],
        }
        res1 = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_exec)
        res2 = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_exec)
        self.assertEqual(res1["status"], "failed")
        self.assertEqual(res2["status"], "failed")
        self.assertEqual(res2["reason"], "previous_deploy_failed_no_retry")
        self.assertEqual(deploy_calls, 1)

    def test_existing_intent_recovers_via_health_without_replaying_deploy(self):
        (self.state_dir / f"deploy-{SHA_OK}.json").write_text(
            json.dumps({"repo": "owner/repo", "merged_sha": SHA_OK, "target": "prod-host", "status": "intent"}),
            encoding="utf-8",
        )
        calls = []

        def fake_exec_unconfirmed(argv, **kwargs):
            calls.append(argv)
            return {"returncode": 1, "stdout": b"", "stderr": b"", "timed_out": False, "truncated": False}

        policy = {
            "type": "command",
            "approved": True,
            "target": "prod-host",
            "argv": ["/usr/local/bin/deploy-app", "{sha}"],
            "health_argv": ["/usr/local/bin/check-health", "{sha}"],
        }
        res_unknown = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_exec_unconfirmed)
        self.assertEqual(res_unknown["status"], "unknown")
        self.assertEqual(calls, [["/usr/local/bin/check-health", SHA_OK]])

        def fake_exec_confirmed(argv, **kwargs):
            calls.append(argv)
            return {"returncode": 0, "stdout": json.dumps({"sha": SHA_OK, "healthy": True}).encode(), "stderr": b"", "timed_out": False, "truncated": False}

        res_ok = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_exec_confirmed)
        self.assertEqual(res_ok["status"], "healthy")
        self.assertEqual(res_ok["reason"], "recovered_via_health")
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(c[0] == "/usr/local/bin/check-health" for c in calls))

    def test_default_runner_enforces_timeout_and_process_group_cleanup(self):
        policy = {
            "type": "command",
            "approved": True,
            "target": "prod-host",
            "timeout_seconds": 0.1,
            "argv": [sys.executable, "-I", "-c", "import time; time.sleep(5)"],
            "health_argv": [sys.executable, "-I", "-c", f"import json; print(json.dumps({{'sha': '{SHA_OK}', 'healthy': True}}))"],
        }
        res = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir)
        self.assertEqual(res["status"], "unknown")
        self.assertEqual(res["reason"], "deploy_timeout")

    def test_default_runner_bounds_output_and_preserves_nonzero_exit(self):
        res = deploy._default_runner(
            [sys.executable, "-I", "-c", "import sys; sys.stdout.buffer.write(b'x' * 2048); sys.exit(3)"],
            timeout=5.0,
            max_output_bytes=512,
        )
        self.assertFalse(res["timed_out"])
        self.assertTrue(res["truncated"])
        self.assertEqual(res["returncode"], 3)
        self.assertEqual(len(res["stdout"]), 512)

    def test_receipt_mismatch_is_blocked_and_never_reuses_healthy(self):
        policy = {
            "type": "command",
            "approved": True,
            "target": "prod-host",
            "argv": ["/usr/local/bin/deploy-app", "{sha}"],
            "health_argv": ["/usr/local/bin/check-health", "{sha}"],
        }
        calls = []

        def fake_exec(argv, **kwargs):
            calls.append(argv)
            return {"returncode": 0, "stdout": b"{}", "stderr": b"", "timed_out": False, "truncated": False}

        for bad_receipt in (
            {"repo": "other/repo", "merged_sha": SHA_OK, "target": "prod-host", "status": "healthy"},
            {"repo": "owner/repo", "merged_sha": SHA_STALE, "target": "prod-host", "status": "healthy"},
            {"repo": "owner/repo", "merged_sha": SHA_OK, "target": "staging-host", "status": "healthy"},
        ):
            (self.state_dir / f"deploy-{SHA_OK}.json").write_text(json.dumps(bad_receipt), encoding="utf-8")
            res = deploy.reconcile("owner/repo", SHA_OK, policy, self.state_dir, runner=fake_exec)
            self.assertEqual(res["status"], "blocked")
            self.assertEqual(res["reason"], "receipt_mismatch")
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
