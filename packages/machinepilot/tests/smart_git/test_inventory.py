"""inventory.py 单元测试：基于临时真实 Git 仓库验证只读发现适配器。"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


INVENTORY_PATH = (Path(__file__).resolve().parents[2] / "src/machinepilot/plugins/smart_git/integration") / "inventory.py"


def _load_inventory_module():
    """通过明确文件路径加载 inventory 模块，不依赖包安装或 __init__.py。"""
    spec = importlib.util.spec_from_file_location("inventory", INVENTORY_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载模块: {INVENTORY_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


inventory = _load_inventory_module()


def _git(repo_dir: Path, *args: str) -> str:
    """在临时测试仓库中执行 git 命令并返回标准输出。"""
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    res = subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=True,
    )
    return res.stdout.strip()


def _init_repo(repo_dir: Path, branch: str = "main") -> str:
    """初始化一个带初始提交的真实临时 Git 仓库并返回 HEAD SHA。"""
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "init", "-b", branch, str(repo_dir)],
        capture_output=True,
        text=True,
        check=True,
    )
    _git(repo_dir, "config", "user.name", "Test User")
    _git(repo_dir, "config", "user.email", "test@example.com")
    readme = repo_dir / "README.md"
    readme.write_text("hello\n", encoding="utf-8")
    _git(repo_dir, "add", "README.md")
    _git(repo_dir, "commit", "-m", "init")
    return _git(repo_dir, "rev-parse", "HEAD")


class InventoryTestCase(unittest.TestCase):
    """覆盖嵌套发现、worktree 去重、URL 脱敏、dirty 计数与限额截断。"""

    def test_nested_discovery_excludes_and_symlinks(self) -> None:
        """验证嵌套仓库发现、指令文件收集、依赖目录排除与不跟随 symlink。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace"
            outer = root / "outer"
            inner = outer / "packages" / "inner"
            ignored_dep = outer / "node_modules" / "dep-repo"
            outside_target = Path(tmp) / "outside-symlink-target"

            _init_repo(outer)
            _init_repo(inner)
            _init_repo(ignored_dep)
            _init_repo(outside_target)

            (outer / "CLAUDE.md").write_text("# claude\n", encoding="utf-8")
            (outer / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
            os.symlink(outside_target, root / "linked-repo")

            result = inventory.discover([str(root)])
            self.assertFalse(result["truncated"])
            found_paths = [repo["path"] for repo in result["repositories"]]

            outer_real = os.path.realpath(outer)
            inner_real = os.path.realpath(inner)
            self.assertEqual(sorted(found_paths), sorted([outer_real, inner_real]))

            outer_rec = next(r for r in result["repositories"] if r["path"] == outer_real)
            self.assertEqual(
                sorted(outer_rec["instruction_files"]),
                sorted([
                    os.path.realpath(outer / "CLAUDE.md"),
                    os.path.realpath(outer / "AGENTS.md"),
                ]),
            )

    def test_budget_keeps_breadth_first_order_and_detects_extra_child(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'root'
            for name in ('z', 'b', 'a', 'a/nested', 'ignored'):
                _init_repo(root / name)
            _init_repo(root)
            (root / 'file').touch()
            (root / 'alias').symlink_to(root / 'z', target_is_directory=True)
            excluded = [str(root / 'ignored')]
            roots = [str(root), str(root / 'b')]
            result = inventory.discover(roots, excluded, max_dirs=3)
            self.assertEqual(result['visited_dirs'], 3)
            self.assertTrue(result['truncated'])
            self.assertEqual([r['path'] for r in result['repositories']],
                             [str(root), str(root / 'a'), str(root / 'b')])
            result = inventory.discover(roots, excluded, max_dirs=4)
            self.assertTrue(result['truncated'])
            self.assertIn(str(root / 'z'), [r['path'] for r in result['repositories']])
            result = inventory.discover(roots, excluded, max_dirs=5)
            self.assertFalse(result['truncated'])
            self.assertEqual(result['visited_dirs'], 5)

    def test_worktree_git_file_common_dir_dedup(self) -> None:
        """验证 .git 文件型 worktree 与主仓库按 common_dir 去重并保留主路径。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "wt-root"
            main_repo = root / "main-repo"
            worktree_dir = root / "a-worktree"

            _init_repo(main_repo)
            _git(main_repo, "worktree", "add", "-b", "feat/wt", str(worktree_dir))

            self.assertTrue((worktree_dir / ".git").is_file())

            result = inventory.discover([str(root)])
            self.assertEqual(len(result["repositories"]), 1)
            repo = result["repositories"][0]
            self.assertEqual(repo["path"], os.path.realpath(main_repo))
            self.assertEqual(repo["common_dir"], os.path.realpath(main_repo / ".git"))

    def test_remote_url_credential_stripping_and_filtering(self) -> None:
        """验证仅接受 github.com remote、剥离凭据且不在错误或输出中泄露认证信息。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "remotes"
            repo_https = root / "repo-https"
            repo_ssh = root / "repo-ssh"
            repo_gitlab = root / "repo-gitlab"

            _init_repo(repo_https)
            _git(
                repo_https,
                "remote",
                "add",
                "origin",
                "https://{}:{}@github.com/octocat/hello-world.git".format("x-access-token", "ghp_SecretToken999"),
            )

            _init_repo(repo_ssh)
            _git(repo_ssh, "remote", "add", "origin", "git@github.com:octocat/ssh-repo.git")

            _init_repo(repo_gitlab)
            _git(
                repo_gitlab,
                "remote",
                "add",
                "origin",
                "https://{}:{}@gitlab.com/someone/private-proj.git".format("oauth2", "glpat_Secret888"),
            )

            result = inventory.discover([str(root)])
            serialized = json.dumps(result, ensure_ascii=False)
            self.assertNotIn("ghp_SecretToken999", serialized)
            self.assertNotIn("glpat_Secret888", serialized)
            self.assertNotIn("x-access-token", serialized)
            self.assertNotIn("oauth2", serialized)

            by_path = {r["path"]: r for r in result["repositories"]}
            self.assertEqual(
                by_path[os.path.realpath(repo_https)]["github_repo"],
                "octocat/hello-world",
            )
            self.assertEqual(
                by_path[os.path.realpath(repo_ssh)]["github_repo"],
                "octocat/ssh-repo",
            )
            self.assertIsNone(by_path[os.path.realpath(repo_gitlab)]["github_repo"])

    def test_porcelain_byte_boundaries_and_incomplete_records(self) -> None:
        parse = inventory._parse_porcelain_z
        raw = b"?? x\xff\n\0R  new\0?? old\0 C a\0b\0 M path with spaces\0"
        self.assertEqual(parse([]), 0)
        for i in range(len(raw) + 1):
            self.assertEqual(parse([raw[:i], raw[i:]]), 4)
        self.assertEqual(parse(raw[i:i + 1] for i in range(len(raw))), 4)
        self.assertEqual(parse([b"?? ", *([b"a" * 65536] * 20), b"\0"]), 1)
        for bad in [b"?? x", b"R  new\0", b" C new\0old", b"R  new\0\0", b"?? \0", b"M\0"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse([bad])

    def test_status_stream_discards_partial_results_on_failure(self) -> None:
        popen = subprocess.Popen
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            subprocess.run(["git", "init", "-q", tmp], check=True)
            self.assertEqual(inventory._status_count(tmp), 0)
            for ending, error in [
                ("sys.exit(17)", "exit code 17"),
                ("os.write(1, b'?? unfinished')", "ValueError"),
                ("time.sleep(5)", "TimeoutExpired"),
                ("os.close(1); time.sleep(5)", "TimeoutExpired"),
            ]:
                script = "import os,sys,time; os.write(1, b'?? file\\x00'); os.write(2, b'private'); " + ending

                def launch(argv, script=script, **kwargs):
                    if argv[3:] == ["status", "--porcelain", "-z"]:
                        return popen([sys.executable, "-I", "-c", script], **kwargs)
                    return popen(argv, **kwargs)

                with (self.subTest(ending=ending), patch.object(inventory, "_GIT_TIMEOUT_SECONDS", 0.5),
                      patch.object(inventory.subprocess, "Popen", side_effect=launch)):
                    record, _, _ = inventory._inspect_repository(tmp)
                    self.assertTrue(record["dirty"])
                    self.assertEqual(record["dirty_count"], 0)
                    self.assertIn(error, record["error"])
                    self.assertNotIn("private", str(record))

    def test_dirty_rename_untracked_and_error_not_clean(self) -> None:
        """验证 dirty/rename/untracked 精确计数、default_branch 提取与错误不当 clean。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dirty-check"
            repo_dirty = root / "repo-dirty"
            repo_corrupt = root / "repo-corrupt"

            head_sha = _init_repo(repo_dirty, branch="main")
            _git(repo_dirty, "update-ref", "refs/remotes/origin/main", head_sha)
            _git(repo_dirty, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
            # 1 条重命名 + 1 条未跟踪文件 = 2 条 dirty 记录
            _git(repo_dirty, "mv", "README.md", "README_NEW.md")
            (repo_dirty / "untracked.txt").write_text("new\n", encoding="utf-8")

            _init_repo(repo_corrupt, branch="main")
            # 破坏索引使 git status 失败，验证不会误判为 clean
            (repo_corrupt / ".git" / "index").write_bytes(b"corrupt-index-bytes")

            result = inventory.discover([str(root)])
            by_path = {r["path"]: r for r in result["repositories"]}

            dirty_rec = by_path[os.path.realpath(repo_dirty)]
            self.assertTrue(dirty_rec["dirty"])
            self.assertEqual(dirty_rec["dirty_count"], 2)
            self.assertEqual(dirty_rec["head"], head_sha)
            self.assertEqual(dirty_rec["default_branch"], "main")

            corrupt_rec = by_path[os.path.realpath(repo_corrupt)]
            self.assertTrue(corrupt_rec["dirty"])
            self.assertIn("error", corrupt_rec)

    def test_missing_file_roots_max_dirs_and_cli(self) -> None:
        """验证缺失/文件根路径错误处理、max_dirs 严格截断及 python -I CLI 输出。"""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            missing_root = base / "does-not-exist"
            file_root = base / "plain-file.txt"
            file_root.write_text("not a dir\n", encoding="utf-8")

            scan_root = base / "tree"
            for i in range(4):
                (scan_root / f"sub_{i}").mkdir(parents=True, exist_ok=True)

            result = inventory.discover(
                [str(missing_root), str(file_root), str(scan_root)],
                max_dirs=2,
            )
            self.assertTrue(result["truncated"])
            self.assertEqual(result["visited_dirs"], 2)
            error_paths = {err["path"] for err in result["errors"]}
            self.assertIn(os.path.abspath(missing_root), error_paths)
            self.assertIn(os.path.abspath(file_root), error_paths)

            cli_proc = subprocess.run(
                [sys.executable, "-I", str(INVENTORY_PATH), str(scan_root), "--max-dirs", "2"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            cli_data = json.loads(cli_proc.stdout)
            self.assertTrue(cli_data["truncated"])
            self.assertEqual(cli_data["visited_dirs"], 2)
            self.assertIsInstance(cli_data["exclusions"], list)


if __name__ == "__main__":
    unittest.main()
