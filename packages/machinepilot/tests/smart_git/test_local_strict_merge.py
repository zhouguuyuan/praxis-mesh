"""local 严格合并门禁与零署名策略测试。"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_git'
BATON_PKG = ROOT / "vendor" / "baton" / "baton"


def _ensure_baton_loaded():
    """显式加载 vendor/baton/baton 包，不把下载根目录加入 sys.path。"""
    if "baton" in sys.modules:
        return sys.modules["baton"]
    spec = importlib.util.spec_from_file_location(
        "baton", BATON_PKG / "__init__.py", submodule_search_locations=[str(BATON_PKG)]
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 baton 包: {BATON_PKG}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["baton"] = module
    spec.loader.exec_module(module)
    return module


_ensure_baton_loaded()

from baton import merge as baton_merge  # noqa: E402
from baton import pr as baton_pr  # noqa: E402


HEAD_SHA = "a" * 40
NEW_HEAD_SHA = "b" * 40


def _make_env(tmp_dir: Path, *, auto_merge: bool = True):
    state = tmp_dir / "state"
    ctx = tmp_dir / "ctx"
    clone = tmp_dir / "clone"
    worktrees = tmp_dir / "worktrees"
    for d in (state, ctx, clone, worktrees):
        d.mkdir(parents=True, exist_ok=True)
    from dataclasses import replace
    from baton import config, session
    path = tmp_dir / "config.toml"
    path.write_text((ROOT / "vendor/baton/config.example.toml").read_text())
    cfg = config.load(path, home=tmp_dir)
    repo = replace(cfg.repos[0], gh_repo="owner/repo", owner="human-owner",
                   auto_merge=auto_merge, owner_review_paths=(), ci_fixable_checks=(),
                   advisor_ci_log_excerpts=False, base_branch="main")
    cfg = replace(cfg, repos=(repo,), scheduling=replace(cfg.scheduling, auto_merge=auto_merge))
    env = session.create(cfg, repo=repo)
    env = replace(env, dirs=replace(env.dirs, state=state, ctx=ctx, clone=clone, worktrees=worktrees))
    session.bind(env)
    return env


def _make_hooks():
    return SimpleNamespace(enabled=False, ci=lambda *a, **kw: None, task=lambda *a, **kw: None)


class LocalStrictGateTests(unittest.TestCase):
    """验证 GIT_STEWARD_LOCAL=1 下 pr.gate 与 Merger.queue_plan 禁用 ADR0031 绕过。"""

    def test_pr_gate_rejects_queueable_and_carried_in_local_mode(self) -> None:
        body = "Summary\n\n## Checks to verify\n- check one\n"
        carried = [{"id": "D1", "checks": ["check one"], "text": "fix layout"}]
        with mock.patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"}):
            with mock.patch.object(baton_pr, "body", return_value=body), \
                 mock.patch.object(baton_pr, "preflight", return_value=None):
                res_queue = baton_pr.gate(12, cleared=None, carried=None, queueable="- check one")
                self.assertEqual(res_queue["action"], "manual_checks")

                res_carried = baton_pr.gate(12, cleared="- check one", carried=carried, queueable=None)
                self.assertEqual(res_carried["action"], "manual_checks")

                res_ok = baton_pr.gate(12, cleared="- check one", carried=None, queueable=None)
                self.assertEqual(res_ok, {"action": "merge"})

    def test_pr_gate_allows_checks_none_without_carried_in_local_mode(self) -> None:
        body = "Summary\n\n## Checks to verify\nnone\n"
        with mock.patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"}):
            with mock.patch.object(baton_pr, "body", return_value=body), \
                 mock.patch.object(baton_pr, "preflight", return_value=None):
                res = baton_pr.gate(12, cleared=None, carried=None, queueable=None)
                self.assertEqual(res, {"action": "merge"})

    def test_pr_gate_preserves_upstream_queueable_when_not_local(self) -> None:
        body = "Summary\n\n## Checks to verify\n- check one\n"
        env_clean = {k: v for k, v in os.environ.items() if k != "GIT_STEWARD_LOCAL"}
        with mock.patch.dict(os.environ, env_clean, clear=True):
            with mock.patch.object(baton_pr, "body", return_value=body), \
                 mock.patch.object(baton_pr, "preflight", return_value=None):
                res = baton_pr.gate(12, cleared=None, carried=None, queueable="- check one")
                self.assertEqual(res, {"action": "merge"})

    def test_queue_plan_disabled_in_local_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _make_env(Path(tmp))
            merger = baton_merge.Merger(env, _make_hooks(), "12", issue="3")
            body = "Summary\n\n## Checks to verify\nnone\n"
            with mock.patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"}):
                self.assertIsNone(merger.queue_plan(None, body))


class LocalStrictMergeTests(unittest.TestCase):
    """验证 GIT_STEWARD_LOCAL=1 下 statusCheckRollup、--match-head-commit、recheck 与 auto_merge=False。"""

    def test_blocks_merge_when_rollup_missing_pending_or_failed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _make_env(Path(tmp))
            merger = baton_merge.Merger(env, _make_hooks(), "42", issue="7")
            for rollup, expected_state in (
                (None, "unavailable"),
                ([], "unavailable"),
                ([{"status": "COMPLETED", "conclusion": "SKIPPED"}], "no_successful_check"),
                ([{"status": "COMPLETED", "conclusion": "NEUTRAL"}], "no_successful_check"),
                ([{"status": "IN_PROGRESS", "conclusion": None}], "pending"),
                ([{"status": "COMPLETED", "conclusion": "FAILURE"}], "failed"),
            ):
                with self.subTest(expected_state=expected_state):
                    with mock.patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"}):
                        with mock.patch.object(
                            merger, "pr_merge_state",
                            return_value={"mergeStateStatus": "CLEAN", "headRefOid": HEAD_SHA},
                        ), mock.patch.object(
                            baton_merge.pr_helpers, "view",
                            return_value={"headRefOid": HEAD_SHA, "statusCheckRollup": rollup},
                        ), mock.patch.object(baton_merge.pr_helpers, "gh") as mock_gh:
                            res = merger.merge_with_updates(10)
                            self.assertFalse(res["ok"])
                            self.assertEqual(res["reason"], "ci_before_merge_not_green")
                            self.assertIn(expected_state, res["detail"])
                            mock_gh.assert_not_called()

    def test_binds_match_head_commit_without_admin_when_settled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _make_env(Path(tmp))
            merger = baton_merge.Merger(env, _make_hooks(), "42", issue="7")
            settled = [{"status": "COMPLETED", "conclusion": "SUCCESS"}]
            with mock.patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"}):
                with mock.patch.object(
                    merger, "pr_merge_state",
                    return_value={"mergeStateStatus": "CLEAN", "headRefOid": HEAD_SHA},
                ), mock.patch.object(
                    baton_merge.pr_helpers, "view",
                    return_value={"headRefOid": HEAD_SHA, "statusCheckRollup": settled},
                ), mock.patch.object(
                    baton_merge.pr_helpers, "gh",
                    return_value=subprocess.CompletedProcess(["gh"], 0, "", ""),
                ) as mock_gh:
                    res = merger.merge_with_updates(10)
                    self.assertEqual(res, {"ok": True})
                    mock_gh.assert_called_once()
                    args = mock_gh.call_args[0]
                    self.assertEqual(args[:5], ("pr", "merge", "42", "-R", "owner/repo"))
                    self.assertIn("--match-head-commit", args)
                    self.assertEqual(args[args.index("--match-head-commit") + 1], HEAD_SHA)
                    self.assertNotIn("--admin", args)

    def test_blocks_merge_when_head_changes_before_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _make_env(Path(tmp))
            merger = baton_merge.Merger(env, _make_hooks(), "42", issue="7")
            settled = [{"status": "COMPLETED", "conclusion": "SUCCESS"}]
            with mock.patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"}):
                with mock.patch.object(
                    merger, "pr_merge_state",
                    return_value={"mergeStateStatus": "CLEAN", "headRefOid": HEAD_SHA},
                ), mock.patch.object(
                    baton_merge.pr_helpers, "view",
                    return_value={"headRefOid": NEW_HEAD_SHA, "statusCheckRollup": settled},
                ), mock.patch.object(baton_merge.pr_helpers, "gh") as mock_gh:
                    res = merger.merge_with_updates(10)
                    self.assertFalse(res["ok"])
                    self.assertEqual(res["reason"], "head_changed")
                    mock_gh.assert_not_called()

    def test_behind_update_recheck_blocks_carried_and_unsettled_rollup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _make_env(Path(tmp))
            wt = Path(tmp) / "wt"
            wt.mkdir()
            merger = baton_merge.Merger(env, _make_hooks(), "42", issue="7")
            body_initial = "Summary\n\n## Checks to verify\nnone\n"
            body_updated = "Summary\n\n## Checks to verify\n- verify button\n"

            with mock.patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"}):
                with mock.patch.object(baton_merge.fix, "Runner") as mock_runner_cls, \
                     mock.patch.object(merger, "ci_green", return_value=True), \
                     mock.patch.object(merger, "owner_paths_touched", return_value=[]), \
                     mock.patch.object(baton_merge.pr_helpers, "body", side_effect=[body_initial, body_updated]), \
                     mock.patch.object(baton_merge.pr_helpers, "preflight", return_value=None), \
                     mock.patch.object(
                         merger, "pr_merge_state",
                         return_value={"mergeStateStatus": "BEHIND", "headRefOid": HEAD_SHA},
                     ), mock.patch.object(
                         baton_merge.pr_helpers, "gh",
                         return_value=subprocess.CompletedProcess(["gh"], 0, "", ""),
                     ) as mock_gh, \
                     mock.patch.object(merger, "confirm_new_head", return_value=NEW_HEAD_SHA), \
                     mock.patch.object(merger, "handoff") as mock_handoff, \
                     mock.patch.object(baton_merge.notify, "send_shots"):
                    mock_runner_cls.return_value.waiting_push.return_value = None
                    merger.merge_or_handoff(wt, screenshot=None)
                    mock_handoff.assert_called_once()
                    self.assertEqual(mock_handoff.call_args[0][0], "manual_checks")
                    # gh 只应被调用过 update-branch，绝不能调用 pr merge
                    for call_args in mock_gh.call_args_list:
                        self.assertNotEqual(call_args[0][:2], ("pr", "merge"))

    def test_auto_merge_false_still_hands_off_in_local_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = _make_env(Path(tmp), auto_merge=False)
            wt = Path(tmp) / "wt"
            wt.mkdir()
            merger = baton_merge.Merger(env, _make_hooks(), "42", issue="7")
            with mock.patch.dict(os.environ, {"GIT_STEWARD_LOCAL": "1"}):
                with mock.patch.object(baton_merge.pr_helpers, "body", return_value="## Checks to verify\nnone\n"), \
                     mock.patch.object(merger, "handoff") as mock_handoff, \
                     mock.patch.object(baton_merge.pr_helpers, "gh") as mock_gh:
                    merger.merge_or_handoff(wt, screenshot=None)
                    mock_handoff.assert_called_once()
                    self.assertEqual(mock_handoff.call_args[0][0], "auto_merge_off")
                    mock_gh.assert_not_called()

    def test_no_ai_attribution_in_pr_and_merge_modules(self) -> None:
        for path in (BATON_PKG / "pr.py", BATON_PKG / "merge.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("Co-authored-by", text)
            self.assertNotIn("Co-Authored-By", text)
            self.assertNotIn("Generated with", text)
            self.assertNotIn("baton-author", text)


if __name__ == "__main__":
    unittest.main()
