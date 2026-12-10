"""user_host_install 的包根布局与 launcher 收敛回归。

守的边界：

- 旧布局（包就在 HOME 根）与新布局（包在 ``HOME/<项目>/AgentOS``）都能生成
  可直接运行的入口，子进程里 ``AgentOS.__path__`` 指向该包；
- 入口只写相对 HOME 的 ``PACKAGE_REL``，宿主目录整体改名/搬移后仍可用；
- 包根越出 HOME、或缺普通文件 ``__init__.py`` ⇒ 具名拒绝；
- 内容不同的 launcher：不带 ``--adopt-launcher`` ⇒ 拒绝；非 AgentOS 内容即使
  带 adopt 也拒绝且不吃掉原文件；
- adopt 只替换带 AgentOS 标记的早期入口，并在 manifest 记录；再装一次零改动。

所有用例使用真实临时目录，不 mock 文件系统。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from AgentOS.integrations.claude_code import user_host_install as install_mod

#: 假包里的宿主模块：只回显被 launcher 解析出的 AgentOS 包路径。
FAKE_USER_HOST = '''
import json
import sys


def main(argv=None):
    print(json.dumps(list(sys.modules["AgentOS"].__path__)))
    return 0
'''

MARKED_LAUNCHER = (
    '#!/usr/bin/env python3\n'
    '"""AgentOS 用户级入口（早期手写版本）。"""\n'
    'raise SystemExit("should have been replaced")\n'
)


def _make_package(root: Path) -> Path:
    """创建一个可被 launcher 导入的最小 AgentOS 包。"""
    module_dir = root / "integrations" / "claude_code"
    module_dir.mkdir(parents=True, exist_ok=True)
    for directory in (root, root / "integrations", module_dir):
        (directory / "__init__.py").write_text("", encoding="utf-8")
    (module_dir / "user_host.py").write_text(FAKE_USER_HOST, encoding="utf-8")
    return root


def _write_skill(source_root: Path) -> None:
    skill = source_root / ".claude" / "skills" / "agentos" / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("# agentos\n", encoding="utf-8")


def _clean_env() -> dict:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("AGENTOS_PACKAGE", None)
    return env


def _run_launcher(home: Path, cwd: Path, env: dict | None = None) -> list[str]:
    result = subprocess.run(
        [sys.executable, str(home / "agentos")],
        cwd=str(cwd), env=env or _clean_env(),
        capture_output=True, text=True, timeout=120,
    )
    if result.returncode != 0:
        raise AssertionError(f"launcher 退出 {result.returncode}: {result.stderr}")
    return json.loads(result.stdout.strip().splitlines()[-1])


class UserHostInstallLayoutTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.source = self.tmp / "source"
        _write_skill(self.source)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _install(self, home: Path, **kwargs) -> dict:
        return install_mod.install(
            str(home), source_root=str(self.source), **kwargs)

    # ------------------------------------------------------------------
    # 正控：两种布局都能运行
    # ------------------------------------------------------------------

    def test_legacy_layout_launcher_runs(self) -> None:
        home = self.tmp / "AgentOS"
        package = _make_package(home)

        result = self._install(home)

        self.assertEqual(result["package_rel"], ".")
        self.assertEqual(os.path.realpath(result["package_root"]),
                         os.path.realpath(package))
        self.assertEqual(_run_launcher(home, self.tmp),
                         [os.path.realpath(package)])

    def test_new_layout_launcher_uses_relative_package_path(self) -> None:
        home = self.tmp / "AgentOS"
        package = _make_package(home / "crypto-quant" / "AgentOS")

        result = self._install(home)

        self.assertEqual(result["package_rel"], "crypto-quant/AgentOS")
        text = (home / "agentos").read_text(encoding="utf-8")
        self.assertIn("PACKAGE_REL = 'crypto-quant/AgentOS'", text)
        # 不写安装时的绝对路径：整棵树必须可搬移。
        self.assertNotIn(str(self.tmp), text)
        self.assertEqual(_run_launcher(home, self.tmp),
                         [os.path.realpath(package)])

        # 整体改名后仍可运行（相对路径证明）。
        moved = self.tmp / "MovedHost"
        os.rename(home, moved)
        self.assertEqual(
            _run_launcher(moved, self.tmp),
            [os.path.realpath(moved / "crypto-quant" / "AgentOS")])

    def test_agentos_package_env_overrides_relative_default(self) -> None:
        home = self.tmp / "AgentOS"
        _make_package(home)
        self._install(home)
        alternate = _make_package(self.tmp / "alternate" / "AgentOS")

        env = _clean_env()
        env["AGENTOS_PACKAGE"] = str(alternate)
        self.assertEqual(_run_launcher(home, self.tmp, env=env),
                         [os.path.realpath(alternate)])

    # ------------------------------------------------------------------
    # 负控：包根非法
    # ------------------------------------------------------------------

    def test_package_outside_home_refused(self) -> None:
        home = self.tmp / "AgentOS"
        home.mkdir()
        outside = _make_package(self.tmp / "outside" / "AgentOS")

        with self.assertRaises(install_mod.InstallRefused) as caught:
            self._install(home, package_root=str(outside))
        self.assertIn("越出宿主根", str(caught.exception))

    def test_no_default_package_refused_with_next_step(self) -> None:
        home = self.tmp / "AgentOS"
        home.mkdir()  # 空 HOME：既无 crypto-quant/AgentOS，也无根包

        with self.assertRaises(install_mod.InstallRefused) as caught:
            self._install(home)
        self.assertIn("--package-root", str(caught.exception))

    def test_package_without_init_refused(self) -> None:
        home = self.tmp / "AgentOS"
        bare = home / "crypto-quant" / "AgentOS"
        bare.mkdir(parents=True)

        with self.assertRaises(install_mod.InstallRefused) as caught:
            self._install(home, package_root=str(bare))
        self.assertIn("__init__.py", str(caught.exception))

    # ------------------------------------------------------------------
    # launcher 冲突 / adopt 通道
    # ------------------------------------------------------------------

    def test_different_launcher_refused_without_adopt(self) -> None:
        home = self.tmp / "AgentOS"
        _make_package(home / "crypto-quant" / "AgentOS")
        home.mkdir(parents=True, exist_ok=True)
        original = '#!/bin/sh\necho mine\n'
        (home / "agentos").write_text(original, encoding="utf-8")

        with self.assertRaises(install_mod.InstallRefused) as caught:
            self._install(home)
        self.assertIn("--adopt-launcher", str(caught.exception))
        self.assertEqual((home / "agentos").read_text(encoding="utf-8"),
                         original)

    def test_non_agentos_launcher_refused_even_with_adopt(self) -> None:
        home = self.tmp / "AgentOS"
        _make_package(home / "crypto-quant" / "AgentOS")
        home.mkdir(parents=True, exist_ok=True)
        original = '#!/bin/sh\necho not an agentos entry\n'
        (home / "agentos").write_text(original, encoding="utf-8")

        with self.assertRaises(install_mod.InstallRefused) as caught:
            self._install(home, adopt_launcher=True)
        self.assertIn("不是 AgentOS 入口", str(caught.exception))
        self.assertEqual((home / "agentos").read_text(encoding="utf-8"),
                         original)

    def test_adopt_replaces_marked_launcher_and_records_it(self) -> None:
        home = self.tmp / "AgentOS"
        _make_package(home / "crypto-quant" / "AgentOS")
        home.mkdir(parents=True, exist_ok=True)
        (home / "agentos").write_text(MARKED_LAUNCHER, encoding="utf-8")

        result = self._install(home, adopt_launcher=True)

        self.assertEqual(result["adopted"], ["launcher"])
        self.assertEqual(result["package_rel"], "crypto-quant/AgentOS")
        self.assertEqual(
            (home / "agentos").read_bytes(),
            install_mod._launcher_bytes(result["package_rel"]))
        self.assertEqual(_run_launcher(home, self.tmp),
                         [os.path.realpath(
                             home / "crypto-quant" / "AgentOS")])

        manifest_path = (Path(result["backup_dir"])
                         / "manifest.json")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        launcher = [row for row in manifest["files"]
                    if row["key"] == "launcher"]
        self.assertEqual(len(launcher), 1)
        self.assertTrue(launcher[0]["adopted"])
        self.assertEqual(manifest["package_rel"], "crypto-quant/AgentOS")

        # 收敛完成后再装一次：零改动、不再记为 adopt。
        again = self._install(home, adopt_launcher=True)
        self.assertEqual(again["changed"], 0)
        self.assertEqual(again["adopted"], [])


if __name__ == "__main__":
    unittest.main()
