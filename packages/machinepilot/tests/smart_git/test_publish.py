"""publish.py 连接行为测试：仅使用临时 Git fixtures 与 unittest mocks，不联网也不调用真实模型或 GitHub。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = (Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_git')

_loader_spec = importlib.util.spec_from_file_location("local_baton_loader", ROOT / "integration/run_baton.py")
_loader = importlib.util.module_from_spec(_loader_spec)
sys.modules[_loader_spec.name] = _loader
_loader_spec.loader.exec_module(_loader)
_loader.load_baton()

_publish_spec = importlib.util.spec_from_file_location("publish_under_test", ROOT / "integration/publish.py")
publish = importlib.util.module_from_spec(_publish_spec)
sys.modules[_publish_spec.name] = publish
_publish_spec.loader.exec_module(publish)

_deploy_spec = importlib.util.spec_from_file_location("deploy_under_test", ROOT / "integration/deploy.py")
deploy = importlib.util.module_from_spec(_deploy_spec)
sys.modules[_deploy_spec.name] = deploy
_deploy_spec.loader.exec_module(deploy)

from baton import initialization, pr, pr_contract, scan, session
from baton.bootstrap import main as _unused_bootstrap_check  # noqa: F401


def _completed(args, returncode=0, stdout=b"", stderr=b""):
    if isinstance(stdout, str):
        stdout = stdout.encode()
    if isinstance(stderr, str):
        stderr = stderr.encode()
    return subprocess.CompletedProcess(args=args, returncode=returncode, stdout=stdout, stderr=stderr)


def _real_git(cwd, *args, check=True):
    return subprocess.run(["git", "-C", str(cwd), *args], check=check, capture_output=True)


def _base_policy(repo_id="owner/repo", *, mode="maintain", base_branch="main"):
    return {
        "id": repo_id,
        "github": repo_id,
        "mode": mode,
        "base_branch": base_branch,
        "allowed_paths": ["src/**"],
        "validation": {"commands": [{"argv": ["/usr/bin/true"]}]},
        "scan_areas": ["src"],
        "deploy": {"type": "none"},
    }


def _make_invocation(root: Path, *, clone_dir: Path | None = None, owner="alice", base_branch="main"):
    state = root / "state/repos/owner/repo"
    ctx = root / "ctx/owner/repo"
    clone = clone_dir if clone_dir is not None else (root / "state/publish/clones/owner/repo")
    state.mkdir(parents=True, exist_ok=True)
    ctx.mkdir(parents=True, exist_ok=True)
    (state / "scan-drafts").mkdir(parents=True, exist_ok=True)
    dirs = SimpleNamespace(state=state, ctx=ctx, clone=clone)
    repo = SimpleNamespace(owner=owner, gh_repo="owner/repo", base_branch=base_branch)
    return SimpleNamespace(dirs=dirs, repo=repo)


class _FakeHost:
    def __init__(self, root: Path):
        self.ROOT = ROOT
        self.STATE = root / "state"
        self.CONFIG = root / "config"
        self.STATE.mkdir(parents=True, exist_ok=True)
        self.CONFIG.mkdir(parents=True, exist_ok=True)
        self.gh_responses = {}
        self.git_identity = {"user.name": "Test Bot", "user.email": "bot@example.com"}
        self.fetch_remote_url = None
        self.commands = []
        self.modules = {"local_deployment_driver": deploy}

    def command(self, args, *, cwd=None, data=None, timeout=60, check=True):
        self.commands.append(list(args))
        if args[:1] == ["gh"]:
            key = tuple(args[1:])
            if key in self.gh_responses:
                resp = self.gh_responses[key]
                if callable(resp):
                    return resp(args)
                return _completed(args, stdout=json.dumps(resp))
            # Match prefix for query-string or variable flags
            joined = " ".join(args[1:])
            for pattern, resp in self.gh_responses.items():
                if isinstance(pattern, str) and pattern in joined:
                    if callable(resp):
                        return resp(args)
                    return _completed(args, stdout=json.dumps(resp))
            raise AssertionError(f"未模拟的 gh 调用: {args}")
        if args[:4] == ["git", "config", "--global", "--get"]:
            val = self.git_identity.get(args[4], "")
            return _completed(args, stdout=val + ("\n" if val else ""))
        res = subprocess.run(args, cwd=cwd, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        if check and res.returncode:
            raise RuntimeError(f"命令失败: {res.returncode}")
        return res

    def git(self, path, *args, **kwargs):
        if args and args[0] == "fetch" and self.fetch_remote_url:
            rewritten = [self.fetch_remote_url if a == "origin" else a for a in args]
            return self.command(["git", "-C", str(path), *rewritten], **{k: v for k, v in kwargs.items() if k != "timeout"})
        return self.command(["git", "-C", str(path), *args], **kwargs)

    def write_text(self, path: Path, text: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def write_json(self, path: Path, value):
        self.write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    def instruction_context(self, policy):
        return f"instructions for {policy['id']}\n"

    def module(self, name, filename):
        if name in self.modules:
            return self.modules[name]
        raise AssertionError(f"未模拟的模块加载: {name} ({filename})")


class RemoteInfoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.host = _FakeHost(self.root)
        self.host.gh_responses["repo view owner/repo"] = {
            "nameWithOwner": "Owner/Repo",
            "defaultBranchRef": {"name": "main"},
            "viewerPermission": "WRITE",
            "isArchived": False,
        }
        self.host.gh_responses[("api", "user")] = {"login": "alice"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_remote_info_accepts_canonical_write_target(self):
        info = publish.remote_info(_base_policy("owner/repo"), self.host)
        self.assertEqual(info["publisher"], "alice")
        self.assertEqual(info["viewerPermission"], "WRITE")

    def test_remote_info_rejects_mismatched_slug_or_missing_policy_fields(self):
        bad_slug = _base_policy("owner/repo")
        bad_slug["github"] = "other/repo"
        with self.assertRaises(ValueError):
            publish.remote_info(bad_slug, self.host)

        no_paths = _base_policy("owner/repo")
        no_paths["allowed_paths"] = []
        with self.assertRaises(ValueError):
            publish.remote_info(no_paths, self.host)

        no_val = _base_policy("owner/repo")
        no_val["validation"] = {}
        with self.assertRaises(ValueError):
            publish.remote_info(no_val, self.host)

    def test_remote_info_rejects_insufficient_permission_archived_or_branch_mismatch(self):
        for bad_perm in ("READ", "TRIAGE", None):
            self.host.gh_responses["repo view owner/repo"]["viewerPermission"] = bad_perm
            with self.assertRaises(ValueError):
                publish.remote_info(_base_policy("owner/repo"), self.host)

        self.host.gh_responses["repo view owner/repo"]["viewerPermission"] = "WRITE"
        self.host.gh_responses["repo view owner/repo"]["isArchived"] = True
        with self.assertRaises(ValueError):
            publish.remote_info(_base_policy("owner/repo"), self.host)

        self.host.gh_responses["repo view owner/repo"]["isArchived"] = False
        self.host.gh_responses["repo view owner/repo"]["defaultBranchRef"] = {"name": "develop"}
        with self.assertRaises(ValueError):
            publish.remote_info(_base_policy("owner/repo"), self.host)


class PrepareCloneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.host = _FakeHost(self.root)
        self.info = {"nameWithOwner": "owner/repo", "publisher": "alice"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_prepare_clone_rejects_path_outside_publish_clones(self):
        bad_clone = self.host.STATE / "clones/owner/repo"
        inv = _make_invocation(self.root, clone_dir=bad_clone)
        with self.assertRaises(ValueError):
            publish.prepare_clone(_base_policy(), inv, self.host, self.info)

    def test_prepare_clone_fetches_remote_and_never_reads_dirty_source(self):
        bare = self.root / "remote.git"
        seed = self.root / "seed"
        source = self.root / "dirty-source"
        subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(bare)], check=True)
        subprocess.run(["git", "clone", "-q", f"file://{bare}", str(seed)], check=True)
        (seed / "app.py").write_text("remote_v1\n")
        _real_git(seed, "add", "app.py")
        _real_git(seed, "-c", "user.name=Seed", "-c", "user.email=seed@example.com", "commit", "-q", "-m", "remote base")
        _real_git(seed, "push", "-q", "origin", "main")
        remote_sha = _real_git(seed, "rev-parse", "HEAD").stdout.decode().strip()

        # Dirty local source with unpushed commit, modified tracked file, and untracked file
        subprocess.run(["git", "clone", "-q", f"file://{bare}", str(source)], check=True)
        (source / "local_only.py").write_text("unpushed\n")
        _real_git(source, "add", "local_only.py")
        _real_git(source, "-c", "user.name=Dev", "-c", "user.email=dev@example.com", "commit", "-q", "-m", "local unpushed")
        (source / "app.py").write_text("dirty_tracked\n")
        (source / "dirty_untracked.txt").write_text("secret_dirty\n")

        self.host.fetch_remote_url = f"file://{bare}"
        self.host.gh_responses["repos/owner/repo/git/ref/heads/main"] = {"object": {"sha": remote_sha}}
        inv = _make_invocation(self.root)

        head = publish.prepare_clone(_base_policy(), inv, self.host, self.info)

        self.assertEqual(head, remote_sha)
        self.assertEqual((inv.dirs.clone / "app.py").read_text(), "remote_v1\n")
        self.assertFalse((inv.dirs.clone / "local_only.py").exists())
        self.assertFalse((inv.dirs.clone / "dirty_untracked.txt").exists())
        # 原 source 脏内容完全不变
        self.assertEqual((source / "app.py").read_text(), "dirty_tracked\n")
        self.assertEqual((source / "dirty_untracked.txt").read_text(), "secret_dirty\n")
        # origin 保持 HTTPS canonical URL
        origin_url = _real_git(inv.dirs.clone, "remote", "get-url", "origin").stdout.decode().strip()
        self.assertEqual(origin_url, "https://github.com/owner/repo.git")

    def test_prepare_clone_rejects_remote_sha_drift(self):
        bare = self.root / "remote.git"
        seed = self.root / "seed"
        subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(bare)], check=True)
        subprocess.run(["git", "clone", "-q", f"file://{bare}", str(seed)], check=True)
        (seed / "app.py").write_text("remote_v1\n")
        _real_git(seed, "add", "app.py")
        _real_git(seed, "-c", "user.name=Seed", "-c", "user.email=seed@example.com", "commit", "-q", "-m", "remote base")
        _real_git(seed, "push", "-q", "origin", "main")

        self.host.fetch_remote_url = f"file://{bare}"
        self.host.gh_responses["repos/owner/repo/git/ref/heads/main"] = {"object": {"sha": "f" * 40}}
        inv = _make_invocation(self.root)
        with self.assertRaises(RuntimeError):
            publish.prepare_clone(_base_policy(), inv, self.host, self.info)


class FileFindingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.host = _FakeHost(self.root)
        self.inv = _make_invocation(self.root)
        self.info = {"nameWithOwner": "owner/repo", "publisher": "Alice"}
        self.receipt_path = self.inv.dirs.state / "remote-scan.json"
        self.draft = self.inv.dirs.state / "scan-drafts/finding-1"
        Path(str(self.draft) + ".title").write_text("Fix null check\n")
        Path(str(self.draft) + ".md").write_text("Detailed body\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_file_finding_requires_remote_default_source_and_valid_draft(self):
        bad = {"source_kind": "local-dirty", "head": "a" * 40, "draft": str(self.draft)}
        with self.assertRaises(ValueError):
            publish.file_finding(_base_policy(), self.inv, bad, self.receipt_path, self.host, self.info)

        outside = self.root / "outside-draft"
        Path(str(outside) + ".title").write_text("Title\n")
        Path(str(outside) + ".md").write_text("Body\n")
        bad_draft = {"source_kind": "remote-default", "head": "a" * 40, "draft": str(outside)}
        with self.assertRaises(ValueError):
            publish.file_finding(_base_policy(), self.inv, bad_draft, self.receipt_path, self.host, self.info)

    def test_file_finding_persists_intent_before_create_issue(self):
        receipt = {"source_kind": "remote-default", "head": "a" * 40, "draft": str(self.draft)}

        def failing_create(*args, **kwargs):
            saved = json.loads(self.receipt_path.read_text())
            self.assertIn("filing_intent", saved)
            self.assertNotIn("issue", saved)
            return _completed(["gh"], returncode=1), ()

        with patch.object(pr, "create_issue", side_effect=failing_create):
            with self.assertRaises(RuntimeError):
                publish.file_finding(_base_policy(), self.inv, receipt, self.receipt_path, self.host, self.info)

        persisted = json.loads(self.receipt_path.read_text())
        self.assertIn("filing_intent", persisted)
        self.assertNotIn("issue", persisted)

    def test_file_finding_unknown_intent_queries_remote_without_recreating(self):
        marker = "<!-- local-maintenance source=remote-default base=" + ("a" * 40) + " draft=finding-1 -->"
        receipt = {"source_kind": "remote-default", "head": "a" * 40, "draft": str(self.draft), "filing_intent": marker}
        self.host.gh_responses["repos/owner/repo/issues?state=all&per_page=100"] = [
            {"number": 10, "body": marker, "user": {"login": "alice"}, "pull_request": {}},
            {"number": 42, "body": f"Body\n\n{marker}\n", "user": {"login": "alice"}},
        ]

        with patch.object(pr, "create_issue", side_effect=AssertionError("禁止重复创建 issue")):
            issue = publish.file_finding(_base_policy(), self.inv, receipt, self.receipt_path, self.host, self.info)

        self.assertEqual(issue, "42")
        self.assertEqual(json.loads(self.receipt_path.read_text())["issue"], "42")


class DeploymentResultsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.host = _FakeHost(self.root)
        self.inv = _make_invocation(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_deployment_results_uses_merged_pr_merge_commit_not_head_sha(self):
        head_sha = "1" * 40
        merge_sha = "2" * 40
        (self.inv.dirs.state / "task-merged-pr-12").write_text("merged\n")
        seen_shas = []

        def fake_reconcile(repo, sha, policy, state_dir, **kwargs):
            seen_shas.append(sha)
            return {"status": "none", "repo": repo, "sha": sha}

        self.host.modules["local_deployment_driver"] = SimpleNamespace(reconcile=fake_reconcile)
        history = [{"number": 12, "state": "MERGED"}, {"number": 13, "state": "CLOSED"}]
        pr_12 = {
            "state": "MERGED",
            "baseRefName": "main",
            "headRefOid": head_sha,
            "mergeCommit": {"oid": merge_sha},
            "body": "<!-- baton-task issue=7 completion=complete -->",
        }

        with patch.object(pr, "issue_history", return_value=history), \
             patch.object(pr, "view", side_effect=lambda num, *a, **kw: pr_12 if str(num) == "12" else {"state": "CLOSED", "baseRefName": "main", "body": ""}):
            results = publish.deployment_results(_base_policy(), self.inv, "7", self.host)
            command_policy = _base_policy()
            command_policy["deploy"] = {"type": "command", "approved": True}
            self.host.gh_responses["repos/owner/repo/git/ref/heads/main"] = {"object": {"sha": "9" * 40}}
            superseded = publish.deployment_results(command_policy, self.inv, "7", self.host)

        self.assertEqual(superseded[0]["reason"], "merge_no_longer_default_head")
        self.assertEqual(seen_shas, [merge_sha])
        self.assertNotIn(head_sha, seen_shas)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["pr"], "12")
        self.assertEqual(results[0]["merge_sha"], merge_sha)

    def test_deployment_results_handles_unavailable_history_and_missing_merge_sha(self):
        with patch.object(pr, "issue_history", return_value=None):
            res = publish.deployment_results(_base_policy(), self.inv, "7", self.host)
        self.assertEqual(res, [{"status": "unknown", "reason": "pr_history_unavailable"}])

        history = [{"number": 12, "state": "MERGED"}]
        pr_no_sha = {
            "state": "MERGED",
            "baseRefName": "main",
            "mergeCommit": None,
            "body": "<!-- baton-task issue=7 completion=complete -->",
        }
        with patch.object(pr, "issue_history", return_value=history), \
             patch.object(pr, "view", return_value=pr_no_sha):
            res = publish.deployment_results(_base_policy(), self.inv, "7", self.host)
        self.assertEqual(res, [{"pr": "12", "status": "unknown", "reason": "merge_sha_unavailable"}])

    def test_deployment_results_observes_existing_task_merged_pr_markers(self):
        merge_sha = "3" * 40
        (self.inv.dirs.state / "task-merged-pr-19").write_text("merged\n")
        seen_shas = []

        def fake_reconcile(repo, sha, policy, state_dir, **kwargs):
            seen_shas.append(sha)
            return {"status": "none", "repo": repo, "sha": sha}

        self.host.modules["local_deployment_driver"] = SimpleNamespace(reconcile=fake_reconcile)
        pr_19 = {
            "state": "MERGED",
            "baseRefName": "main",
            "mergeCommit": {"oid": merge_sha},
            "body": "<!-- baton-task issue=99 completion=complete -->",
        }
        with patch.object(pr, "issue_history", return_value=[]), \
             patch.object(pr, "view", return_value=pr_19):
            results = publish.deployment_results(_base_policy(), self.inv, None, self.host)

        self.assertEqual(seen_shas, [merge_sha])
        self.assertEqual(results[0]["pr"], "19")


class RunContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.host = _FakeHost(self.root)
        (self.host.CONFIG / "publish-baton.toml").write_text("# stub\n")
        self.inv = _make_invocation(self.root)
        self.host.gh_responses["repo view owner/repo"] = {
            "nameWithOwner": "owner/repo",
            "defaultBranchRef": {"name": "main"},
            "viewerPermission": "WRITE",
            "isArchived": False,
        }
        self.host.gh_responses[("api", "user")] = {"login": "alice"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_run_requires_maintain_mode_and_policy_guards(self):
        for bad_mode in ("review", "disabled"):
            with self.assertRaises((ValueError, RuntimeError)):
                publish.run(_base_policy(mode=bad_mode), self.host, force=False, interval_hours=6)

        no_paths = _base_policy()
        no_paths["allowed_paths"] = []
        with self.assertRaises((ValueError, RuntimeError)):
            publish.run(no_paths, self.host, force=False, interval_hours=6)

        no_val = _base_policy()
        no_val["validation"] = {}
        with self.assertRaises((ValueError, RuntimeError)):
            publish.run(no_val, self.host, force=False, interval_hours=6)

    def test_run_respects_interval_hours_and_force_without_scanning(self):
        head = "a" * 40
        receipt_path = self.inv.dirs.state / "remote-scan.json"
        self.host.write_json(receipt_path, {"head": head, "status": "reviewed", "time": time.time() - 2 * 3600})
        self.host.write_text(self.inv.dirs.ctx / "local-instructions.md", self.host.instruction_context(_base_policy()))

        with patch("baton.config.load", return_value=SimpleNamespace()), \
             patch.object(session, "create", return_value=self.inv), \
             patch.object(session, "bind"), \
             patch.object(initialization, "prepare"), \
             patch.object(publish, "prepare_clone", return_value=head), \
             patch.object(scan, "scan_area", side_effect=AssertionError("未超期不应扫描")):
            res = publish.run(_base_policy(), self.host, force=False, interval_hours=6)
        self.assertEqual(res["status"], "unchanged_recently_reviewed")

        with patch("baton.config.load", return_value=SimpleNamespace()), \
             patch.object(session, "create", return_value=self.inv), \
             patch.object(session, "bind"), \
             patch.object(initialization, "prepare"), \
             patch.object(publish, "prepare_clone", return_value=head), \
             patch.object(scan, "scan_area", return_value=("SCAN: none", None)) as mock_scan:
            res_expired = publish.run(_base_policy(), self.host, force=False, interval_hours=1)
        self.assertEqual(mock_scan.call_count, 1)
        self.assertEqual(res_expired["status"], "reviewed")

    def test_run_uses_scheduled_issue_and_retains_waiting_returncode(self):
        self.host.write_json(self.inv.dirs.state / "remote-scan.json", {"issue": "42"})
        self.host.gh_responses["issue view 42"] = {"state": "OPEN"}
        with patch("baton.config.load", return_value=SimpleNamespace()), \
             patch.object(session, "create", return_value=self.inv), \
             patch.object(session, "bind"), patch.object(initialization, "prepare"), \
             patch.object(pr, "issue_history", return_value=[]), \
             patch("baton.bootstrap.main", return_value=81) as tick:
            result = publish.run(_base_policy(), self.host)
        args = tick.call_args.args[0]
        self.assertEqual(args[-3:], ["--serve-child", "--issue", "42"])
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(result["tick_returncode"], 81)

    def test_run_does_not_force_closed_issue_and_allows_next_scan(self):
        head = "a" * 40
        receipt_path = self.inv.dirs.state / "remote-scan.json"
        self.host.write_json(receipt_path, {
            "source_kind": "remote-default",
            "head": head,
            "status": "reviewed",
            "issue": "42",
            "time": time.time(),
        })
        self.host.gh_responses["issues/42"] = {"number": 42, "state": "closed"}
        self.host.gh_responses["issue view 42"] = {"number": 42, "state": "CLOSED"}

        baton_calls = []

        def fake_baton_main(argv):
            baton_calls.append(list(argv))
            return 0

        with patch("baton.config.load", return_value=SimpleNamespace()), \
             patch.object(session, "create", return_value=self.inv), \
             patch.object(session, "bind"), \
             patch.object(initialization, "prepare"), \
             patch.object(publish, "prepare_clone", return_value=head), \
             patch("baton.bootstrap.main", side_effect=fake_baton_main), \
             patch.object(pr, "issue_history", return_value=[]), \
             patch.object(scan, "scan_area", return_value=("SCAN: none", None)):
            publish.run(_base_policy(), self.host, force=False, interval_hours=6)
            self.assertNotIn("42", [arg for call in baton_calls for arg in call])
            # 下一轮应可重新 scan，不再被已关闭 issue #42 锁死
            with patch.object(scan, "scan_area", return_value=("SCAN: none", None)) as next_scan:
                publish.run(_base_policy(), self.host, force=True, interval_hours=6)
            self.assertEqual(next_scan.call_count, 1)


if __name__ == "__main__":
    unittest.main()
