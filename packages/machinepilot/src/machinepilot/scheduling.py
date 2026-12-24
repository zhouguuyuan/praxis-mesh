"""只生成 systemd user 单元，不调用安装或启用命令。"""
import os
import sys
from pathlib import Path

from .config import ConfigError, Paths, validate_resource


def _quote(value, *, executable=False):
    value = str(value)
    if any(ord(char) < 32 for char in value):
        raise ConfigError("单元参数不能包含控制字符")
    value = value.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    if executable:
        value = value.replace("$", "$$")
    return '"' + value + '"'


def render(resource, home, output_dir, python_executable=None):
    validate_resource(resource)
    if resource["backend"] != "native" or resource["schedule"]["owner"] != "machinepilot":
        raise ConfigError("外部管理资源已有调度所有者，禁止生成重复 timer")
    if not resource["enabled"]:
        raise ConfigError("资源未启用，不能生成自动执行单元")
    permission = "trash" if resource["plugin"] == "clean" else "ai"
    if not resource["authorization"][permission] or (permission == "ai" and not resource["runtime"]):
        raise ConfigError("缺少资源执行授权或 Runtime")
    executable = python_executable or sys.executable
    if not Path(executable).is_absolute():
        raise ConfigError("Python 可执行文件必须为绝对路径")
    entry = Path(__file__).resolve().parents[2] / "machinepilot.py"
    argv = [executable, "-I"]
    argv += [str(entry)] if entry.is_file() else ["-m", "machinepilot"]
    if home is not None:
        argv += ["--home", str(Path(home).absolute())]
    argv += ["run", resource["id"], "--apply"]
    name = "machinepilot-" + resource["id"]
    environment = ""
    if home is None:
        paths = Paths.resolve()
        environment = ("Environment=" + _quote("XDG_CONFIG_HOME=" + str(paths.config.parent)) + "\n"
                       + "Environment=" + _quote("XDG_STATE_HOME=" + str(paths.state.parent)) + "\n")
    service = ("[Unit]\nDescription=MachinePilot " + resource["id"] + "\n\n[Service]\nType=oneshot\n"
               + "UMask=0077\nNoNewPrivileges=yes\n" + environment
               + "ExecStart=" + " ".join(_quote(arg, executable=True) for arg in argv) + "\n"
               + "TimeoutStartSec=35min\nKillMode=control-group\n")
    interval = resource["schedule"]["interval_hours"]
    timer = ("[Unit]\nDescription=MachinePilot timer " + resource["id"]
             + f"\n\n[Timer]\nOnBootSec=5min\nOnUnitActiveSec={interval:g}h\nUnit={name}.service\n"
             + "\n[Install]\nWantedBy=timers.target\n")
    output_dir = Path(output_dir).expanduser().absolute()
    if output_dir.resolve() != output_dir:
        raise ConfigError("输出目录不能包含符号链接")
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    created = []
    try:
        for suffix, content in (("service", service), ("timer", timer)):
            path = output_dir / f"{name}.{suffix}"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            created.append(path)
            with os.fdopen(fd, "w") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
    except BaseException:
        for path in created:
            path.unlink()
        raise
    return {"status": "success", "files": list(map(str, created)), "installed": False, "enabled": False,
            "missed_run": "开机后5分钟运行一次，不重放休眠期间历史次数", "note": "仅渲染；尚未安装、启用或执行"}
