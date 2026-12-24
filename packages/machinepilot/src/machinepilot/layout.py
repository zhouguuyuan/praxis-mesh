"""插件路径和命令的唯一生产者；源码树与 wheel 安装使用同一契约。"""
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import Paths


@dataclass(frozen=True)
class Layout:
    paths: Paths
    data: Path

    @classmethod
    def resolve(cls, home=None):
        home = home or os.environ.get("MACH_HOME")
        paths = Paths.resolve(home)
        data = paths.home / "data" if paths.home else Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "machinepilot"
        return cls(paths, data)

    @property
    def clean_config(self):
        return self.paths.config / "clean/registry.json"

    @property
    def clean_state(self):
        return self.paths.state / "clean"

    @property
    def git_config(self):
        return self.paths.config / "git"

    @property
    def git_state(self):
        return self.paths.state / "git"

    @property
    def git_python(self):
        return self.data / "runtimes/git/bin/python"

    @property
    def migration(self):
        return self.paths.state / "migration.json"


def launch_argv(*args, python=None, home=None):
    entry = Path(__file__).resolve().parents[2] / "mach.py"
    argv = [str(python or sys.executable), "-I"]
    argv += [str(entry if entry.is_file() else Path(__file__).with_name("bootstrap.py"))]
    home = home or os.environ.get("MACH_HOME")
    if home:
        argv += ["--home", str(Path(home).absolute())]
    return [*argv, *map(str, args)]


def plugin_environment(home=None):
    layout = Layout.resolve(home)
    env = dict(os.environ)
    if layout.paths.home:
        env["MACH_HOME"] = str(layout.paths.home)
    else:
        env.pop("MACH_HOME", None)
    env.update(TC_REGISTRY=str(layout.clean_config), TC_STATE=str(layout.clean_state),
               MACH_GIT_CONFIG=str(layout.git_config), MACH_GIT_STATE=str(layout.git_state),
               MACH_GIT_PYTHON=str(layout.git_python))
    return env
