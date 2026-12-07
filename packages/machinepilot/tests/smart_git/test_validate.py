"""真实 bwrap 边界测试；不读取真实秘密，不访问外部网络。"""
import importlib.util
import os
import socket
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = (Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_git')
spec = importlib.util.spec_from_file_location("host_validation", ROOT / "integration/validate.py")
validation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validation)


class ValidateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir="/tmp")
        self.root = Path(self.temporary.name)
        self.owned = self.root / "owned"
        self.cwd = self.owned / "candidate"
        self.cwd.mkdir(parents=True)
        self.logs = self.root / "logs"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.cwd)], check=True)
        (self.cwd / "code.py").write_text("value = 1\n")
        self.git("add", "--", "code.py")
        self.git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-q", "-m", "fixture")
        self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD").strip())

    def tearDown(self):
        self.temporary.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.cwd), *args], check=True,
                              capture_output=True, text=True).stdout

    def run_code(self, code, **settings):
        specification = {"commands": [{"argv": ["/usr/bin/python3", "-I", "-c", code]}], **settings}
        return validation.run(self.cwd, specification, self.logs, owned_root=self.owned)

    def test_allowed_write_private_read_environment_and_network_isolation(self):
        outside = self.root / "host-private-fixture"
        outside.write_text("not a real credential")
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen(5)
        port = listener.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass  # 对照：宿主端口确实可连接，不能用不存在的服务假证隔离。
        code = f"""
import os, pathlib, socket
assert not pathlib.Path({str(outside)!r}).exists()
assert os.environ.get('HOST_TEST_SECRET') is None
assert not pathlib.Path('/proc/{os.getpid()}').exists()
pathlib.Path('test-output').write_text('allowed')
try:
    pathlib.Path('.git/config').write_text('tampered')
except OSError:
    pass
else:
    raise AssertionError('Git controls writable')
s = socket.socket()
s.settimeout(0.2)
try:
    s.connect(('127.0.0.1', {port}))
except OSError:
    pass
else:
    raise AssertionError('network namespace escaped')
"""
        old = os.environ.get("HOST_TEST_SECRET")
        os.environ["HOST_TEST_SECRET"] = "fixture-only"
        try:
            result = self.run_code(code)
        finally:
            if old is None:
                os.environ.pop("HOST_TEST_SECRET", None)
            else:
                os.environ["HOST_TEST_SECRET"] = old
        self.assertTrue(result["ok"], result)
        self.assertEqual((self.cwd / "test-output").read_text(), "allowed")
        self.assertEqual(outside.read_text(), "not a real credential")

    def test_dependency_mount_is_readonly(self):
        dependency = self.root / "dependency"
        dependency.mkdir()
        (dependency / "version").write_text("locked")
        result = self.run_code("""
from pathlib import Path
assert Path('/workspace/.venv/version').read_text() == 'locked'
try:
    Path('/workspace/.venv/version').write_text('tampered')
except OSError:
    pass
else:
    raise AssertionError('dependency writable')
""", readonly_mounts=[{"source": str(dependency), "target": "/workspace/.venv"}])
        self.assertTrue(result["ok"], result)
        self.assertEqual((dependency / "version").read_text(), "locked")

    def test_failure_timeout_and_changed_candidate_are_not_success(self):
        self.assertFalse(self.run_code("raise SystemExit(7)")["ok"])
        timed = self.run_code("import time; time.sleep(10)", timeout_seconds=1)
        self.assertEqual(timed["reason"], "timeout")
        changed = self.run_code("from pathlib import Path; Path('code.py').write_text('changed')")
        self.assertEqual(changed["reason"], "candidate_changed")

    def test_outside_workspace_or_private_mount_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "owned"):
            validation.run(self.root, {"commands": []}, self.logs, owned_root=self.owned)
        with self.assertRaisesRegex(ValueError, "私有"):
            validation.sandbox_argv(self.cwd, ["true"], [{"source": str(Path.home()), "target": "/opt/leak"}])

    def test_explicit_test_files_and_no_parallel_or_directory_sweep(self):
        policies = [
            {"argv": ["/usr/bin/python3", "-m", "pytest", "-q"], "test_files": []},
            {"argv": ["/usr/bin/python3", "-m", "pytest", "-nauto"], "test_files": ["code.py"]},
            {"argv": ["/usr/bin/python3", "-m", "pytest", "tests"], "test_files": ["code.py"]},
            {"argv": ["/usr/bin/python3", "-m", "pytest"], "test_files": ["code.py"] * 4},
            {"argv": ["/bin/bash", "-c", "pytest"]},
        ]
        for policy in policies:
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                validation.run(self.cwd, {"commands": [policy]}, self.logs, owned_root=self.owned)

    def test_scope_checks_both_rename_ends(self):
        self.git("mv", "code.py", "allowed.py")
        with self.assertRaisesRegex(ValueError, "code.py"):
            validation.check_scope(self.cwd, "origin/main", ["allowed.py"])
        self.assertEqual(set(validation.check_scope(self.cwd, "origin/main", ["*.py"])), {"code.py", "allowed.py"})


if __name__ == "__main__":
    unittest.main()
