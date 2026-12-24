"""完整插件公开入口；Git 保留独立解释器，真实退出码不包装成成功。"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

from .config import ConfigError, read_json
from .layout import Layout, launch_argv, plugin_environment

PLUGIN_ROOT = Path(__file__).resolve().parent / "plugins"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def dispatch(family, argv, home=None):
    os.environ.update(plugin_environment(home))
    if family == "clean":
        sys.path.insert(0, str(PLUGIN_ROOT / "smart_clean/src"))
        from tc.cli import main
        return main(argv or ["status"])
    if family == "migrate":
        from .migration import main
        return main(argv, home)
    if family == "git":
        layout = Layout.resolve(home)
        action = argv[0] if argv else "status"
        if action == "logs":
            return subprocess.call(["/usr/bin/journalctl", "--user", "-u", "mach-git.service", "-n", "50", "--no-pager", *argv[1:]])
        if action == "service-status":
            return subprocess.call(["/usr/bin/systemctl", "--user", "status", "mach-git.timer", "mach-git.service", "--no-pager"])
        if sys.version_info < (3, 15):
            if not layout.git_python.is_file():
                raise ConfigError(f"Git插件需要独立Python3.15运行时：{layout.git_python}；运行 mach migrate runtime --python /绝对路径/python3.15")
            return subprocess.call(launch_argv("git", *(argv or ["status"]), python=layout.git_python, home=home))
        engine = PLUGIN_ROOT / "smart_git/integration"
        if action == "verify":
            module = _load("mach_git_validation", engine / "validate.py")
            sys.argv = ["mach git verify", *argv[1:]]
            return module.main()
        if action == "config-refresh":
            steward = _load("mach_git_steward", engine / "steward.py")
            policy = read_json(layout.git_config / "policy.json")
            steward.render_config(policy["repositories"])
            maintained = [item for item in policy["repositories"] if item["mode"] == "maintain"]
            if maintained:
                steward.render_config(maintained, publishing=True)
            print(json.dumps({"status": "success", "configuration_generated": True, "discovery_executed": False}))
            return 0
        steward = _load("mach_git_steward", engine / "steward.py")
        return steward.main(argv or ["status"])
    raise ConfigError("未知插件入口")


def early_route(argv):
    """只解析公共 --home 前缀，插件其余参数原样交给已有解析器。"""
    args = list(argv)
    home = None
    if args[:1] == ["--home"]:
        if len(args) < 3:
            return None
        home, args = args[1], args[2:]
    elif args and args[0].startswith("--home="):
        home, args = args[0].split("=", 1)[1], args[1:]
    if args and args[0] in {"clean", "git", "migrate"}:
        return args[0], args[1:], home
    if len(args) >= 2 and args[0] in {"plan", "run"} and ":" in args[1]:
        family, resource_id = args[1].split(":", 1)
        if family in {"clean", "git"}:
            apply = args[0] == "run" and args[2:] == ["--apply"]
            if args[2:] not in ([], ["--apply"]) or (args[0] == "plan" and args[2:]):
                raise ConfigError("完整插件资源只接受 plan ID 或 run ID [--apply]")
            if family == "clean":
                command = ["run", resource_id, "--apply"] if apply else ["preview", resource_id]
            else:
                command = ["run", "--repo", resource_id] + ([] if apply else ["--dry-run"])
            return family, command, home
    return None


def resource_views(paths):
    layout = Layout(paths, paths.home / "data" if paths.home else Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "machinepilot")
    result = []
    if layout.clean_config.is_file():
        for item in read_json(layout.clean_config)["policies"]:
            result.append({"id": "clean:" + item["id"], "plugin": "clean", "backend": "smart-clean", "path": item.get("root"),
                           "enabled": item["enabled"], "kind": item["kind"], "configuration": str(layout.clean_config), "schedule_owner": "mach"})
    policy_path = layout.git_config / "policy.json"
    if policy_path.is_file():
        policy = read_json(policy_path)
        for item in policy["repositories"]:
            result.append({"id": "git:" + item["id"], "plugin": "git", "backend": "smart-git", "path": item["source"],
                           "enabled": not policy["paused"] and item["mode"] != "disabled", "mode": item["mode"],
                           "configuration": str(policy_path), "schedule_owner": "mach"})
    return result
