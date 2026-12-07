"""宿主发布入口和 linked worktree 控制文件的行为测试；无 GitHub 副作用。"""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = (Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_git')
spec = importlib.util.spec_from_file_location("controls_loader", ROOT / "integration/run_baton.py")
loader = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loader)
loader.load_baton()
from baton import claude_cli, common, dispatch, gitcontrol, local, migrate, session


class PublishControlsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.root = Path(self.temp.name)
        self.clone = self.root / "publish/clones/example/repo"
        self.work = self.root / "publish/worktrees/example/repo/job"
        self.work.parent.mkdir(parents=True)
        self.clone.mkdir(parents=True)
        self.git(self.clone, "init", "-q", "-b", "main")
        self.git(self.clone, "config", "user.name", "Test")
        self.git(self.clone, "config", "user.email", "test@localhost")
        (self.clone / "code.py").write_text("value = 1\n")
        self.git(self.clone, "add", "--", "code.py")
        self.git(self.clone, "commit", "-qm", "fixture")
        self.git(self.clone, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.git(self.clone, "remote", "add", "origin", "https://github.com/example/repo.git")
        self.git(self.clone, "worktree", "add", "-qb", "maintenance", str(self.work))
        (self.work / "code.py").write_text("value = 2\n")
        self.git(self.work, "add", "--", "code.py")
        self.git(self.work, "commit", "-qm", "change")
        self.state = self.root / "repos/example/repo"
        self.state.mkdir(parents=True)
        self.hook = self.root / "verify"
        self.hook.write_text("#!/bin/sh\nexit 0\n")
        self.hook.chmod(0o700)
        self.invocation = SimpleNamespace(
            tools={"PATH": os.environ["PATH"]},
            dirs=SimpleNamespace(worktrees=self.work.parent, state=self.state, logs=self.root / "logs", ctx=self.root / "ctx"),
            repo=SimpleNamespace(gh_repo="example/repo", base_branch="main", base_ref="origin/main", verify_hook=self.hook),
            config=SimpleNamespace(paths=SimpleNamespace(state=self.root), scheduling=SimpleNamespace(cooldown_hours=1)))
        self.env = patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"})
        self.env.start()
        self.bound = patch.object(session, "resolve", return_value=self.invocation)
        self.bound.start()

    def tearDown(self):
        self.bound.stop()
        self.env.stop()
        self.temp.cleanup()

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()

    def test_readonly_review_receives_actual_diff_without_bash(self):
        import json
        request = common.Request(vendor="claude", role="review", prompt="review fixture", cwd=self.work,
            log=self.root / "review.jsonl", minutes=1, context_dir=str(self.invocation.dirs.ctx), scratch=str(self.root / "scratch"))
        def fake_cli(argv, log, minutes, env, cwd):
            self.assertEqual(argv[argv.index("--tools") + 1], "Read,Glob,Grep,Write")
            diff = self.invocation.dirs.ctx / "local-review.diff"
            self.assertIn(str(diff), argv[argv.index("-p") + 1])
            self.assertIn("-value = 1", diff.read_text())
            self.assertIn("+value = 2", diff.read_text())
            log.write_text(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "REVIEW: pass"}) + "\n")
            return 0
        with patch.object(claude_cli, "launch_problem", return_value=(self.hook, "")), \
             patch.object(claude_cli, "child_env", return_value={"PATH": os.environ["PATH"]}), \
             patch.object(local, "settings", return_value=self.hook), patch.object(local, "record_cost"), \
             patch.object(claude_cli, "run_cli", side_effect=fake_cli):
            result = claude_cli.run(request)
        self.assertEqual(result.rc, 0)

    def test_migration_keeps_host_globals_but_still_blocks_unknown_legacy_tasks(self):
        machine = self.root / "machine"
        machine.mkdir()
        for name in ("cache", "clones", "ctx", "worktrees", "publish"):
            (machine / name).mkdir()
        (machine / "local-cost-2026-12-06.json").write_text("{}")
        unknown = machine / "checkpoint-unknown-issue"
        unknown.write_text("preserve this legacy task")
        config = SimpleNamespace(paths=SimpleNamespace(state=machine, logs=machine / "logs", ctx=machine / "publish/ctx"))
        self.assertEqual(migrate._legacy_state(config), [unknown])
        with patch.object(local, "enabled", return_value=False):
            self.assertIn(machine / "cache", migrate._legacy_state(config))
        self.assertEqual(unknown.read_text(), "preserve this legacy task")

    def test_git_pointer_tampering_is_restored_without_following_new_target(self):
        pointer = self.work / ".git"
        before = pointer.read_bytes()
        local.prepare_git_controls(self.work)
        with patch.object(gitcontrol, "git", side_effect=self.git):
            controls = gitcontrol.snapshot(self.work)
        pointer.write_text("gitdir: /tmp/not-an-authorized-repository\n")
        self.assertTrue(gitcontrol.restore(controls))
        self.assertEqual(pointer.read_bytes(), before)
        self.assertEqual(gitcontrol.matches(controls), [])

    def test_each_push_consumes_host_hook_and_failure_never_reaches_transport(self):
        mark = self.root / "verification-count"
        self.hook.write_text(f'#!/bin/sh\nprintf "verified\\n" >> "{mark}"\nexit 0\n')
        sent = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        ref = self.git(self.work, "rev-parse", "HEAD") + ":refs/heads/maintenance"
        with patch.object(session, "run_process", return_value=sent) as transport:
            self.assertTrue(common.push(self.work, ref))
            self.assertTrue(common.push(self.work, ref))
            self.assertEqual(transport.call_count, 2)
            self.assertEqual(mark.read_text().splitlines(), ["verified", "verified"])
            self.hook.write_text("#!/bin/sh\nexit 7\n")
            self.assertFalse(common.push(self.work, ref))
            self.assertEqual(transport.call_count, 2)

    def test_dirty_wrong_head_default_branch_force_and_remote_are_rejected(self):
        ref = "HEAD:refs/heads/maintenance"
        with patch.object(session, "run_process") as transport:
            for candidate, options in (("HEAD:refs/heads/main", {}), ("origin/main:refs/heads/maintenance", {}),
                                       (ref, {"lease": "0" * 40})):
                self.assertFalse(common.push(self.work, candidate, **options))
            (self.work / "code.py").write_text("uncommitted\n")
            self.assertFalse(common.push(self.work, ref))
            self.git(self.work, "restore", "--", "code.py")
            self.git(self.clone, "remote", "set-url", "origin", "https://github.com/different/target.git")
            self.assertFalse(common.push(self.work, ref))
            transport.assert_not_called()

    def test_sandbox_initialization_denial_latches_without_cli_permission_denials(self):
        import json
        request = common.Request(vendor="claude", role="dev", prompt="fixture", cwd=self.work,
            log=self.root / "sandbox.jsonl", minutes=1, scratch=str(self.root / "scratch"))
        error = "apply-seccomp: write /proc/self/setgroups (nested userns is capability-restricted; caller must provide CAP_SYS_ADMIN): Permission denied"
        latch = self.state / "local-permission-block.json"
        for is_error in (False, True):
            with self.subTest(is_error=is_error):
                def fake_cli(argv, log, minutes, env, cwd):
                    rows = [
                        {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": is_error, "content": error}]}},
                        {"type": "result", "subtype": "success", "is_error": False,
                         "permission_denials": [], "result": "RESULT: ready"},
                    ]
                    log.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
                    return 0
                with patch.object(claude_cli, "launch_problem", return_value=(self.hook, "")), \
                     patch.object(local, "settings", return_value=self.hook), patch.object(local, "record_cost"), \
                     patch.object(claude_cli, "run_cli", side_effect=fake_cli):
                    result = claude_cli.run(request)
                self.assertEqual(result.rc, int(is_error))
                self.assertEqual(latch.exists(), is_error)
        self.assertEqual(json.loads(latch.read_text())["reason"], "sandbox_initialization_denied")
        with patch.object(dispatch.settle, "count_run") as count, patch.object(dispatch.agents, "run") as model:
            result = dispatch._dispatch("claude", "dev", "fixture", "dev", self.work, "", "", self.invocation,
                                        None, continues_step=False, recover_interrupt=False,
                                        attempt_spent=False, recovery="", resume=None)
        self.assertEqual(result["rc"], 1)
        count.assert_not_called()
        model.assert_not_called()

    def test_actual_denial_latches_and_next_dispatch_does_not_start_a_model(self):
        request = SimpleNamespace(role="fix", log=self.root / "denied.jsonl")
        local.freeze_permissions(request)
        self.assertTrue((self.state / "local-permission-block.json").exists())
        with patch.object(dispatch.settle, "count_run") as count, patch.object(dispatch.agents, "run") as model:
            result = dispatch._dispatch("claude", "fix", "fixture", "fix", self.work, "", "", self.invocation,
                                        None, continues_step=False, recover_interrupt=False,
                                        attempt_spent=False, recovery="", resume=None)
        self.assertEqual(result["rc"], 1)
        self.assertIn("permission_denied", result["outcome"])
        count.assert_not_called()
        model.assert_not_called()
        with patch.object(session, "run_process") as transport:
            self.assertFalse(common.push(self.work, "HEAD:refs/heads/maintenance"))
            transport.assert_not_called()


if __name__ == "__main__":
    unittest.main()
