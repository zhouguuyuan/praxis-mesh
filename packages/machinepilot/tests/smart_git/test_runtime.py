"""本机适配的行为测试：真实 Git 快照与模拟 Claude 终态。"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = (Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_git')
spec = importlib.util.spec_from_file_location("steward_under_test", ROOT / "integration/steward.py")
steward = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = steward
spec.loader.exec_module(steward)
steward.loader.load_baton()
from baton import claude_cli, common, local, settle


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.env = patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temporary.cleanup()

    def test_local_budget_is_reserved_and_corruption_is_not_zero(self):
        state = self.root / "state"
        state.mkdir()
        for _ in range(24):
            settle.count_run(state, "claude")
        with self.assertRaisesRegex(RuntimeError, "上限"):
            settle.count_run(state, "claude")
        self.assertEqual(settle.runs_file(state, "claude", __import__("time").strftime("%F")).read_text().strip(), "24")
        settle.runs_file(state, "claude", __import__("time").strftime("%F")).write_text("damaged")
        with self.assertRaisesRegex(RuntimeError, "不可读"):
            settle.count_run(state, "claude")

    def test_cost_unknown_is_not_fabricated_and_known_limit_blocks(self):
        state = self.root / "state"
        state.mkdir()
        local.cost_path(state).write_text(json.dumps({"known_usd": 10.0, "unknown_calls": 2}))
        with self.assertRaisesRegex(RuntimeError, "上限"):
            settle.count_run(state, "claude")
        self.assertEqual(local.cost(state)["unknown_calls"], 2)

    def test_failed_or_denied_cli_is_not_a_success_and_does_not_retry(self):
        request = common.Request(vendor="claude", role="scan", prompt="审查", cwd=self.root,
            log=self.root / "model.jsonl", minutes=30, model="agentos-superior", budget="2", scratch=str(self.root))
        cases = [({}, 1), ({"type": "result", "subtype": "error", "is_error": True, "result": "SCAN: none"}, 1),
                 ({"type": "result", "subtype": "success", "is_error": False,
                   "permission_denials": [{"tool_name": "Bash"}], "result": "SCAN: none"}, 1),
                 ({"type": "result", "subtype": "success", "is_error": False,
                   "permission_denials": [], "result": "SCAN: none"}, 0)]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                def fake_run(args, log, minutes, env, cwd):
                    self.assertIn("--restricted", args)
                    self.assertNotIn("--resume", args)
                    self.assertEqual(env["GIT_CONFIG_GLOBAL"], "/dev/null")
                    self.assertEqual(args[args.index("--tools") + 1], "Read,Glob,Grep,Write")
                    self.assertEqual(minutes, 10)
                    self.assertNotIn("GH_TOKEN", env)
                    log.write_text(json.dumps(payload) + "\n")
                    return 0
                with patch.object(claude_cli, "launch_problem", return_value=(self.root / "settings.json", "")), \
                     patch.object(claude_cli, "child_env", return_value={"GH_TOKEN": "secret"}), \
                     patch.object(local, "settings", return_value=self.root / "settings.json"), \
                     patch.object(local, "record_cost"), patch.object(local, "freeze_permissions") as freeze, \
                     patch.object(claude_cli, "run_cli", side_effect=fake_run) as run:
                    result = claude_cli.run(request)
                self.assertEqual(result.rc, expected)
                self.assertIsNone(result.denial)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(freeze.call_count, int(bool(payload.get("permission_denials"))))

    def test_patch_limit_preserves_exact_bytes_and_refuses_partial_input(self):
        source = self.root / 'source'
        source.mkdir()
        steward.git(source, 'init', '-q')
        tracked = source / 'data'
        tracked.write_bytes(b'old\n')
        steward.git(source, 'add', '--', 'data')
        steward.git(source, '-c', 'user.name=Test', '-c', 'user.email=test@localhost', 'commit', '-qm', 'base')
        policy = {'source': str(source)}
        for content in (b'not utf8: \xff\n', b'\x00binary\xff'):
            tracked.write_bytes(content)
            expected = steward.git(source, 'diff', '--no-ext-diff', '--no-textconv', '--binary', 'HEAD').stdout
            with patch.object(steward, 'MAX_PATCH_BYTES', len(expected)):
                self.assertEqual(steward.input_version(policy)[1], expected)
            with (patch.object(steward, 'MAX_PATCH_BYTES', len(expected) - 1),
                  self.assertRaisesRegex(RuntimeError, '超过 8 MiB')):
                steward.input_version(policy)
            self.assertEqual(tracked.read_bytes(), content)

    def test_patch_reader_aborts_before_producer_finishes(self):
        command = [sys.executable, '-I', '-c', "import os,time; os.write(1,b'x'*1025); time.sleep(30)"]
        with self.assertRaises(steward.process.OutputLimitExceeded):
            steward.process.run_stdout_bytes(command, timeout=3, max_output_bytes=1024)
        command[-1] = "import os; os.write(1,b'partial'); os.write(2,b'private'); raise SystemExit(3)"
        with self.assertRaisesRegex(RuntimeError, '退出码 3') as error:
            steward.process.run_stdout_bytes(command, timeout=3, max_output_bytes=1024)
        self.assertNotIn('private', str(error.exception))

    def test_snapshot_preserves_dirty_source_and_excludes_untracked_secret(self):
        source = self.root / "source"
        source.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(source)], check=True)
        steward.git(source, "config", "user.name", "Test")
        steward.git(source, "config", "user.email", "test@localhost")
        (source / "code.py").write_text("value = 1\n")
        (source / "private.pem").write_text("fixture, not a real key\n")
        steward.git(source, "add", "--", "code.py", "private.pem")
        steward.git(source, "commit", "-q", "-m", "initial")
        (source / "code.py").write_text("value = 2\n")
        (source / ".env").write_text("SECRET=not-for-snapshot\n")
        (source / "AGENTS.md").write_text("本机有效指令\n")
        before = steward.git(source, "status", "--porcelain", "-z").stdout
        policy = {"source": str(source), "github": None}
        invocation = SimpleNamespace(dirs=SimpleNamespace(clone=self.root / "owned/repo"),
                                     repo=SimpleNamespace(base_branch="main"))
        head, diff, key = steward.input_version(policy)
        steward.snapshot(policy, invocation, diff)
        self.assertEqual((invocation.dirs.clone / "code.py").read_text(), "value = 2\n")
        self.assertEqual((invocation.dirs.clone / "AGENTS.md").read_text(), "本机有效指令\n")
        self.assertFalse((invocation.dirs.clone / ".env").exists())
        self.assertFalse((invocation.dirs.clone / "private.pem").exists())
        self.assertEqual(steward.git(source, "status", "--porcelain", "-z").stdout, before)
        (source / "code.py").write_text("value = 3\n")
        next_head, _, next_key = steward.input_version(policy)
        self.assertEqual(head, next_head)
        self.assertNotEqual(key, next_key)
        from baton import gitcontrol, session
        with patch.object(session, "resolve", return_value=SimpleNamespace(config=SimpleNamespace(paths=SimpleNamespace(state=self.root)))):
            local.prepare_git_controls(invocation.dirs.clone)
        with patch.object(gitcontrol, "git", side_effect=lambda cwd, *args: steward.git(cwd, *args).stdout.decode().rstrip("\n")):
            controls = gitcontrol.snapshot(invocation.dirs.clone)
        config_file = invocation.dirs.clone / ".git/config.worktree"
        self.assertEqual(config_file.read_bytes(), b"")
        config_file.write_text("[core]\n    hooksPath = /untrusted\n")
        self.assertTrue(gitcontrol.restore(controls))
        self.assertEqual(gitcontrol.matches(controls), [])
        self.assertEqual(config_file.read_bytes(), b"")
        with self.assertRaisesRegex(RuntimeError, "HEAD"):
            steward.snapshot(policy, invocation, diff, source_head="0" * 40)

    def test_generated_toml_round_trip_and_no_fallback_provider(self):
        policy = {"id": "example/repo", "github": "example/repo", "base_branch": "master",
                  "scan_areas": ["src"], "test_command": "", "auto_merge": False}
        with patch.object(steward, "CONFIG", self.root / "config"), patch.object(steward, "STATE", self.root / "state"):
            steward.render_config([policy])
            import tomllib
            with (steward.CONFIG / "baton.toml").open("rb") as stream:
                data = tomllib.load(stream)
        self.assertEqual(data["repos"][0]["base_branch"], "master")
        self.assertEqual(set(data["vendors"]), {"claude"})
        self.assertEqual(data["vendors"]["claude"]["fallback_models"], [])
        self.assertFalse(data["repos"][0]["auto_merge"])
        self.assertEqual(data["models"]["budget_scan"], 2)

    def test_publish_config_separates_sources_and_wires_host_verification(self):
        import tomllib
        policy = {"id": "example/repo", "mode": "maintain", "base_branch": "main", "scan_areas": ["src"],
                  "test_command": "", "auto_merge": True, "publisher": "actual-publisher"}
        with patch.object(steward, "CONFIG", self.root / "config"), patch.object(steward, "STATE", self.root / "state"):
            steward.render_config([policy], publishing=True)
            data = tomllib.loads((steward.CONFIG / "publish-baton.toml").read_text())
            from baton import prompts, session, spec as proposal, vendors
            from baton.config import load
            invocation = session.create(load(steward.CONFIG / "publish-baton.toml"), repo=policy["id"])
            with patch.object(session, "resolve", return_value=invocation):
                chosen, _ = vendors.pick(str(steward.STATE), ["claude"], "reviser", ["claude"],
                                         exclude=["claude"], other_model="unknown")
            self.assertEqual(chosen["vendor"], "claude")
            for role in ("dev", "fix", "review"):
                text = prompts.render(ROOT / "vendor/baton/bin" / (role + "-prompt.md"), [], env=invocation)
                self.assertIn("不执行占位 CI 命令", text)
                self.assertNotIn("run `false`", text)
                self.assertNotIn("{{> ", text)
            self.assertFalse(proposal.Spec.unverified("claude", "claude", "unknown", "unknown"))
            note = proposal.Spec.mode_note("Revision", "claude", "claude", "unknown", "unknown")
            self.assertIn("fresh-context", note)
            self.assertNotIn("different-model", note)
            with patch.object(local, "enabled", return_value=False):
                self.assertTrue(proposal.Spec.unverified("claude", "claude", "unknown", "unknown"))
        self.assertEqual(data["paths"]["clones"], str(self.root / "state/publish/clones"))
        self.assertEqual(data["paths"]["state"], str(self.root / "state"))
        self.assertTrue(data["scheduling"]["auto_merge"])
        self.assertTrue(data["repos"][0]["auto_merge"])
        self.assertEqual(data["repos"][0]["owner"], "actual-publisher")
        hook = Path(data["repos"][0]["verify_hook"])
        self.assertTrue(os.access(hook, os.X_OK))
        self.assertIn('--repo example/repo --worktree "$1" --base "$2"', hook.read_text())
        self.assertEqual(data["models"]["aliases"]["local_review"], "agentos-subordinate")
        self.assertEqual(data["models"]["routes"]["review"]["claude"]["model"], "local_review")

    def test_native_sandbox_opt_out_is_explicit_and_preserves_readonly_roles(self):
        from baton import session
        original = self.root / "original.settings.json"
        hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard-fixture"}]}]}
        original.write_text(json.dumps({"hooks": hooks, "permissions": {"allow": ["Bash(git *)"]}}))
        invocation = SimpleNamespace(repo=SimpleNamespace(env=()), dirs=SimpleNamespace(ctx=self.root / "ctx"),
            config=SimpleNamespace(paths=SimpleNamespace(state=self.root), source=self.root / "baton.toml"))
        cases = [(None, "dev", True), ("1", "dev", True), ("0", "dev", False),
                 ("0", "fix", False), ("0", "spec", False), ("0", "review", True),
                 ("0", "scan", True)]
        with patch.object(session, "resolve", return_value=invocation), \
             patch.dict(os.environ, {"GIT_STEWARD_NATIVE_SANDBOX": "0"}):
            for value, role, enabled in cases:
                with self.subTest(value=value, role=role):
                    invocation.repo.env = () if value is None else (("GIT_STEWARD_NATIVE_SANDBOX", value),)
                    request = common.Request(vendor="claude", role=role, prompt="fixture", cwd=self.root,
                        log=self.root / (role + ".jsonl"), minutes=1, scratch=str(self.root / "scratch"))
                    data = json.loads(local.settings(request, original).read_text())
                    self.assertEqual(data["sandbox"]["enabled"], enabled)
                    self.assertEqual(data["sandbox"]["allowUnsandboxedCommands"], not enabled)
                    self.assertEqual(data["permissions"]["defaultMode"], "dontAsk")
                    self.assertEqual(data["permissions"]["allow"], ["Bash(git *)"])
                    self.assertIn("Bash(git push *)", data["permissions"]["deny"])
                    self.assertEqual(data["hooks"], hooks)
            invocation.repo.env = (("GIT_STEWARD_NATIVE_SANDBOX", "false"),)
            with self.assertRaisesRegex(ValueError, "必须为 0 或 1"):
                local.settings(request, original)

    def test_native_sandbox_policy_round_trip_and_invalid_values(self):
        import tomllib
        policy = {"id": "example/repo", "mode": "maintain", "base_branch": "main", "scan_areas": ["src"],
                  "test_command": "", "auto_merge": True}
        with patch.object(steward, "CONFIG", self.root / "config"), patch.object(steward, "STATE", self.root / "state"):
            for value in (None, False, True):
                with self.subTest(value=value):
                    if value is not None:
                        policy["native_sandbox"] = value
                    steward.render_config([policy], publishing=True)
                    data = tomllib.loads((steward.CONFIG / "publish-baton.toml").read_text())
                    self.assertEqual(data["repos"][0]["env"]["GIT_STEWARD_NATIVE_SANDBOX"], "0" if value is False else "1")
            for invalid in ("false", 0, None):
                policy["native_sandbox"] = invalid
                with self.assertRaisesRegex(ValueError, "native_sandbox"):
                    steward.render_config([policy], publishing=True)

    def test_guard_blocks_host_reads_source_writes_and_symlink_escape(self):
        work = self.root / "work"
        scratch = self.root / "scratch"
        work.mkdir()
        scratch.mkdir()
        outside = self.root / "host-secret"
        outside.write_text("fixture, not a real secret")
        (work / "escape").symlink_to(outside)
        env = dict(os.environ, BATON_AGENT="1", BATON_AGENT_ROLE="scan",
                   BATON_AGENT_WORKTREE=str(work), BATON_AGENT_SCRATCH=str(scratch),
                   GIT_STEWARD_CONTEXT=str(scratch), BATON_AGENT_LOGS="")
        cases = [("Read", work / "code.py", False), ("Read", outside, True),
                 ("Read", work / "escape", True), ("Write", work / "code.py", True),
                 ("Write", scratch / "report.md", False)]
        for tool, path, denied in cases:
            with self.subTest(tool=tool, path=path):
                result = subprocess.run(["bash", str(ROOT / "vendor/baton/bin/guard.sh")],
                    input=json.dumps({"tool_name": tool, "tool_input": {"file_path": str(path)}}),
                    env=env, cwd=work, text=True, capture_output=True, check=True)
                self.assertEqual('"deny"' in result.stdout, denied)

    def test_cli_log_size_limit_fails_instead_of_silent_truncation(self):
        log = self.root / "bounded.log"
        rc = common.run_cli([sys.executable, "-I", "-c", "import os; os.write(1,b'x'*(6*1024*1024)); os.write(1,b'y')"],
                            log, 1, os.environ.copy(), cwd=self.root)
        self.assertNotEqual(rc, 0)
        self.assertLessEqual(log.stat().st_size, 5 * 1024**2)

    def test_readonly_entry_rejects_publication_and_disabled_does_not_call_model(self):
        disabled = steward.run_one({"id": "x/y", "mode": "disabled", "reason": "privacy"}, None)
        self.assertEqual(disabled["status"], "disabled")
        with self.assertRaisesRegex(RuntimeError, "验证策略"):
            steward.run_one({"id": "x/y", "mode": "maintain"}, None)
        driver = SimpleNamespace(run=__import__("unittest.mock", fromlist=["Mock"]).Mock(return_value={"status": "fixture"}))
        policy = {"id": "x/y", "mode": "maintain", "allowed_paths": ["src/*.py"],
                  "validation": {"commands": [{"argv": ["true"]}]}}
        with patch.object(steward, "module", return_value=driver):
            self.assertEqual(steward.run_one(policy, None)["status"], "fixture")
        self.assertEqual(driver.run.call_count, 1)

    def test_retention_keeps_five_completed_local_logs(self):
        from datetime import datetime
        from baton import config, log_retention
        logs = self.root / "logs"
        folder = logs / "owner/repo"
        folder.mkdir(parents=True)
        state = self.root / "state"
        state.mkdir()
        for number in range(8):
            (folder / f"2026-12-06-01000{number}-scan.jsonl").write_text("fixture\n")
        log_retention.sweep(logs, state, config.LogRetention(max_total_bytes=25*1024**2), datetime.now())
        self.assertEqual(len(list(folder.glob("*.jsonl"))), 5)

    def test_no_ai_attribution_or_github_credentials_in_child(self):
        self.assertEqual(common.format_author_marker("claude", "model"), "")
        self.assertEqual(common.public_actor("claude"), "maintenance")
        cleaned = local.worker_env({"GH_TOKEN": "secret", "GITHUB_TOKEN": "secret", "SSH_AUTH_SOCK": "socket",
                                    "ANTHROPIC_API_KEY": "local-gateway-key", "CLAUDECODE": "parent"})
        self.assertNotIn("GH_TOKEN", cleaned)
        self.assertNotIn("SSH_AUTH_SOCK", cleaned)
        self.assertNotIn("CLAUDECODE", cleaned)
        self.assertEqual(cleaned["ANTHROPIC_API_KEY"], "local-gateway-key")


if __name__ == "__main__":
    unittest.main()
